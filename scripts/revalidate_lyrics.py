"""Revalidate cached LRC timestamps against duration-matched LRClib lyrics."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

# Enforce UTF-8 output on Windows
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dadtool import gamestate, lyrics, meta, paths
from dadtool.lrc_common import fetch_lrclib, parse_lrc_lines, read_lrc_tags, write_no_bom


def log(*args):
    print(*args, file=sys.stderr, flush=True)


def get_audio_duration(path: Path) -> float:
    """Read audio duration via soundfile/mutagen headers, falling back to imageio-ffmpeg."""
    try:
        import soundfile as sf
        return float(sf.info(str(path)).duration)
    except Exception:
        pass
    try:
        from mutagen import File as MF
        f = MF(str(path))
        if f and getattr(f, "info", None) and getattr(f.info, "length", None):
            return float(f.info.length)
    except Exception:
        pass
    try:
        import imageio_ffmpeg
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        out = subprocess.run(
            [ff, "-i", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", out.stderr or "")
        if m:
            hours, minutes, seconds = int(m.group(1)), int(m.group(2)), float(m.group(3))
            return hours * 3600 + minutes * 60 + seconds
    except Exception as e:
        log(f"Error getting duration for {path.name}: {e}")
    return 0.0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fix", action="store_true", help="overwrite mismatched files with correct lyrics")
    ap.add_argument("--limit", type=int, default=0, help="limit number of files to process")
    args = ap.parse_args()

    if args.fix:
        try:
            gamestate.refuse_if_running()
        except RuntimeError as e:
            log(f"Error: {e}")
            sys.exit(1)

    cfg = paths.load_config()
    eff_transliterate = bool(cfg.get("transliterate_lyrics", False))
    try:
        ldir = lyrics.cache_dir()
    except RuntimeError as e:
        log(f"Error: {e}")
        sys.exit(1)
    idir = paths.imported_songs_dir()
    catalog_path = ldir / "_catalog.jsonl"

    log(f"Lyrics directory: {ldir}")
    log(f"Imported songs directory: {idir}")

    if not ldir.exists():
        log("Error: Lyrics cache directory does not exist.")
        sys.exit(1)

    catalog: dict = {}
    if catalog_path.exists():
        try:
            for line in catalog_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                obj = json.loads(line)
                k = obj.get("key")
                if k:
                    catalog[str(k)] = obj
        except Exception as e:
            log(f"Warning: Failed to load catalog: {e}")

    imported: dict[str, dict] = {}
    if idir.exists():
        for d in idir.iterdir():
            if d.is_dir():
                mj = d / "Meta.json"
                audio = d / "Audio.ogg"
                if mj.exists() and audio.exists():
                    try:
                        meta_data, _ = meta.read_meta(mj)
                        uid = str(meta_data.get("uniqueId") or "")
                        if uid:
                            imported[uid] = {"folder": d.name, "path": audio, "meta": meta_data}
                    except Exception as e:
                        log(f"Warning: Failed to parse Meta.json in {d.name}: {e}")

    lrc_files = sorted(ldir.glob("*.lrc"), key=lambda p: p.name)
    if args.limit > 0:
        lrc_files = lrc_files[: args.limit]

    log(f"Found {len(lrc_files)} cached LRC files to validate.\n")
    print("| Key | Artist - Title | Duration (s) | Status | Details |")
    print("| --- | --- | --- | --- | --- |")

    mismatches = fixed_count = ok_count = no_online_count = 0

    for p in lrc_files:
        key = p.stem
        cached_text = p.read_text(encoding="utf-8", errors="replace")
        ti, ar = read_lrc_tags(cached_text)

        duration = 0.0
        start_off = 0.0
        if key in imported:
            duration = get_audio_duration(imported[key]["path"])
            start_off = float(imported[key]["meta"].get("startSongOffset") or 0.0)
        elif key in catalog:
            duration = float(catalog[key].get("durationSec") or 0.0)

        if not ti or not ar:
            if key in catalog:
                ti = ti or catalog[key].get("title")
                ar = ar or catalog[key].get("artist")
            elif key in imported:
                ia, it = lyrics._artist_title(imported[key]["meta"])
                ti = ti or it
                ar = ar or ia

        if not ti:
            print(f"| {key} | Unknown Song | {duration:.1f} | SKIPPED | Missing title metadata in LRC |")
            continue

        label = f"{(ar or 'Unknown')} - {ti}"
        if duration <= 0.0:
            print(f"| {key} | {label} | 0.0 | SKIPPED | Unknown duration |")
            continue

        online_text = fetch_lrclib(ar or "", ti, duration)
        if not online_text:
            is_asr = "ASR" in cached_text or "faster-whisper" in cached_text
            status = "ASR_DRAFT" if is_asr else "NO_ONLINE_SYNC"
            print(f"| {key} | {label} | {duration:.1f} | {status} | No synced lyrics on LRClib matching duration |")
            no_online_count += 1
            continue

        cached_lines = parse_lrc_lines(cached_text)
        online_lines = parse_lrc_lines(online_text)
        if key in imported and start_off > 0:
            for ln in online_lines:
                ln["t"] = max(0.0, round(ln["t"] - start_off, 2))
            online_lines = [ln for ln in online_lines if ln["t"] >= 0.0]

        if not cached_lines or not online_lines:
            print(f"| {key} | {label} | {duration:.1f} | SKIPPED | Failed to parse timestamps |")
            continue

        compare_limit = min(3, len(cached_lines), len(online_lines))
        diffs = [abs(cached_lines[i]["t"] - online_lines[i]["t"]) for i in range(compare_limit)]
        mismatch = any(d > 1.0 for d in diffs)

        if mismatch:
            mismatches += 1
            max_diff = max(diffs)
            details = (
                f"Timestamps differ (max diff: {max_diff:.2f}s). "
                f"Cached starts at {cached_lines[0]['t']:.2f}s, online at {online_lines[0]['t']:.2f}s."
            )
            if args.fix:
                lyrics._backup_existing(p)
                out_lines = [dict(ln) for ln in online_lines]
                if eff_transliterate:
                    for ln in out_lines:
                        ln["text"] = lyrics.transliterate_line(ln["text"])
                by_tag = "dadtool (online synced LRC, trim-corrected)" if key in imported else "dadtool (LRClib, built-in)"
                new_content = lyrics._format_lrc(ti, ar or "", out_lines, by_tag)
                write_no_bom(p, new_content)
                fixed_count += 1
                status = "FIXED"
            else:
                status = "MISMATCH"
            print(f"| {key} | {label} | {duration:.1f} | **{status}** | {details} |")
        else:
            ok_count += 1
            print(f"| {key} | {label} | {duration:.1f} | OK | Timestamps align within {max(diffs):.2f}s |")

    log(f"\nRevalidation complete: {ok_count} OK, {mismatches} mismatches, {no_online_count} no online matches.")
    if args.fix:
        log(f"Fixed {fixed_count} mismatched files.")


if __name__ == "__main__":
    main()

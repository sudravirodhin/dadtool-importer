"""Revalidate cached LRC timestamps against duration-matched LRClib lyrics."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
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
    ap.add_argument("--imported-only", action="store_true",
                    help="only validate imported songs (leave built-in PS_* tracks untouched)")
    ap.add_argument("--upgrade-asr", action="store_true",
                    help="upgrade cached ASR drafts when duration-matched LRClib lyrics exist")
    ap.add_argument("--pace", type=float, default=0.15,
                    help="delay in seconds between LRClib HTTP lookups (default 0.15)")
    ap.add_argument("--force", action="store_true",
                    help="allow overwriting even if LRClib has far fewer lines than cached")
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
    if args.imported_only:
        lrc_files = [p for p in lrc_files if p.stem in imported and not p.stem.startswith("PS_")]
    if args.limit > 0:
        lrc_files = lrc_files[: args.limit]

    log(f"Found {len(lrc_files)} cached LRC files to validate.\n")
    print("| Key | Artist - Title | Duration (s) | Status | Details |")
    print("| --- | --- | --- | --- | --- |")

    mismatches = fixed_count = ok_count = no_online_count = stub_skip_count = 0
    queried = 0

    for p in lrc_files:
        key = p.stem
        cached_text = p.read_text(encoding="utf-8", errors="replace")
        ti, ar = read_lrc_tags(cached_text)
        header_text = "\n".join(ln for ln in cached_text.splitlines()[:8] if not re.match(r"^\s*\[\d", ln))
        is_asr = ("ASR" in header_text or "faster-whisper" in header_text)

        duration = 0.0
        start_off = 0.0
        if key in imported:
            duration = get_audio_duration(imported[key]["path"])
            start_off = float(imported[key]["meta"].get("startSongOffset") or 0.0)
            ia, it = lyrics._artist_title(imported[key]["meta"])
            if not ti:
                ti = it
            if not ar:
                ar = ia
        elif key in catalog:
            duration = float(catalog[key].get("durationSec") or 0.0)
            if not ti:
                ti = catalog[key].get("title")
            if not ar:
                ar = catalog[key].get("artist")

        if not ti:
            print(f"| {key} | Unknown Song | {duration:.1f} | SKIPPED | Missing title metadata in LRC |")
            continue

        label = f"{(ar or 'Unknown')} - {ti}"
        if duration <= 0.0:
            print(f"| {key} | {label} | 0.0 | SKIPPED | Unknown duration |")
            continue

        if queried and args.pace > 0:
            time.sleep(args.pace)
        queried += 1
        online_text, online_dur = fetch_lrclib(ar or "", ti, duration, return_meta=True)
        if not online_text:
            status = "ASR_DRAFT" if is_asr else "NO_ONLINE_SYNC"
            print(f"| {key} | {label} | {duration:.1f} | {status} | No synced lyrics on LRClib matching duration |")
            no_online_count += 1
            continue

        cached_lines = parse_lrc_lines(cached_text)
        online_lines = parse_lrc_lines(online_text)
        if not cached_lines or not online_lines:
            print(f"| {key} | {label} | {duration:.1f} | SKIPPED | Failed to parse timestamps |")
            continue

        first_t = float(online_lines[0]["t"])
        album_timed = (
            key in imported and start_off > 0.3 and online_dur > 0 and duration > 0
            and first_t < start_off
            and abs(online_dur - (duration - start_off)) + 0.3 < abs(online_dur - duration)
        )
        adj_lines = [dict(ln) for ln in online_lines]
        if key in imported and start_off > 0 and not album_timed:
            for ln in adj_lines:
                ln["t"] = max(0.0, round(ln["t"] - start_off, 2))
            adj_lines = [ln for ln in adj_lines if ln["t"] >= 0.0]
        if not adj_lines:
            print(f"| {key} | {label} | {duration:.1f} | SKIPPED | No lines left after trim offset |")
            continue

        t0_diff = abs(cached_lines[0]["t"] - adj_lines[0]["t"])
        if not args.force and (
            (len(cached_lines) >= 8 and len(adj_lines) < len(cached_lines) * 0.6)
            or (not is_asr and len(cached_lines) >= 8 and len(adj_lines) < len(cached_lines) * 0.75 and t0_diff <= 1.5)
        ):
            stub_skip_count += 1
            print(f"| {key} | {label} | {duration:.1f} | STUB_SKIP | "
                  f"LRClib returned only {len(adj_lines)}L vs cached {len(cached_lines)}L |")
            continue

        nn_diffs = [min(abs(cl["t"] - ol["t"]) for ol in adj_lines) for cl in cached_lines[:5]]
        max_diff = max(t0_diff, sorted(nn_diffs)[len(nn_diffs) // 2])
        upgrade = is_asr and args.upgrade_asr and len(adj_lines) >= 4
        album_fix = album_timed and "album-timed" not in header_text and max_diff > 0.6
        mismatch = upgrade or album_fix or max_diff > 1.2

        if is_asr and not args.upgrade_asr:
            print(f"| {key} | {label} | {duration:.1f} | ASR_DRAFT | Online LRClib exists ({len(adj_lines)}L); pass --upgrade-asr |")
            no_online_count += 1
            continue

        if mismatch:
            mismatches += 1
            off_p = ldir / f"{key}.offset"
            off_note = f" [HAS_OFFSET={off_p.read_text(encoding='utf-8').strip()}]" if off_p.exists() else ""
            reason = "ASR->LRClib upgrade" if upgrade else ("Album-timed shift" if album_fix else f"Timestamps differ (max diff: {max_diff:.2f}s)")
            details = (
                f"{reason}. Cached {len(cached_lines)}L@{cached_lines[0]['t']:.2f}s, "
                f"online {len(adj_lines)}L@{adj_lines[0]['t']:.2f}s.{off_note}"
            )
            if args.fix:
                lyrics._backup_existing(p)
                txt_p = p.with_suffix(".txt")
                if txt_p.exists():
                    lyrics._backup_existing(txt_p)
                out_lines = [dict(ln) for ln in adj_lines]
                if eff_transliterate:
                    for ln in out_lines:
                        ln["text"] = lyrics.transliterate_line(ln["text"])
                if key in imported:
                    by_tag = ("dadtool (online synced LRC, album-timed)" if album_timed
                              else "dadtool (online synced LRC, trim-corrected)")
                else:
                    by_tag = "dadtool (LRClib, built-in)"
                new_content = lyrics._format_lrc(ti, ar or "", out_lines, by_tag)
                write_no_bom(p, new_content)
                if key in imported:
                    write_no_bom(txt_p, "\n".join(ln["text"] for ln in out_lines) + "\n")
                fixed_count += 1
                status = "UPGRADED" if upgrade else "FIXED"
            else:
                status = "UPGRADE_ASR" if upgrade else ("ALBUM_SHIFT" if album_fix else "MISMATCH")
            print(f"| {key} | {label} | {duration:.1f} | **{status}** | {details} |")
        else:
            ok_count += 1
            print(f"| {key} | {label} | {duration:.1f} | OK | Timestamps align within {max_diff:.2f}s |")

    log(f"\nRevalidation complete: {ok_count} OK, {mismatches} mismatches/upgrades, "
        f"{stub_skip_count} stub-skipped, {no_online_count} ASR/no-online.")
    if args.fix:
        log(f"Updated {fixed_count} file(s) (legacy .offset files left untouched).")


if __name__ == "__main__":
    main()

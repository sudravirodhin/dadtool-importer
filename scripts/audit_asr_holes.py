"""Deterministic overnight hole audit and targeted recovery for cached FMOD ASR stems.

Scans built-in FMOD stems against ``cache/lyrics_ost_asr.json`` for suspicious
silent-lyric gaps (leading >= ``--intro-gap`` or interior/trailing >= ``--min-gap``)
that contain sustained vocal-band (300-3400 Hz) audio energy. Runs completely
offline on local CPU with zero AI/agent tokens.

Defaults to ``--dry-run`` (read-only audit + report); pass ``--apply`` while
Dead as Disco is closed to run padded-window Whisper retries and non-destructively
merge recovered lines back into the cache and Marquee ``.lrc`` files.
"""

from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dadtool import gamestate, lyrics, paths
from dadtool.lrc_common import split_long_lines, write_no_bom


def log(*args) -> None:
    print(*args, file=sys.stderr, flush=True)


def _decode_mp3_mono_16k(ff_exe: str, mp3_path: Path) -> np.ndarray:
    """Decode audio to mono 16 kHz float32 PCM via bundled ffmpeg."""
    flags = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) if sys.platform == "win32" else 0
    proc = subprocess.run(
        [ff_exe, "-hide_banner", "-loglevel", "error", "-i", str(mp3_path),
         "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
        capture_output=True, check=False, creationflags=flags,
    )
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()[-300:]
        raise RuntimeError(f"ffmpeg decode failed for {mp3_path.name}: {err}")
    return np.frombuffer(proc.stdout, dtype=np.float32)


def _extract_wav_window(ff_exe: str, mp3_path: Path, out_wav: Path, start_s: float, end_s: float) -> None:
    """Extract a padded [start_s, end_s] mono 16 kHz WAV slice for targeted ASR retry."""
    flags = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) if sys.platform == "win32" else 0
    proc = subprocess.run(
        [ff_exe, "-y", "-hide_banner", "-loglevel", "error",
         "-ss", f"{start_s:.3f}", "-to", f"{end_s:.3f}",
         "-i", str(mp3_path), "-ac", "1", "-ar", "16000", str(out_wav)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False, creationflags=flags,
    )
    if proc.returncode != 0 or not out_wav.exists() or out_wav.stat().st_size <= 0:
        raise RuntimeError(f"ffmpeg slice failed ({start_s:.2f}..{end_s:.2f}s): {(proc.stderr or '').strip()[-250:]}")


def scan_stem_holes(
    audio: np.ndarray,
    lines: list[dict],
    *,
    min_gap: float = 12.0,
    intro_gap: float = 6.0,
    vocal_db: float = -32.0,
) -> dict:
    """Detect active 300-3400 Hz holes not covered by cached lyric timestamps."""
    sr = 16000
    dur = len(audio) / float(sr)
    if dur <= 0.0:
        return {"dur": 0.0, "peak_db": -99.0, "rms_db": -99.0, "holes": []}

    peak = float(np.max(np.abs(audio)))
    rms = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2)))
    peak_db = 20.0 * math.log10(max(peak, 1e-9))
    rms_db = 20.0 * math.log10(max(rms, 1e-9))

    if peak < 0.01:
        return {"dur": dur, "peak_db": peak_db, "rms_db": rms_db, "holes": []}

    norm = audio * (0.95 / peak)
    n_sec = int(len(norm) // sr)
    frame_db: list[float] = []
    if n_sec > 0:
        freqs = np.fft.rfftfreq(sr, d=1.0 / sr)
        band_mask = (freqs >= 300.0) & (freqs <= 3400.0)
        blocks = norm[: n_sec * sr].reshape(n_sec, sr).astype(np.float64)
        spec = np.fft.rfft(blocks, axis=1)
        power = (np.abs(spec[:, band_mask]) ** 2) * (2.0 / (sr * sr))
        v_rms = np.sqrt(np.sum(power, axis=1))
        frame_db = [20.0 * math.log10(max(float(v), 1e-9)) for v in v_rms]

    ordered = sorted(
        (ln for ln in (lines or []) if (ln.get("text") or "").strip()),
        key=lambda x: float(x["t"]),
    )
    candidates: list[tuple[float, float, str]] = []
    if not ordered:
        if dur >= intro_gap:
            candidates.append((0.0, dur, "empty"))
    else:
        first_t = float(ordered[0]["t"])
        if first_t >= intro_gap:
            candidates.append((0.0, first_t, "leading"))
        for a, b in zip(ordered, ordered[1:]):
            ta, tb = float(a["t"]), float(b["t"])
            if (tb - ta) >= min_gap:
                candidates.append((ta + 2.0, tb, "interior"))
        last_t = float(ordered[-1]["t"])
        if (dur - last_t) >= min_gap:
            candidates.append((last_t + 2.0, dur, "trailing"))

    holes: list[dict] = []
    for h0, h1, kind in candidates:
        s0 = 0 if h0 <= 0.0 else max(0, int(math.ceil(h0)))
        s1 = min(len(frame_db), int(math.floor(h1)))
        if s1 <= s0:
            continue
        vals = frame_db[s0:s1]
        active = [v for v in vals if v >= vocal_db]
        if len(active) >= 3:
            holes.append({
                "kind": kind,
                "h0": round(h0, 2),
                "h1": round(h1, 2),
                "active_secs": len(active),
                "max_vocal_db": round(max(active), 1),
            })

    return {"dur": dur, "peak_db": peak_db, "rms_db": rms_db, "holes": holes}


_TRIVIAL_FILLERS = frozenset({
    "oh", "ah", "ooh", "yeah", "hey", "la", "whoa", "huh", "hmm",
    "uh", "um", "thanks", "thank you", "music", "bye", "you",
})


def _norm_dedup(txt: str) -> str:
    return re.sub(r"[\s.!?,。、「」♪♫¡¿'\"-]+", "", txt).casefold()


def _norm_filler(txt: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", "", txt.lower())).strip()


def _is_filler_or_loop(txt: str) -> bool:
    norm = _norm_filler(txt)
    if not norm or norm in _TRIVIAL_FILLERS:
        return True
    words = norm.split()
    if all(w in _TRIVIAL_FILLERS for w in words):
        return True
    if len(words) >= 8 and len(set(words)) <= 2:
        return True
    return False


def _line_script(txt: str) -> str:
    counts = {"latin": 0, "cjk": 0, "cyrillic": 0, "other": 0}
    for ch in txt:
        if not ch.isalpha():
            continue
        o = ord(ch)
        if 0x3040 <= o <= 0x30FF or 0x3400 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7A3:
            counts["cjk"] += 1
        elif 0x0400 <= o <= 0x04FF:
            counts["cyrillic"] += 1
        elif o <= 0x024F:
            counts["latin"] += 1
        else:
            counts["other"] += 1
    total = sum(counts.values())
    if total == 0:
        return "none"
    return max(counts, key=counts.__getitem__)


def _dominant_scripts(lines: list[dict]) -> set[str] | None:
    counts: dict[str, int] = {}
    for ln in lines:
        sc = _line_script(ln.get("text") or "")
        if sc != "none":
            counts[sc] = counts.get(sc, 0) + 1
    total = sum(counts.values())
    if total < 3:
        return None
    thresh = max(2, int(total * 0.05))
    top = max(counts.values())
    return {sc for sc, cnt in counts.items() if cnt >= thresh or cnt == top}


def _line_avg_prob(t_rel: float, nxt_rel: float, words: list[dict]) -> float | None:
    probs = [
        float(w["prob"])
        for w in words
        if "prob" in w and (t_rel - 0.20) <= float(w.get("start", -1.0)) < nxt_rel
    ]
    return (sum(probs) / len(probs)) if probs else None


def _collect_builtin_stems(out: Path, ost_cache: dict, keys_filter: set[str] | None) -> list[dict]:
    """Resolve unique built-in FMOD stems that map to existing cached ASR data."""
    entries = [e for e in lyrics._read_queue(out) if not e.get("isImported")]
    if keys_filter is not None:
        entries = [e for e in entries if str(e.get("key") or "").lower() in keys_filter]

    stems_map: dict[str, dict] = {}
    for e in entries:
        key = str(e.get("key") or "")
        title = (e.get("title") or e.get("songName") or "").strip()
        if not key or title.lower() in lyrics._PLACEHOLDER_TITLES:
            continue
        artist = (e.get("artist") or "").strip()
        tl = lyrics._resolve_fmod_timeline(key, fmod_event=e.get("fmodEvent"))
        if tl and tl.slices:
            bp = tl.streams_bank
            nb = len(lyrics._list_fmod_samples(bp))
            raw_stems = lyrics._unique_timeline_stems(tl)
            multi = len(raw_stems) > 1
            for sidx, sname, sdur in raw_stems:
                ck, data = lyrics._lookup_ost_cache(ost_cache, bp, sname, sdur, nb)
                if data is None or ck not in ost_cache:
                    continue
                mp3_key = f"{key}__s{sidx}" if multi else key
                rec = stems_map.setdefault(ck, {
                    "ck": ck, "bank_path": bp, "sidx": sidx, "sname": sname,
                    "sdur": sdur, "mp3_key": mp3_key, "song_keys": [],
                    "title": title, "artist": artist,
                })
                if key not in rec["song_keys"]:
                    rec["song_keys"].append(key)
        else:
            src = lyrics._find_fmod_source(key)
            if not src:
                continue
            bp, sidx, sname, sdur = src
            nb = len(lyrics._list_fmod_samples(bp))
            ck, data = lyrics._lookup_ost_cache(ost_cache, bp, sname, sdur, nb)
            if data is None or ck not in ost_cache:
                continue
            rec = stems_map.setdefault(ck, {
                "ck": ck, "bank_path": bp, "sidx": sidx, "sname": sname,
                "sdur": sdur, "mp3_key": key, "song_keys": [],
                "title": title, "artist": artist,
            })
            if key not in rec["song_keys"]:
                rec["song_keys"].append(key)

    return sorted(
        (r for r in stems_map.values() if any((out / f"{sk}.lrc").exists() for sk in r["song_keys"])),
        key=lambda r: r["mp3_key"],
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Audit cached built-in FMOD ASR stems for missing vocal holes.")
    ap.add_argument("--apply", action="store_true",
                    help="run targeted Whisper retries on flagged holes and merge non-destructively")
    ap.add_argument("--keys", nargs="+", default=None,
                    help="restrict audit/recovery to specific built-in catalog keys (e.g. PS_ED_SubwayAsylum_142)")
    ap.add_argument("--offset", type=int, default=0,
                    help="zero-based start index into scanned stems for chunked runs (default 0)")
    ap.add_argument("--limit", type=int, default=0,
                    help="max number of stems to scan/process (0 = all)")
    ap.add_argument("--min-gap", type=float, default=12.0,
                    help="minimum interior/trailing gap in seconds to inspect (default 12.0)")
    ap.add_argument("--intro-gap", type=float, default=6.0,
                    help="minimum leading gap in seconds to inspect (default 6.0)")
    ap.add_argument("--vocal-db", type=float, default=-32.0,
                    help="vocal-band (300-3400 Hz) threshold in dBFS after peak-norm (default -32.0)")
    ap.add_argument("--min-prob", type=float, default=0.40,
                    help="minimum average Whisper word probability for recovered lines (default 0.40)")
    ap.add_argument("--report", default="cache/overnight_asr_audit.txt",
                    help="output report file path (default cache/overnight_asr_audit.txt)")
    args = ap.parse_args()

    out = lyrics.cache_dir()
    if not lyrics.mod_installed(out):
        raise SystemExit(f"Marquee lyrics dir not found ({out})")

    if args.apply:
        gamestate.refuse_if_running()

    import imageio_ffmpeg
    ff_exe = imageio_ffmpeg.get_ffmpeg_exe()
    cfg = lyrics._cfg()
    model = cfg.get("lyrics_model") or "large-v3"

    ost_cache = lyrics._load_ost_cache()
    keys_filter = {k.lower() for k in args.keys} if args.keys else None
    stems = _collect_builtin_stems(out, ost_cache, keys_filter)
    if args.offset > 0 or args.limit > 0:
        end = (args.offset + args.limit) if args.limit > 0 else None
        stems = stems[args.offset : end]

    log(f"Scanning {len(stems)} built-in FMOD stem(s) (mode={'APPLY' if args.apply else 'DRY-RUN'})...")
    report_lines = [
        f"# Overnight ASR Hole Audit ({time.strftime('%Y-%m-%d %H:%M:%S')})",
        f"# mode={'apply' if args.apply else 'dry-run'} | stems={len(stems)} | "
        f"offset={args.offset} | min_gap={args.min_gap}s | intro_gap={args.intro_gap}s | "
        f"vocal_db={args.vocal_db}dB | min_prob={args.min_prob}",
        "",
    ]

    flagged: list[tuple[dict, Path, dict]] = []
    for rec in stems:
        try:
            mp3_p = lyrics._cached_fmod_audio(rec["mp3_key"], rec["bank_path"], rec["sidx"], rec["sname"])
            audio = _decode_mp3_mono_16k(ff_exe, mp3_p)
        except Exception as ex:  # noqa: BLE001
            report_lines.append(f"[ERROR] {rec['mp3_key']}: {ex}")
            continue
        entry = ost_cache[rec["ck"]]
        split_lines = split_long_lines(entry.get("lines") or [], entry.get("words") or [])
        scan = scan_stem_holes(
            audio, split_lines,
            min_gap=args.min_gap, intro_gap=args.intro_gap, vocal_db=args.vocal_db,
        )
        holes = scan["holes"]
        status = f"{len(holes)} hole(s)" if holes else "clean"
        summary = (
            f"{rec['mp3_key']:40s} dur={scan['dur']:5.1f}s "
            f"peak={scan['peak_db']:5.1f}dB rms={scan['rms_db']:5.1f}dB "
            f"lines={len(entry.get('lines') or []):3d} (split={len(split_lines):3d}) -> {status}"
        )
        report_lines.append(summary)
        for h in holes:
            report_lines.append(
                f"    [{h['kind']:8s}] {h['h0']:6.1f}..{h['h1']:6.1f}s "
                f"(active={h['active_secs']}s, max_vocal={h['max_vocal_db']:5.1f}dB)"
            )
        if holes:
            flagged.append((rec, mp3_p, scan))

    report_lines.append("")
    report_lines.append(f"Flagged stems with active holes: {len(flagged)} / {len(stems)}")
    log(f"Flagged {len(flagged)} / {len(stems)} stem(s) with active vocal-band holes.")

    updated_song_keys: set[str] = set()
    if args.apply and flagged:
        lyrics._backup_existing(paths.CACHE_DIR / "lyrics_ost_asr.json")
        total_added = 0
        with tempfile.TemporaryDirectory(prefix="dad_hole_") as tmpdir, lyrics.worker_session():
            tmp_root = Path(tmpdir)
            for idx, (rec, mp3_p, scan) in enumerate(flagged, 1):
                if gamestate.is_game_running():
                    log("Warning: game launched; stopping recovery cleanly.")
                    report_lines.append("ABORTED: Dead as Disco launched during recovery.")
                    break
                entry = ost_cache[rec["ck"]]
                existing_lines = list(entry.get("lines") or [])
                existing_words = list(entry.get("words") or [])
                split_existing = split_long_lines(existing_lines, existing_words)
                allowed_scripts = _dominant_scripts(split_existing)
                dur = scan["dur"]
                added_here = 0
                merged_msgs: list[str] = []

                for h_i, h in enumerate(scan["holes"]):
                    win_start = max(0.0, round(h["h0"] - 1.5, 3))
                    win_end = min(dur, round(h["h1"] + 1.5, 3))
                    if (win_end - win_start) < 2.0:
                        continue
                    wav_p = tmp_root / f"stem_{idx}_hole_{h_i}.wav"
                    try:
                        _extract_wav_window(ff_exe, mp3_p, wav_p, win_start, win_end)
                        wdata = lyrics._run_worker(
                            wav_p, rec["title"], rec["artist"], "off", model, asr_only=True,
                        )
                    except Exception as ex:  # noqa: BLE001
                        log(f"[{idx}/{len(flagged)}] retry failed {rec['mp3_key']} {h['h0']}..{h['h1']}s: {ex}")
                        continue

                    w_lines = wdata.get("lines") or []
                    w_words = wdata.get("words") or []
                    dedup_ref = existing_lines + split_existing
                    candidates: list[tuple[float, str, float | None]] = []
                    for li, ln in enumerate(w_lines):
                        txt = (ln.get("text") or "").strip()
                        if not txt:
                            continue
                        t_rel = float(ln["t"])
                        nxt_rel = float(w_lines[li + 1]["t"]) if (li + 1) < len(w_lines) else (t_rel + 10.0)
                        t_abs = round(t_rel + win_start, 2)
                        if not (max(0.0, h["h0"] - 0.25) <= t_abs < (h["h1"] - 0.25)):
                            continue
                        txt_norm = _norm_dedup(txt)
                        if any(abs(float(ex["t"]) - t_abs) <= 1.5 for ex in dedup_ref):
                            continue
                        if txt_norm and any(
                            abs(float(ex["t"]) - t_abs) <= 3.0 and _norm_dedup(ex.get("text") or "") == txt_norm
                            for ex in dedup_ref
                        ):
                            continue
                        avg_prob = _line_avg_prob(t_rel, nxt_rel, w_words)
                        if avg_prob is not None and avg_prob < args.min_prob:
                            log(f"    [SKIP low-prob={avg_prob:.2f}] {rec['mp3_key']} @{t_abs:.2f}s: {txt}")
                            continue
                        sc = _line_script(txt)
                        if allowed_scripts is not None and sc != "none" and sc not in allowed_scripts:
                            log(f"    [SKIP script={sc} not in {sorted(allowed_scripts)}] {rec['mp3_key']} @{t_abs:.2f}s: {txt}")
                            continue
                        if _is_filler_or_loop(txt):
                            log(f"    [SKIP filler/loop] {rec['mp3_key']} @{t_abs:.2f}s: {txt}")
                            continue
                        candidates.append((t_abs, txt, avg_prob))

                    if len(candidates) == 1:
                        only_t, only_txt, _ = candidates[0]
                        if _line_script(only_txt) == "latin" and len(only_txt.split()) < 2:
                            log(f"    [SKIP solo-word] {rec['mp3_key']} @{only_t:.2f}s: {only_txt}")
                            candidates = []

                    new_here: list[dict] = []
                    for t_abs, txt, avg_prob in candidates:
                        new_ln = {"t": t_abs, "text": txt}
                        existing_lines.append(new_ln)
                        split_existing.append(new_ln)
                        new_here.append(new_ln)
                        added_here += 1
                        prob_s = f"{avg_prob:.2f}" if avg_prob is not None else "n/a"
                        merged_msgs.append(f"    [+MERGED prob={prob_s}] @{t_abs:6.2f}s {txt}")

                    if new_here:
                        for w in w_words:
                            ws = round(float(w["start"]) + win_start, 3)
                            we = round(float(w["end"]) + win_start, 3)
                            if (h["h0"] - 0.25) <= ws < (h["h1"] - 0.25):
                                if not any(abs(float(ew["start"]) - ws) <= 0.15 for ew in existing_words):
                                    existing_words.append({**w, "start": ws, "end": we})

                if added_here:
                    existing_lines.sort(key=lambda x: float(x["t"]))
                    existing_words.sort(key=lambda x: float(x["start"]))
                    entry["lines"] = existing_lines
                    entry["words"] = existing_words
                    entry["kept"] = len(existing_lines)
                    lyrics._save_ost_cache(ost_cache)
                    total_added += added_here
                    updated_song_keys.update(rec["song_keys"])
                    msg = f"[MERGED] {rec['mp3_key']}: +{added_here} line(s) (total={len(existing_lines)})"
                    log(msg)
                    report_lines.append(msg)
                    for m_line in merged_msgs:
                        log(m_line)
                        report_lines.append(m_line)

        if updated_song_keys:
            res = lyrics.process_queue(force=True, fmod_only=True, keys=sorted(updated_song_keys))
            proj_msg = f"Re-projected {res['ok']} LRC file(s): {sorted(updated_song_keys)}"
            log(proj_msg)
            report_lines.append(proj_msg)
        else:
            report_lines.append(f"No missing lines recovered across {len(flagged)} flagged stem(s).")
        report_lines.append(f"Total recovered lines merged: +{total_added}")

    rep_p = Path(args.report)
    if not rep_p.is_absolute():
        rep_p = REPO_ROOT / rep_p
    rep_p.parent.mkdir(parents=True, exist_ok=True)
    write_no_bom(rep_p, "\n".join(report_lines) + "\n")
    log(f"Wrote audit report: {rep_p}")


if __name__ == "__main__":
    main()

"""Chunked zero-trust lyrics sync audit & repair across imported songs."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dadtool import gamestate, lyrics, meta, paths, sync_verify
from dadtool.lrc_common import parse_lrc_lines, read_lrc_tags, write_no_bom


def log(*args) -> None:
    print(*args, file=sys.stderr, flush=True)


def _read_by_tag(text: str) -> str:
    m = re.search(r"^\s*\[by:(.+?)\]\s*$", text, re.M)
    return m.group(1).strip() if m else ""


def _offset_note(out_dir: Path, uid: str) -> str:
    op = out_dir / f"{uid}.offset"
    if op.exists():
        val = op.read_text(encoding="utf-8", errors="replace").strip()
        return f" [STALE_OFFSET={val}]"
    return ""


def _apply_transliterate(lines: list[dict], eff_transliterate: bool) -> list[dict]:
    if not eff_transliterate:
        return lines
    return [{**ln, "text": lyrics.transliterate_line(ln.get("text") or "")} for ln in lines]


def _pick_verified_online(
    artist: str,
    title: str,
    duration: float,
    probe: dict,
    min_shift: float,
) -> tuple[list[dict], str, str, dict] | None:
    """Try online candidates against audio probe; return first verified (lines, verdict, by, ev)."""
    for raw_lrc, _cdur, _tname in lyrics.iter_online_candidates(artist, title, duration):
        cand_lines = parse_lrc_lines(raw_lrc)
        if not cand_lines:
            continue
        ev = sync_verify.evaluate_sync(probe, cand_lines, min_shift=min_shift, raw_candidate=True)
        if ev["verdict"] == "OK":
            return cand_lines, "OK", "dadtool (online synced LRC, audio-verified)", ev
        if ev["verdict"] == "SHIFTED":
            shifted = sync_verify.shift_lrc_lines(cand_lines, ev["shift_s"])
            return shifted, "SHIFTED", f"dadtool (online synced LRC, audio-aligned {ev['shift_s']:+.2f}s)", ev
    return None


def _collect_imported(
    out_dir: Path,
    keys_filter: set[str] | None,
    song_filter: str | None,
    offset: int,
    limit: int,
) -> tuple[list[dict], int]:
    idir = paths.imported_songs_dir()
    if not idir.exists():
        return [], 0
    recs: list[dict] = []
    flt = song_filter.lower() if song_filter else None
    for d in sorted(idir.iterdir(), key=lambda p: p.name.casefold()):
        if not d.is_dir():
            continue
        mj = d / "Meta.json"
        ogg = d / "Audio.ogg"
        if not mj.exists() or not ogg.exists():
            continue
        try:
            m, _ = meta.read_meta(mj)
        except Exception:  # noqa: BLE001
            continue
        uid = lyrics.song_key(m)
        lrc_p = out_dir / f"{uid}.lrc"
        if not uid or not lrc_p.exists():
            continue
        if keys_filter is not None and uid.lower() not in keys_filter:
            continue
        if flt and flt not in d.name.lower() and flt not in str(m.get("songName") or "").lower():
            continue
        recs.append({
            "uid": uid,
            "folder": d.name,
            "dir": d,
            "audio": ogg,
            "meta": m,
            "lrc_path": lrc_p,
        })
    total = len(recs)
    if offset > 0 or limit > 0:
        end = (offset + limit) if limit > 0 else None
        recs = recs[offset:end]
    return recs, total


def run_audit(
    *,
    apply: bool = False,
    keys: list[str] | None = None,
    song_filter: str | None = None,
    offset: int = 0,
    limit: int = 0,
    model: str = "small",
    min_shift: float = sync_verify.SYNC_OK_MAX_SHIFT,
    skip_asr_regen: bool = False,
    report: str = "cache/lyrics_sync_audit.md",
) -> dict:
    out_dir = lyrics.cache_dir()
    if not lyrics.mod_installed(out_dir):
        raise SystemExit(f"Marquee lyrics dir not found ({out_dir})")
    if apply:
        gamestate.refuse_if_running()

    cfg = paths.load_config()
    eff_transliterate = bool(cfg.get("transliterate_lyrics", False))
    keys_filter = {str(k).lower() for k in keys} if keys else None
    recs, total_avail = _collect_imported(out_dir, keys_filter, song_filter, offset, limit)
    log(f"Sync audit ({'APPLY' if apply else 'DRY-RUN'}): probing {len(recs)} song(s) (of {total_avail} matching, offset={offset})...")

    jobs = [
        {
            "id": r["uid"],
            "audio": str(r["audio"]),
            "start_off": float(r["meta"].get("startSongOffset") or 0.0),
            "end_off": float(r["meta"].get("endSongOffset") or 0.0),
        }
        for r in recs
    ]

    def _on_prog(done: int, total: int, obj: dict) -> None:
        if done % 15 == 0 or done == total:
            log(f"  probed {done}/{total} ({obj.get('id')})")

    probes = sync_verify.probe_tracks(jobs, model=model, on_progress=_on_prog)

    verdict_counts: Counter[str] = Counter()
    action_counts: Counter[str] = Counter()
    deferred_asr: list[str] = []
    stale_offsets: list[str] = []
    rows_md: list[str] = []

    with lyrics.worker_session():
        for idx, r in enumerate(recs, 1):
            uid = r["uid"]
            folder = r["folder"]
            m = r["meta"]
            start_off = float(m.get("startSongOffset") or 0.0)
            lrc_p = r["lrc_path"]
            raw_lrc = lrc_p.read_text(encoding="utf-8", errors="replace")
            cached_lines = parse_lrc_lines(raw_lrc)
            ti, ar = read_lrc_tags(raw_lrc)
            def_ar, def_ti = lyrics._artist_title(m)
            ti = ti or def_ti
            ar = ar or def_ar
            by_tag = _read_by_tag(raw_lrc)
            is_asr = ("asr" in by_tag.lower() or "whisper" in by_tag.lower())

            pr = probes.get(uid) or {}
            if pr.get("error"):
                verdict_counts["PROBE_ERROR"] += 1
                rows_md.append(f"| {uid} | {folder} | {start_off:.3f} | PROBE_ERROR | — | {pr['error']} |")
                continue

            ev = sync_verify.evaluate_sync(pr, cached_lines, min_shift=min_shift)
            verdict = ev["verdict"]
            if is_asr and verdict == "SHIFTED" and start_off >= 0.3 and abs(ev["shift_s"] + start_off) <= 1.2:
                verdict = "ASR_OFFSET"
            verdict_counts[verdict] += 1

            off_note = _offset_note(out_dir, uid)
            action = "-"

            if apply and verdict in ("ASR_OFFSET", "SHIFTED", "WRONG_SONG", "DRIFT"):
                if gamestate.is_game_running():
                    log("Warning: Dead as Disco launched during repair; stopping cleanly.")
                    rows_md.append(f"| {uid} | {folder} | {start_off:.3f} | ABORTED | — | game launched |")
                    break

                txt_p = out_dir / f"{uid}.txt"
                words_p = out_dir / f"{uid}.words.json"

                if verdict == "ASR_OFFSET":
                    shifted = sync_verify.shift_lrc_lines(cached_lines, -start_off)
                    post = sync_verify.evaluate_sync(pr, shifted, min_shift=min_shift)
                    if post["verdict"] in ("OK", "UNVERIFIABLE") or abs(post["shift_s"]) < abs(ev["shift_s"]):
                        lyrics._backup_existing(lrc_p)
                        write_no_bom(lrc_p, lyrics._format_lrc(ti, ar, shifted, by_tag or lyrics.BY_TAG))
                        if words_p.exists():
                            try:
                                warr = json.loads(words_p.read_text(encoding="utf-8", errors="replace"))
                                if isinstance(warr, list):
                                    lyrics._backup_existing(words_p)
                                    for w in warr:
                                        w["start"] = max(0.0, round(float(w["start"]) - start_off, 3))
                                        w["end"] = max(0.0, round(float(w["end"]) - start_off, 3))
                                    write_no_bom(words_p, json.dumps(warr, ensure_ascii=False, indent=2))
                            except Exception:  # noqa: BLE001
                                pass
                        action = f"SHIFTED_ASR({-start_off:+.2f}s -> {post['verdict']})"
                        action_counts["FIXED_ASR_OFFSET"] += 1
                        if off_note:
                            stale_offsets.append(f"{uid} ({folder}){off_note}")
                    else:
                        action = f"SKIP_VERIFY_FAIL({post['verdict']} {post['shift_s']:+.2f}s)"
                        action_counts["SKIP_VERIFY_FAIL"] += 1

                elif verdict == "SHIFTED":
                    picked = None
                    if ev["clamped_zeros"] >= 2:
                        picked = _pick_verified_online(ar, ti, float(pr.get("duration") or 0.0), pr, min_shift)
                    if picked is not None:
                        new_lines, p_verdict, new_by, p_ev = picked
                        new_lines = _apply_transliterate(new_lines, eff_transliterate)
                        lyrics._backup_existing(lrc_p)
                        if txt_p.exists():
                            lyrics._backup_existing(txt_p)
                        write_no_bom(lrc_p, lyrics._format_lrc(ti, ar, new_lines, new_by))
                        write_no_bom(txt_p, "\n".join(ln["text"] for ln in new_lines) + "\n")
                        action = f"REPLACED_UNCLAMPED({p_verdict} {p_ev['shift_s']:+.2f}s)"
                        action_counts["REPLACED_UNCLAMPED"] += 1
                        if off_note:
                            stale_offsets.append(f"{uid} ({folder}){off_note}")
                    elif ev["clamped_zeros"] >= 3:
                        # Unfixably clamped online file; escalate to ASR
                        if skip_asr_regen:
                            deferred_asr.append(uid)
                            action = "DEFERRED_ASR(clamped)"
                            action_counts["DEFERRED_ASR"] += 1
                        else:
                            gres = lyrics.generate(
                                folder, reference="auto", timing="auto", verify_sync=False,
                                allow_running=True, transliterate=eff_transliterate, asr_only=True, probe=pr,
                            )
                            action = "MISS_ASR" if gres.get("instrumental") else f"REGEN_ASR({gres.get('lines')}L)"
                            action_counts["REGEN_ASR"] += 1
                            if off_note:
                                stale_offsets.append(f"{uid} ({folder}){off_note}")
                    else:
                        shifted = sync_verify.shift_lrc_lines(cached_lines, ev["shift_s"])
                        post = sync_verify.evaluate_sync(pr, shifted, min_shift=min_shift)
                        if post["verdict"] in ("OK", "UNVERIFIABLE") or abs(post["shift_s"]) < abs(ev["shift_s"]):
                            new_by = (
                                f"dadtool ASR (audio-aligned {ev['shift_s']:+.2f}s)"
                                if is_asr
                                else f"dadtool (online synced LRC, audio-aligned {ev['shift_s']:+.2f}s)"
                            )
                            lyrics._backup_existing(lrc_p)
                            write_no_bom(lrc_p, lyrics._format_lrc(ti, ar, shifted, new_by))
                            action = f"ALIGNED({ev['shift_s']:+.2f}s -> {post['verdict']})"
                            action_counts["FIXED_SHIFTED"] += 1
                            if off_note:
                                stale_offsets.append(f"{uid} ({folder}){off_note}")
                        else:
                            action = f"SKIP_VERIFY_FAIL({post['verdict']} {post['shift_s']:+.2f}s)"
                            action_counts["SKIP_VERIFY_FAIL"] += 1

                elif verdict in ("WRONG_SONG", "DRIFT"):
                    picked = _pick_verified_online(ar, ti, float(pr.get("duration") or 0.0), pr, min_shift)
                    if picked is not None:
                        new_lines, p_verdict, new_by, p_ev = picked
                        new_lines = _apply_transliterate(new_lines, eff_transliterate)
                        lyrics._backup_existing(lrc_p)
                        if txt_p.exists():
                            lyrics._backup_existing(txt_p)
                        write_no_bom(lrc_p, lyrics._format_lrc(ti, ar, new_lines, new_by))
                        write_no_bom(txt_p, "\n".join(ln["text"] for ln in new_lines) + "\n")
                        action = f"SWAPPED_ONLINE({p_verdict} {p_ev['shift_s']:+.2f}s)"
                        action_counts["SWAPPED_ONLINE"] += 1
                        if off_note:
                            stale_offsets.append(f"{uid} ({folder}){off_note}")
                    elif skip_asr_regen:
                        deferred_asr.append(uid)
                        action = f"DEFERRED_ASR({verdict})"
                        action_counts["DEFERRED_ASR"] += 1
                    else:
                        log(f"  [{idx}/{len(recs)}] running large-v3 ASR regeneration for {uid} ({folder[:44]})...")
                        gres = lyrics.generate(
                            folder, reference="auto", timing="auto", verify_sync=False,
                            allow_running=True, transliterate=eff_transliterate, asr_only=True, probe=pr,
                        )
                        action = "MISS_ASR" if gres.get("instrumental") else f"REGEN_ASR({gres.get('lines')}L)"
                        action_counts["REGEN_ASR"] += 1
                        if off_note:
                            stale_offsets.append(f"{uid} ({folder}){off_note}")

            print(f"[{idx:3d}/{len(recs)}] {verdict:12s} dt={ev['shift_s']:+6.2f}s n={ev['matched']:2d} {uid:12s} | {folder[:44]} | {action}{off_note}")
            rows_md.append(
                f"| {uid} | {folder} | {start_off:.3f} | {verdict} | {ev['shift_s']:+.2f}s | {ev['reason']}{off_note} | {action} |"
            )

    rep_p = Path(report)
    if not rep_p.is_absolute():
        rep_p = REPO_ROOT / rep_p
    rep_p.parent.mkdir(parents=True, exist_ok=True)
    md = [
        f"# Zero-Trust Lyrics Sync Audit ({time.strftime('%Y-%m-%d %H:%M:%S')})",
        f"- Mode: `{'APPLY' if apply else 'DRY-RUN'}` | Probed: `{len(recs)}` / `{total_avail}` | `offset={offset}` | `min_shift={min_shift}s` | `skip_asr_regen={skip_asr_regen}`",
        f"- Verdicts: `{dict(verdict_counts)}`",
        f"- Actions: `{dict(action_counts)}`",
        "",
        "## Stale Player `.offset` Warnings (Left Untouched)",
        *([f"- `{s}`" for s in stale_offsets] if stale_offsets else ["- None"]),
        "",
        "## Deferred ASR Keys",
        f"- Keys ({len(deferred_asr)}): `{' '.join(deferred_asr)}`" if deferred_asr else "- None",
        "",
        "## Track Results",
        "| UID | Folder | startOff | Verdict | Shift | Details | Action |",
        "|---|---|---:|---|---:|---|---|",
        *rows_md,
        "",
    ]
    write_no_bom(rep_p, "\n".join(md))
    log(f"Verdicts: {dict(verdict_counts)} | Actions: {dict(action_counts)}")
    if deferred_asr:
        log(f"DEFERRED_ASR keys ({len(deferred_asr)}): {' '.join(deferred_asr)}")
    log(f"Wrote audit report: {rep_p}")
    return {
        "probed": len(recs),
        "verdicts": dict(verdict_counts),
        "actions": dict(action_counts),
        "deferred_asr": deferred_asr,
        "stale_offsets": stale_offsets,
        "report": str(rep_p),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Zero-trust audio-verified lyrics sync audit & repair.")
    ap.add_argument("--apply", action="store_true", help="repair misaligned .lrc files (game must be closed)")
    ap.add_argument("--keys", nargs="+", default=None, help="specific song uniqueId key(s)")
    ap.add_argument("--filter", default=None, help="case-insensitive folder/songName substring filter")
    ap.add_argument("--offset", type=int, default=0, help="zero-based start index for chunked audits")
    ap.add_argument("--limit", type=int, default=0, help="max songs to process (0 = all)")
    ap.add_argument("--model", default="small", help="faster-whisper probe model (default small)")
    ap.add_argument("--min-shift", type=float, default=sync_verify.SYNC_OK_MAX_SHIFT,
                    help=f"maximum allowed uniform shift before SHIFTED (default {sync_verify.SYNC_OK_MAX_SHIFT}s)")
    ap.add_argument("--skip-asr-regen", action="store_true",
                    help="with --apply, defer large-v3 ASR regeneration for DRIFT/WRONG_SONG songs")
    ap.add_argument("--report", default="cache/lyrics_sync_audit.md",
                    help="markdown report output path (default cache/lyrics_sync_audit.md)")
    args = ap.parse_args()
    run_audit(
        apply=args.apply,
        keys=args.keys,
        song_filter=args.filter,
        offset=args.offset,
        limit=args.limit,
        model=args.model,
        min_shift=args.min_shift,
        skip_asr_regen=args.skip_asr_regen,
        report=args.report,
    )


if __name__ == "__main__":
    main()

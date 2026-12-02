"""Scan ImportedSongs for sync drift, low beat-tracking confidence, and lyric/variant issues."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from dadtool import analyzer, cache as cm, gamestate, lyrics, meta, paths, tracker, writer
from dadtool.lrc_common import read_lrc_tags
from dadtool.metadata import _extract_keywords, _is_acoustid_plausible, from_tags


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Diagnose sync, variant, and lyric issues across ImportedSongs.")
    ap.add_argument("--report", default=None, help="Optional markdown report output path")
    args = ap.parse_args(argv)

    print("=" * 80)
    print("                     DEAD AS DISCO IMPORTED SONGS DIAGNOSTICS")
    print("=" * 80)

    songs = paths.imported_songs()
    if not songs:
        print("No imported songs found.")
        return

    print(f"Analyzing {len(songs)} song(s) in the library...\n")

    songs_dir = paths.imported_songs_dir()
    analysis_cache = cm.load()
    build = gamestate.detect_version().get("value")
    fmt = cm.format_hash()
    try:
        lrc_dir = lyrics.cache_dir()
    except RuntimeError:
        lrc_dir = None

    flagged = []

    with tracker.beat_session():
        for i, folder in enumerate(songs, 1):
            folder_path = songs_dir / folder
            meta_file = folder_path / "Meta.json"
            audio_file = folder_path / "Audio.ogg"

            m, _enc = meta.read_meta(meta_file)
            key = cm.key_for(m, audio_file)
            entry = cm.get(analysis_cache, key)

            is_cached = True
            if entry and cm.fresh(entry, build, fmt, analyzer.ANALYZER_VERSION):
                ad = entry["analysis"]
            else:
                is_cached = False
                try:
                    ad = analyzer.analyze(str(audio_file)).to_dict()
                except Exception as e:
                    print(f"[{i}/{len(songs)}] ERROR analyzing {folder}: {e}")
                    continue

            issues = []

            # 1. Check beatOffset and Tempo alignment
            tempo_game = m.get("tempo", 120)
            sections = ad.get("bpm_sections") or []
            expected_bpm = sections[0]["tempo"] if sections else ad["final_bpm"]
            expected_tempo = writer.tempo_json_value(expected_bpm)

            start_off = float(m.get("startSongOffset") or 0.0)
            expected_offset = writer.beat_offset_ms(ad["first_downbeat_s"], expected_bpm, start_off)
            offset_game = m.get("beatOffset", 0)

            if abs(offset_game - expected_offset) > 3:
                issues.append(
                    f"Sync mismatch: Meta beatOffset is {offset_game}ms, but analyzer expects "
                    f"{expected_offset}ms (diff: {offset_game - expected_offset}ms)"
                )
            if abs(tempo_game - expected_tempo) > 0.01:
                issues.append(f"Tempo mismatch: Meta tempo is {tempo_game} BPM, but analyzer expects {expected_tempo} BPM")

            # 2. Check tracking confidence / grid residual
            residual = ad.get("grid_residual_ms", 0.0)
            confidence = ad.get("confidence", 1.0)
            consistency = ad.get("consistency", "CONSISTENT")

            if confidence < 0.6:
                issues.append(f"Low beat tracking confidence ({confidence:.2f})")
            if residual > 30.0:
                issues.append(f"High grid residual error ({residual:.1f} ms) - beats might drift or feel loose")
            if consistency == "VARIABLE":
                issues.append(f"Variable tempo detected ({len(ad.get('bpm_sections', []))} sections)")

            # 3. Check version variant plausibility
            song_name = m.get("songName", "")
            if " - " in song_name:
                artist, title = (p.strip() for p in song_name.split(" - ", 1))
            else:
                artist, title = "", song_name

            t_title, t_artist = from_tags(audio_file)
            if not _is_acoustid_plausible(title, artist, folder, t_title, t_artist):
                issues.append(
                    f"Implausible version matched: Meta has '{song_name}', but folder/tags suggest "
                    "a different version (e.g. live, acoustic, or wrong song)"
                )

            # 4. Check Lyrics status
            if lrc_dir is not None:
                lrc_key = lyrics.song_key(m)
                lrc_file = lrc_dir / f"{lrc_key}.lrc"
                miss_file = lrc_dir / f"{lrc_key}.miss"

                if not lrc_file.exists() and not miss_file.exists():
                    issues.append("Missing lyrics file (no .lrc or .miss found in mod cache)")
                elif lrc_file.exists():
                    try:
                        ti_val, _ = read_lrc_tags(lrc_file)
                        ti_tag = ti_val or ""
                        ac_var = _extract_keywords(ti_tag) & {"live", "remix", "acoustic", "instrumental"}
                        meta_var = _extract_keywords(title) & {"live", "remix", "acoustic", "instrumental"}
                        if ac_var != meta_var:
                            issues.append(
                                f"Lyric mismatch: Lyric [ti:{ti_tag}] is a different version variant than the song title '{title}'"
                            )
                    except Exception as e:
                        issues.append(f"Error checking lyrics file: {e}")

            if issues:
                flagged.append({
                    "folder": folder,
                    "title": song_name,
                    "issues": issues,
                    "is_cached": is_cached,
                    "confidence": confidence,
                    "residual": residual,
                })

    if not flagged:
        print("All songs are fully aligned, highly confident, and correctly synchronized!")
        if args.report:
            Path(args.report).write_text(
                "# dead_as_disco Sync & Lyrics Diagnostics Report\n\n"
                "All songs are fully aligned, highly confident, and correctly synchronized!\n",
                encoding="utf-8",
            )
        return

    print(f"Found {len(flagged)} song(s) with potential sync, metadata, or lyric issues:\n")

    md = [
        "# dead_as_disco Sync & Lyrics Diagnostics Report",
        "",
        "> [Tailored Diagnostics]",
        f"> Scanned **{len(songs)}** imported songs in the library. Found **{len(flagged)}** songs that have potential sync mismatches, low beat tracking confidence, or incorrect version/lyric variants.",
        "",
        "## Summary of Diagnostic Recommendations",
        "1. **Automatic Sync Fixes**: For beatOffset and Tempo mismatches, run:",
        "   ```powershell",
        "   python -m dadtool.cli batch",
        "   ```",
        "2. **Version / Lyric Mismatches**: For songs flagged with implausible versions, run the corresponding ASR command to regenerate correct lyrics locally.",
        "",
        "---",
        "",
        "## Flagged Songs",
        "",
    ]

    for idx, item in enumerate(flagged, 1):
        print(f"{idx}. [{item['title']}]")
        print(f"   Folder: {item['folder']}")
        print(f"   Beat Confidence: {item['confidence']:.2f} | Grid Residual: {item['residual']:.1f} ms | Cached: {item['is_cached']}")
        print("   Issues:")

        md.append(f"### {idx}. {item['title']}")
        md.append(f"- **Folder**: `{item['folder']}`")
        md.append(f"- **Confidence**: `{item['confidence']:.2f}` | **Grid Residual**: `{item['residual']:.1f} ms`")
        md.append("- **Issues Found**:")

        for issue in item["issues"]:
            print(f"     - {issue}")
            md.append(f"  - ❌ {issue}")

        print("   Recommended Fix command:")
        has_sync_issue = any("Sync mismatch" in iss for iss in item["issues"])
        has_variant_issue = any("Implausible version" in iss or "Lyric mismatch" in iss for iss in item["issues"])

        cmds = []
        if has_variant_issue:
            cmds.append(f"python -m dadtool.cli lyrics \"{item['folder']}\" --force --reference off")
        if has_sync_issue:
            cmds.append(f"python -m dadtool.cli write \"{item['folder']}\"")
        if not cmds:
            cmds.append(f"python -m dadtool.cli preview \"{item['folder']}\"  (Ear-check beats)")

        cmd_str = " && ".join(cmds)
        print(f"     {cmd_str}")
        print("-" * 80)

        md.append("- **Recommended Command to Fix**:")
        md.append(f"  ```powershell\n  {cmd_str}\n  ```")
        md.append("")

    print("\nSummary of Diagnostic Recommendations:")
    print("  1. Run 'python -m dadtool.cli batch' to automatically fix all beatOffset / sync mismatches.")
    print("  2. For variant/lyric mismatches (e.g. live version matched to studio), run the recommended lyrics command to regenerate them via local ASR.")

    if args.report:
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text("\n".join(md), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()

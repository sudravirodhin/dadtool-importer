"""Timestamp-locked ASR lyric proofing using a local/LAN Ollama LLM.

Repairs obvious Whisper phonetic mishears, garbled words, or punctuation in
ASR-generated ``.lrc`` drafts WITHOUT altering timestamps, translating languages,
or touching player ``.offset`` files. Defaults to dry-run preview; pass ``--apply``
to back up and rewrite approved files cleanly (UTF-8 no BOM, LF).
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dadtool import gamestate, lyrics, meta, paths
from dadtool.lrc_common import _strip_title_tail, clean_title, lrclib_get, parse_lrc_lines, read_lrc_tags, write_no_bom

DEFAULT_HOSTS = ("http://127.0.0.1:11434", "http://192.168.0.247:11434")
PREFERRED_MODELS = (
    "huihui_ai/qwen3.5-abliterated:9b-Claude",
    "richardyoung/qwen3-14b-abliterated:IQ4_XS",
    "richardyoung/qwen3-14b-abliterated:latest",
)
_TS_LINE_RE = re.compile(r"^(\s*(?:\[\d{1,2}:\d{2}(?:\.\d{1,3})?\])+)(.*)$")
_ANY_TS_RE = re.compile(r"\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]")

SYSTEM_PROMPT = """You proofread timestamp-locked speech-recognition (ASR) song lyric lines.
Rules:
1. Repair ONLY genuine ASR mishears, phonetic errors, broken words, or obvious capitalization/punctuation issues.
2. NEVER invent missing verses, NEVER translate into another language, and NEVER include timestamps like [00:12.34] in your text.
3. If reference lyrics are given, use them ONLY to correct garbled words on lines that clearly correspond; if a line sounds valid or ambiguous, leave it untouched.
4. Return JSON only matching: {"fixes": [{"i": <line_index_int>, "text": "<corrected line text>"}]}. Include ONLY indices that need a real correction; return {"fixes": []} if nothing clearly needs fixing."""


def log(*args):
    print(*args, file=sys.stderr, flush=True)


def _ollama_json(base_url: str, path: str, payload: dict | None = None, timeout: int = 120) -> dict:
    url = base_url.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def resolve_ollama(host_arg: str | None, model_arg: str | None) -> tuple[str, str]:
    """Resolve reachable Ollama base URL and installed model name."""
    cfg = paths.load_config()
    candidates: list[str] = []
    for h in (host_arg, cfg.get("ollama_url"), *DEFAULT_HOSTS):
        if h and h.rstrip("/") not in candidates:
            candidates.append(h.rstrip("/"))

    chosen_host = None
    installed: list[str] = []
    for h in candidates:
        try:
            tags = _ollama_json(h, "/api/tags", timeout=3)
            models = [m.get("name") for m in (tags.get("models") or []) if m.get("name")]
            if models:
                chosen_host = h
                installed = models
                break
        except (OSError, urllib.error.URLError, ValueError):
            continue

    if not chosen_host:
        raise RuntimeError(f"No reachable Ollama server with models found (tried: {', '.join(candidates)})")

    if model_arg:
        return chosen_host, model_arg
    cfg_model = cfg.get("ollama_model")
    if cfg_model and cfg_model in installed:
        return chosen_host, cfg_model
    for pref in PREFERRED_MODELS:
        if pref in installed:
            return chosen_host, pref
    return chosen_host, installed[0]


def _fetch_plain_reference(artist: str, title: str) -> str:
    """Optional untimed plain reference lyrics from LRClib (text hint only)."""
    if not title:
        return ""
    for cand in (_strip_title_tail(title), clean_title(title)):
        if not cand:
            continue
        q = {"track_name": cand}
        if artist and artist != "?":
            q["artist_name"] = artist
        st, results = lrclib_get("/api/search", q, timeout=10)
        if st == 200 and isinstance(results, list):
            for c in results:
                plain = (c.get("plainLyrics") or "").strip()
                if plain:
                    return "\n".join(plain.splitlines()[:80])
                synced = (c.get("syncedLyrics") or "").strip()
                if synced:
                    stripped = "\n".join(_ANY_TS_RE.sub("", ln).strip() for ln in synced.splitlines())
                    if stripped.strip():
                        return "\n".join(stripped.splitlines()[:80])
    return ""


def _word_overlap_ok(old_text: str, new_text: str) -> bool:
    old_words = re.findall(r"[a-z0-9']+", old_text.lower())
    new_words = re.findall(r"[a-z0-9']+", new_text.lower())
    if len(old_words) < 4 or not new_words:
        return True
    overlap = len(set(old_words) & set(new_words))
    char_ratio = difflib.SequenceMatcher(None, old_text.lower(), new_text.lower()).ratio()
    return (overlap / len(old_words) >= 0.35) or (char_ratio >= 0.45)


def validate_fixes(raw_fixes, timed_lines: list[dict], *, has_reference: bool) -> tuple[dict[int, str], int]:
    """Validate LLM fix proposals strictly before applying."""
    if not isinstance(raw_fixes, list):
        return {}, 0
    accepted: dict[int, str] = {}
    rejected = 0
    for item in raw_fixes:
        if not isinstance(item, dict):
            rejected += 1
            continue
        idx = item.get("i")
        txt = item.get("text")
        if not isinstance(idx, int) or idx < 0 or idx >= len(timed_lines) or not isinstance(txt, str):
            rejected += 1
            continue
        new_text = txt.strip()
        old_text = timed_lines[idx]["text"]
        if not new_text or new_text == old_text or _ANY_TS_RE.search(new_text) or "\n" in new_text or "\r" in new_text:
            rejected += 1
            continue
        ratio = len(new_text) / max(1, len(old_text))
        if ratio < 0.4 or ratio > 2.2:
            rejected += 1
            continue
        if not has_reference and not _word_overlap_ok(old_text, new_text):
            rejected += 1
            continue
        accepted[idx] = new_text
    return accepted, rejected


def proof_one(host: str, model: str, lrc_path: Path, artist: str, title: str) -> tuple[list[str], list[str], dict[int, str], int]:
    """Inspect one .lrc file via Ollama and return (orig_lines, timed_entries, accepted_fixes, rejected_count)."""
    raw_lines = lrc_path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").splitlines()
    timed: list[dict] = []
    for raw_idx, ln in enumerate(raw_lines):
        m = _TS_LINE_RE.match(ln)
        if m:
            txt = m.group(2).strip()
            if txt:
                timed.append({"raw_idx": raw_idx, "ts": m.group(1), "text": txt})

    if not timed:
        return raw_lines, timed, {}, 0

    ref_text = _fetch_plain_reference(artist, title)
    numbered = "\n".join(f"{i}: {entry['text']}" for i, entry in enumerate(timed))
    ref_block = f"\n\nReference lyrics (for word verification only):\n{ref_text}" if ref_text else ""
    user_prompt = (
        f"Artist: {artist or 'Unknown'}\nTitle: {title or lrc_path.stem}"
        f"{ref_block}\n\nASR LRC lines ({len(timed)} total):\n{numbered}"
    )

    resp = _ollama_json(
        host,
        "/api/chat",
        payload={
            "model": model,
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"temperature": 0.1, "num_ctx": 8192},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        },
        timeout=180,
    )
    content = ((resp.get("message") or {}).get("content") or "").strip()
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return raw_lines, timed, {}, 1
    accepted, rejected = validate_fixes(parsed.get("fixes"), timed, has_reference=bool(ref_text))
    return raw_lines, timed, accepted, rejected


def main() -> None:
    ap = argparse.ArgumentParser(description="Timestamp-locked ASR lyric proofing via Ollama")
    ap.add_argument("--builtins", action="store_true", help="include built-in PS_* ASR LRCs")
    ap.add_argument("--imported", action="store_true", help="include imported song ASR LRCs")
    ap.add_argument("--keys", nargs="+", help="specific LRC stem key(s) to proof")
    ap.add_argument("--host", help="Ollama base URL (default: config -> Pragaha -> Acyutarus)")
    ap.add_argument("--model", help="Ollama model name (default: qwen3.5-abliterated:9b-Claude)")
    ap.add_argument("--limit", type=int, default=0, help="max files to inspect")
    ap.add_argument("--dry-run", action="store_true", help="preview proposed fixes without writing (default)")
    ap.add_argument("--apply", action="store_true", help="back up and write validated fixes cleanly")
    args = ap.parse_args()

    do_apply = bool(args.apply) and not args.dry_run
    if do_apply:
        gamestate.refuse_if_running()

    try:
        host, model = resolve_ollama(args.host, args.model)
    except RuntimeError as e:
        raise SystemExit(str(e))
    log(f"Using Ollama: {host} (model={model})")

    ldir = lyrics.cache_dir()
    if not ldir.exists():
        raise SystemExit(f"Lyrics cache dir not found: {ldir}")

    # Build artist/title lookup for keys missing LRC tags
    meta_map: dict[str, tuple[str, str]] = {}
    cat_p = ldir / "_catalog.jsonl"
    if cat_p.exists():
        for ln in cat_p.read_text(encoding="utf-8", errors="replace").splitlines():
            if not ln.strip():
                continue
            try:
                obj = json.loads(ln)
                k = str(obj.get("key") or "")
                if k:
                    meta_map[k] = (obj.get("artist") or "", obj.get("title") or obj.get("songName") or "")
            except json.JSONDecodeError:
                pass
    for folder in paths.imported_songs():
        try:
            m, _ = meta.read_meta(paths.imported_songs_dir() / folder / "Meta.json")
            k = lyrics.song_key(m)
            meta_map[k] = lyrics._artist_title(m)
        except Exception:
            pass

    wanted = {k.lower() for k in args.keys} if args.keys else None
    include_b = args.builtins or (not args.builtins and not args.imported and not wanted)
    include_i = args.imported or (not args.builtins and not args.imported and not wanted)

    targets: list[Path] = []
    for p in sorted(ldir.glob("*.lrc")):
        k = p.stem
        if wanted is not None:
            if k.lower() in wanted:
                targets.append(p)
            continue
        is_builtin = k.startswith("PS_")
        if is_builtin and not include_b:
            continue
        if not is_builtin and not include_i:
            continue
        hdr = "\n".join(ln for ln in p.read_text(encoding="utf-8", errors="replace").splitlines()[:8] if not ln.startswith("[0"))
        if "ASR" in hdr or "faster-whisper" in hdr:
            targets.append(p)

    if args.limit > 0:
        targets = targets[: args.limit]

    log(f"Proofing {len(targets)} LRC file(s) ({'APPLY' if do_apply else 'DRY-RUN'})...\n")
    total_changed = 0
    total_fixes = 0

    for p in targets:
        k = p.stem
        ti, ar = read_lrc_tags(p)
        if not ti or not ar:
            mar, mti = meta_map.get(k, ("", ""))
            ti = ti or mti
            ar = ar or mar
        try:
            raw_lines, timed, fixes, rejected = proof_one(host, model, p, ar or "", ti or "")
        except Exception as e:  # noqa: BLE001
            log(f"ERROR {k}: {e}")
            continue

        if not fixes and not rejected:
            continue

        print(f"=== {k} ({ar or '?'} - {ti or '?'}) : {len(fixes)} fix(es), {rejected} rejected ===")
        for idx, new_txt in sorted(fixes.items()):
            print(f"  [{idx:02d}] {timed[idx]['ts']}")
            print(f"     - {timed[idx]['text']}")
            print(f"     + {new_txt}")

        if fixes and do_apply:
            gamestate.refuse_if_running()
            lyrics._backup_existing(p)
            txt_p = p.with_suffix(".txt")
            if txt_p.exists():
                lyrics._backup_existing(txt_p)
            out_raw = list(raw_lines)
            for idx, new_txt in fixes.items():
                entry = timed[idx]
                out_raw[entry["raw_idx"]] = f"{entry['ts']}{new_txt}"
                entry["text"] = new_txt
            write_no_bom(p, "\n".join(out_raw).rstrip("\n") + "\n")
            write_no_bom(txt_p, "\n".join(entry["text"] for entry in timed) + "\n")
            total_changed += 1
        elif fixes:
            total_changed += 1
        total_fixes += len(fixes)

    verb = "applied across" if do_apply else "proposed across"
    print(f"\nDone: {total_fixes} fix(es) {verb} {total_changed} song(s).")


if __name__ == "__main__":
    main()

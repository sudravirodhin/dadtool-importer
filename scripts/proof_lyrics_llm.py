"""Timestamp-locked ASR lyric proofing and optional translation via local/LAN Ollama LLM.

Repairs obvious Whisper phonetic mishears, garbled words, or missing accents in
ASR-generated ``.lrc`` drafts WITHOUT altering timestamps or touching player
``.offset`` files. On built-in FMOD ASR songs, proofs the raw native-script
lyrics from ``cache/lyrics_ost_asr.json`` (Hangul/Spanish/Japanese) before
transliterating so Hangul never turns into ASCII mangles or tofu boxes.

Defaults to dry-run preview; pass ``--apply`` to back up and write approved fixes.
Pass ``--translate-en`` to preview (or with ``--apply``, write ``<key>.en.lrc``
sidecars) concise English translations for non-English lines without altering ``<key>.lrc``.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import unicodedata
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

from dadtool import fmod_timeline, gamestate, lyrics, meta, paths
from dadtool.lrc_common import (
    _strip_title_tail,
    clean_title,
    format_ts,
    lrclib_get,
    read_lrc_tags,
    split_long_lines,
    write_no_bom,
)

DEFAULT_HOSTS = ("http://127.0.0.1:11434", "http://192.168.0.247:11434")
PREFERRED_MODELS = (
    "huihui_ai/qwen3-abliterated:30b-a3b-instruct-2507-q4_K_M",
    "huihui_ai/qwen3.5-abliterated:9b-Claude",
    "richardyoung/qwen3-14b-abliterated:IQ4_XS",
    "richardyoung/qwen3-14b-abliterated:latest",
)
_TS_LINE_RE = re.compile(r"^(\s*(?:\[\d{1,2}:\d{2}(?:\.\d{1,3})?\])+)(.*)$")
_ONE_TS_RE = re.compile(r"\[(\d{1,2}):(\d{2}(?:\.\d{1,3})?)\]")
_ANY_TS_RE = re.compile(r"\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")

TRANS_MIN_DUR_SEC = 0.80
TRANS_TARGET_MAX_CHARS = 48
TRANS_HARD_MAX_CHARS = 52
TRANS_MAX_CPS = 24.0
_FILLER_TOKENS = frozenset({
    "a", "ah", "ai", "aye", "ba", "da", "dance", "di", "eh", "ei", "ey", "go",
    "ha", "hah", "hey", "hm", "hmm", "kitty", "la", "lets", "ma", "mmm", "na",
    "oe", "oh", "ok", "okay", "oo", "ooh", "party", "shh", "uh", "uhh", "um",
    "whoa", "wo", "woah", "woo", "ya", "yay", "yea", "yeah", "yo", "yoyo",
})
_FOREIGN_HINT_WORDS = frozenset({
    # Spanish / Spanglish
    "y", "de", "del", "el", "los", "las", "un", "una", "que", "por", "para", "con",
    "sin", "como", "pero", "yo", "tu", "su", "te", "se", "es", "son", "esta", "estas",
    "estoy", "soy", "eres", "era", "fue", "voy", "vas", "va", "vamos", "tengo", "tiene",
    "tienes", "hacer", "haces", "hazme", "quiero", "siento", "veo", "mira", "miras",
    "conoces", "tropece", "celosa", "carino", "chica", "leida", "tranquila", "idiota",
    "cuerpo", "acusa", "cuento", "cuadra", "senor", "fuego", "miedo", "miedos", "cien",
    "rico", "riquisimo", "rikisimo", "melodia", "melodias", "confia", "vocal",
    "prenderme", "dormir", "llamas", "piel", "perder", "brokame", "rocame", "caer",
    "delirio", "atame", "despacio", "caricia", "llorame", "noche", "codicia",
    "susurraste", "fantasia", "fantasias", "mundo", "dos", "todo", "suelo", "patera",
    "mila", "calguera", "hoguera", "hoquera", "fiera", "pequeno", "muy", "amigo",
    "realidad", "prometido", "calle", "bala", "balas", "fiesta", "males", "alejo",
    "alegro", "bailando", "consigo", "respuesta", "dale", "celebro", "arriesgo", "curar",
    "pa", "comience", "suavemente", "besame", "besa", "besas", "beso", "besos", "labios",
    "otra", "vez", "ratito", "poquito", "aire", "sueno", "alma", "boca", "calma", "prisa",
    "despacito", "acercate", "valiente", "intentando", "sabemos", "termina", "secreto",
    "encuentro", "anhelo", "pregunto", "escaparme", "preso", "damelo", "mi", "me", "lo",
    "bandera", "caballera", "sopa", "piedra", "patas", "pata", "sombras",
    # German
    "ich", "du", "er", "sie", "wir", "ihr", "und", "der", "die", "das", "ein", "eine",
    "nicht", "ist", "sind", "mit", "zu", "auf", "vor", "mir", "aus", "mensch",
    "maschine", "plastik", "stahl", "zieht", "leicht", "bild", "dient", "heute", "hilft",
    "bald", "bist", "kalt", "zukunft", "erwacht", "verschlingt", "nacht", "vereint",
    "licht", "augen", "wild", "zeit", "steht", "still", "neues", "gewilde", "adern",
    "fliesst", "gift", "milde", "brennt", "dunkles", "gedicht", "keine", "traume",
    "fahnen", "klang", "macht", "geboren", "qual", "entkommen", "spiel", "gute", "blick",
    "fleisch", "gehalter", "fragen",
    # French
    "je", "elle", "nous", "vous", "les", "des", "est", "pas", "dans", "cest", "mais",
    "avec", "pour", "sur", "mon", "ton",
})
_EN_HINT_WORDS = frozenset({
    "i", "im", "ive", "ill", "id", "you", "your", "youre", "youve", "youll",
    "he", "his", "him", "she", "her", "hers", "we", "were", "our", "they", "them",
    "their", "the", "a", "an", "and", "but", "or", "not", "dont", "cant", "wont",
    "didnt", "isnt", "arent", "was", "are", "am", "is", "be", "been", "being",
    "have", "has", "had", "will", "would", "could", "should", "can", "do", "does",
    "did", "it", "its", "this", "that", "these", "those", "with", "from", "into",
    "onto", "through", "over", "under", "while", "until", "when", "where", "what",
    "who", "why", "how", "all", "just", "now", "out", "down", "off", "up", "back",
    "away", "never", "always", "still", "very", "to", "of", "for", "at", "by", "if",
    "as", "my", "me", "in", "on", "so", "too", "here", "there", "need", "want",
    "wanted", "came", "got", "let", "make", "made", "say", "said", "called",
    "picked", "hid", "playing", "learned", "wait", "smile", "grew", "pride", "live",
    "living", "dream", "cheer", "scream", "shadows", "bright", "light", "dark",
    "flame", "heat", "place", "face", "name", "frame", "game", "fame", "cut", "hard",
    "within", "touch", "wound", "drop", "claws", "side", "glance", "gave", "blow",
    "final", "sink", "cry", "leap", "eating", "eat", "slow", "small", "holes",
    "record", "fold", "every", "note", "hit", "tearing", "apart", "move", "fire",
    "spark", "voice", "deep", "lost", "tighten", "hear", "die", "ruins",
    "devastation", "bargain", "teeth", "night", "silence", "ignite", "envy", "papa",
})

SYSTEM_PROMPT = """You proofread timestamp-locked speech-recognition (ASR) song lyric lines.
Rules:
1. Repair ONLY genuine ASR mishears, phonetic errors, broken words, or missing accents/diacritics that belong to the word.
2. NEVER translate between languages: keep Korean in Korean Hangul, Spanish in Spanish, Japanese in Japanese, German in German, and English in English.
3. NEVER invent missing verses, NEVER shift lines to adjacent indices, and NEVER include timestamps like [00:12.34] in your text.
4. Tracks may be original songs or game re-imaginings with altered lyrics or structure. If reference lyrics are provided, ONLY use a reference phrase when it phonetically matches what ASR heard at THAT exact line index `i` — never force unrelated reference text onto mismatched lines.
5. Do NOT emit capitalization-only or minor punctuation-only changes.
6. Return JSON only matching: {"fixes": [{"i": <line_index_int>, "text": "<corrected line text>"}]}. Include ONLY indices that need a real word or accent correction; return {"fixes": []} if nothing clearly needs fixing."""

TRANSLATE_SYSTEM_PROMPT = """You translate non-English song lyric lines into punchy, combat-readable English subtitles (3-8 words max) for fast rhythm-action combat (130-194 BPM).
Rules:
1. Only lines requiring translation are listed below, each prefixed with `i: [max=Nch]`. Keep strict 1-to-1 index correspondence on `i` and NEVER shift adjacent lines.
2. OMIT any line that is already pure English or near-English (even with a loanword or song title like "La Pantera"), and any vocalizations/shouts/fillers ("Na na na", "Ah ah", "Oh", "Yeah").
3. Favor natural 3-8 word idiomatic paraphrases that convey the meaning at one glance. Condense repetitive chants (e.g. "bullet, bullet..." repeated 5+ times -> a short punchy gloss like "Bullets flying!" — NEVER output meta words like "repeat").
4. STRICTLY stay within each line's `[max=Nch]` character cap (ideally <= 48 chars, never multi-clause, never include timestamps like [00:12.34]). If a line cannot fit meaningfully under its cap, omit it.
5. Return JSON only matching: {"translations": [{"i": <exact_line_index_int>, "en": "<concise English subtitle>"}]}."""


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
    cands: list[str] = []
    for cand in (_strip_title_tail(title), clean_title(title)):
        if cand and cand not in cands:
            cands.append(cand)
    for cand in cands:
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


def _parse_first_ts(ts_prefix: str) -> float:
    m = _ONE_TS_RE.search(ts_prefix)
    if not m:
        return 0.0
    return round(int(m.group(1)) * 60 + float(m.group(2)), 2)


def _ascii_fold(text: str) -> str:
    """Transliterate and strip combining diacritics for phonetic similarity comparison."""
    rom = lyrics.transliterate_line(text)
    decomposed = unicodedata.normalize("NFKD", rom)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower().strip()


def _similarity_ok(old_text: str, new_text: str, *, has_reference: bool) -> bool:
    """Reject line-shift replacements and unrelated hallucinations via raw + phonetic match."""
    old_fold = _ascii_fold(old_text)
    new_fold = _ascii_fold(new_text)
    old_words = re.findall(r"[a-z0-9']+", old_fold)
    new_words = re.findall(r"[a-z0-9']+", new_fold)

    raw_ratio = difflib.SequenceMatcher(None, old_text.lower(), new_text.lower()).ratio()
    fold_ratio = difflib.SequenceMatcher(None, old_fold, new_fold).ratio()
    best_ratio = max(raw_ratio, fold_ratio)

    overlap_ratio = 0.0
    if old_words and new_words:
        shared = len(set(old_words) & set(new_words))
        overlap_ratio = shared / max(len(old_words), len(new_words))

    if has_reference:
        return best_ratio >= 0.32 or overlap_ratio >= 0.25
    if len(old_words) < 4 or not new_words:
        return best_ratio >= 0.35 or len(old_words) < 3
    return best_ratio >= 0.45 or overlap_ratio >= 0.35


def validate_fixes(raw_fixes, prompt_lines: list[dict], *, has_reference: bool) -> tuple[dict[int, str], int]:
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
        if not isinstance(idx, int) or idx < 0 or idx >= len(prompt_lines) or not isinstance(txt, str):
            rejected += 1
            continue
        new_text = txt.strip()
        old_text = prompt_lines[idx]["text"]
        if not new_text or new_text == old_text or _ANY_TS_RE.search(new_text) or "\n" in new_text or "\r" in new_text:
            rejected += 1
            continue
        if re.sub(r"\s+", " ", old_text).strip().lower() == re.sub(r"\s+", " ", new_text).strip().lower():
            rejected += 1
            continue
        if _HANGUL_RE.search(old_text) and not _HANGUL_RE.search(new_text):
            rejected += 1
            continue
        if lyrics.is_japanese(old_text) and not lyrics.is_japanese(new_text):
            rejected += 1
            continue
        ratio = len(new_text) / max(1, len(old_text))
        if ratio < 0.4 or ratio > 2.2:
            rejected += 1
            continue
        if not _similarity_ok(old_text, new_text, has_reference=has_reference):
            rejected += 1
            continue
        accepted[idx] = new_text
    return accepted, rejected


def _load_native_builtin_lines(key: str, meta_entry: dict | None, ost_cache: dict) -> list[dict] | None:
    """Re-project pre-transliteration cached lines for a built-in FMOD ASR song."""
    if not ost_cache:
        return None
    fmod_event = (meta_entry or {}).get("fmodEvent")
    tl = lyrics._resolve_fmod_timeline(key, fmod_event=fmod_event)
    if tl and tl.slices:
        bank_path = tl.streams_bank
        n_bank = len(lyrics._list_fmod_samples(bank_path))
        stems = lyrics._unique_timeline_stems(tl)
        multi = len(stems) > 1
        lines_by_sample: dict[int, list[dict]] = {}
        words_by_sample: dict[int, list[dict]] = {}
        for sidx, sname, sdur in stems:
            _ck, data = lyrics._lookup_ost_cache(ost_cache, bank_path, sname, sdur, n_bank)
            if data and data.get("lines"):
                if not (data.get("instrumental") and (not multi or sdur >= 60.0)):
                    raw_words = data.get("words") or []
                    lines_by_sample[sidx] = split_long_lines(data["lines"], raw_words)
                    words_by_sample[sidx] = raw_words
            elif data and data.get("instrumental") and not multi:
                return None
        out_lines = fmod_timeline.project_lines_to_timeline(
            tl.slices, lines_by_sample, words_by_sample=words_by_sample, emit_clear_markers=len(tl.slices) > 1,
        )
        return [{"t": float(l["t"]), "text": l["text"].strip()} for l in out_lines if (l.get("text") or "").strip()]

    fmod_src = lyrics._find_fmod_source(key)
    if not fmod_src:
        return None
    bank_path, _sidx, sname, sdur = fmod_src
    n_bank = len(lyrics._list_fmod_samples(bank_path))
    _ck, data = lyrics._lookup_ost_cache(ost_cache, bank_path, sname, sdur, n_bank)
    if not data or data.get("instrumental") or not data.get("lines"):
        return None
    out_lines = split_long_lines(data["lines"], data.get("words"))
    return [{"t": float(l["t"]), "text": l["text"].strip()} for l in out_lines if (l.get("text") or "").strip()]


def _cue_char_budget(
    dur_s: float,
    *,
    max_chars: int = TRANS_HARD_MAX_CHARS,
    max_cps: float = TRANS_MAX_CPS,
    min_dur: float = TRANS_MIN_DUR_SEC,
) -> int:
    if dur_s < min_dur:
        return 0
    budget = min(int(max_chars), int(dur_s * max_cps))
    return budget if budget >= 10 else 0


def _is_filler_or_vocalization(text: str) -> bool:
    fold = _ascii_fold(text)
    toks = re.findall(r"[a-z]+", fold)
    if not toks:
        return True
    if all(tok in _FILLER_TOKENS for tok in toks):
        return True
    if len(toks) == 1 and len(set(toks[0])) <= 2:
        return True
    return False


def _is_near_english_rephrase(orig_text: str, en_text: str) -> bool:
    if _HANGUL_RE.search(orig_text) or lyrics.is_japanese(orig_text):
        return False
    orig_clean = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", _ascii_fold(orig_text))).strip()
    en_clean = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", _ascii_fold(en_text))).strip()
    if not orig_clean or not en_clean:
        return True
    if difflib.SequenceMatcher(None, orig_clean, en_clean).ratio() >= 0.78:
        return True
    orig_toks = re.findall(r"[a-z]+", orig_clean)
    en_toks = re.findall(r"[a-z]+", en_clean)
    if orig_toks and (len(set(orig_toks) & set(en_toks)) / len(set(orig_toks))) >= 0.72:
        return True
    return False


def _is_pure_english_latin(text: str) -> bool:
    if any(ord(ch) > 127 for ch in text):
        return False
    toks = re.findall(r"[a-z]+", text.lower().replace("'", ""))
    if not toks:
        return True
    if all(tok in {"la", "pantera", "panteras", "kumala", "bumbala", "kumbala"} for tok in toks):
        return True
    # Only unambiguous non-title foreign words trigger foreign detection ("me"/"die" collide with English)
    en_hits = sum(1 for tok in toks if tok in _EN_HINT_WORDS)
    ambig = {"me", "sombras", "amigo"} | ({"die"} if en_hits >= 2 else set())
    unambig_foreign = [
        tok for tok in toks
        if tok in _FOREIGN_HINT_WORDS and tok not in ambig
    ]
    loan_or_foreign = [
        tok for tok in toks
        if tok in _FOREIGN_HINT_WORDS and tok not in ({"me"} | ({"die"} if en_hits >= 2 else set()))
    ]
    if not unambig_foreign:
        if len(loan_or_foreign) <= 1 and en_hits >= max(1 if len(toks) <= 5 else 3, int(len(toks) * 0.45)):
            return True
    return False


def _extract_lrc_timed(lrc_path: Path) -> tuple[list[str], list[dict]]:
    raw_lines = lrc_path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").splitlines()
    all_ts = sorted(
        _parse_first_ts(m.group(1))
        for ln in raw_lines
        for m in (_TS_LINE_RE.match(ln),)
        if m
    )
    timed: list[dict] = []
    for raw_idx, ln in enumerate(raw_lines):
        m = _TS_LINE_RE.match(ln)
        if m:
            txt = m.group(2).strip()
            if txt:
                t = _parse_first_ts(m.group(1))
                nxt = next((nt for nt in all_ts if nt > t), None)
                dur = round(nxt - t, 3) if nxt is not None else 5.0
                timed.append({"raw_idx": raw_idx, "ts": m.group(1), "t": t, "dur": dur, "text": txt})
    return raw_lines, timed


def _resolve_prompt_lines(
    key: str,
    timed: list[dict],
    meta_entry: dict | None,
    ost_cache: dict,
    *,
    force_cache: bool = False,
) -> tuple[list[dict], bool]:
    """Return (lines_for_llm, used_native_cache) preferring native Hangul/ES/JA over romanized LRC."""
    native = _load_native_builtin_lines(key, meta_entry, ost_cache)
    if not native:
        return timed, False
    aligned = (
        len(native) == len(timed)
        and all(abs(float(n["t"]) - float(e["t"])) <= 0.15 for n, e in zip(native, timed))
    )
    if aligned:
        prompt_lines = [
            {"raw_idx": e["raw_idx"], "ts": e["ts"], "t": e["t"], "dur": e["dur"], "text": n["text"]}
            for e, n in zip(timed, native)
        ]
        return prompt_lines, True
    if force_cache:
        all_t = [float(n["t"]) for n in native]
        prompt_lines = []
        for idx_n, n in enumerate(native):
            t_cur = float(n["t"])
            nxt = next((nt for nt in all_t[idx_n + 1 :] if nt > t_cur), None)
            dur = round(nxt - t_cur, 3) if nxt is not None else 5.0
            prompt_lines.append(
                {"raw_idx": -1, "ts": f"[{format_ts(n['t'])}]", "t": n["t"], "dur": dur, "text": n["text"]}
            )
        return prompt_lines, True
    return timed, False


def proof_one(
    host: str,
    model: str,
    lrc_path: Path,
    artist: str,
    title: str,
    *,
    meta_entry: dict | None = None,
    ost_cache: dict | None = None,
    force_cache: bool = False,
    apply_translit: bool = False,
) -> tuple[list[str], list[dict], list[dict], dict[int, tuple[str, str | None]], int, bool]:
    """Inspect one .lrc file via Ollama using native script when available."""
    raw_lines, timed = _extract_lrc_timed(lrc_path)
    if not timed:
        return raw_lines, timed, timed, {}, 0, False

    prompt_lines, used_native = _resolve_prompt_lines(
        lrc_path.stem, timed, meta_entry, ost_cache or {}, force_cache=force_cache,
    )
    ref_text = _fetch_plain_reference(artist, title)
    numbered = "\n".join(f"{i}: {entry['text']}" for i, entry in enumerate(prompt_lines))
    ref_block = f"\n\nReference lyrics (for word verification only):\n{ref_text}" if ref_text else ""
    user_prompt = (
        f"Artist: {artist or 'Unknown'}\nTitle: {title or lrc_path.stem}"
        f"{ref_block}\n\nASR LRC lines ({len(prompt_lines)} total):\n{numbered}"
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
        return raw_lines, timed, prompt_lines, {}, 1, used_native

    accepted, rejected = validate_fixes(parsed.get("fixes"), prompt_lines, has_reference=bool(ref_text))
    final_fixes: dict[int, tuple[str, str | None]] = {}
    for idx, fixed_native in accepted.items():
        rendered = lyrics.transliterate_line(fixed_native) if apply_translit else fixed_native
        note = fixed_native if rendered != fixed_native else None
        final_fixes[idx] = (rendered, note)
    return raw_lines, timed, prompt_lines, final_fixes, rejected, used_native


def _condense_over_budget(
    host: str,
    model: str,
    over_budget: dict[int, str],
    prompt_lines: list[dict],
    budgets: dict[int, int],
) -> dict[int, str]:
    """Run one targeted Ollama pass to shorten translations exceeding their cue char budget."""
    lines_req = [
        f"{idx}: [max={budgets[idx]}ch] {prompt_lines[idx]['text']} -> {draft}"
        for idx, draft in sorted(over_budget.items())
    ]
    sys_msg = (
        "Shorten each numbered English subtitle strictly under its `[max=Nch]` cap. "
        "Keep a natural 2-6 word combat gloss, preserve the core meaning, and condense repetitions. "
        "Omit an index if it cannot fit cleanly under N chars. "
        'Return JSON only: {"translations": [{"i": <int>, "en": "<short English>"}]}.'
    )
    resp = _ollama_json(
        host,
        "/api/chat",
        payload={
            "model": model,
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"temperature": 0.1, "num_ctx": 4096},
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": "\n".join(lines_req)},
            ],
        },
        timeout=120,
    )
    content = ((resp.get("message") or {}).get("content") or "").strip()
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return {}
    out: dict[int, str] = {}
    for item in (parsed.get("translations") or []):
        if not isinstance(item, dict):
            continue
        idx = item.get("i")
        en = item.get("en")
        if isinstance(idx, int) and idx in over_budget and isinstance(en, str):
            out[idx] = lyrics.transliterate_line(en.strip())
    return out


def translate_one(
    host: str,
    model: str,
    lrc_path: Path,
    artist: str,
    title: str,
    *,
    meta_entry: dict | None = None,
    ost_cache: dict | None = None,
    force_cache: bool = False,
    max_chars: int = TRANS_HARD_MAX_CHARS,
    max_cps: float = TRANS_MAX_CPS,
    min_dur: float = TRANS_MIN_DUR_SEC,
) -> tuple[list[str], list[dict], list[dict], dict[int, str], int, bool]:
    """Generate concise English subtitle translations for non-English lines via Ollama."""
    raw_lines, timed = _extract_lrc_timed(lrc_path)
    if not timed:
        return raw_lines, timed, timed, {}, 0, False

    prompt_lines, used_native = _resolve_prompt_lines(
        lrc_path.stem, timed, meta_entry, ost_cache or {}, force_cache=force_cache,
    )
    has_cjk_song = any(_HANGUL_RE.search(pl["text"]) or lyrics.is_japanese(pl["text"]) for pl in prompt_lines)

    budgets: dict[int, int] = {}
    numbered_lines: list[str] = []
    for i, entry in enumerate(prompt_lines):
        txt = entry["text"]
        dur_s = float(entry.get("dur", 5.0))
        ineligible = (
            _is_filler_or_vocalization(txt)
            or (has_cjk_song and txt.strip().isascii())
            or (not has_cjk_song and _is_pure_english_latin(txt))
        )
        b = 0 if ineligible else _cue_char_budget(dur_s, max_chars=max_chars, max_cps=max_cps, min_dur=min_dur)
        budgets[i] = b
        if b > 0:
            numbered_lines.append(f"{i}: [max={b}ch] {txt}")

    if not numbered_lines:
        return raw_lines, timed, prompt_lines, {}, 0, used_native

    user_prompt = (
        f"Artist: {artist or 'Unknown'}\nTitle: {title or lrc_path.stem}"
        f"\n\nEligible non-English lines ({len(numbered_lines)} of {len(prompt_lines)}):\n"
        + "\n".join(numbered_lines)
    )

    resp = _ollama_json(
        host,
        "/api/chat",
        payload={
            "model": model,
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"temperature": 0.2, "num_ctx": 8192},
            "messages": [
                {"role": "system", "content": TRANSLATE_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        },
        timeout=240,
    )
    content = ((resp.get("message") or {}).get("content") or "").strip()
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return raw_lines, timed, prompt_lines, {}, 1, used_native

    raw_trans = parsed.get("translations")
    if not isinstance(raw_trans, list):
        return raw_lines, timed, prompt_lines, {}, 0, used_native

    candidates: dict[int, str] = {}
    rejected = 0
    for item in raw_trans:
        if not isinstance(item, dict):
            rejected += 1
            continue
        idx = item.get("i")
        en = item.get("en")
        if not isinstance(idx, int) or idx < 0 or idx >= len(prompt_lines) or not isinstance(en, str):
            rejected += 1
            continue
        if budgets.get(idx, 0) <= 0:
            continue
        if _HANGUL_RE.search(en) or lyrics.is_japanese(en):
            rejected += 1
            continue
        clean_en = lyrics.transliterate_line(en.strip())
        if not clean_en or _ANY_TS_RE.search(clean_en) or "\n" in clean_en or "\r" in clean_en:
            rejected += 1
            continue
        orig_txt = prompt_lines[idx]["text"]
        if _is_filler_or_vocalization(clean_en) or _is_near_english_rephrase(orig_txt, clean_en):
            continue
        candidates[idx] = clean_en

    over_budget = {idx: txt for idx, txt in candidates.items() if len(txt) > budgets[idx]}
    if over_budget:
        shortened = _condense_over_budget(host, model, over_budget, prompt_lines, budgets)
        for idx, new_txt in shortened.items():
            if (
                new_txt
                and not _HANGUL_RE.search(new_txt)
                and not lyrics.is_japanese(new_txt)
                and not _ANY_TS_RE.search(new_txt)
                and "\n" not in new_txt
                and "\r" not in new_txt
            ):
                candidates[idx] = new_txt

    accepted: dict[int, str] = {}
    for idx, txt in candidates.items():
        budget = budgets.get(idx, 0)
        dur_s = max(0.01, float(prompt_lines[idx].get("dur", 5.0)))
        if (
            budget <= 0
            or len(txt) > budget
            or len(txt) > max_chars
            or (len(txt) / dur_s) > (max_cps + 0.5)
            or _is_filler_or_vocalization(txt)
            or _is_near_english_rephrase(prompt_lines[idx]["text"], txt)
        ):
            rejected += 1
            continue
        accepted[idx] = txt
    return raw_lines, timed, prompt_lines, accepted, rejected, used_native


def main() -> None:
    ap = argparse.ArgumentParser(description="Timestamp-locked ASR lyric proofing & translation via Ollama")
    ap.add_argument("--builtins", action="store_true", help="include built-in PS_* ASR LRCs")
    ap.add_argument("--imported", action="store_true", help="include imported song ASR LRCs")
    ap.add_argument("--keys", nargs="+", help="specific LRC stem key(s) to process")
    ap.add_argument("--host", help="Ollama base URL (default: config -> localhost -> LAN)")
    ap.add_argument("--model", help="Ollama model name (default: qwen3-abliterated:30b-a3b-instruct-2507-q4_K_M)")
    ap.add_argument("--limit", type=int, default=0, help="max files to inspect")
    ap.add_argument("--from-cache", action="store_true",
                    help="allow using cached native ASR lines even if .lrc timestamps differ")
    ap.add_argument("--translate-en", action="store_true",
                    help="preview concise English translations (with --apply, writes <key>.en.lrc sidecar)")
    ap.add_argument("--max-chars", type=int, default=TRANS_HARD_MAX_CHARS,
                    help=f"maximum characters per .en.lrc cue (default {TRANS_HARD_MAX_CHARS})")
    ap.add_argument("--max-cps", type=float, default=TRANS_MAX_CPS,
                    help=f"maximum characters/second per .en.lrc cue (default {TRANS_MAX_CPS})")
    ap.add_argument("--min-dur", type=float, default=TRANS_MIN_DUR_SEC,
                    help=f"minimum cue duration in seconds for .en.lrc translation (default {TRANS_MIN_DUR_SEC})")
    ap.add_argument("--dry-run", action="store_true", help="preview without writing (default)")
    ap.add_argument("--apply", action="store_true", help="back up and write approved files cleanly")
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

    cfg = paths.load_config()
    apply_translit = bool(cfg.get("transliterate_lyrics", False))
    ost_cache = lyrics._load_ost_cache()

    # Build artist/title and full catalog lookup for built-ins + imported songs
    meta_map: dict[str, tuple[str, str]] = {}
    cat_map: dict[str, dict] = {}
    cat_p = ldir / "_catalog.jsonl"
    if cat_p.exists():
        for ln in cat_p.read_text(encoding="utf-8", errors="replace").splitlines():
            if not ln.strip():
                continue
            try:
                obj = json.loads(ln)
                k = str(obj.get("key") or "")
                if k:
                    cat_map[k] = obj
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
        if p.name.endswith(".en.lrc"):
            continue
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

    mode_lbl = "TRANSLATE-EN" if args.translate_en else "Proofing"
    log(f"{mode_lbl} {len(targets)} LRC file(s) ({'APPLY' if do_apply else 'DRY-RUN'})...\n")
    total_changed = 0
    total_items = 0

    for p in targets:
        k = p.stem
        ti, ar = read_lrc_tags(p)
        if not ti or not ar:
            mar, mti = meta_map.get(k, ("", ""))
            ti = ti or mti
            ar = ar or mar
        cat_entry = cat_map.get(k)

        if args.translate_en:
            try:
                raw_lines, timed, prompt_lines, trans, rejected, used_native = translate_one(
                    host, model, p, ar or "", ti or "",
                    meta_entry=cat_entry, ost_cache=ost_cache, force_cache=args.from_cache,
                    max_chars=args.max_chars, max_cps=args.max_cps, min_dur=args.min_dur,
                )
            except Exception as e:  # noqa: BLE001
                log(f"ERROR {k}: {e}")
                continue
            if not trans and not rejected:
                continue
            src_tag = " [native-cache]" if used_native else ""
            print(f"=== {k} ({ar or '?'} - {ti or '?'}{src_tag}) : {len(trans)} EN translation(s), {rejected} rejected ===")
            for idx, en_txt in sorted(trans.items()):
                e = prompt_lines[idx]
                print(f"  [{idx:02d}] {e['ts']} {e['text']}")
                print(f"       -> EN: {en_txt}")
            if trans and do_apply and not args.from_cache:
                gamestate.refuse_if_running()
                en_p = p.with_name(f"{k}.en.lrc")
                if en_p.exists():
                    lyrics._backup_existing(en_p)
                out_raw = list(raw_lines)
                for idx, entry in enumerate(timed):
                    if idx in trans:
                        out_raw[entry["raw_idx"]] = f"{entry['ts']}{trans[idx]}"
                    else:
                        out_raw[entry["raw_idx"]] = entry["ts"]
                replaced_by = False
                for r_idx, r_ln in enumerate(out_raw):
                    if r_ln.lower().startswith("[by:"):
                        out_raw[r_idx] = "[by:dadtool Ollama EN translation]"
                        replaced_by = True
                        break
                if not replaced_by:
                    out_raw.insert(0, "[by:dadtool Ollama EN translation]")
                write_no_bom(en_p, "\n".join(out_raw).rstrip("\n") + "\n")
                total_changed += 1
            elif trans:
                total_changed += 1
            total_items += len(trans)
            continue

        try:
            raw_lines, timed, prompt_lines, fixes, rejected, used_native = proof_one(
                host, model, p, ar or "", ti or "",
                meta_entry=cat_entry, ost_cache=ost_cache,
                force_cache=args.from_cache, apply_translit=apply_translit,
            )
        except Exception as e:  # noqa: BLE001
            log(f"ERROR {k}: {e}")
            continue

        if not fixes and not rejected:
            continue

        src_tag = " [native-cache]" if used_native else ""
        print(f"=== {k} ({ar or '?'} - {ti or '?'}{src_tag}) : {len(fixes)} fix(es), {rejected} rejected ===")
        for idx, (rendered, native_note) in sorted(fixes.items()):
            pe = prompt_lines[idx]
            suffix = f"   (native: {native_note})" if native_note else ""
            print(f"  [{idx:02d}] {pe['ts']}")
            print(f"     - {pe['text']}")
            print(f"     + {rendered}{suffix}")

        if fixes and do_apply and all(prompt_lines[idx]["raw_idx"] >= 0 for idx in fixes):
            gamestate.refuse_if_running()
            lyrics._backup_existing(p)
            txt_p = p.with_suffix(".txt")
            if txt_p.exists():
                lyrics._backup_existing(txt_p)
            out_raw = list(raw_lines)
            for idx, (rendered, _note) in fixes.items():
                entry = timed[idx]
                out_raw[entry["raw_idx"]] = f"{entry['ts']}{rendered}"
                entry["text"] = rendered
            write_no_bom(p, "\n".join(out_raw).rstrip("\n") + "\n")
            write_no_bom(txt_p, "\n".join(entry["text"] for entry in timed) + "\n")
            total_changed += 1
        elif fixes:
            total_changed += 1
        total_items += len(fixes)

    noun = "translation(s)" if args.translate_en else "fix(es)"
    verb = "applied across" if do_apply else "proposed across"
    print(f"\nDone: {total_items} {noun} {verb} {total_changed} song(s).")


if __name__ == "__main__":
    main()

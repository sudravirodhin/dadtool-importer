r"""Audio -> lyrics ASR worker. Runs INSIDE the isolated lyrics venv (faster-whisper,
no torch). Invoked as a subprocess by dadtool (dadtool/lyrics.py) -- mirrors
beat_this_worker.py:

    <lyrics venv>\Scripts\python.exe scripts\lrcgen_worker.py --audio "<path>" \
        --title "<title>" --artist "<artist>" [--reference auto|off|"Artist - Title"] \
        [--model large-v3] [--models-dir DIR] [--threads N]

Prints ONE line of JSON to stdout (all model/library chatter -> stderr):
    {"language","language_prob","duration","instrumental","lines":[{"t","text"}],
     "words":[...],"transcript","reconciled","corrected","kept","dropped","segments"}

Timestamps are FILE-relative (seconds from t=0 of the decoded audio); dadtool applies
the startSongOffset timing convention. Output is a DRAFT -- ASR mishears sung lyrics.
VAD is intentionally OFF (Silero drops ~half the sung vocals on busy EDM mixes); the
hallucinations that VAD-off invites over instrumental gaps are filtered by stock-phrase
match below (no_speech_prob is unreliable on heavy backing tracks, so it is not used).
"""
import argparse
import contextlib
import difflib
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dadtool.lrc_common import (
    _strip_title_tail,
    clean_title,
    fetch_lrclib as _shared_fetch_lrclib,
    parse_lrc_lines,
    split_long_lines,
)

for _s in (sys.stdin, sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# Stock ASR hallucinations Whisper invents over instrumental gaps. Compared after
# normalize() (lowercased, alnum+space). The plain transcript (.txt) keeps everything,
# so a wrongly-dropped real line is always recoverable in the human proof pass.
STOCK = {
    "thanks for watching", "thank you for watching", "thanks for watching everyone",
    "thank you for watching this video", "thank you so much for watching",
    "thank you", "thank you very much", "we ll be right back", "well be right back",
    "well see you next time", "please subscribe", "like and subscribe", "subscribe",
    "see you next time", "see you in the next video",
    "bye", "bye bye", "goodbye", "you", "the end", "music", "applause", "outro", "intro",
    "subtitles by the amara org community", "subtitles by the amaraorg community",
    "amara org", "amaraorg", "transcription by",
    "copyright", "all rights reserved",
}
_NON_ASCII_STOCK = {
    "ご視聴ありがとうございました",
    "ご視聴ありがとうございます",
    "チャンネル登録よろしくお願いします",
    "시청해주셔서 감사합니다",
    "자막제공및영상제공및광고를포함하고있습니다",
    "자막제공및",
    "영상제공및",
    "광고를포함하고있습니다",
    "다음영상에서만나요",
    "구독과좋아요부탁드립니다",
    "구독과좋아요",
}


def normalize(t):
    return re.sub(r"[^a-z0-9 ]", "", t.lower()).strip()


def is_hallucination(text):
    raw_clean = re.sub(r"[\s.!?,。、「」♪♫]+", "", text.strip())
    if raw_clean in _NON_ASCII_STOCK:
        return True
    n = normalize(text)
    if not n:
        # If original text had letters/digits but normalize wiped them out, it's a non-ASCII script
        if any(c.isalnum() for c in text):
            return False
        return True
    if n in STOCK:
        return True
    if re.fullmatch(r"[\W_]+", text.strip() or "x"):  # pure symbols / music notes
        return True
    return False


_MUSIC = re.compile(r"[\U0001F3B5\U0001F3B6\U0001F3BC♪♫♬♩]")  # 🎵🎶🎼 ♪♫♬♩


def _clean_line(t: str) -> str:
    return _MUSIC.sub("", t).strip(" -–—")


def _char_script(ch: str) -> str:
    o = ord(ch)
    if 0x3040 <= o <= 0x30ff or 0x3400 <= o <= 0x9fff or 0xac00 <= o <= 0xd7a3:
        return "cjk"
    if 0x0400 <= o <= 0x04ff:
        return "cyrillic"
    if 0x0590 <= o <= 0x06ff:
        return "semitic"
    if 0x0e00 <= o <= 0x0eff:
        return "thai_lao"
    if 0x1780 <= o <= 0x17ff:
        return "khmer"
    if ch.isascii() and ch.isalpha():
        return "latin"
    return "other"


def _line_script(text: str):
    counts: dict = {}
    for ch in text:
        if ch.isalpha():
            s = _char_script(ch)
            counts[s] = counts.get(s, 0) + 1
    return max(counts, key=counts.get) if counts else None


def _detect_active_islands(
    audio,
    sr: int = 16000,
    *,
    frame_sec: float = 0.25,
    active_db: float = -45.0,
    deep_silence_db: float = -55.0,
    merge_gap_sec: float = 3.0,
    pad_sec: float = 0.5,
    min_dur_sec: float = 0.6,
) -> tuple[list[tuple[float, float]], float]:
    """Find active vocal islands on mostly-silent isolated stems to avoid 30s silence hallucinations."""
    import math
    import numpy as np

    dur = len(audio) / float(sr)
    if dur <= 0.0:
        return [], 0.0
    frame_len = max(1, int(round(sr * frame_sec)))
    n_full = len(audio) // frame_len
    dbs: list[float] = []
    if n_full > 0:
        blocks = audio[: n_full * frame_len].reshape(n_full, frame_len)
        rms = np.sqrt(np.mean(blocks.astype(np.float64) ** 2, axis=1))
        dbs.extend(20.0 * math.log10(max(float(r), 1e-10)) for r in rms)
    rem = audio[n_full * frame_len :]
    if len(rem) > 0:
        r = float(np.sqrt(np.mean(rem.astype(np.float64) ** 2)))
        dbs.append(20.0 * math.log10(max(r, 1e-10)))

    deep_silence_sec = sum(
        (frame_sec if i < n_full else len(rem) / float(sr))
        for i, db in enumerate(dbs)
        if db < deep_silence_db
    )

    raw: list[list[float]] = []
    for i, db in enumerate(dbs):
        if db > active_db:
            t0 = i * frame_sec
            t1 = min(dur, (i + 1) * frame_sec)
            if raw and (t0 - raw[-1][1]) <= 1e-6:
                raw[-1][1] = t1
            else:
                raw.append([t0, t1])

    if not raw:
        return [], round(deep_silence_sec, 2)

    merged: list[list[float]] = [raw[0]]
    for t0, t1 in raw[1:]:
        if t0 - merged[-1][1] <= merge_gap_sec:
            merged[-1][1] = t1
        else:
            merged.append([t0, t1])

    padded: list[list[float]] = []
    for t0, t1 in merged:
        if (t1 - t0) < min_dur_sec:
            continue
        p0 = max(0.0, round(t0 - pad_sec, 3))
        p1 = min(dur, round(t1 + pad_sec, 3))
        if padded and p0 <= padded[-1][1] + 0.25:
            padded[-1][1] = max(padded[-1][1], p1)
        else:
            padded.append([p0, p1])

    return [(a, b) for a, b in padded], round(deep_silence_sec, 2)


def fetch_reference(artist, title):
    """Plain reference WORDS via syncedlyrics (timing is never taken from here). The DB
    may return a different version/language than the audio -- reconcile() guards against
    that, so this just returns whatever lines it finds."""
    try:
        import syncedlyrics
        q = f"{clean_title(title)} {artist}".strip()
        log(f"[ref] syncedlyrics search: {q!r}")
        res = syncedlyrics.search(q)
    except Exception as e:  # network / parse / not found
        log(f"[ref] failed: {e}")
        return []
    if not res:
        log("[ref] no reference found")
        return []
    out = []
    for ln in res.splitlines():
        ln = re.sub(r"\[\d{1,2}:\d{2}(\.\d{1,3})?\]", "", ln)    # strip [mm:ss.xx]
        ln = re.sub(r"\[[a-z]+:[^\]]*\]", "", ln, flags=re.I)    # strip [ti:]/[ar:]/..
        ln = ln.strip()
        if ln and not re.fullmatch(r"\[[^\]]*\]", ln):           # skip [Chorus] headers
            out.append(ln)
    log(f"[ref] {len(out)} reference lines")
    return out


def fetch_synced(artist, title, duration=0):
    """Try to get a SYNCED (timestamped) LRC online. Matches closest duration on LRClib first,
    falling back to syncedlyrics query. Returns (lines, ok, online_duration)."""
    res, online_dur = _shared_fetch_lrclib(artist, title, duration, timeout=15, log_fn=log, return_meta=True)

    if not res:
        try:
            import syncedlyrics
        except Exception as e:  # not installed
            log(f"[synced] syncedlyrics unavailable: {e}")
            return [], False, 0.0
        search_title = _strip_title_tail(title) or clean_title(title)
        term = f"{search_title} {artist}".strip()
        if not term:
            return [], False, 0.0
        log(f"[synced] syncedlyrics search: {term!r}")
        for kw in ({"synced_only": True}, {}):
            try:
                res = syncedlyrics.search(term, **kw)
            except TypeError:
                continue  # signature without this kwarg
            except Exception:
                res = None
            if res and re.search(r"\[\d+:\d+", res):  # accept only if it actually has timestamps
                break
            res = None

    if not res:
        log("[synced] no synced lyrics found")
        return [], False, 0.0
    lines = parse_lrc_lines(res)
    log(f"[synced] {len(lines)} synced lines")
    return lines, len(lines) >= 4, online_dur


def reconcile(lines, ref_lines):
    """Conservatively repair ASR mishearings using the closest reference line, KEEPING
    ASR timing. Accept a swap only when the lines are near-but-not-identical (0.50<=
    ratio<0.95) and share >=2 tokens -- so a wrong-language or wrong-version reference
    (no token overlap) can't corrupt good ASR. Returns (lines, n_corrected)."""
    if not ref_lines:
        return lines, 0
    ref = [(r, set(normalize(r).split())) for r in ref_lines]
    corrected = 0
    for ln in lines:
        a = normalize(ln["text"])
        atok = set(a.split())
        if len(atok) < 2:
            continue
        best, best_r = None, 0.0
        for r, rtok in ref:
            if len(atok & rtok) < 2:
                continue
            ratio = difflib.SequenceMatcher(None, a, normalize(r)).ratio()
            if ratio > best_r:
                best, best_r = r, ratio
        if best is not None and 0.50 <= best_r < 0.95:
            ln["text"] = best
            corrected += 1
    return lines, corrected


def _process_job(
    audio_path: str,
    title: str,
    artist: str,
    reference: str,
    *,
    asr_only: bool,
    min_lines: int,
    stem_chunk: str,
    get_model,
) -> dict:
    """Decode audio, optionally try online synced lyrics, else run Whisper ASR."""
    from collections import Counter
    import math
    import numpy as np
    from faster_whisper.audio import decode_audio

    audio = decode_audio(audio_path, sampling_rate=16000)   # PyAV decode, no ffmpeg CLI
    dur = len(audio) / 16000.0

    # Online-first: if a real SYNCED LRC exists, use it (real words) and skip ASR entirely.
    # dadtool trim-corrects the timing. Falls through to ASR when nothing usable is found.
    if reference != "off" and not asr_only:
        synced_lines, synced_ok, synced_dur = fetch_synced(artist, title, dur)
        if synced_ok:
            return {
                "language": None, "language_prob": 0.0, "duration": round(dur, 2),
                "online_duration": round(float(synced_dur or 0.0), 2), "instrumental": False,
                "lines": synced_lines, "words": [],
                "transcript": "\n".join(l["text"] for l in synced_lines),
                "reconciled": True, "corrected": 0, "kept": len(synced_lines),
                "dropped": 0, "segments": 0, "source": "online",
            }

    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    if 0.01 <= peak < 0.85:
        gain = 0.95 / peak
        audio = (audio * gain).astype(np.float32, copy=False)
        log(f"[audio] peak-normalized {peak:.3f} -> 0.95 (+{20.0 * math.log10(gain):.1f} dB)")
    islands, deep_silence_sec = _detect_active_islands(audio, sr=16000)
    use_chunks = (stem_chunk == "on") or (stem_chunk == "auto" and deep_silence_sec >= 8.0 and dur >= 20.0)
    model = get_model(dur)

    lines, words, transcript, dropped = [], [], [], 0
    total_segs = 0
    best_lang, best_prob, best_kept = None, 0.0, -1

    def _collect_segments(segs_iter, offset_s: float = 0.0) -> int:
        nonlocal dropped, total_segs
        kept_here = 0
        for s in segs_iter:
            total_segs += 1
            txt = _clean_line((s.text or "").strip())
            if not txt:
                continue
            transcript.append(txt)
            if is_hallucination(txt):
                dropped += 1
                continue
            lines.append({"t": round(float(s.start) + offset_s, 2), "text": txt})
            kept_here += 1
            for w in (s.words or []):
                ww = (w.word or "").strip()
                if ww:
                    words.append({"start": round(float(w.start) + offset_s, 3),
                                  "end": round(float(w.end) + offset_s, 3),
                                  "word": ww, "prob": round(float(w.probability), 3)})
        return kept_here

    if use_chunks:
        active_sec = sum(iend - istart for istart, iend in islands)
        log(f"[stem-chunk] {len(islands)} active island(s) ({active_sec:.1f}s/{dur:.1f}s active, {deep_silence_sec:.1f}s <-55dB)")
        for istart, iend in islands:
            chunk = audio[int(istart * 16000):int(iend * 16000)]
            segments, info = model.transcribe(
                chunk, language=None, beam_size=5, vad_filter=False,
                word_timestamps=True, condition_on_previous_text=False,
                no_speech_threshold=0.8,
            )
            segs_list = list(segments)
            kept_here = _collect_segments(segs_list, istart)
            if kept_here > best_kept or (kept_here == best_kept and info.language_probability > best_prob):
                best_lang = info.language
                best_prob = float(info.language_probability)
                best_kept = kept_here
        log(f"[asr] chunked lang={best_lang} p={best_prob:.2f}, {total_segs} segments across {len(islands)} islands")
    else:
        segments, info = model.transcribe(
            audio, language=None, beam_size=5, vad_filter=False,
            word_timestamps=True, condition_on_previous_text=False,
        )
        segs_list = list(segments)   # generator -> list (transcription happens here)
        best_lang = info.language
        best_prob = float(info.language_probability)
        log(f"[asr] language={best_lang} p={best_prob:.2f}, {len(segs_list)} segments")
        _collect_segments(segs_list, 0.0)

    # Keep dominant script plus legitimate bilingual secondary scripts (Latin/CJK),
    # while still dropping stray single-line hallucinations in unrelated scripts.
    scr = [x for x in (_line_script(l["text"]) for l in lines) if x]
    if scr:
        counts = Counter(scr)
        dom = counts.most_common(1)[0][0]
        total = len(scr)
        keep_scripts = {dom}
        for sc in ("latin", "cjk"):
            if counts[sc] >= 2 and (sc == "latin" or counts[sc] >= 4 or (counts[sc] / total) >= 0.10):
                keep_scripts.add(sc)
        before = len(lines)
        lines = [l for l in lines if (_line_script(l["text"]) or dom) in keep_scripts]
        dropped += before - len(lines)

    lines = split_long_lines(lines, words)

    instrumental = len(lines) < min_lines
    corrected, reconciled = 0, False
    if not instrumental and reference != "off":
        if reference == "auto":
            ref = fetch_reference(artist, title)
        elif " - " in reference:
            ar, ti = reference.split(" - ", 1)
            ref = fetch_reference(ar, ti)
        else:
            ref = fetch_reference(artist, reference)
        lines, corrected = reconcile(lines, ref)
        reconciled = bool(ref)

    result = {
        "language": best_lang, "language_prob": round(float(best_prob), 3),
        "duration": round(dur, 2), "instrumental": instrumental,
        "lines": lines, "words": words, "transcript": "\n".join(transcript),
        "reconciled": reconciled, "corrected": corrected,
        "kept": len(lines), "dropped": dropped, "segments": total_segs,
        "source": "asr",
    }
    log(f"[asr] kept {len(lines)} lines, dropped {dropped} hallucination(s), "
        f"corrected {corrected}; instrumental={instrumental}")
    return result


def main():
    import os

    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", default=None)
    ap.add_argument("--serve", action="store_true", help="Stream JSONL jobs from stdin to stdout")
    ap.add_argument("--title", default="")
    ap.add_argument("--artist", default="")
    ap.add_argument("--reference", default="auto")     # auto | off | "Artist - Title" query
    ap.add_argument("--model", default="large-v3")
    ap.add_argument("--models-dir", default=None)
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--min-lines", type=int, default=4)  # fewer real lines -> instrumental
    ap.add_argument("--asr-only", action="store_true", help="skip online-synced shortcut and run Whisper ASR on the audio")
    ap.add_argument("--stem-chunk", choices=("auto", "on", "off"), default="auto",
                    help="chunk active audio islands on mostly-silent isolated vocal stems")
    a = ap.parse_args()

    if not a.serve and not a.audio:
        ap.error("Specify --audio or --serve")

    threads = a.threads or (os.cpu_count() or 8)
    loaded_model = None

    def _get_model(dur: float):
        nonlocal loaded_model
        if loaded_model is None:
            from faster_whisper import WhisperModel

            log(f"[audio] {dur:.1f}s decoded; loading {a.model} (int8/cpu, {threads} threads)")
            loaded_model = WhisperModel(
                a.model, device="cpu", compute_type="int8",
                download_root=a.models_dir, cpu_threads=threads,
            )
        return loaded_model

    real_stdout = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):  # keep C++/model chatter off real stdout
        if not a.serve:
            result = _process_job(
                a.audio, a.title, a.artist, a.reference,
                asr_only=a.asr_only, min_lines=a.min_lines, stem_chunk=a.stem_chunk,
                get_model=_get_model,
            )
            real_stdout.write(json.dumps(result, ensure_ascii=False))
            real_stdout.flush()
            return

        while True:
            raw = sys.stdin.readline()
            if not raw:
                break
            s = raw.strip()
            if not s:
                continue
            jid = None
            try:
                job = json.loads(s)
                jid = job.get("id")
                result = _process_job(
                    str(job["audio"]),
                    str(job.get("title") or ""),
                    str(job.get("artist") or ""),
                    str(job.get("reference") or "auto"),
                    asr_only=bool(job.get("asr_only", False)),
                    min_lines=int(job.get("min_lines", a.min_lines)),
                    stem_chunk=str(job.get("stem_chunk") or a.stem_chunk),
                    get_model=_get_model,
                )
            except Exception as ex:  # noqa: BLE001
                result = {"error": str(ex)}
            if jid is not None:
                result["id"] = jid
            real_stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
            real_stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log("FATAL:\n" + traceback.format_exc())
        sys.exit(1)

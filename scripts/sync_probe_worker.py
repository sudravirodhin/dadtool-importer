"""Isolated faster-whisper probe worker for zero-trust lyrics sync verification.

Runs inside ``lyrics_lab/.venv`` (stdlib + numpy + faster_whisper only) to sample
short vocal windows across an audio file and emit game-time word timestamps
(``game_time = file_time - start_off``) as single-line JSON or batch JSONL.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path

import numpy as np

for _s in (sys.stdin, sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def log(*args) -> None:
    print(*args, file=sys.stderr, flush=True)


def vocal_band_energy_1s(audio: np.ndarray, sr: int = 16000) -> np.ndarray:
    """Per-second peak-normalized 300-3400 Hz Parseval vocal-band energy (dBFS)."""
    n_sec = len(audio) // sr
    if n_sec <= 0:
        return np.zeros(0, dtype=np.float32)
    peak = float(np.max(np.abs(audio)))
    if peak < 1e-6:
        return np.full(n_sec, -120.0, dtype=np.float32)
    norm = audio[: n_sec * sr].reshape(n_sec, sr) / peak
    spec = np.fft.rfft(norm, axis=1)
    freqs = np.fft.rfftfreq(sr, d=1.0 / sr)
    mask = (freqs >= 300.0) & (freqs <= 3400.0)
    band_power = np.sum(np.abs(spec[:, mask]) ** 2, axis=1) * (2.0 / (sr * sr))
    return (10.0 * np.log10(band_power + 1e-12)).astype(np.float32)


def pick_windows(
    audio: np.ndarray,
    start_off: float = 0.0,
    end_off: float = 0.0,
    win_len: float = 26.0,
    sr: int = 16000,
) -> list[tuple[float, float]]:
    """Select up to 3 non-overlapping vocal windows spanning active playback."""
    dur = len(audio) / float(sr)
    eff_start = min(max(0.0, float(start_off)), max(0.0, dur - 5.0))
    eff_end = max(eff_start + 5.0, dur - max(0.0, float(end_off)))
    span = eff_end - eff_start
    if span <= win_len * 2.2:
        return [(round(eff_start, 2), round(eff_end, 2))]

    vdb = vocal_band_energy_1s(audio, sr=sr)
    anchors: list[tuple[float, float]] = []
    for frac in (0.04, 0.45, 0.76):
        t0 = eff_start + span * frac
        if frac < 0.1 and len(vdb) > int(eff_start) + 10:
            idx0 = int(eff_start)
            idx_lim = min(len(vdb) - 5, int(eff_start + span * 0.35))
            for k in range(idx0, idx_lim):
                if vdb[k] > -24.0:
                    t0 = float(k)
                    break
        t1 = min(eff_end, t0 + win_len)
        t0 = max(eff_start, t1 - win_len)
        if not anchors or t0 >= anchors[-1][1] - 2.0:
            anchors.append((round(t0, 2), round(t1, 2)))
    return anchors


def _transcribe_window(
    model,
    audio: np.ndarray,
    w0: float,
    w1: float,
    start_off: float,
    lang: str | None,
    sr: int = 16000,
) -> tuple[list[dict], str | None, float]:
    chunk = audio[int(w0 * sr) : int(w1 * sr)]
    if len(chunk) == 0:
        return [], None, 0.0
    peak = float(np.max(np.abs(chunk)))
    if 0.01 <= peak < 0.85:
        chunk = (chunk * (0.95 / peak)).astype(np.float32, copy=False)
    segs, info = model.transcribe(
        chunk,
        language=lang,
        beam_size=1,
        temperature=0.0,
        vad_filter=False,
        word_timestamps=True,
        condition_on_previous_text=False,
    )
    segs_list = list(segs)
    words: list[dict] = []
    for s in segs_list:
        for w in (s.words or []):
            ww = (w.word or "").strip()
            if ww:
                words.append({
                    "t": round(w0 + float(w.start) - start_off, 3),
                    "w": ww,
                    "p": round(float(w.probability), 3),
                })
    det_lang = getattr(info, "language", None)
    det_prob = float(getattr(info, "language_probability", 0.0) or 0.0)
    return words, det_lang, det_prob


def probe_audio(
    model,
    audio_path: str | Path,
    start_off: float = 0.0,
    end_off: float = 0.0,
    win_len: float = 26.0,
) -> dict:
    """Decode audio and extract 1-3 game-time word windows with fallback intro probe."""
    from faster_whisper.audio import decode_audio

    audio = decode_audio(str(audio_path), sampling_rate=16000)
    dur = len(audio) / 16000.0
    eff_start = min(max(0.0, float(start_off)), max(0.0, dur - 5.0))
    eff_end = max(eff_start + 5.0, dur - max(0.0, float(end_off)))
    span = eff_end - eff_start

    wins = pick_windows(audio, start_off=start_off, end_off=end_off, win_len=win_len)
    win_results: list[tuple[float, float, list[dict]]] = []
    lang: str | None = None

    for w0, w1 in wins:
        words, det_lang, det_prob = _transcribe_window(model, audio, w0, w1, start_off, lang)
        if lang is None and det_lang and det_prob >= 0.85 and len(words) >= 8:
            lang = det_lang
        win_results.append((w0, w1, words))

    # Fallback early-mid probe if window 0 had < 6 words (long instrumental intro)
    if win_results and len(win_results[0][2]) < 6 and span > win_len * 2.5 and len(wins) >= 2:
        fb0 = max(win_results[0][1], eff_start + span * 0.22)
        fb1 = min(wins[1][0] - 1.0, fb0 + win_len)
        fb0 = max(eff_start, min(fb0, fb1 - win_len))
        if (fb1 - fb0) >= 8.0 and fb0 >= win_results[0][1] - 1.0:
            fb_words, det_lang, det_prob = _transcribe_window(model, audio, fb0, fb1, start_off, lang)
            if lang is None and det_lang and det_prob >= 0.85 and len(fb_words) >= 8:
                lang = det_lang
            win_results.append((round(fb0, 2), round(fb1, 2), fb_words))
            win_results.sort(key=lambda item: item[0])

    return {
        "duration": round(dur, 2),
        "start_off": float(start_off),
        "end_off": float(end_off),
        "lang": lang,
        "windows": [
            {
                "w0": round(w0 - start_off, 2),
                "w1": round(w1 - start_off, 2),
                "words": words,
            }
            for w0, w1, words in win_results
        ],
    }


def _load_model(model_name: str, models_dir: str | None, threads: int):
    from faster_whisper import WhisperModel

    try:
        return WhisperModel(
            model_name,
            device="cpu",
            compute_type="int8",
            download_root=models_dir,
            cpu_threads=threads,
            local_files_only=True,
        )
    except Exception:
        return WhisperModel(
            model_name,
            device="cpu",
            compute_type="int8",
            download_root=models_dir,
            cpu_threads=threads,
            local_files_only=False,
        )


def main() -> None:
    ap = argparse.ArgumentParser(description="Whisper probe worker for lyrics sync verification.")
    ap.add_argument("--audio", help="Single audio file path")
    ap.add_argument("--start-offset", type=float, default=0.0)
    ap.add_argument("--end-offset", type=float, default=0.0)
    ap.add_argument("--batch", help="JSONL file of jobs, or '-' for stdin")
    ap.add_argument("--serve", action="store_true", help="Stream JSONL probe jobs from stdin to stdout")
    ap.add_argument("--model", default="small")
    ap.add_argument("--models-dir", default=None)
    ap.add_argument("--threads", type=int, default=0)
    args = ap.parse_args()

    if not args.audio and not args.batch and not args.serve:
        ap.error("Specify --audio, --batch, or --serve")

    threads = args.threads or min(12, max(4, (os.cpu_count() or 8) // 2))
    real_stdout = sys.stdout
    model = None

    def _get_model():
        nonlocal model
        if model is None:
            model = _load_model(args.model, args.models_dir, threads)
        return model

    if args.audio:
        with contextlib.redirect_stdout(sys.stderr):
            res = probe_audio(
                _get_model(),
                args.audio,
                start_off=args.start_offset,
                end_off=args.end_offset,
            )
        real_stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
        real_stdout.flush()
        return

    def _iter_stdin():
        while True:
            raw = sys.stdin.readline()
            if not raw:
                break
            yield raw

    lines_iter = (
        _iter_stdin()
        if (args.serve or args.batch == "-")
        else Path(args.batch).read_text(encoding="utf-8-sig").splitlines()
    )
    with contextlib.redirect_stdout(sys.stderr):
        for raw in lines_iter:
            raw = raw.strip()
            if not raw:
                continue
            jid = None
            try:
                job = json.loads(raw)
                jid = job.get("id")
                res = probe_audio(
                    _get_model(),
                    job["audio"],
                    start_off=float(job.get("start_off") or 0.0),
                    end_off=float(job.get("end_off") or 0.0),
                )
                out_obj = {"id": jid, **res} if jid is not None else res
            except Exception as ex:  # noqa: BLE001
                out_obj = {"id": jid, "error": str(ex)} if jid is not None else {"error": str(ex)}
            real_stdout.write(json.dumps(out_obj, ensure_ascii=False) + "\n")
            real_stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log("FATAL:\n" + traceback.format_exc())
        sys.exit(1)

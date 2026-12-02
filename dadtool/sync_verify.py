"""Zero-trust audio-verified lyrics synchronization against live Whisper word probes.

Verifies any `.lrc` (cached or freshly fetched) directly against 1-3 short
faster-whisper ``small`` word-timestamp probes in game-time coordinates
(``game_time = file_time - startSongOffset``), distinguishing:
  - ``OK``           uniform alignment within ``SYNC_OK_MAX_SHIFT`` (0.65s)
  - ``SHIFTED``      consistent constant offset shift across active windows
  - ``DRIFT``        structural edit/cut mismatch, speed change, or corrupt clamped LRC
  - ``WRONG_SONG``   intelligible vocals present in >=2 windows, <2 LRC line matches
  - ``UNVERIFIABLE`` insufficient intelligible speech to trust/reject
"""

from __future__ import annotations

import contextvars
import difflib
import functools
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable

from . import lyrics, paths, worker

SYNC_OK_MAX_SHIFT = 0.65
MAX_LINEAR_DRIFT = 1.50
MAX_CLUSTER_MAD = 0.80
DISSENT_WINDOW_DRIFT = 2.00
CLUSTER_RADIUS = 1.50

PROBE_WORKER = paths.REPO_ROOT / "scripts" / "sync_probe_worker.py"
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]")
_PROBE_SESSION: contextvars.ContextVar[worker.JsonlWorkerSession | None] = contextvars.ContextVar(
    "dadtool_probe_session", default=None,
)


@functools.lru_cache(maxsize=4096)
def _norm_words_cached(text: str) -> tuple[str, ...]:
    if not text:
        return ()
    t = text if text.isascii() else lyrics.transliterate_line(text)
    return tuple(_NON_ALNUM_RE.sub(" ", t.lower()).split())


def norm_words(text: str) -> list[str]:
    """Transliterate and normalize text into lowercase ASCII alphanumeric tokens."""
    return list(_norm_words_cached(text or ""))


def _probe_worker_env(model: str, threads: int | None) -> tuple[str, int]:
    py = lyrics._lrcgen_python()
    if not py or not PROBE_WORKER.exists():
        raise RuntimeError(
            "sync probe unavailable: set 'lrcgen_python' in dad_config.json "
            "and ensure scripts/sync_probe_worker.py exists"
        )
    eff_threads = threads or int(
        lyrics._cfg().get("lyrics_threads") or min(12, max(4, (os.cpu_count() or 8) // 2))
    )
    return py, eff_threads


def probe_session(*, timeout: int = 1800):
    """Context manager reusing one persistent ``sync_probe_worker.py --serve`` process."""
    return worker.active_session(_PROBE_SESSION, name="sync_probe", default_timeout=timeout)


def probe_tracks(
    jobs: list[dict],
    *,
    model: str = "small",
    threads: int | None = None,
    on_progress: Callable[[int, int, dict], None] | None = None,
    timeout: int = 1800,
) -> dict[str, dict]:
    """Run batch zero-trust audio probes once using a shared worker process."""
    if not jobs:
        return {}
    py, threads = _probe_worker_env(model, threads)

    with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", encoding="utf-8", delete=False) as tf:
        tmp_path = Path(tf.name)
        for job in jobs:
            tf.write(json.dumps(job, ensure_ascii=False) + "\n")

    results: dict[str, dict] = {}
    stderr_lines: list[str] = []
    try:
        creationflags = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) if sys.platform == "win32" else 0
        cmd = [
            py,
            str(PROBE_WORKER),
            "--batch",
            str(tmp_path),
            "--model",
            model,
            "--models-dir",
            str(lyrics.MODELS_DIR),
            "--threads",
            str(threads),
        ]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_lines.append(line.rstrip())
                if len(stderr_lines) > 40:
                    del stderr_lines[0]

        err_thread = threading.Thread(target=_drain_stderr, daemon=True)
        err_thread.start()

        assert proc.stdout is not None
        for raw in proc.stdout:
            s = raw.strip()
            if not s:
                continue
            obj = json.loads(s)
            results[str(obj["id"])] = obj
            if on_progress is not None:
                on_progress(len(results), len(jobs), obj)

        rc = proc.wait(timeout=timeout)
        err_thread.join(timeout=5.0)
        if rc != 0 and len(results) < len(jobs):
            tail = "\n".join(stderr_lines[-10:])
            raise RuntimeError(f"sync probe worker failed (rc={rc}): {tail[-400:]}")
    finally:
        try:
            tmp_path.unlink()
        except OSError:
            pass
    return results


def probe_one(audio: Path, start_off: float = 0.0, end_off: float = 0.0, *, model: str = "small") -> dict:
    """Probe a single audio file and return its game-time word windows."""
    sess = _PROBE_SESSION.get()
    if sess is not None:
        py, threads = _probe_worker_env(model, None)
        cmd = [
            py,
            str(PROBE_WORKER),
            "--serve",
            "--model",
            model,
            "--models-dir",
            str(lyrics.MODELS_DIR),
            "--threads",
            str(threads),
        ]
        out = sess.request(
            cmd,
            {"id": "one", "audio": str(audio), "start_off": float(start_off), "end_off": float(end_off)},
        )
        if out.get("error"):
            raise RuntimeError(f"sync probe failed: {out['error']}")
        return out

    res = probe_tracks(
        [{"id": "one", "audio": str(audio), "start_off": float(start_off), "end_off": float(end_off)}],
        model=model,
    )
    out = res.get("one") or {}
    if out.get("error"):
        raise RuntimeError(f"sync probe failed: {out['error']}")
    return out


def _prep_lrc_lines(
    lrc_lines: list[dict],
    *,
    skip_zeros: bool,
) -> list[tuple[int, float, str, tuple[str, ...], frozenset[str], str]]:
    prepped: list[tuple[int, float, str, tuple[str, ...], frozenset[str], str]] = []
    for li, ln in enumerate(lrc_lines):
        lt = float(ln["t"])
        if skip_zeros and lt <= 0.01:
            continue
        raw_text = ln.get("text") or ""
        ltoks = _norm_words_cached(raw_text)
        if len(ltoks) < 2:
            continue
        l_str = " ".join(ltoks)
        if len(l_str) < 6:
            continue
        prepped.append((li, lt, raw_text, ltoks, frozenset(ltoks), l_str))
    return prepped


def _match_window(
    wi: int,
    win_words: list[dict],
    lrc_lines: list[dict],
    *,
    skip_zeros: bool,
    max_shift: float = 45.0,
    _prepped: list[tuple[int, float, str, tuple[str, ...], frozenset[str], str]] | None = None,
) -> tuple[int, list[tuple]]:
    """Match LRC lines against one probe window's normalized word stream."""
    conf_words = 0
    w_toks: list[tuple[float, str, float]] = []
    for w in win_words:
        toks = _norm_words_cached(w.get("w") or "")
        if not toks:
            continue
        if float(w.get("p", 0.0)) >= 0.50:
            conf_words += 1
        wt = float(w["t"])
        prob = float(w.get("p", 0.5))
        for tok in toks:
            w_toks.append((wt, tok, prob))
    if len(w_toks) < 3:
        return conf_words, []

    win_t0 = w_toks[0][0]
    win_t1 = w_toks[-1][0]
    w_strs = [x[1] for x in w_toks]
    n_w = len(w_strs)
    pref_len = [0] * (n_w + 1)
    for idx, ws in enumerate(w_strs):
        pref_len[idx + 1] = pref_len[idx] + len(ws)

    prepped = _prepped if _prepped is not None else _prep_lrc_lines(lrc_lines, skip_zeros=skip_zeros)
    head_cache: dict[tuple[str, str], float] = {}

    votes: list[tuple] = []
    for li, lt, raw_text, ltoks, ltok_set, l_str in prepped:
        if lt < (win_t0 - max_shift) or lt > (win_t1 + max_shift):
            continue
        n = len(ltoks)
        l_str_len = len(l_str)
        max_len_diff = max(8, 0.55 * l_str_len)
        ltok0 = ltoks[0]

        li_hits: list[tuple[float, float, str]] = []
        for i in range(n_w - 1):
            w_i = w_strs[i]
            if not any(w in ltok_set for w in w_strs[i : min(n_w, i + n + 1)]):
                h_key = (ltok0, w_i)
                h_sim = head_cache.get(h_key)
                if h_sim is None:
                    h_sim = difflib.SequenceMatcher(None, ltok0, w_i).ratio()
                    head_cache[h_key] = h_sim
                if h_sim < 0.55:
                    continue

            best_here = None
            t_i = w_toks[i][0]
            for span_len in (n, n - 1, n + 1, n - 2, n + 2):
                if span_len < 2 or i + span_len > n_w:
                    continue
                if (w_toks[i + span_len - 1][0] - t_i) > 14.0:
                    continue
                sub_len = pref_len[i + span_len] - pref_len[i] + span_len - 1
                if abs(sub_len - l_str_len) > max_len_diff:
                    continue
                sub_str = " ".join(w_strs[i : i + span_len])
                ratio = difflib.SequenceMatcher(None, l_str, sub_str).ratio()
                if ratio >= 0.58:
                    h_key = (ltok0, w_i)
                    head_sim = head_cache.get(h_key)
                    if head_sim is None:
                        head_sim = difflib.SequenceMatcher(None, ltok0, w_i).ratio()
                        head_cache[h_key] = head_sim
                    score = ratio * 0.8 + head_sim * 0.2
                    if best_here is None or score > best_here[0]:
                        best_here = (score, t_i, sub_str)
            if best_here is not None:
                li_hits.append(best_here)

        # Keep up to 3 non-overlapping matches per line in this window so repeated choruses align cleanly
        li_hits.sort(key=lambda item: -item[0])
        kept_hits: list[tuple[float, float, str]] = []
        for hit in li_hits:
            if all(abs(hit[1] - prev[1]) >= 2.0 for prev in kept_hits):
                kept_hits.append(hit)
                if len(kept_hits) >= 3:
                    break
        for score, act_t, sub_str in kept_hits:
            votes.append((wi, round(act_t - lt, 2), round(score, 3), li, lt, act_t, raw_text, sub_str))

    return conf_words, votes


def _dedup_1to1(votes: list[tuple], center_dt: float | None = None) -> list[tuple]:
    """Enforce strict 1-to-1 matching between LRC indices and probe vocal occurrences."""
    ordered = sorted(
        votes,
        key=lambda v: (
            -v[2],
            abs(v[1] - center_dt) if center_dt is not None else 0.0,
            v[3],
        ),
    )
    used_li: set[int] = set()
    used_act_by_win: dict[int, list[float]] = {}
    out: list[tuple] = []
    for v in ordered:
        wi, _dt, _score, li, _lt, act_t, *_ = v
        if li in used_li:
            continue
        prev_acts = used_act_by_win.get(wi, [])
        if any(abs(act_t - pa) < 1.0 for pa in prev_acts):
            continue
        used_li.add(li)
        used_act_by_win.setdefault(wi, []).append(act_t)
        out.append(v)
    return out


def evaluate_sync(
    probe: dict,
    lrc_lines: list[dict],
    *,
    max_shift: float = 45.0,
    min_shift: float = SYNC_OK_MAX_SHIFT,
    raw_candidate: bool = False,
) -> dict:
    """Evaluate how accurately ``lrc_lines`` align with ``probe`` vocal word times."""
    clamped_zeros = sum(1 for ln in lrc_lines if float(ln["t"]) <= 0.01)
    if raw_candidate and clamped_zeros >= 3:
        return {
            "verdict": "DRIFT",
            "shift_s": 0.0,
            "mad_s": 0.0,
            "drift_s": 0.0,
            "matched": 0,
            "windows_hit": [],
            "conf_words": [],
            "clamped_zeros": clamped_zeros,
            "reason": f"corrupt raw candidate ({clamped_zeros} lines clamped at 00:00.00)",
        }

    skip_zeros = clamped_zeros >= 2
    prepped_lines = _prep_lrc_lines(lrc_lines, skip_zeros=skip_zeros)
    windows = probe.get("windows") or []
    all_votes: list[tuple] = []
    per_win_votes: dict[int, list[tuple]] = {}
    conf_words_per_win: list[int] = []

    for wi, wd in enumerate(windows):
        cw, vs = _match_window(
            wi,
            wd.get("words") or [],
            lrc_lines,
            skip_zeros=skip_zeros,
            max_shift=max_shift,
            _prepped=prepped_lines,
        )
        conf_words_per_win.append(cw)
        per_win_votes[wi] = vs
        all_votes.extend(vs)

    best_cluster: list[tuple] = []
    best_weight = 0.0
    for v in all_votes:
        d0 = v[1]
        in_rad = [u for u in all_votes if abs(u[1] - d0) <= CLUSTER_RADIUS]
        cl = _dedup_1to1(in_rad, center_dt=d0)
        w_sum = sum(x[2] for x in cl)
        if w_sum > best_weight or (w_sum == best_weight and len(cl) > len(best_cluster)):
            best_weight = w_sum
            best_cluster = cl

    total_cw = sum(conf_words_per_win)
    active_wins = sum(1 for c in conf_words_per_win if c >= 6)

    if len(best_cluster) < 2:
        verdict = "WRONG_SONG" if (total_cw >= 15 and active_wins >= 2) else "UNVERIFIABLE"
        return {
            "verdict": verdict,
            "shift_s": 0.0,
            "mad_s": 0.0,
            "drift_s": 0.0,
            "matched": len(best_cluster),
            "windows_hit": sorted({x[0] for x in best_cluster}),
            "conf_words": conf_words_per_win,
            "clamped_zeros": clamped_zeros,
            "reason": f"{len(best_cluster)} consensus match(es); conf_words={conf_words_per_win}",
        }

    deltas = [x[1] for x in best_cluster]
    med_dt = float(statistics.median(deltas))
    mad = float(statistics.median([abs(d - med_dt) for d in deltas]))
    wins_hit = sorted({x[0] for x in best_cluster})
    per_win_med = {
        wi: round(float(statistics.median([x[1] for x in best_cluster if x[0] == wi])), 2)
        for wi in wins_hit
    }
    drift = (max(per_win_med.values()) - min(per_win_med.values())) if len(per_win_med) >= 2 else 0.0

    # Check unconfirmed active windows for a rival shift cluster (structural edit/cut mismatch)
    dissenting_wins: list[tuple[int, float, int]] = []
    for wi, vs in per_win_votes.items():
        if wi in wins_hit or conf_words_per_win[wi] < 8 or len(vs) < 2:
            continue
        best_wi: list[tuple] = []
        best_wi_w = 0.0
        for v in vs:
            d0 = v[1]
            cl = _dedup_1to1([u for u in vs if abs(u[1] - d0) <= CLUSTER_RADIUS], center_dt=d0)
            w_sum = sum(x[2] for x in cl)
            if w_sum > best_wi_w:
                best_wi_w = w_sum
                best_wi = cl
        if len(best_wi) >= 2:
            dt_wi = round(float(statistics.median([x[1] for x in best_wi])), 2)
            if abs(dt_wi - med_dt) > DISSENT_WINDOW_DRIFT:
                dissenting_wins.append((wi, dt_wi, len(best_wi)))

    max_sim = max(x[2] for x in best_cluster)
    if dissenting_wins or drift > MAX_LINEAR_DRIFT or (len(best_cluster) >= 4 and mad > MAX_CLUSTER_MAD):
        verdict = "DRIFT"
        reason = (
            f"drift={drift:.2f}s mad={mad:.2f}s dissenting={dissenting_wins} per_win={per_win_med}"
        )
    elif len(best_cluster) < 3 and max_sim < 0.78:
        verdict = "UNVERIFIABLE"
        reason = f"weak match (n={len(best_cluster)}, max_sim={max_sim:.2f})"
    elif len(wins_hit) < 2 and active_wins >= 2 and len(best_cluster) < 4:
        verdict = "UNVERIFIABLE"
        reason = f"single-window thin match (n={len(best_cluster)}, win={wins_hit}, active_wins={active_wins})"
    elif abs(med_dt) <= min_shift and clamped_zeros < 2:
        verdict = "OK"
        reason = f"shift={med_dt:+.2f}s n={len(best_cluster)} wins={wins_hit}"
    else:
        verdict = "SHIFTED"
        reason = f"shift={med_dt:+.2f}s n={len(best_cluster)} wins={wins_hit} per_win={per_win_med}"

    return {
        "verdict": verdict,
        "shift_s": round(med_dt, 2),
        "mad_s": round(mad, 2),
        "drift_s": round(drift, 2),
        "matched": len(best_cluster),
        "windows_hit": wins_hit,
        "per_win_med": per_win_med,
        "dissenting_wins": dissenting_wins,
        "conf_words": conf_words_per_win,
        "clamped_zeros": clamped_zeros,
        "reason": reason,
    }


def shift_lrc_lines(lines: list[dict], delta_s: float) -> list[dict]:
    """Return a shifted copy of parsed LRC lines clamped at >= 0.00s."""
    return [
        {**ln, "t": max(0.0, round(float(ln["t"]) + float(delta_s), 2))}
        for ln in lines
    ]

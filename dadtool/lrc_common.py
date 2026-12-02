"""Stdlib-only shared LRClib client and LRC parsing/formatting helpers.

Kept strictly zero-dependency so both ``dadtool`` and isolated workers
(e.g. ``scripts/lrcgen_worker.py`` inside ``lyrics_lab/.venv``) can share one
implementation.
"""
from __future__ import annotations

import http.client
import json
import re
import threading
import urllib.parse
from pathlib import Path
from typing import Iterator

LRCLIB_URL = "https://lrclib.net"
USER_AGENT = "dadtool-lyrics/1.0 (+https://lrclib.net)"
DURATION_TOLERANCE_S = 8

_HTTP_LOCAL = threading.local()
_VER_TOKEN_RE = re.compile(r"[\(\[]([^)\]]+)[\)\]]")


def _strip_title_tail(title: str) -> str:
    """Strip '/', 'feat.' tails, and video-junk tags while preserving version tags like '(01.23)'."""
    t = re.sub(r"\s*[/／]\s*.*$", "", title)
    t = re.sub(r"\s*(feat\.|ft\.|featuring)\s.*$", "", t, flags=re.I)
    t = re.sub(
        r"\s*[\(\[](?=[^)\]]*\b(?:official|lyrics?|mv|hd|4k|visuali[sz]er|audio|video)\b)[^)\]]*[\)\]]",
        "", t, flags=re.I,
    )
    return t.strip() or title.strip()


def clean_title(title: str) -> str:
    """Strip '/', parenthetical/bracketed suffixes, and featured-artist tails for search."""
    t = re.sub(r"\s*[/／]\s*.*$", "", title)
    t = re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", t)
    t = re.sub(r"\s*(feat\.|ft\.|featuring)\s.*$", "", t, flags=re.I)
    return t.strip() or title.strip()


def format_ts(t: float) -> str:
    """Format seconds as LRC ``MM:SS.xx`` timestamp."""
    if not t or t < 0:
        t = 0.0
    m = int(t // 60)
    return f"{m:02d}:{t - m * 60:05.2f}"


def _close_http_conn() -> None:
    conn = getattr(_HTTP_LOCAL, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    _HTTP_LOCAL.conn = None
    _HTTP_LOCAL.target = None


def _get_http_conn(scheme: str, netloc: str, timeout: int) -> http.client.HTTPConnection:
    target = (scheme, netloc)
    conn = getattr(_HTTP_LOCAL, "conn", None)
    if conn is None or getattr(_HTTP_LOCAL, "target", None) != target:
        _close_http_conn()
        parsed = urllib.parse.urlsplit(f"{scheme}://{netloc}")
        host = parsed.hostname or netloc
        port = parsed.port
        if scheme == "http":
            conn = http.client.HTTPConnection(host, port=port, timeout=timeout)
        else:
            conn = http.client.HTTPSConnection(host, port=port, timeout=timeout)
        _HTTP_LOCAL.conn = conn
        _HTTP_LOCAL.target = target
    else:
        conn.timeout = timeout
        if conn.sock is not None:
            try:
                conn.sock.settimeout(timeout)
            except OSError:
                _close_http_conn()
                return _get_http_conn(scheme, netloc, timeout)
    return conn


def lrclib_get(path: str, params: dict, *, timeout: int = 20, log_fn=None) -> tuple[int, dict | list | None]:
    """Perform a pooled Keep-Alive GET JSON request against LRClib."""
    base = urllib.parse.urlsplit(LRCLIB_URL)
    scheme = base.scheme or "https"
    netloc = base.netloc or "lrclib.net"
    base_path = base.path.rstrip("/")
    req_path = f"{base_path}{path}?{urllib.parse.urlencode(params)}"
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Connection": "keep-alive",
    }

    for attempt in range(2):
        conn = _get_http_conn(scheme, netloc, timeout)
        try:
            conn.request("GET", req_path, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            status = resp.status
            conn_hdr = (resp.getheader("Connection") or "").lower()
            if resp.will_close or conn_hdr == "close":
                _close_http_conn()
            if status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                if loc:
                    r_url = urllib.parse.urlsplit(urllib.parse.urljoin(LRCLIB_URL, loc))
                    r_conn = _get_http_conn(r_url.scheme or scheme, r_url.netloc or netloc, timeout)
                    r_path = r_url.path + (f"?{r_url.query}" if r_url.query else "")
                    r_conn.request("GET", r_path, headers=headers)
                    r_resp = r_conn.getresponse()
                    body = r_resp.read()
                    status = r_resp.status
            if status == 200:
                return 200, json.loads(body.decode("utf-8"))
            return status, None
        except (http.client.HTTPException, OSError) as e:
            _close_http_conn()
            if attempt == 0:
                continue
            if log_fn:
                log_fn(f"[lrclib] request failed: {e}")
            return 0, None
        except Exception as e:  # noqa: BLE001  (JSON parse or unexpected error)
            _close_http_conn()
            if log_fn:
                log_fn(f"[lrclib] request failed: {e}")
            return 0, None
    return 0, None


def _title_search_plan(title: str) -> tuple[list[str], list[str]]:
    """Build ordered deduplicated title variants and lowercase version tokens."""
    stripped = _strip_title_tail(title) if title else ""
    ver_tokens = [m.strip().lower() for m in _VER_TOKEN_RE.findall(stripped) if m.strip()]
    cands: list[str] = []
    for c in (title.strip(), stripped, clean_title(title) if title else ""):
        if c and c not in cands:
            cands.append(c)
    return cands, ver_tokens


def _ver_mismatch(ver_tokens: list[str], track_name: str) -> int:
    if not ver_tokens:
        return 0
    tn = (track_name or "").lower()
    return sum(1 for tok in ver_tokens if tok not in tn)


def lrc_candidate_signature(raw_lrc: str, *, min_lines: int = 4) -> tuple | None:
    """Return a compact deduplication key for a synced LRC, or None if under ``min_lines``."""
    lns = parse_lrc_lines(raw_lrc)
    if len(lns) < min_lines:
        return None
    return (len(lns), round(lns[0]["t"], 1), lns[0]["text"].lower()[:24], round(lns[-1]["t"], 1))


def fetch_lrclib(artist: str, title: str, duration: float = 0.0, *, timeout: int = 20,
                 log_fn=None, return_meta: bool = False) -> str | None | tuple[str | None, float]:
    """Synced LRC text from LRClib, matched on artist/title/version/duration."""
    def _ret(lrc: str | None, dur_val: float = 0.0):
        return (lrc, dur_val) if return_meta else lrc

    cands, ver_tokens = _title_search_plan(title)
    if not cands:
        return _ret(None, 0.0)

    for cand in cands:
        if artist:
            params: dict[str, str | int] = {"artist_name": artist, "track_name": cand}
            if duration > 0:
                params["duration"] = int(duration)
            st, data = lrclib_get("/api/get", params, timeout=timeout, log_fn=log_fn)
            if st == 200 and isinstance(data, dict) and data.get("syncedLyrics"):
                if _ver_mismatch(ver_tokens, data.get("trackName") or "") == 0:
                    cdur = float(data.get("duration") or 0.0)
                    if log_fn:
                        log_fn(f"[lrclib] exact match found ({cand!r}, duration={cdur:.1f}s)")
                    return _ret(data["syncedLyrics"], cdur)

        q: dict[str, str] = {"track_name": cand}
        if artist:
            q["artist_name"] = artist
        st, results = lrclib_get("/api/search", q, timeout=timeout, log_fn=log_fn)
        if st == 200 and isinstance(results, list):
            eligible = []
            for c in results:
                if not c.get("syncedLyrics"):
                    continue
                cdur = float(c.get("duration") or 0.0)
                diff = abs(cdur - duration) if duration else 0.0
                if not duration or diff <= DURATION_TOLERANCE_S:
                    eligible.append((_ver_mismatch(ver_tokens, c.get("trackName") or ""), diff, c, cdur))
            if eligible:
                eligible.sort(key=lambda item: (item[0], item[1]))
                _mm, best_diff, best, best_dur = eligible[0]
                if log_fn:
                    log_fn(f"[lrclib] search match found ({best.get('trackName')!r}, diff={best_diff:.1f}s, dur={best_dur:.1f}s)")
                return _ret(best["syncedLyrics"], best_dur)
    return _ret(None, 0.0)


def iter_lrclib_candidates(
    artist: str,
    title: str,
    duration: float = 0.0,
    *,
    timeout: int = 20,
    log_fn=None,
    max_candidates: int = 5,
) -> Iterator[tuple[str, float, str]]:
    """Staged generator yielding unique synced LRC candidates ``(text, dur, track)``.

    Yields ``/api/get`` exact hits immediately before issuing ``/api/search`` or
    secondary title variants so callers verifying sync can short-circuit on match.
    """
    cands, ver_tokens = _title_search_plan(title)
    if not cands or max_candidates <= 0:
        return

    seen_sigs: set[tuple] = set()
    yielded = 0

    def _score_candidate(raw_lrc: str, cdur: float, track_name: str, force_bucket: int | None = None):
        sig = lrc_candidate_signature(raw_lrc)
        if sig is None or sig in seen_sigs:
            return None
        diff = abs(cdur - duration) if (duration and cdur) else 0.0
        if duration and cdur and diff > 30.0:
            return None
        bucket = force_bucket if force_bucket is not None else (0 if (not duration or not cdur or diff <= DURATION_TOLERANCE_S) else 1)
        seen_sigs.add(sig)
        return ((bucket, _ver_mismatch(ver_tokens, track_name), diff), raw_lrc, float(cdur or 0.0), track_name)

    for cand in cands:
        if artist:
            params: dict[str, str | int] = {"artist_name": artist, "track_name": cand}
            if duration > 0:
                params["duration"] = int(duration)
            st, data = lrclib_get("/api/get", params, timeout=timeout, log_fn=log_fn)
            if st == 200 and isinstance(data, dict) and data.get("syncedLyrics"):
                cdur = float(data.get("duration") or 0.0)
                tname = data.get("trackName") or cand
                item = _score_candidate(data["syncedLyrics"], cdur, tname, force_bucket=0)
                if item is not None:
                    yield (item[1], item[2], item[3])
                    yielded += 1
                    if yielded >= max_candidates:
                        return

        q: dict[str, str] = {"track_name": cand}
        if artist:
            q["artist_name"] = artist
        st, results = lrclib_get("/api/search", q, timeout=timeout, log_fn=log_fn)
        if st == 200 and isinstance(results, list):
            batch: list[tuple[tuple[int, int, float], str, float, str]] = []
            for c in results:
                if not c.get("syncedLyrics"):
                    continue
                cdur = float(c.get("duration") or 0.0)
                tname = c.get("trackName") or ""
                item = _score_candidate(c["syncedLyrics"], cdur, tname)
                if item is not None:
                    batch.append(item)
            batch.sort(key=lambda it: it[0])
            for _key, raw_lrc, cdur, tname in batch:
                yield (raw_lrc, cdur, tname)
                yielded += 1
                if yielded >= max_candidates:
                    return


def fetch_lrclib_candidates(
    artist: str,
    title: str,
    duration: float = 0.0,
    *,
    timeout: int = 20,
    log_fn=None,
    max_candidates: int = 5,
) -> list[tuple[str, float, str]]:
    """Return up to ``max_candidates`` unique synced LRC candidates ``(text, dur, track)``."""
    return list(
        iter_lrclib_candidates(
            artist,
            title,
            duration,
            timeout=timeout,
            log_fn=log_fn,
            max_candidates=max_candidates,
        )
    )


def parse_lrc_lines(text: str) -> list[dict]:
    """Parse timed ``[mm:ss.xx]`` LRC lines (stripping inline word stamps), sorted by time."""
    lines: list[dict] = []
    if not text:
        return lines
    for ln in text.splitlines():
        m = re.match(r"\s*((?:\[\d{1,2}:\d{2}(?:\.\d{1,3})?\])+)(.*)", ln)
        if not m:
            continue
        txt = re.sub(r"<\d{1,2}:\d{2}(?:\.\d{1,3})?>", "", m.group(2)).strip()
        if not txt:
            continue
        for mm, ss in re.findall(r"\[(\d{1,2}):(\d{2}(?:\.\d{1,3})?)\]", m.group(1)):
            lines.append({"t": round(int(mm) * 60 + float(ss), 2), "text": txt})
    lines.sort(key=lambda x: x["t"])
    return lines


def read_lrc_tags(source: str | Path) -> tuple[str | None, str | None]:
    """Extract ``(ti, ar)`` metadata tags from an LRC file path or raw text."""
    if isinstance(source, Path):
        try:
            text = source.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None, None
    else:
        text = source
    ti = ar = None
    for line in text.splitlines()[:15]:
        if ti is None:
            m = re.match(r"\s*\[ti:(.*)\]\s*$", line, re.I)
            if m:
                ti = m.group(1).strip()
        if ar is None:
            m = re.match(r"\s*\[ar:(.*)\]\s*$", line, re.I)
            if m:
                ar = m.group(1).strip()
        if ti is not None and ar is not None:
            break
    return ti, ar


def write_no_bom(path: str | Path, text: str) -> None:
    """Write UTF-8 text with LF endings and NO BOM (BOM breaks ``[ti:]`` in LRC)."""
    Path(path).write_text(text, encoding="utf-8", newline="\n")


_MUSIC_RE = re.compile(r"[\U0001F3B5\U0001F3B6\U0001F3BC♪♫♬♩]")
_SENT_END_RE = re.compile(r"[.!?。！？]+[\"')\]”’]*$")
_ABBREV_RE = re.compile(r"^(?:mr|mrs|ms|dr|st|jr|sr|vs|etc|no)\.$", re.I)
_NO_CAP_PREV = {
    "a", "an", "the", "in", "on", "at", "to", "of", "for", "from", "with", "by",
    "as", "into", "about", "over", "under", "like", "my", "your", "his", "her",
    "our", "their", "this", "that", "these", "those", "los", "las", "san", "el",
    "la", "new", "big", "old", "little", "mr", "mrs", "ms", "dr", "st", "kung",
}
_CONJ_WORDS = {
    "and", "but", "or", "so", "then", "when", "while", "if", "til", "till",
    "until", "because", "cause", "'cause", "that", "where", "before", "after",
    "yet", "nor",
}
_CLAUSE_STARTERS = {
    "and", "but", "or", "so", "when", "where", "while", "if", "till", "until",
    "because", "cause", "we", "you", "they", "he", "she", "it", "my", "your",
    "our", "their", "no", "not", "never", "just", "now", "let", "let's", "tell",
    "stay", "come", "move", "take", "give", "keep", "make", "watch", "look",
    "feel", "know", "said", "say", "every", "all", "this", "that", "these",
    "those", "there", "here", "what", "who", "why", "how", "yeah", "oh", "yo",
    "hey", "ay", "te", "me", "se", "la", "el", "los", "las", "que", "y", "con",
    "dame", "dale", "consumed", "sacrificing", "authority", "black", "chopper",
}


def _is_cjk_char(ch: str) -> bool:
    o = ord(ch)
    return 0x3040 <= o <= 0x30FF or 0x3400 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF


def _vis_len(s: str) -> int:
    n = 0
    for ch in s:
        o = ord(ch)
        if (
            0x1100 <= o <= 0x11FF
            or 0x2E80 <= o <= 0x9FFF
            or 0xAC00 <= o <= 0xD7AF
            or 0xF900 <= o <= 0xFAFF
            or 0xFF00 <= o <= 0xFFEF
        ):
            n += 2
        else:
            n += 1
    return n


def _strip_ws_music(s: str) -> str:
    return re.sub(r"\s+", "", _MUSIC_RE.sub("", s))


def _align_line_words(
    text: str,
    line_t: float,
    words: list[dict],
    start_cursor: int = 0,
) -> tuple[list[tuple[dict, int, int]] | None, int]:
    """Map line text onto a contiguous slice of word timestamps with original char spans."""
    if not words or not text:
        return None, start_cursor
    orig_pos: list[int] = []
    compact_chars: list[str] = []
    for idx, ch in enumerate(text):
        if ch.isspace() or _MUSIC_RE.match(ch):
            continue
        compact_chars.append(ch.lower())
        orig_pos.append(idx)
    target = "".join(compact_chars)
    if not target:
        return None, start_cursor

    n_w = len(words)
    lo = max(0, start_cursor - 4)
    while lo < n_w and float(words[lo].get("start", 0.0)) < line_t - 1.5:
        lo += 1
    for i in range(lo, n_w):
        ws = float(words[i].get("start", 0.0))
        if ws > line_t + 2.0:
            break
        w0 = _strip_ws_music(words[i].get("word") or "").lower()
        if not w0 or not target.startswith(w0):
            continue
        pos = 0
        matched: list[tuple[dict, int, int]] = []
        ok = True
        j = i
        while pos < len(target) and j < n_w:
            wj = _strip_ws_music(words[j].get("word") or "").lower()
            if not wj:
                j += 1
                continue
            if not target.startswith(wj, pos):
                ok = False
                break
            c0 = orig_pos[pos]
            c1 = orig_pos[pos + len(wj) - 1] + 1
            matched.append((words[j], c0, c1))
            pos += len(wj)
            j += 1
        if ok and pos == len(target):
            return matched, j
    return None, start_cursor


def _absorbed_pause(w: dict) -> float:
    ws = float(w["start"])
    we = float(w.get("end", ws))
    wdur = we - ws
    wclean = re.sub(r"[^\w]", "", w.get("word") or "")
    max_natural = max(1.1, 0.14 * len(wclean) + 0.35)
    return max(0.0, wdur - max_natural)


def _split_ts(w: dict, prev_t: float, next_line_t: float | None) -> float:
    ws = float(w["start"])
    we = float(w.get("end", ws))
    wclean = re.sub(r"[^\w]", "", w.get("word") or "")
    # Whisper sometimes absorbs preceding silence into the next word's start time.
    if _absorbed_pause(w) > 0.0 and we > ws:
        est_word_dur = min(0.85, max(0.35, 0.10 * max(1, len(wclean))))
        ws = max(ws, we - est_word_dur)
    t = max(prev_t + 0.05, ws)
    if next_line_t is not None:
        t = min(t, next_line_t - 0.15)
    return round(t, 2)


def _word_count_ok(txt: str, is_cjk: bool) -> bool:
    if is_cjk:
        return _vis_len(txt) >= 12
    return len(txt.split()) >= 2


def _split_one_segment(
    text: str,
    line_t: float,
    matched: list[tuple[dict, int, int]],
    next_line_t: float | None = None,
    *,
    max_chars: int = 58,
    max_dur: float = 7.5,
    min_piece_chars: int = 12,
    min_piece_dur: float = 0.8,
) -> list[dict]:
    """Recursively split a long Whisper segment at musical/sentence boundaries."""
    vlen = _vis_len(text)
    if not matched or len(matched) < 4:
        return [{"t": round(line_t, 2), "text": text}]
    seg_dur = float(matched[-1][0]["end"]) - float(matched[0][0]["start"])

    has_sent_break = any(
        bool(_SENT_END_RE.search((matched[k - 1][0].get("word") or "").strip()))
        and not bool(_ABBREV_RE.match((matched[k - 1][0].get("word") or "").strip()))
        for k in range(1, len(matched))
    )
    max_gap = max(
        (float(matched[k][0]["start"]) - float(matched[k - 1][0]["end"]) for k in range(1, len(matched))),
        default=0.0,
    )
    needs_split = (
        (vlen >= max_chars)
        or (seg_dur >= max_dur and vlen >= 34)
        or (has_sent_break and (vlen >= 38 or seg_dur >= 4.5))
        or (max_gap >= 1.5 and vlen >= 26)
    )
    if not needs_split:
        return [{"t": round(line_t, 2), "text": text}]

    best_score: float | None = None
    best_k: int | None = None

    for k in range(1, len(matched)):
        w_prev, _p_c0, p_c1 = matched[k - 1]
        w_cur, c_c0, _c_c1 = matched[k]
        left_txt = text[:p_c1].strip()
        right_txt = text[c_c0:].strip()
        if not left_txt or not right_txt:
            continue
        lv = _vis_len(left_txt)
        rv = _vis_len(right_txt)
        sep = text[p_c1:c_c0]
        has_space = bool(sep and any(ch.isspace() for ch in sep))
        is_cjk_bnd = _is_cjk_char(left_txt[-1]) or _is_cjk_char(right_txt[0])
        if not has_space and not is_cjk_bnd:
            continue

        gap = float(w_cur["start"]) - float(w_prev["end"])
        absorbed = _absorbed_pause(w_cur)
        pw_str = (w_prev.get("word") or "").strip()
        cw_str = (w_cur.get("word") or "").strip()
        pw_alpha = re.sub(r"[^A-Za-z']", "", pw_str).lower()
        cw_alpha = re.sub(r"[^A-Za-z']", "", cw_str).lower()

        is_sent_end = bool(_SENT_END_RE.search(pw_str)) and not bool(_ABBREV_RE.match(pw_str))
        is_comma = pw_str.endswith((",", ";", ":", "—", "–", "、"))
        is_mid_cap = (
            has_space
            and not is_sent_end
            and bool(cw_str) and cw_str[0].isupper() and cw_str[0].isascii()
            and cw_alpha not in ("i", "i'm", "i'll", "i've", "i'd")
            and pw_alpha not in _NO_CAP_PREV
            and (
                not (pw_str and pw_str[0].isupper())
                or cw_alpha in _CLAUSE_STARTERS
            )
            and not is_comma
        )

        if not _word_count_ok(left_txt, is_cjk_bnd) or not _word_count_ok(right_txt, is_cjk_bnd):
            continue
        min_v = 12 if (is_sent_end or gap >= 1.5) else min_piece_chars
        if lv < min_v or rv < min_v:
            continue

        cand_right_t = _split_ts(w_cur, line_t, next_line_t)
        if cand_right_t <= line_t + 0.15:
            continue
        if next_line_t is not None and cand_right_t >= next_line_t - 0.20:
            continue

        left_dur = float(w_prev["end"]) - float(matched[0][0]["start"])
        right_dur = float(matched[-1][0]["end"]) - float(w_cur["start"])
        if not (is_sent_end or gap >= 1.5):
            if left_dur < min_piece_dur or right_dur < min_piece_dur:
                continue

        if is_sent_end:
            tier = 50
        elif gap >= 1.5:
            tier = 45
        elif is_mid_cap:
            tier = 40
        elif is_cjk_bnd and has_space and (gap >= 0.20 or absorbed > 0.0):
            tier = 38
        elif is_comma and (gap >= 0.30 or absorbed >= 0.30):
            tier = 35
        elif gap >= 0.45:
            tier = 32
        elif absorbed >= 0.45 and (vlen >= 45 or seg_dur >= 8.0):
            tier = 28
        elif is_comma and vlen >= max_chars:
            tier = 22
        elif has_space and cw_alpha in _CONJ_WORDS and vlen >= max_chars:
            tier = 16
        elif has_space and vlen >= 68:
            tier = 10
        else:
            continue

        frac = lv / max(1, lv + rv)
        balance = 1.0 - abs(frac - 0.5) * 2.0
        pause_bonus = min(6.0, max(0.0, gap) * 3.5 + max(0.0, absorbed) * 2.5)
        score = tier + balance * 8.0 + pause_bonus
        if best_score is None or score > best_score:
            best_score = score
            best_k = k

    if best_k is None:
        return [{"t": round(line_t, 2), "text": text}]

    left_m = matched[:best_k]
    right_m = matched[best_k:]
    left_raw = text[: left_m[-1][2]]
    l_lead = len(left_raw) - len(left_raw.lstrip())
    left_txt = left_raw.strip()
    left_rebased = [(w, a - l_lead, b - l_lead) for w, a, b in left_m]

    r0 = right_m[0][1]
    right_txt = text[r0:].strip()
    right_rebased = [(w, a - r0, b - r0) for w, a, b in right_m]

    right_t = _split_ts(right_m[0][0], line_t, next_line_t)
    kw = dict(
        max_chars=max_chars,
        max_dur=max_dur,
        min_piece_chars=min_piece_chars,
        min_piece_dur=min_piece_dur,
    )
    left_res = _split_one_segment(left_txt, line_t, left_rebased, next_line_t=right_t, **kw)
    right_res = _split_one_segment(right_txt, right_t, right_rebased, next_line_t=next_line_t, **kw)
    return left_res + right_res


def split_long_lines(
    lines: list[dict],
    words: list[dict] | None = None,
    *,
    max_chars: int = 58,
    max_dur: float = 7.5,
    min_piece_chars: int = 12,
    min_piece_dur: float = 0.8,
) -> list[dict]:
    """Split long merged ASR segments into single bars using per-word timestamps."""
    if not lines or not words:
        return [dict(l) for l in lines]
    out: list[dict] = []
    cursor = 0
    for i, ln in enumerate(lines):
        text = (ln.get("text") or "").strip()
        t0 = float(ln["t"])
        if not text:
            out.append({"t": round(t0, 2), "text": ""})
            continue
        nxt_t = float(lines[i + 1]["t"]) if i + 1 < len(lines) else None
        matched, new_cur = _align_line_words(text, t0, words, cursor)
        if matched is not None:
            cursor = new_cur
            out.extend(
                _split_one_segment(
                    text,
                    t0,
                    matched,
                    next_line_t=nxt_t,
                    max_chars=max_chars,
                    max_dur=max_dur,
                    min_piece_chars=min_piece_chars,
                    min_piece_dur=min_piece_dur,
                )
            )
        else:
            out.append(dict(ln))
    return out

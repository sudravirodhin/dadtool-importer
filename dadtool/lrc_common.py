"""Stdlib-only shared LRClib client and LRC parsing/formatting helpers.

Kept strictly zero-dependency so both ``dadtool`` and isolated workers
(e.g. ``scripts/lrcgen_worker.py`` inside ``lyrics_lab/.venv``) can share one
implementation.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LRCLIB_URL = "https://lrclib.net"
USER_AGENT = "dadtool-lyrics/1.0 (+https://lrclib.net)"
DURATION_TOLERANCE_S = 8


def clean_title(title: str) -> str:
    """Strip parenthetical/bracketed suffixes and featured-artist tails for search."""
    t = re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", title)
    t = re.sub(r"\s*(feat\.|ft\.|featuring)\s.*$", "", t, flags=re.I)
    return t.strip() or title.strip()


def format_ts(t: float) -> str:
    """Format seconds as LRC ``MM:SS.xx`` timestamp."""
    if not t or t < 0:
        t = 0.0
    m = int(t // 60)
    return f"{m:02d}:{t - m * 60:05.2f}"


def lrclib_get(path: str, params: dict, *, timeout: int = 20, log_fn=None) -> tuple[int, dict | list | None]:
    """Perform a GET JSON request against LRClib."""
    url = LRCLIB_URL + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:  # noqa: BLE001  (network/parse: treat as no-result)
        if log_fn:
            log_fn(f"[lrclib] request failed: {e}")
        return 0, None


def fetch_lrclib(artist: str, title: str, duration: float = 0.0, *, timeout: int = 20, log_fn=None) -> str | None:
    """Synced LRC text from LRClib, matched on artist/title/duration."""
    if artist and title:
        params: dict[str, str | int] = {"artist_name": artist, "track_name": title}
        if duration > 0:
            params["duration"] = int(duration)
        st, data = lrclib_get("/api/get", params, timeout=timeout, log_fn=log_fn)
        if st == 200 and isinstance(data, dict) and data.get("syncedLyrics"):
            if log_fn:
                log_fn(f"[lrclib] exact match found (duration={duration:.1f}s)")
            return data["syncedLyrics"]

    q: dict[str, str] = {}
    if title:
        q["track_name"] = title
    if artist:
        q["artist_name"] = artist
    if not q and title:
        q = {"q": title}
    st, results = lrclib_get("/api/search", q, timeout=timeout, log_fn=log_fn)
    if st == 200 and isinstance(results, list):
        best, best_score = None, None
        for c in results:
            if not c.get("syncedLyrics"):
                continue
            score = abs((c.get("duration") or 0) - (duration or 0))
            if best is None or score < best_score:
                best, best_score = c, score
        if best and (not duration or best_score <= DURATION_TOLERANCE_S):
            if log_fn:
                log_fn(f"[lrclib] search match found, score={best_score:.1f}s (target={duration:.1f}s)")
            return best["syncedLyrics"]
    return None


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

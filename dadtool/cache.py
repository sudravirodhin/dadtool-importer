"""Analysis cache keyed by the source-audio hash (QoL #2).

Re-runs become instant, and the data survives the game wiping or changing its
save during an early-access patch (pairs with `restore`). Each entry records the
game build id and FORMAT.md hash it was produced under, so a version/format
change invalidates stale entries.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

from . import paths
from .snapshot import sha256_file

CACHE_FILE = paths.CACHE_DIR / "analysis_cache.json"


class JsonFileCache:
    """In-memory mtime+size JSON dict cache with optional batched atomic flushes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._mem: tuple[tuple[Path, int, int] | None, dict] = (None, {})
        self._dirty = False
        self._batch_var: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
            f"dadtool_cache_{path.stem}", default=None,
        )

    def load(self) -> dict:
        if self._dirty:
            return self._mem[1]
        if not self.path.exists():
            self._mem = (None, {})
            return {}
        try:
            st = self.path.stat()
            sig = (self.path, st.st_mtime_ns, st.st_size)
            if self._mem[0] == sig:
                return self._mem[1]
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
            self._mem = (sig, data)
            return data
        except (OSError, json.JSONDecodeError, ValueError):
            return {}

    def flush(self) -> None:
        if not self._dirty:
            return
        data = self._mem[1]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)
        self._dirty = False
        state = self._batch_var.get()
        if state is not None:
            state["dirty"] = 0
        try:
            st = self.path.stat()
            self._mem = ((self.path, st.st_mtime_ns, st.st_size), data)
        except OSError:
            pass

    def mark_dirty(self, data: dict) -> None:
        self._mem = (self._mem[0], data)
        self._dirty = True
        state = self._batch_var.get()
        if state is None:
            self.flush()
        else:
            state["dirty"] += 1
            if state["dirty"] >= state["flush_every"]:
                self.flush()

    @contextlib.contextmanager
    def batch(self, *, flush_every: int = 10):
        if self._batch_var.get() is not None:
            yield
            return
        tok = self._batch_var.set({"flush_every": max(1, int(flush_every)), "dirty": 0})
        try:
            yield
        finally:
            try:
                self.flush()
            finally:
                self._batch_var.reset(tok)


def format_hash() -> str | None:
    if paths.FORMAT_MD.exists():
        return hashlib.sha256(paths.FORMAT_MD.read_bytes()).hexdigest()[:16]
    return None


def load() -> dict:
    if CACHE_FILE.exists():
        try:
            return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {"schema": 1, "entries": {}}


def save(cache: dict) -> None:
    paths.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, CACHE_FILE)


def key_for(meta_dict: dict, ogg_path) -> str:
    """Prefer the stable source-file MD5 the game records; fall back to the ogg."""
    h = meta_dict.get("originalAudioFileHash")
    if h:
        return f"src:{h}"
    return f"ogg:{sha256_file(Path(ogg_path))[:32]}"


def get(cache: dict, key: str):
    return cache.get("entries", {}).get(key)


def fresh(entry: dict | None, build_id, fmt_hash, analyzer_version=None) -> bool:
    return (bool(entry) and entry.get("game_build_id") == build_id
            and entry.get("format_hash") == fmt_hash
            and entry.get("analyzer_version") == analyzer_version)


def put(cache: dict, key: str, song: str, analysis: dict, build_id, fmt_hash,
        analyzer_version=None) -> None:
    cache.setdefault("entries", {})[key] = {
        "song": song,
        "updated": datetime.now().isoformat(timespec="seconds"),
        "game_build_id": build_id,
        "format_hash": fmt_hash,
        "analyzer_version": analyzer_version,
        "analysis": analysis,
    }

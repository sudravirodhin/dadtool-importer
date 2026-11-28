r"""Path resolution for the Dead as Disco import tool.

The game directory is an EXTERNAL, CONFIGURABLE target and must never be
hardcoded in logic outside this module. Override order:

  1. ``DAD_SAVED_DIR`` environment variable
  2. ``dad_config.json`` in the repo root  ({"saved_dir": "..."})
  3. Default: %LOCALAPPDATA%\Pagoda\Saved
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = REPO_ROOT / "dad_config.json"

SNAPSHOTS_DIR = REPO_ROOT / "snapshots"
BACKUPS_DIR = REPO_ROOT / "backups"
CACHE_DIR = REPO_ROOT / "cache"
FORMAT_MD = REPO_ROOT / "FORMAT.md"

# Source-audio staging in the workspace (not the game dir)
AUDIO_DIR = REPO_ROOT / "audio"
PENDING_DIR = AUDIO_DIR / "pending"      # drop new source audio here
PROCESSED_DIR = AUDIO_DIR / "processed"  # sources that have been imported

_CONFIG_CACHE: tuple[tuple[Path, int, int] | None, dict] = (None, {})


def _default_saved_dir() -> Path:
    lad = os.environ.get("LOCALAPPDATA", "")
    return Path(lad) / "Pagoda" / "Saved"


def load_config() -> dict:
    """Load ``dad_config.json``, cached in-process by file path, mtime, and size."""
    global _CONFIG_CACHE
    if not CONFIG_FILE.exists():
        _CONFIG_CACHE = (None, {})
        return {}
    st = CONFIG_FILE.stat()
    sig = (CONFIG_FILE, st.st_mtime_ns, st.st_size)
    if _CONFIG_CACHE[0] != sig:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        _CONFIG_CACHE = (sig, data)
    return dict(_CONFIG_CACHE[1])


def saved_dir() -> Path:
    """Resolve the game's Saved directory (the external target root)."""
    env = os.environ.get("DAD_SAVED_DIR")
    if env:
        return Path(env)
    cfg = load_config()
    if cfg.get("saved_dir"):
        return Path(cfg["saved_dir"])
    return _default_saved_dir()


def imported_songs_dir() -> Path:
    return saved_dir() / "ImportedSongs"


def imported_songs() -> list[str]:
    """Return sorted folder names under ``ImportedSongs`` having both Meta.json and Audio.ogg."""
    base = imported_songs_dir()
    if not base.exists():
        return []
    return sorted(
        p.name for p in base.iterdir()
        if p.is_dir() and (p / "Meta.json").exists() and (p / "Audio.ogg").exists()
    )


def savegames_dir() -> Path:
    return saved_dir() / "SaveGames"


def sanitize_filename(name: str, *, replacement: str = "_", fallback: str = "") -> str:
    """Strip Windows-forbidden path characters from a filename or folder name."""
    cleaned = "".join(replacement if c in '<>:"/\\|?*' else c for c in name).strip().rstrip(".")
    return cleaned or fallback


def file_hash(path, algo: str = "sha256", chunk_size: int = 1 << 20) -> str:
    """Stream-hash a file with *algo* (e.g. ``md5`` or ``sha256``)."""
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk_size), b""):
            h.update(block)
    return h.hexdigest()


def md5_file(path) -> str:
    return file_hash(path, "md5")


def sha256_file(path) -> str:
    return file_hash(path, "sha256")

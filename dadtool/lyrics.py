r"""Audio -> timed .lrc lyrics for the Marquee mod's cache (producer side).

The mod is a pure CONSUMER: it reads ``<key>.lrc`` from its cache dir at runtime. This
module is the producer. ASR runs in an ISOLATED venv (faster-whisper, no torch) via
scripts/lrcgen_worker.py, invoked as a subprocess (configured by ``lrcgen_python`` in
dad_config.json) -- exactly like beat_this in tracker.py.

dadtool owns the TIMING CONVENTION: the worker emits file-relative timestamps and this
module applies ``lyrics_timing_model`` (it already has each song's startSongOffset):
  file                  -> timestamps == file time, no shift   (game plays from t=0)
  subtract-start-offset -> timestamp = file_time - startSongOffset (game starts at offset)

Files written into the cache dir, keyed by the song's stable ``uniqueId``:
  <key>.lrc        timed lyrics the mod reads (UTF-8, NO BOM -- a BOM breaks [ti:])
  <key>.txt        plain transcript for the human proof pass
  <key>.words.json per-word timings (future karaoke; the mod ignores word stamps now)
  <key>.miss       written INSTEAD, for instrumentals (mod stops re-querying)

Output is a DRAFT: ASR mishears sung lyrics, so it is for proofing, never silently final.
Lyrics are generated per-user at import time; never bundle them in mod releases.
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import struct
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import fmod_timeline, gamestate, meta, paths, worker
from .lrc_common import (
    DURATION_TOLERANCE_S,
    LRCLIB_URL as LRCLIB,
    fetch_lrclib,
    fetch_lrclib_candidates,
    format_ts as _ts,
    iter_lrclib_candidates,
    lrc_candidate_signature,
    parse_lrc_lines,
    read_lrc_tags as _read_lrc_tags,
    split_long_lines,
    write_no_bom as _write_no_bom,
)

WORKER = paths.REPO_ROOT / "scripts" / "lrcgen_worker.py"
MODELS_DIR = paths.REPO_ROOT / "lyrics_lab" / "models"        # cached large-v3 lives here
BACKUP_DIR = paths.REPO_ROOT / "lyrics_lab" / "backup_existing"
FMOD_AUDIO_CACHE_DIR = paths.CACHE_DIR / "fmod_audio"         # persistent built-in MP3 cache

BY_TAG = "dadtool ASR (faster-whisper large-v3) - DRAFT, proof the .txt"
_LRCGEN_SESSION: contextvars.ContextVar[worker.JsonlWorkerSession | None] = contextvars.ContextVar(
    "dadtool_lrcgen_session", default=None,
)


def _cfg() -> dict:
    return paths.load_config()


def cache_dir() -> Path:
    """Resolve the Marquee mod's lyrics cache directory.

    Priority: explicit ``lyrics_cache_dir`` config key → derived from
    ``game_install_dir`` → raise with actionable message.
    """
    cfg = _cfg()
    # Explicit override takes priority
    explicit = cfg.get("lyrics_cache_dir")
    if explicit:
        return Path(explicit)
    # Derive from game_install_dir if available
    install = cfg.get("game_install_dir")
    if install:
        derived = (Path(install) / "Pagoda" / "Binaries" / "Win64"
                   / "ue4ss" / "Mods" / "Marquee" / "Scripts" / "data" / "lyrics")
        return derived
    raise RuntimeError(
        "lyrics cache dir unknown: set 'lyrics_cache_dir' or 'game_install_dir' "
        "in dad_config.json (see dad_config.example.json)")


def mod_installed(out=None) -> bool:
    """True when the Marquee mod's lyrics dir is available (Marquee is a SISTER mod; we
    only write when it's installed -- e.g. the game is installed and the mod is present).
    We never fabricate a fake mod tree: the dir must exist, or its parent (the mod's
    .../Scripts/data) must already exist so creating the leaf 'lyrics' folder is correct.
    A custom out dir is treated the same way (its parent must exist)."""
    d = Path(out) if out else cache_dir()
    return d.exists() or d.parent.exists()


def purge_cache(out_dir=None) -> dict:
    """Back up the ENTIRE lyrics cache, then delete every generated lyric file (.lrc/.miss/
    .offset/.txt/.words.json) so a regenerate starts clean. KEEPS .gitkeep, _requests.jsonl, and _catalog.jsonl
    (the latter is the mod's built-in queue, needed by `--queue` after a purge). For a
    deliberate full rebuild: the old .offset nudges are cleared too (they were calibrated to
    the old, possibly mistimed lyrics) -- the full backup preserves them if needed."""
    import shutil
    out = Path(out_dir) if out_dir else cache_dir()
    if not out.exists():
        return {"backup": None, "removed": 0}
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = BACKUP_DIR / f"lyrics_cache_{ts}"
    shutil.copytree(out, backup)
    removed = 0
    for p in out.iterdir():
        if p.is_file() and p.name not in (".gitkeep", "_requests.jsonl", "_catalog.jsonl"):
            p.unlink()
            removed += 1
    return {"backup": str(backup), "removed": removed}


# --------------------------------------------------------------------------- built-ins
# Built-in (packed) game songs can't be imported/ASR'd by dadtool, so the mod queues them
# to _requests.jsonl and dadtool fetches their lyrics online (LRClib), matched on duration.
# Generic/placeholder titles we won't fuzzy-fetch (the game's blank "No Song" asset would
# otherwise grab another track's lyrics).
_PLACEHOLDER_TITLES = {"", "no song", "untitled", "no title", "none", "no lyrics"}
_OST_CACHE = paths.CACHE_DIR / "lyrics_ost_asr.json"


def _load_ost_cache() -> dict:
    try:
        return json.loads(_OST_CACHE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def _save_ost_cache(c: dict) -> None:
    paths.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _OST_CACHE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _OST_CACHE)


def _syncedlyrics_search(artist: str, title: str) -> str | None:
    term = f"{title} {artist}".strip()
    if not term:
        return None
    try:
        import syncedlyrics
        for kw in ({"synced_only": True}, {}):
            try:
                r = syncedlyrics.search(term, **kw)
            except TypeError:
                continue
            except Exception:  # noqa: BLE001
                r = None
            if r and re.search(r"\[\d+:\d+", r):
                return r
    except Exception:  # noqa: BLE001
        pass
    return None


def _fetch_synced_text(artist: str, title: str, duration: int = 0) -> str | None:
    """Best-available synced LRC: LRClib (duration-matched, accurate) first, then
    syncedlyrics multi-provider (Musixmatch/NetEase/Genius/Megalobiz) for broader coverage
    of niche soundtrack tracks LRClib lacks."""
    text = fetch_lrclib(artist, title, duration)
    if text:
        return text
    return _syncedlyrics_search(artist, title)


def iter_online_candidates(
    artist: str,
    title: str,
    duration: float = 0.0,
    *,
    max_candidates: int = 5,
):
    """Yield distinct synced LRC candidates lazily, deferring ``syncedlyrics`` until needed."""
    seen_sigs: set[tuple] = set()
    yielded = 0
    for raw_lrc, cdur, tname in iter_lrclib_candidates(
        artist, title, duration, max_candidates=max_candidates,
    ):
        sig = lrc_candidate_signature(raw_lrc)
        if sig is not None:
            seen_sigs.add(sig)
        yield (raw_lrc, cdur, tname)
        yielded += 1
        if yielded >= max_candidates:
            return
    if yielded < max_candidates:
        sl = _syncedlyrics_search(artist, title)
        if sl:
            sig = lrc_candidate_signature(sl)
            if sig is not None and sig not in seen_sigs:
                yield (sl, 0.0, title)


def _fetch_online_candidates(
    artist: str,
    title: str,
    duration: float = 0.0,
    *,
    max_candidates: int = 5,
) -> list[tuple[str, float, str]]:
    """Fetch distinct synced LRC candidates from LRClib plus syncedlyrics fallback."""
    return list(iter_online_candidates(artist, title, duration, max_candidates=max_candidates))


def _normalize(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _index_soundtrack(dirs) -> dict:
    """Map normalized-title -> audio path over the configured soundtrack dir(s). Prefers MP3
    over WAV (same audio, far smaller to decode). Strips a leading track number from names."""
    idx: dict = {}
    for d in dirs or []:
        base = Path(d)
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if p.suffix.lower() not in (".mp3", ".wav", ".flac", ".ogg", ".m4a"):
                continue
            stem = re.sub(r"^\s*\d+[_\-.\s]*", "", p.stem)   # drop a leading "05_" track number
            k = _normalize(stem)
            if not k:
                continue
            cur = idx.get(k)
            if cur is None or (p.suffix.lower() == ".mp3" and cur.suffix.lower() != ".mp3"):
                idx[k] = p
    return idx


def _find_soundtrack(title: str, dirs, *, index: dict | None = None) -> Path | None:
    """Exact normalized-title match in the soundtrack (e.g. 'Hyper Sunrise' -> 05_HyperSunrise.mp3),
    with a fallback that strips a parenthetical suffix ('Echolokators (Radio Edit)' -> 'Echolokators').
    Still exact on the cleaned title -- avoids 'Mission' grabbing 'Mission_BOSS_RMX'."""
    idx = index if index is not None else _index_soundtrack(dirs)
    k = _normalize(title)
    if k and k in idx:
        return idx[k]
    k2 = _normalize(re.sub(r"[\(\[].*?[\)\]]", "", title))   # drop "(Radio Edit)" etc.
    if k2 and k2 != k and k2 in idx:
        return idx[k2]
    return None


def _read_queue(out: Path) -> list[dict]:
    """Parse Marquee's lyrics manifest -- the full per-load `_catalog.jsonl` (every song,
    rewritten each game load), falling back to the legacy per-session `_requests.jsonl`.
    Dedup by key, preferring the entry with the richest metadata (non-empty artist, then more
    fields). process_queue filters to `not isImported` and skips keys that already have a
    `.lrc`/`.miss`, so handing it the whole catalog just lets that skip find the gaps."""
    reqfile = out / "_catalog.jsonl"           # Marquee f3d6b76+: full catalog manifest
    if not reqfile.exists():
        reqfile = out / "_requests.jsonl"      # fallback: legacy per-session queue
    if not reqfile.exists():
        return []
    best: dict = {}
    for line in reqfile.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        k = str(obj.get("key") or "")
        if not k:
            continue
        score = (1 if (obj.get("artist") or "").strip() else 0, len(obj))
        if k not in best or score > best[k][0]:
            best[k] = (score, obj)
    return [v[1] for v in best.values()]


_FSB5_PATCHED = False
_FMOD_INDEX_CACHE: dict[str, list[tuple[Path, list[tuple[int, str, float]]]]] = {}
_FMOD_SAMPLES_CACHE: dict[Path, tuple[int, int, list[tuple[int, str, float]]]] = {}
_NON_VOCAL_STEM_TOKENS = {
    "inst", "novox", "drums", "bass", "gtrs", "gits", "syn", "synhi", "synbs",
    "other", "extras", "bs", "dr",
}


def _fmod_banks_dir() -> Path | None:
    game_install_dir = _cfg().get("game_install_dir")
    if not game_install_dir:
        return None
    bdir = Path(game_install_dir) / "Pagoda" / "Content" / "FMOD" / "Banks" / "Desktop"
    return bdir if bdir.exists() else None


def _ensure_fsb5_loaded() -> None:
    """Monkeypatch fsb5 once to preload the game's bundled libogg_64/libvorbis_64 DLLs."""
    global _FSB5_PATCHED
    if _FSB5_PATCHED:
        return
    import ctypes

    game_install_dir = _cfg().get("game_install_dir")
    if game_install_dir:
        game_dir = Path(game_install_dir)
        vorbis_dll = game_dir / "Engine" / "Binaries" / "ThirdParty" / "Vorbis" / "Win64" / "VS2015" / "libvorbis_64.dll"
        ogg_dll = game_dir / "Engine" / "Binaries" / "ThirdParty" / "Ogg" / "Win64" / "VS2015" / "libogg_64.dll"

        if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
            if vorbis_dll.exists():
                os.add_dll_directory(str(vorbis_dll.parent))
            if ogg_dll.exists():
                os.add_dll_directory(str(ogg_dll.parent))

        loaded_ogg = None
        if ogg_dll.exists():
            try:
                loaded_ogg = ctypes.CDLL(str(ogg_dll))
            except Exception:  # noqa: BLE001
                pass

        import fsb5.utils
        original_load_lib = fsb5.utils.load_lib

        def patched_load_lib(*names):
            for name in names:
                if name == "vorbis" and vorbis_dll.exists():
                    try:
                        return ctypes.CDLL(str(vorbis_dll))
                    except Exception:  # noqa: BLE001
                        pass
                elif name == "ogg" and ogg_dll.exists():
                    if loaded_ogg:
                        return loaded_ogg
                    try:
                        return ctypes.CDLL(str(ogg_dll))
                    except Exception:  # noqa: BLE001
                        pass
            return original_load_lib(*names)

        fsb5.utils.load_lib = patched_load_lib
    _FSB5_PATCHED = True


def _scan_for_fsb5(f, start: int, end: int) -> int | None:
    """Scan ``f`` in 64 KiB chunks within ``[start, end)`` for the ``FSB5`` magic header."""
    pos = start
    chunk_sz = 65536
    tail = b""
    while pos < end:
        f.seek(pos)
        to_read = min(chunk_sz, end - pos)
        blk = f.read(to_read)
        if not blk:
            break
        buf = tail + blk
        idx = buf.find(b"FSB5")
        if idx != -1:
            return pos - len(tail) + idx
        tail = buf[-3:] if len(buf) >= 3 else buf
        pos += len(blk)
    return None


def _find_fsb5_offset(f) -> int | None:
    """Locate the byte offset of ``FSB5`` in a ``.streams.bank`` without full-file reads."""
    f.seek(0)
    magic = f.read(4)
    if magic == b"RIFF":
        for cid, ps, plen in fmod_timeline._iter_riff_locations(f):
            if cid == "SND " and plen >= 60:
                f.seek(ps)
                head = f.read(min(plen, 256))
                idx = head.find(b"FSB5")
                if idx != -1:
                    return ps + idx
                found = _scan_for_fsb5(f, ps + len(head) - 3, ps + plen)
                if found is not None:
                    return found
        return None
    f.seek(0, 2)
    return _scan_for_fsb5(f, 0, f.tell())


def _list_fmod_samples(bank_path: Path) -> list[tuple[int, str, float]]:
    """Return ``[(index, sample_name, duration_s), ...]`` from a .streams.bank FSB5 header."""
    try:
        st = bank_path.stat()
    except OSError:
        return []
    cached = _FMOD_SAMPLES_CACHE.get(bank_path)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return list(cached[2])

    import fsb5

    with open(bank_path, "rb") as f:
        off = _find_fsb5_offset(f)
        if off is None:
            return []
        f.seek(off)
        hdr64 = f.read(64)
        if len(hdr64) < 60 or hdr64[:4] != b"FSB5":
            return []
        _magic, version, _num_samples, sample_hdr_size, name_tbl_size, _data_size = struct.unpack_from(
            "<4sIIIII", hdr64, 0,
        )
        hdr_base = 64 if version == 0 else 60
        f.seek(off)
        hdr_buf = f.read(hdr_base + sample_hdr_size + name_tbl_size)

    fsb_file = fsb5.FSB5(hdr_buf)
    out: list[tuple[int, str, float]] = []
    for idx, s in enumerate(fsb_file.samples):
        dur = round(s.samples / s.frequency, 2) if s.frequency else 0.0
        out.append((idx, s.name or f"sample_{idx}", dur))
    _FMOD_SAMPLES_CACHE[bank_path] = (st.st_mtime_ns, st.st_size, out)
    return list(out)


def _fmod_key_tokens(key: str) -> str:
    """Extract normalized core title tokens from a built-in catalog key."""
    s = key
    if s.startswith("PS_"):
        s = s[3:]
    if s.startswith(("ED_", "MC_")):
        s = s[3:]
    s = re.sub(r"_\d+(?:p\d+)?(?:BPM)?$", "", s, flags=re.I)
    return _normalize(s)


def _select_fmod_sample(samples: list[tuple[int, str, float]], key: str) -> tuple[int, str, float] | None:
    """Pick the best vocal/full-length sample from a multi-sample FSB5 bank."""
    if not samples:
        return None
    if len(samples) == 1:
        return samples[0]

    full = [s for s in samples if s[2] >= 60.0]
    pool = full if full else list(samples)

    def _tokens(name: str) -> set[str]:
        return set(re.split(r"[^a-z0-9]+", name.lower()))

    vocal_or_mix = [s for s in pool if not (_tokens(s[1]) & _NON_VOCAL_STEM_TOKENS)]
    if vocal_or_mix:
        pool = vocal_or_mix

    key_tok = _fmod_key_tokens(key)

    def _score(item: tuple[int, str, float]) -> tuple[int, int, int, int, float, int]:
        idx, name, dur = item
        low = name.lower()
        toks = _tokens(name)
        exact = 1 if (key_tok and key_tok in _normalize(name)) else 0
        vox = 1 if (("vox" in toks or "vocals" in toks) and "trimmed" not in toks and "chorus" not in toks) else 0
        non_loop = 0 if ("intro_lp" in low or low.endswith("_lp")) else 1
        vm = re.search(r"_v(\d+)\b", low)
        ver = int(vm.group(1)) if vm else 0
        return (exact, vox, non_loop, ver, dur, -idx)

    return max(pool, key=_score)


def _mx_bank_index(bdir: Path) -> list[tuple[Path, list[tuple[int, str, float]]]]:
    cache_k = str(bdir)
    if cache_k not in _FMOD_INDEX_CACHE:
        entries: list[tuple[Path, list[tuple[int, str, float]]]] = []
        for bp in sorted(bdir.glob("MX_*.streams.bank")):
            try:
                samples = _list_fmod_samples(bp)
            except Exception:  # noqa: BLE001
                samples = []
            if samples:
                entries.append((bp, samples))
        _FMOD_INDEX_CACHE[cache_k] = entries
    return _FMOD_INDEX_CACHE[cache_k]


def _find_fmod_source(key: str) -> tuple[Path, int, str, float] | None:
    """Resolve ``(bank_path, sample_index, sample_name, duration_s)`` for a built-in key."""
    if not key.startswith("PS_"):
        return None
    bdir = _fmod_banks_dir()
    if not bdir:
        return None

    candidates = [bdir / f"MX_{key[3:]}.streams.bank"]
    if key.startswith("PS_ED_"):
        candidates.append(bdir / f"MX_{key[6:]}.streams.bank")

    for bp in candidates:
        if bp.exists():
            sel = _select_fmod_sample(_list_fmod_samples(bp), key)
            if sel:
                return (bp, sel[0], sel[1], sel[2])

    # Fallback: scan MX_*.streams.bank sample headers (e.g. PS_Kumbala_140 inside MX_SendMeAnAngel_140)
    key_tok = _fmod_key_tokens(key)
    if key_tok and len(key_tok) >= 4:
        is_ed = key.startswith("PS_ED_")
        for bp, samples in _mx_bank_index(bdir):
            if not is_ed and bp.name.startswith("MX_ED_"):
                continue
            matched = [s for s in samples if key_tok in _normalize(s[1])]
            if matched:
                sel = _select_fmod_sample(matched, key)
                if sel:
                    return (bp, sel[0], sel[1], sel[2])
    return None


def _find_fmod_bank(key: str) -> Path | None:
    """Find the .streams.bank file for a built-in song key (e.g. PS_ED_Versus_145)."""
    src = _find_fmod_source(key)
    return src[0] if src else None


def _open_fmod_fsb5(bank_path: Path):
    """Open and parse an FMOD ``.streams.bank`` FSB5 container once from its stream offset."""
    _ensure_fsb5_loaded()
    import fsb5

    with open(bank_path, "rb") as f:
        off = _find_fsb5_offset(f)
        if off is None:
            raise ValueError("No FSB5 magic header found in bank file")
        f.seek(off)
        hdr64 = f.read(64)
        if len(hdr64) < 60 or hdr64[:4] != b"FSB5":
            raise ValueError("Invalid FSB5 header in bank file")
        _magic, version, _num_samples, sample_hdr_size, name_tbl_size, data_size = struct.unpack_from(
            "<4sIIIII", hdr64, 0,
        )
        hdr_base = 64 if version == 0 else 60
        raw_size = hdr_base + sample_hdr_size + name_tbl_size + data_size
        f.seek(off)
        raw = f.read(raw_size)
    return fsb5.FSB5(raw)


def _unpack_fmod_sample(fsb_file, bank_path: Path, temp_dir: Path, file_prefix: str, sample_index: int = 0) -> Path:
    """Extract one sample from an already-parsed ``FSB5`` instance to a temp file."""
    import fsb5

    if not fsb_file.samples:
        raise ValueError("No audio samples found in FMOD bank")
    if sample_index < 0 or sample_index >= len(fsb_file.samples):
        raise IndexError(f"Sample index {sample_index} out of range for {bank_path.name} ({len(fsb_file.samples)})")

    sample = fsb_file.samples[sample_index]
    # python-fsb5 forgets ``* sample.channels`` when slicing PCM16 frames in rebuild_sample
    if fsb_file.header.mode == fsb5.SoundFormat.PCM16:
        import wave

        out_path = temp_dir / f"{file_prefix}.wav"
        nbytes = int(sample.samples) * int(sample.channels) * 2
        with wave.open(str(out_path), "wb") as wf:
            wf.setnchannels(int(sample.channels))
            wf.setsampwidth(2)
            wf.setframerate(int(sample.frequency))
            wf.writeframes(sample.data[:nbytes])
        return out_path

    audio_data = fsb_file.rebuild_sample(sample)

    ext = fsb_file.get_sample_extension()
    if not ext.startswith("."):
        ext = "." + ext

    out_path = temp_dir / f"{file_prefix}{ext}"
    out_path.write_bytes(audio_data)
    return out_path


def _unpack_fmod_bank(bank_path: Path, temp_dir: Path, file_prefix: str, sample_index: int = 0) -> Path:
    """Extract the chosen audio stream from an FMOD bank to a temp file in temp_dir."""
    return _unpack_fmod_sample(_open_fmod_fsb5(bank_path), bank_path, temp_dir, file_prefix, sample_index)


def _fmod_manifest_path() -> Path:
    return FMOD_AUDIO_CACHE_DIR / "_manifest.json"


def _load_fmod_manifest() -> dict:
    try:
        return json.loads(_fmod_manifest_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def _save_fmod_manifest(manifest: dict) -> None:
    FMOD_AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _fmod_manifest_path().with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, _fmod_manifest_path())


def _cached_fmod_audio_entry(
    key: str,
    bank_path: Path,
    sample_index: int,
    sample_name: str,
    *,
    force: bool = False,
    manifest: dict | None = None,
    save: bool = True,
    get_fsb=None,
) -> tuple[Path, bool]:
    """Return ``(mp3_path, was_reused)`` for a built-in FMOD stream, caching losslessly once."""
    FMOD_AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe_key = paths.sanitize_filename(key, fallback="track")
    mp3_path = FMOD_AUDIO_CACHE_DIR / f"{safe_key}.mp3"
    st = bank_path.stat()
    man = manifest if manifest is not None else _load_fmod_manifest()
    rec = man.get(key)
    if (
        not force
        and isinstance(rec, dict)
        and rec.get("bank") == bank_path.name
        and rec.get("bank_mtime_ns") == st.st_mtime_ns
        and rec.get("bank_size") == st.st_size
        and rec.get("sample_index") == sample_index
        and rec.get("sample_name") == sample_name
        and mp3_path.exists()
        and mp3_path.stat().st_size > 0
    ):
        return mp3_path, True

    import imageio_ffmpeg

    tmp_src: Path | None = None
    tmp_mp3 = FMOD_AUDIO_CACHE_DIR / f"_tmp_out_{safe_key}.mp3"
    try:
        if get_fsb is not None:
            tmp_src = _unpack_fmod_sample(
                get_fsb(), bank_path, FMOD_AUDIO_CACHE_DIR, f"_tmp_{safe_key}", sample_index=sample_index,
            )
        else:
            tmp_src = _unpack_fmod_bank(bank_path, FMOD_AUDIO_CACHE_DIR, f"_tmp_{safe_key}", sample_index=sample_index)
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        creationflags = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) if sys.platform == "win32" else 0
        proc = subprocess.run(
            [ff, "-y", "-hide_banner", "-loglevel", "error", "-i", str(tmp_src),
             "-vn", "-c:a", "libmp3lame", "-q:a", "2", str(tmp_mp3)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=creationflags,
        )
        if proc.returncode != 0 or not tmp_mp3.exists() or tmp_mp3.stat().st_size <= 0:
            raise RuntimeError(f"ffmpeg mp3 encode failed: {(proc.stderr or '').strip()[-300:]}")
        os.replace(tmp_mp3, mp3_path)
    finally:
        for stale in (tmp_src, tmp_mp3):
            if stale and stale.exists():
                try:
                    stale.unlink()
                except OSError:
                    pass

    man[key] = {
        "bank": bank_path.name,
        "bank_mtime_ns": st.st_mtime_ns,
        "bank_size": st.st_size,
        "sample_index": sample_index,
        "sample_name": sample_name,
        "mp3": mp3_path.name,
        "bytes": mp3_path.stat().st_size,
    }
    if save:
        _save_fmod_manifest(man)
    return mp3_path, False


def _cached_fmod_audio(
    key: str,
    bank_path: Path,
    sample_index: int,
    sample_name: str,
    *,
    get_fsb=None,
) -> Path:
    """Return persistent cached MP3 for an FMOD stream, extracting and encoding once on miss."""
    mp3_path, _reused = _cached_fmod_audio_entry(
        key, bank_path, sample_index, sample_name, get_fsb=get_fsb,
    )
    return mp3_path


def _resolve_fmod_timeline(key: str, *, fmod_event: str | None = None) -> fmod_timeline.BankTimeline | None:
    """Resolve active FMOD timeline and vocal slices for a built-in song key."""
    bdir = _fmod_banks_dir()
    if not bdir:
        return None
    stem = fmod_timeline.resolve_bank_stem(
        key, bdir, fmod_event=fmod_event, samples_index_fn=lambda: _mx_bank_index(bdir),
    )
    if not stem:
        return None
    return fmod_timeline.parse_bank_timeline(
        stem, bdir, target_key=key, list_samples_fn=_list_fmod_samples,
    )


def _lookup_ost_cache(
    ost_cache: dict,
    streams_bank: Path,
    sample_name: str,
    sample_dur: float,
    n_bank_samples: int,
) -> tuple[str, dict | None]:
    """Return ``(canonical_cache_key, cached_asr_or_None)``, validating duration match."""
    canonical = f"{streams_bank}::{sample_name}"
    candidates = [canonical]
    if n_bank_samples == 1:
        candidates.append(str(streams_bank))
    suffix = f"::{sample_name}"
    for existing in ost_cache:
        if existing.endswith(suffix) and existing not in candidates:
            candidates.append(existing)

    tol = max(2.5, sample_dur * 0.02)
    for ck in candidates:
        data = ost_cache.get(ck)
        if not isinstance(data, dict):
            continue
        dur = float(data.get("duration") or 0.0)
        if sample_dur > 0 and dur > 0 and abs(dur - sample_dur) > tol:
            continue
        return canonical, data
    return canonical, None


def _unique_timeline_stems(timeline: fmod_timeline.BankTimeline) -> list[tuple[int, str, float]]:
    """Deduplicate ``(sample_index, sample_name, sample_dur)`` across timeline slices."""
    seen: set[int] = set()
    stems: list[tuple[int, str, float]] = []
    for sl in timeline.slices:
        if sl.sample_index not in seen:
            seen.add(sl.sample_index)
            stems.append((sl.sample_index, sl.sample_name, sl.sample_dur))
    return stems


def cache_fmod_audio(out_dir=None, *, keys: list[str] | None = None, force: bool = False) -> dict:
    """Extract and persistently cache all built-in FMOD vocal stems as MP3s under cache/fmod_audio/."""
    out = Path(out_dir) if out_dir else cache_dir()
    entries = [e for e in _read_queue(out) if not e.get("isImported")]
    wanted = {k.lower() for k in keys} if keys else None
    if wanted is not None:
        entries = [e for e in entries if str(e.get("key") or "").lower() in wanted]

    manifest = _load_fmod_manifest()
    cached = reused = skipped = failed = 0
    rows = []
    for e in entries:
        key = str(e.get("key") or "")
        tl = _resolve_fmod_timeline(key, fmod_event=e.get("fmodEvent"))
        stems = _unique_timeline_stems(tl) if tl and tl.slices else []
        if not stems:
            src = _find_fmod_source(key)
            if src:
                bank_path, sidx, sname, _sdur = src
                stems = [(sidx, sname, _sdur)]
            else:
                bank_path = None
        else:
            bank_path = tl.streams_bank

        if not stems or bank_path is None:
            skipped += 1
            rows.append((key, "SKIP", "no matching FMOD vocal stream"))
            continue

        multi = len(stems) > 1
        fsb_holder: list[object] = []

        def _get_fsb(bp: Path = bank_path):
            if not fsb_holder:
                fsb_holder.append(_open_fmod_fsb5(bp))
            return fsb_holder[0]

        for sidx, sname, _sdur in stems:
            ck = f"{key}__s{sidx}" if multi else key
            try:
                mp3_p, was_reused = _cached_fmod_audio_entry(
                    ck, bank_path, sidx, sname, force=force, manifest=manifest, save=False, get_fsb=_get_fsb,
                )
                if was_reused:
                    reused += 1
                    rows.append((ck, "REUSED", mp3_p.name))
                else:
                    cached += 1
                    rows.append((ck, "CACHED", mp3_p.name))
            except Exception as ex:  # noqa: BLE001
                failed += 1
                rows.append((ck, "FAIL", str(ex)))
    _save_fmod_manifest(manifest)
    return {
        "cached": cached, "reused": reused, "skipped": skipped,
        "failed": failed, "dir": str(FMOD_AUDIO_CACHE_DIR), "rows": rows,
    }


def _dry_run_queue_label(e: dict, st_dirs: list, st_index: dict, *, fmod_only: bool) -> str:
    key = str(e.get("key") or "")
    tl = _resolve_fmod_timeline(key, fmod_event=e.get("fmodEvent"))
    if tl and tl.slices:
        stems = _unique_timeline_stems(tl)
        if len(tl.slices) == 1:
            sl = tl.slices[0]
            net = sl.tl_start - sl.trim_in
            off = f" offset={net:+.2f}s" if abs(net) > 0.02 else ""
            return f"FMOD:{tl.bank_stem}.bank[{sl.sample_index}:{sl.sample_name} {sl.sample_dur:.1f}s{off}]"
        return f"FMOD:{tl.bank_stem}.bank[{len(tl.slices)} slices, {len(stems)} stems, {tl.total_len:.1f}s]"
    fmod_src = _find_fmod_source(key)
    if fmod_src:
        bp, sidx, sname, sdur = fmod_src
        return f"FMOD:{bp.name}[{sidx}:{sname} {sdur:.1f}s]"
    if not fmod_only:
        audio = _find_soundtrack(e.get("title") or e.get("songName") or "", st_dirs, index=st_index)
        return f"OST:{audio.name}" if audio else "online-or-miss"
    return "FMOD:missing"


def process_queue(out_dir=None, *, include_imported: bool = False, force: bool = False,
                  dry_run: bool = False, allow_running: bool = False, limit: int = 0,
                  transliterate: bool = False, fmod_only: bool = False,
                  keys: list[str] | None = None) -> dict:
    """Process the Marquee catalog (_catalog.jsonl, falling back to legacy _requests.jsonl):
    fetch LRClib or FMOD/OST-ASR lyrics for BUILT-IN songs. Writes <key>.lrc or <key>.miss.
    Imported songs are skipped unless include_imported."""
    out = Path(out_dir) if out_dir else cache_dir()
    if not mod_installed(out):
        raise RuntimeError(f"lyrics target not found ({out}); the Marquee mod isn't installed")
    model = _cfg().get("lyrics_model") or "large-v3"
    st_dirs = _cfg().get("soundtrack_dirs") or []
    ost_cache = _load_ost_cache()   # {ost_path_or_bank_sample: worker_data}
    eff_transliterate = transliterate or _cfg().get("transliterate_lyrics", False)
    entries = [e for e in _read_queue(out) if include_imported or not e.get("isImported")]
    wanted = {k.lower() for k in keys} if keys else None
    if wanted is not None:
        entries = [e for e in entries if str(e.get("key") or "").lower() in wanted]
    todo = [e for e in entries if force or wanted is not None or not (
        (out / f"{e.get('key')}.lrc").exists() or (out / f"{e.get('key')}.miss").exists())]
    if limit:
        todo = todo[:limit]

    st_index = _index_soundtrack(st_dirs) if (todo and not fmod_only) else {}

    def _label(e):
        return f"{(e.get('artist') or '?')} - {e.get('title') or e.get('songName') or '?'}"

    if dry_run:
        rows = [
            (str(e.get("key")), _label(e), _dry_run_queue_label(e, st_dirs, st_index, fmod_only=fmod_only))
            for e in todo
        ]
        return {"requests": len(entries), "todo": len(todo), "ok": 0, "miss": 0, "songs": rows}
    gamestate.refuse_if_running(allow=allow_running)

    ok = miss = 0
    songs = []
    with worker_session():
        for idx, e in enumerate(todo, 1):
            if not allow_running and gamestate.is_game_running():
                print("Warning: game launched; stopping queue processing cleanly.",
                      file=sys.stderr, flush=True)
                break
            key = str(e.get("key"))
            artist = (e.get("artist") or "").strip()
            title = (e.get("title") or e.get("songName") or "").strip()
            dur = e.get("durationSec") or e.get("duration") or 0
            if title.lower() in _PLACEHOLDER_TITLES:
                _write_no_bom(out / f"{key}.miss", "placeholder/untitled track; no lyrics fetched\n")
                miss += 1
                songs.append((key, _label(e), "SKIP"))
                continue
            lrc_p, miss_p = out / f"{key}.lrc", out / f"{key}.miss"
            timeline = _resolve_fmod_timeline(key, fmod_event=e.get("fmodEvent"))
            fmod_src = _find_fmod_source(key) if timeline is None else None
            if not fmod_only and timeline is None and fmod_src is None:
                synced = _fetch_synced_text(artist, title, dur)
                if synced:
                    text = synced.lstrip("\ufeff")
                    if not text.endswith("\n"):
                        text += "\n"
                    tags = "".join(f"[{k}:{v}]\n" for k, v in (("ti", title), ("ar", artist)) if v)
                    lrc_text = f"{tags}[by:dadtool (LRClib, built-in)]\n{text}"
                    if eff_transliterate:
                        lrc_text = transliterate_lrc(lrc_text)
                    _backup_existing(lrc_p)
                    _write_no_bom(lrc_p, lrc_text)
                    if miss_p.exists():
                        _backup_existing(miss_p)
                        miss_p.unlink()
                    ok += 1
                    songs.append((key, _label(e), "OK"))
                    continue

            # Timeline-aware multi-stem FMOD path
            if timeline and timeline.slices:
                bank_path = timeline.streams_bank
                n_bank_samples = len(_list_fmod_samples(bank_path))
                stems = _unique_timeline_stems(timeline)
                multi = len(stems) > 1
                lines_by_sample: dict[int, list[dict]] = {}
                words_by_sample: dict[int, list[dict]] = {}
                any_full_instrumental = False
                bank_fsb_holder: list[object] = []

                def _get_bank_fsb(bp: Path = bank_path):
                    if not bank_fsb_holder:
                        bank_fsb_holder.append(_open_fmod_fsb5(bp))
                    return bank_fsb_holder[0]

                for sidx, sname, sdur in stems:
                    ck, data = _lookup_ost_cache(ost_cache, bank_path, sname, sdur, n_bank_samples)
                    if data is None:
                        mp3_key = f"{key}__s{sidx}" if multi else key
                        try:
                            audio = _cached_fmod_audio(mp3_key, bank_path, sidx, sname, get_fsb=_get_bank_fsb)
                        except Exception as ex:  # noqa: BLE001
                            print(f"Warning: Failed to extract FMOD stem {sidx} for {key}: {ex}",
                                  file=sys.stderr, flush=True)
                            continue
                        print(f"[{idx}/{len(todo)}] ASR {key} [{sidx}:{sname}, {sdur:.1f}s]",
                              file=sys.stderr, flush=True)
                        t0 = time.monotonic()
                        try:
                            data = _run_worker(audio, title, artist, "off", model, asr_only=True)
                            print(f"[{idx}/{len(todo)}] done {key}[{sidx}] in {time.monotonic() - t0:.1f}s",
                                  file=sys.stderr, flush=True)
                        except Exception as ex:  # noqa: BLE001
                            print(f"Warning: ASR failed for {key}[{sidx}]: {ex}",
                                  file=sys.stderr, flush=True)
                            data = None
                        if data:
                            ost_cache[ck] = data
                            _save_ost_cache(ost_cache)

                    if data and data.get("lines"):
                        # Keep 1-3 line clips on multi-slice banks; reject full-song instrumentals cleanly
                        if not (data.get("instrumental") and (not multi or sdur >= 60.0)):
                            raw_words = data.get("words") or []
                            lines_by_sample[sidx] = split_long_lines(data["lines"], raw_words)
                            words_by_sample[sidx] = raw_words
                    elif data and data.get("instrumental") and not multi:
                        any_full_instrumental = True

                out_lines = (
                    [] if any_full_instrumental
                    else fmod_timeline.project_lines_to_timeline(
                        timeline.slices,
                        lines_by_sample,
                        words_by_sample=words_by_sample,
                        emit_clear_markers=len(timeline.slices) > 1,
                    )
                )
                if out_lines:
                    if eff_transliterate:
                        for ln in out_lines:
                            if ln["text"]:
                                ln["text"] = transliterate_line(ln["text"])
                    out_transcript = "\n".join(ln["text"] for ln in out_lines if ln["text"])
                    by_lbl = (
                        "dadtool ASR (built-in FMOD timeline) - DRAFT"
                        if timeline.is_spliced else "dadtool ASR (built-in FMOD) - DRAFT"
                    )
                    _backup_existing(lrc_p)
                    _write_no_bom(lrc_p, _format_lrc(title, artist, out_lines, by_lbl))
                    _write_no_bom(out / f"{key}.txt", out_transcript + "\n")
                    if miss_p.exists():
                        _backup_existing(miss_p)
                        miss_p.unlink()
                    ok += 1
                    songs.append((key, _label(e), "TL" if timeline.is_spliced else "ASR"))
                    continue

                if lrc_p.exists():
                    _backup_existing(lrc_p)
                    lrc_p.unlink()
                if miss_p.exists():
                    _backup_existing(miss_p)
                _write_no_bom(miss_p, "no online lyrics; not in soundtrack/FMOD (or instrumental)\n")
                miss += 1
                songs.append((key, _label(e), "MISS"))
                continue

            # Fallback: linear single-sample FMOD bank or configured OST file
            audio = None
            is_temp_audio = False
            bank_path = None
            ck = None
            sample_label = ""
            dur_label = "?"
            if fmod_src:
                bank_path, sample_idx, sample_name, _sample_dur = fmod_src
                sample_label = sample_name
                dur_label = f"{_sample_dur:.1f}s"
                n_bank_samples = len(_list_fmod_samples(bank_path))
                ck, cached_data = _lookup_ost_cache(
                    ost_cache, bank_path, sample_name, _sample_dur, n_bank_samples,
                )
                if cached_data is not None:
                    audio = bank_path
                else:
                    try:
                        audio = _cached_fmod_audio(key, bank_path, sample_idx, sample_name)
                        is_temp_audio = False
                    except Exception as ex:
                        print(f"Warning: Failed to extract FMOD bank for {key}: {ex}",
                              file=sys.stderr, flush=True)
                        audio = None

            if not audio and not fmod_only:
                audio = _find_soundtrack(title, st_dirs, index=st_index)
                if audio:
                    ck = str(audio)
                    sample_label = audio.name
                    dur_label = f"{dur:.1f}s" if dur else "?"

            if audio and ck:
                data = None
                try:
                    if ck in ost_cache:
                        data = ost_cache[ck]                       # reuse: this stream/file already ASR'd
                    else:
                        print(f"[{idx}/{len(todo)}] ASR {key} ({sample_label}, {dur_label})",
                              file=sys.stderr, flush=True)
                        t0 = time.monotonic()
                        try:
                            data = _run_worker(audio, title, artist, "off", model, asr_only=True)
                            print(f"[{idx}/{len(todo)}] done {key} in {time.monotonic() - t0:.1f}s",
                                  file=sys.stderr, flush=True)
                        except Exception as ex:  # noqa: BLE001
                            print(f"Warning: ASR failed for {key}: {ex}",
                                  file=sys.stderr, flush=True)
                            data = None
                        if data:
                            ost_cache[ck] = data
                            _save_ost_cache(ost_cache)             # persist so later chunks skip re-ASR
                finally:
                    if is_temp_audio and audio and audio.exists():
                        try:
                            audio.unlink()
                        except Exception as ex:
                            print(f"Warning: Failed to delete temporary audio file {audio}: {ex}",
                                  file=sys.stderr, flush=True)

                if data and not data.get("instrumental") and data.get("lines"):
                    source_lbl = "built-in FMOD" if bank_path else "built-in OST"
                    out_lines = split_long_lines(data["lines"], data.get("words"))
                    out_transcript = "\n".join(l["text"] for l in out_lines if l["text"]) or (data.get("transcript") or "")
                    if eff_transliterate:
                        for l in out_lines:
                            l["text"] = transliterate_line(l["text"])
                        if out_transcript:
                            out_transcript = "\n".join(transliterate_line(ln) for ln in out_transcript.splitlines())
                    _backup_existing(lrc_p)
                    _write_no_bom(lrc_p, _format_lrc(title, artist, out_lines,
                                                     f"dadtool ASR ({source_lbl}) - DRAFT"))
                    _write_no_bom(out / f"{key}.txt", out_transcript + "\n")
                    if miss_p.exists():
                        _backup_existing(miss_p)
                        miss_p.unlink()
                    ok += 1
                    d2 = data.get("duration") or 0
                    songs.append((key, _label(e), "ASR?" if (dur and abs(d2 - dur) > 5) else "ASR"))
                    continue
            if lrc_p.exists():
                _backup_existing(lrc_p)
                lrc_p.unlink()
            if miss_p.exists():
                _backup_existing(miss_p)
            _write_no_bom(miss_p, "no online lyrics; not in soundtrack/FMOD (or instrumental)\n")
            miss += 1
            songs.append((key, _label(e), "MISS"))
    return {"requests": len(entries), "todo": len(todo), "ok": ok, "miss": miss, "songs": songs}


# _normalize is defined above (near _index_soundtrack); used by both _index_soundtrack
# and remap for consistent title/artist normalization.


def remap(out_dir=None, *, dry_run: bool = False, allow_running: bool = False) -> dict:
    """Preserve lyrics across a built-in KEY change. For each newly-queued request whose
    <key>.lrc doesn't exist, find an orphaned <oldkey>.lrc whose [ti:]/[ar:] match the
    request and rename <oldkey>.{lrc,txt,words.json,offset} -> <newkey>.* -- keeping the
    player's F9/F10 .offset nudge + any proofing instead of re-fetching. Requests with no
    matching orphan are left for `--queue`. Imported-song lyrics (stable uniqueId keys) are
    never used as rename sources."""
    out = Path(out_dir) if out_dir else cache_dir()
    if not mod_installed(out):
        raise RuntimeError(f"lyrics target not found ({out}); the Marquee mod isn't installed")
    if not dry_run:
        gamestate.refuse_if_running(allow=allow_running)

    imported_keys = set()                      # never remap a valid imported song's lyrics away
    base = paths.imported_songs_dir()
    if base.exists():
        for d in base.iterdir():
            mj = d / "Meta.json"
            if mj.exists():
                try:
                    imported_keys.add(song_key(meta.read_meta(mj)[0]))
                except Exception:  # noqa: BLE001
                    pass

    orphans = {}                               # oldkey -> (norm_title, norm_artist)
    for p in out.glob("*.lrc"):
        if p.stem in imported_keys:
            continue
        ti, ar = _read_lrc_tags(p)
        if ti:
            orphans[p.stem] = (_normalize(ti), _normalize(ar))

    remapped, unmatched, used = [], [], set()
    for e in _read_queue(out):
        newkey = str(e.get("key") or "")
        if not newkey or (out / f"{newkey}.lrc").exists() or (out / f"{newkey}.miss").exists():
            continue                           # already resolved (has lyrics or known-miss)
        title = _normalize(e.get("title") or e.get("songName") or "")
        artist = _normalize(e.get("artist") or "")
        if not title:
            continue
        match = next((k for k, (ti, ar) in orphans.items()
                      if k != newkey and k not in used
                      and ti == title and (not artist or not ar or ar == artist)), None)
        if not match:
            unmatched.append((newkey, e.get("title")))
            continue
        moved = []
        for ext in (".lrc", ".en.lrc", ".txt", ".words.json", ".offset"):
            src, dst = out / f"{match}{ext}", out / f"{newkey}{ext}"
            if src.exists():
                if not dry_run:
                    if dst.exists():
                        dst.unlink()
                    src.rename(dst)
                moved.append(ext)
        if not dry_run:
            miss = out / f"{newkey}.miss"
            if miss.exists():
                miss.unlink()
        used.add(match)
        remapped.append((match, newkey, e.get("title"), ",".join(moved)))
    return {"remapped": remapped, "unmatched": unmatched}


def _lrcgen_python() -> str | None:
    p = _cfg().get("lrcgen_python")
    return p if p and Path(p).exists() else None


def song_key(m: dict) -> str:
    """The stable cache key, matching the mod's lyrics_resolver.lua cleanKey(): imported
    songs key on uniqueId; built-ins on the asset short-name. We only ever import."""
    uid = m.get("uniqueId")
    if uid in (None, 0, "0", ""):
        return (m.get("uEAssetName") or "unknown").rsplit(".", 1)[-1] or "unknown"
    return str(uid)


def _artist_title(m: dict) -> tuple[str, str]:
    """Split the song into (artist, title). songName is '<artist> - <title>' here, with a
    blank performedBy; honor performedBy[0] if a song ever has it."""
    name = (m.get("songName") or "").strip()
    perf = m.get("performedBy") or []
    if isinstance(perf, list) and perf:
        artist = str(perf[0]).strip()
        title = name.split(" - ", 1)[-1] if " - " in name else name
    elif " - " in name:
        artist, title = (p.strip() for p in name.split(" - ", 1))
    else:
        artist, title = "", name
    return artist, title


def worker_session(*, timeout: int = 1800):
    """Context manager reusing one persistent ``lrcgen_worker.py --serve`` process across jobs."""
    return worker.active_session(_LRCGEN_SESSION, name="lrcgen", default_timeout=timeout)


def _run_worker(audio, title, artist, reference, model, timeout: int = 1800, *, asr_only: bool = False) -> dict:
    py = _lrcgen_python()
    if not py or not WORKER.exists():
        raise RuntimeError("lyrics ASR unavailable: set 'lrcgen_python' in dad_config.json "
                           "to the lyrics venv python (and ensure scripts/lrcgen_worker.py exists)")
    threads = int(_cfg().get("lyrics_threads") or min(12, max(4, (os.cpu_count() or 8) // 2)))
    sess = _LRCGEN_SESSION.get()
    if sess is not None:
        cmd = [
            py, str(WORKER), "--serve", "--model", model,
            "--models-dir", str(MODELS_DIR), "--threads", str(threads),
        ]
        res = sess.request(
            cmd,
            {
                "audio": str(audio),
                "title": title,
                "artist": artist,
                "reference": reference,
                "asr_only": bool(asr_only),
            },
            timeout=timeout,
        )
        if res.get("error"):
            raise RuntimeError(f"lrcgen worker failed: {res['error']}")
        return res

    cmd = [py, str(WORKER), "--audio", str(audio), "--title", title, "--artist", artist,
           "--reference", reference, "--model", model, "--models-dir", str(MODELS_DIR),
           "--threads", str(threads)]
    if asr_only:
        cmd.append("--asr-only")
    creationflags = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) if sys.platform == "win32" else 0
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=timeout, creationflags=creationflags)
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError(f"lrcgen worker failed: {(out.stderr or '').strip()[-400:]}")
    return json.loads(out.stdout.strip().splitlines()[-1])  # last line == the JSON


def _backup_existing(path: Path) -> None:
    if path.exists():
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        (BACKUP_DIR / f"{path.name}.{ts}.bak").write_bytes(path.read_bytes())


_KAKASI = None
_ANYASCII = None


def _get_kakasi():
    global _KAKASI
    if _KAKASI is None:
        import pykakasi
        _KAKASI = pykakasi.kakasi()
    return _KAKASI


def _get_anyascii():
    global _ANYASCII
    if _ANYASCII is None:
        import anyascii
        _ANYASCII = anyascii.anyascii
    return _ANYASCII


_KO_LEAD = ["g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h"]
_KO_VOWEL = ["a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi", "yu", "eu", "ui", "i"]
_KO_TAIL = ["", "k", "k", "k", "n", "n", "n", "t", "l", "k", "m", "l", "l", "l", "p", "l", "m", "p", "p", "t", "t", "ng", "t", "t", "k", "t", "p", "t"]
_KO_LIAISON = {
    1: ("", "g"), 2: ("", "kk"), 3: ("k", "s"), 4: ("", "n"), 5: ("n", "j"),
    6: ("n", ""), 7: ("", "d"), 8: ("", "r"), 9: ("l", "g"), 10: ("l", "m"),
    11: ("l", "b"), 12: ("l", "s"), 13: ("l", "t"), 14: ("l", "p"), 15: ("l", ""),
    16: ("", "m"), 17: ("", "b"), 18: ("p", "s"), 19: ("", "s"), 20: ("", "ss"),
    21: ("ng", ""), 22: ("", "j"), 23: ("", "ch"), 24: ("", "k"), 25: ("", "t"),
    26: ("", "p"), 27: ("", ""),
}
_KO_K_TAILS = {1, 2, 3, 9, 24}
_KO_T_TAILS = {7, 19, 20, 22, 23, 25, 27}
_KO_P_TAILS = {14, 17, 18, 26}
_KO_L_TAILS = {8, 11, 12, 13, 15}
_KO_NASAL_LEADS = {2, 6}
_KO_ASPIRATE_MAP = {0: "k", 3: "t", 7: "p", 12: "ch"}
_KO_TAIL_ASPIRATE_H = {1: "k", 2: "k", 7: "t", 17: "p", 22: "ch"}
_KO_PALATAL_VOWELS = {2, 3, 6, 7, 12, 17, 20}
_SCRIPT_RUN_RE = re.compile(r"([\u3040-\u309f\u30a0-\u30ff\u4e00-\u9faf]+|[\uac00-\ud7a3]+)")
_JA_CHAR_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9faf]")
_MULTI_SPACE_RE = re.compile(r" +")
_LRC_META_TAG_RE = re.compile(r"^\s*\[([a-zA-Z]+):(.*)\]\s*$")
_LRC_TIME_LINE_RE = re.compile(r"^\s*((?:\[\d{1,2}:\d{2}(?:\.\d{1,3})?\])+)(.*)$")


def is_japanese(text: str) -> bool:
    # Check for Hiragana, Katakana, or CJK Unified Ideographs (Kanji)
    return bool(_JA_CHAR_RE.search(text))


def romanize_korean(word: str) -> str:
    """Phonetic Korean Revised Romanization with liaison, aspiration, and assimilation."""
    if not word:
        return ""
    syls = []
    for ch in word:
        code = ord(ch)
        if 0xAC00 <= code <= 0xD7A3:
            c = code - 0xAC00
            syls.append((c // 588, (c % 588) // 28, c % 28))
        else:
            syls.append(ch)
    if any(not isinstance(s, tuple) for s in syls):
        out_parts: list[str] = []
        buf: list[str] = []
        for ch in word:
            if 0xAC00 <= ord(ch) <= 0xD7A3:
                buf.append(ch)
            else:
                if buf:
                    out_parts.append(romanize_korean("".join(buf)))
                    buf.clear()
                out_parts.append(ch)
        if buf:
            out_parts.append(romanize_korean("".join(buf)))
        return "".join(out_parts)

    n = len(syls)
    leads = [_KO_LEAD[s[0]] for s in syls]
    vowels = [_KO_VOWEL[s[1]] for s in syls]
    tails = [_KO_TAIL[s[2]] for s in syls]

    for i in range(n - 1):
        t = syls[i][2]
        if t == 0:
            continue
        nl = syls[i + 1][0]
        nv = syls[i + 1][1]
        if nl == 11:  # silent ㅇ onset -> liaison / palatalization
            if t == 7 and nv in _KO_PALATAL_VOWELS:
                tails[i], leads[i + 1] = "", "j"
            elif t == 25 and nv in _KO_PALATAL_VOWELS:
                tails[i], leads[i + 1] = "", "ch"
            else:
                tails[i], leads[i + 1] = _KO_LIAISON[t]
        elif t in (6, 15, 27) and nl in _KO_ASPIRATE_MAP:  # ㅎ coda + ㄱ/ㄷ/ㅂ/ㅈ
            tails[i] = "n" if t == 6 else ("l" if t == 15 else "")
            leads[i + 1] = _KO_ASPIRATE_MAP[nl]
        elif nl == 18 and t in _KO_TAIL_ASPIRATE_H:  # ㄱ/ㄷ/ㅂ/ㅈ coda + ㅎ onset
            tails[i] = ""
            leads[i + 1] = _KO_TAIL_ASPIRATE_H[t]
        elif nl in _KO_NASAL_LEADS:
            if t in _KO_K_TAILS:
                tails[i] = "ng"
            elif t in _KO_T_TAILS:
                tails[i] = "n"
            elif t in _KO_P_TAILS:
                tails[i] = "m"
            elif t in _KO_L_TAILS and nl == 2:
                tails[i], leads[i + 1] = "l", "l"
        elif nl == 5:  # ㄹ onset assimilation
            if t in (4, 5, 6) or t in _KO_L_TAILS:
                tails[i], leads[i + 1] = "l", "l"
            elif t in _KO_K_TAILS:
                tails[i], leads[i + 1] = "ng", "n"
            elif t in _KO_P_TAILS:
                tails[i], leads[i + 1] = "m", "n"
            elif t in (16, 21):
                leads[i + 1] = "n"

    out: list[str] = []
    for i in range(n):
        part = leads[i] + vowels[i] + tails[i]
        if i > 0:
            if tails[i - 1].endswith("n") and leads[i].startswith("g"):
                out.append("-")
            elif not tails[i - 1] and not leads[i]:
                out.append("-")
        out.append(part)
    return "".join(out)


_UE5_PUNCT_TRANS = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2013": "-",
    "\u2014": "-",
    "\u2026": "...",
})


def _transliterate_other(text: str) -> str:
    """Keep Basic Latin + Latin-1/Ext-A accents UE5 Roboto renders; ASCII-fold higher scripts."""
    norm = text.translate(_UE5_PUNCT_TRANS)
    if norm.isascii():
        return norm
    aa = _get_anyascii()
    out: list[str] = []
    for ch in norm:
        o = ord(ch)
        if o <= 0x017F and ch != "\u00ad":
            out.append(ch)
        else:
            out.append(aa(ch))
    return "".join(out)


def transliterate_line(line: str) -> str:
    """Convert Japanese to Romaji, Korean to Revised Romanization, preserving UE5 Latin accents."""
    if not line:
        return ""
    if line.isascii():
        return line if "  " not in line else _MULTI_SPACE_RE.sub(" ", line)

    parts: list[str] = []
    k = None
    prev_kind: str | None = None
    for tok in _SCRIPT_RUN_RE.split(line):
        if not tok:
            continue
        ch0 = tok[0]
        if "\uac00" <= ch0 <= "\ud7a3":
            rom = romanize_korean(tok)
            if parts and parts[-1] and parts[-1][-1].isalnum():
                parts.append(" ")
            parts.append(rom)
            prev_kind = "ko"
        elif is_japanese(ch0):
            if k is None:
                k = _get_kakasi()
            ja = " ".join(item["hepburn"] for item in k.convert(tok) if item.get("hepburn") and item["hepburn"].strip())
            if parts and parts[-1] and not parts[-1][-1].isspace():
                parts.append(" ")
            parts.append(ja)
            prev_kind = "ja"
        else:
            asc = _transliterate_other(tok)
            if asc and prev_kind in ("ko", "ja") and asc[0].isalnum():
                parts.append(" ")
            parts.append(asc)
            prev_kind = "other"

    return _MULTI_SPACE_RE.sub(" ", "".join(parts))


def transliterate_lrc(text: str) -> str:
    """Apply transliteration to an entire LRC block, preserving timestamps and tag formats."""
    out_lines = []
    for line in text.splitlines():
        # Match metadata tag: [ti:Title]
        meta_m = _LRC_META_TAG_RE.match(line)
        if meta_m:
            tag, val = meta_m.group(1), meta_m.group(2)
            trans_val = transliterate_line(val)
            out_lines.append(f"[{tag}:{trans_val}]")
            continue

        # Match timed lyric: [01:23.45] lyric text
        time_m = _LRC_TIME_LINE_RE.match(line)
        if time_m:
            stamps = time_m.group(1)
            lyric_text = time_m.group(2)
            trans_lyric = transliterate_line(lyric_text)
            out_lines.append(f"{stamps}{trans_lyric}")
            continue

        # Fallback
        out_lines.append(transliterate_line(line))

    return "\n".join(out_lines) + "\n"


def _format_lrc(title: str, artist: str, lines: list[dict], by: str = BY_TAG) -> str:
    head = []
    if title:
        head.append(f"[ti:{title}]")
    if artist:
        head.append(f"[ar:{artist}]")
    head += [f"[by:{by}]", ""]
    body = [f"[{_ts(l['t'])}]{l['text']}" for l in lines]
    return "\n".join(head + body) + "\n"


def generate(folder: str, *, reference: str = "auto", timing: str | None = None,
             model: str | None = None, out_dir=None, allow_running: bool = False,
             transliterate: bool = False, verify_sync: bool | None = None,
             probe: dict | None = None, asr_only: bool = False) -> dict:
    """Generate (or refresh) the .lrc for an imported song folder. Writes into the mod
    cache (or out_dir). Refuses while the game is running unless allow_running."""
    gamestate.refuse_if_running(allow=allow_running)

    out = Path(out_dir) if out_dir else cache_dir()
    if not mod_installed(out):
        raise RuntimeError(f"lyrics target not found ({out}); the Marquee mod isn't installed "
                           "(pass out_dir to override)")

    base = paths.imported_songs_dir() / folder
    m, _ = meta.read_meta(base / "Meta.json")
    audio = base / "Audio.ogg"
    if not audio.exists():
        raise FileNotFoundError(audio)

    key = song_key(m)
    artist, title = _artist_title(m)
    cfg = _cfg()
    model = model or cfg.get("lyrics_model") or "large-v3"
    timing = timing or cfg.get("lyrics_timing_model") or "auto"
    start_off = float(m.get("startSongOffset") or 0.0)
    end_off = float(m.get("endSongOffset") or 0.0)
    eff_transliterate = transliterate or cfg.get("transliterate_lyrics", False)
    eff_verify = bool(cfg.get("zero_trust_lyrics_sync", True)) if verify_sync is None else bool(verify_sync)

    out.mkdir(parents=True, exist_ok=True)
    lrc_p = out / f"{key}.lrc"
    txt_p = out / f"{key}.txt"
    words_p = out / f"{key}.words.json"
    miss_p = out / f"{key}.miss"

    # Zero-Trust Online Path: verify online candidates directly against game-time audio probes
    accepted_online = None
    sync_verdict = None
    if not asr_only and reference != "off" and eff_verify and timing == "auto":
        from . import sync_verify

        if probe is None:
            probe = sync_verify.probe_one(audio, start_off, end_off)
        audio_dur = float(probe.get("duration") or 0.0)
        if reference == "auto":
            ref_ar, ref_ti = artist, title
        elif " - " in reference:
            ref_ar, ref_ti = (p.strip() for p in reference.split(" - ", 1))
        else:
            ref_ar, ref_ti = artist, reference

        cands = iter_online_candidates(ref_ar, ref_ti, audio_dur)
        rejected_any = False
        first_unverifiable = None
        for raw_lrc, cdur, _tname in cands:
            cand_lines = parse_lrc_lines(raw_lrc)
            if not cand_lines:
                continue
            ev = sync_verify.evaluate_sync(probe, cand_lines, raw_candidate=True)
            v = ev["verdict"]
            if v == "OK":
                accepted_online = (cand_lines, "audio-verified", "dadtool (online synced LRC, audio-verified)", "OK")
                break
            if v == "SHIFTED":
                shifted = sync_verify.shift_lrc_lines(cand_lines, ev["shift_s"])
                accepted_online = (
                    shifted,
                    "audio-aligned",
                    f"dadtool (online synced LRC, audio-aligned {ev['shift_s']:+.2f}s)",
                    "SHIFTED",
                )
                break
            if v in ("WRONG_SONG", "DRIFT"):
                rejected_any = True
                continue
            if v == "UNVERIFIABLE" and first_unverifiable is None:
                first_unverifiable = (cand_lines, cdur)

        if accepted_online is None and first_unverifiable is not None and not rejected_any:
            cand_lines, cdur = first_unverifiable
            first_t = float(cand_lines[0]["t"]) if cand_lines else 0.0
            album_timed = (
                start_off > 0.3 and cdur > 0 and audio_dur > 0
                and first_t < start_off
                and abs(cdur - (audio_dur - start_off)) + 0.3 < abs(cdur - audio_dur)
            )
            if not album_timed and start_off > 0:
                cand_lines = [
                    {**ln, "t": max(0.0, round(ln["t"] - start_off, 2))}
                    for ln in cand_lines
                    if round(ln["t"] - start_off, 2) >= 0.0
                ]
                eff_t = "subtract-start-offset"
            else:
                eff_t = "file"
            if cand_lines:
                accepted_online = (cand_lines, eff_t, "dadtool (online synced LRC, unverified)", "UNVERIFIABLE")

    if accepted_online is not None:
        lines, eff_timing, by, sync_verdict = accepted_online
        words = []
        src = "online"
        data = {
            "language": probe.get("lang") if probe else None,
            "transcript": "\n".join(ln["text"] for ln in lines),
            "corrected": 0,
            "reconciled": True,
            "dropped": 0,
        }
    else:
        run_asr_only = asr_only or (reference != "off" and eff_verify and timing == "auto")
        data = _run_worker(audio, title, artist, reference, model, asr_only=run_asr_only)
        if data.get("instrumental"):
            _backup_existing(lrc_p)
            if lrc_p.exists():
                lrc_p.unlink()
            _write_no_bom(miss_p, "instrumental: no vocal lyrics detected by ASR\n")
            return {"key": key, "instrumental": True, "out": str(miss_p), "title": title}

        src = data.get("source", "asr")
        online_dur = float(data.get("online_duration") or 0.0)
        audio_dur = float(data.get("duration") or 0.0)
        first_t = float(data["lines"][0]["t"]) if data.get("lines") else 0.0
        album_timed = (
            src == "online" and start_off > 0.3 and online_dur > 0 and audio_dur > 0
            and first_t < start_off
            and abs(online_dur - (audio_dur - start_off)) + 0.3 < abs(online_dur - audio_dur)
        )
        if timing == "auto":
            if src != "online":
                # Audio.ogg on disk is untrimmed while game timeline starts at startSongOffset
                eff_timing = "subtract-start-offset" if start_off > 0.0 else "file"
            else:
                eff_timing = "file" if album_timed else "subtract-start-offset"
        else:
            eff_timing = timing

        lines = data["lines"]
        words = data.get("words") or []
        if eff_timing == "subtract-start-offset" and start_off > 0.0:
            for l in lines:
                l["t"] = max(0.0, round(l["t"] - start_off, 2))
            lines = [l for l in lines if l["t"] >= 0.0]
            for w in words:
                w["start"] = max(0.0, round(w["start"] - start_off, 3))
                w["end"] = max(0.0, round(w["end"] - start_off, 3))

        if src == "online":
            by = ("dadtool (online synced LRC, album-timed)" if eff_timing == "file"
                  else "dadtool (online synced LRC, trim-corrected)")
        else:
            by = BY_TAG

    if eff_transliterate:
        for l in lines:
            l["text"] = transliterate_line(l["text"])
        for w in words:
            w["word"] = transliterate_line(w["word"])
        if data.get("transcript"):
            data["transcript"] = "\n".join(transliterate_line(ln) for ln in data["transcript"].splitlines())

    _backup_existing(lrc_p)
    _write_no_bom(lrc_p, _format_lrc(title, artist, lines, by))
    _write_no_bom(txt_p, (data.get("transcript") or "") + "\n")
    if words:
        _write_no_bom(words_p, json.dumps(words, ensure_ascii=False, indent=2))
    # Clear a stale .miss so the new lyrics aren't hidden. Do NOT touch <key>.offset: per
    # Marquee's spec that's the player's live F9/F10/F11 fine-tune, not ours to remove.
    if miss_p.exists():
        _backup_existing(miss_p)
        miss_p.unlink()

    return {"key": key, "instrumental": False, "out": str(lrc_p), "title": title, "artist": artist,
            "source": src, "lines": len(lines), "language": data.get("language"),
            "corrected": data.get("corrected"), "reconciled": data.get("reconciled"),
            "dropped": data.get("dropped"), "timing": eff_timing, "start_off": start_off,
            "sync_verdict": sync_verdict}

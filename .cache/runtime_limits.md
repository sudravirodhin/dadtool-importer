# Runtime Limits, Config & Safety Contracts
Sources: `dadtool/{paths,gamestate,writer,tracker,lyrics,metadata,analyzer,backup,cache}.py`, `scripts/{beat_this_worker,lrcgen_worker}.py`, `dad_config.example.json`, `AGENTS.md`

## 1. Runtime, Isolated Envs & Config (`dad_config.json`, gitignored)
- **Host**: Windows 11, Python 3.12 (`.venv`). `dadtool/paths.py` is the ONLY game-dir resolver (`DAD_SAVED_DIR` > `dad_config.json:saved_dir` > `%LOCALAPPDATA%\Pagoda\Saved`).
- **`beat_this` worker**: conda env `dad-beat` (py3.11 + CPU torch + `beat_this`); `tracker.py` -> `scripts/beat_this_worker.py` (`--serve` JSONL or single-shot, `timeout=900s`, `librosa` fallback).
- **`lrcgen` worker**: isolated venv (`lyrics_lab/.venv`, `faster-whisper` int8/CPU, no torch; models in `lyrics_lab/models`); `lyrics.py` -> `scripts/lrcgen_worker.py` (`--serve` JSONL or `--audio`, `timeout=1800s`). **VAD OFF** (`vad_filter=False` — Silero drops ~50% vocals on dense EDM); uses `STOCK` + dominant-script filters.
- **`sync_probe` worker**: `lyrics_lab/.venv` (`faster-whisper small`); `sync_verify.py` -> `scripts/sync_probe_worker.py` (`--batch` or `--serve` JSONL, `timeout=1800s`).
- **Audio / Fingerprinting**: bundled `imageio-ffmpeg` (avoids `libmpg123` MP3 crash); Chromaprint `fpcalc` via `FPCALC` env var (`metadata.py:102`).

| `dad_config.json` Key | Purpose / Rule |
|---|---|
| `saved_dir` | `Pagoda\Saved` override (else `DAD_SAVED_DIR` or `%LOCALAPPDATA%\Pagoda\Saved`) |
| `game_install_dir` | Game install root (derives Marquee cache, FMOD banks, DLLs; required if `lyrics_cache_dir` unset) |
| `game_exe`, `shipping_exe` | `Pagoda.exe` (PE FileVersion fallback) & `PagodaSteam-Win64-Shipping.exe` |
| `steam_appid`, `steam_appmanifest` | `3404260`; `appmanifest_3404260.acf` for live `buildid` |
| `beat_this_python`, `lrcgen_python` | Python executables for `dad-beat` conda & `lyrics_lab/.venv` |
| `acoustid_api_key`, `fpcalc_path` | **SECRET** AcoustID key (never commit/echo) + `fpcalc` binary path |
| `auto_generate_challenge`, `auto_generate_lyrics` | `true` -> auto-create Challenge / draft `.lrc` on import/reimport |
| `lyrics_cache_dir`, `lyrics_model` | Override Marquee `data\lyrics\` dir; Whisper model (`"large-v3"`) |
| `lyrics_timing_model`, `transliterate_lyrics` | `"auto"`/`"file"`/`"subtract-start-offset"`; `true` -> Romaji/ASCII |
| `soundtrack_dirs` | OST dir list for built-in ASR fallback |
| `version_baseline` | `{steam_build_id, exe_file_version, captured}` — `26577163` / `CL-35298` (`2026-11-12`) |

## 2. Write Safety Gates & Caching
- **Game-running guard** (`gamestate.py:24-49,101-107`): retries `tasklist /FO CSV /NH` 3× requiring `>= 5` lines (`MIN_PLAUSIBLE_PROCS=5`); matches `pagoda`/`deadasdisco`/`dead as disco` (not `Discord`). Prefer `gamestate.refuse_if_running()`.
- **Version & canary gate** (`writer.py:23-34,114-155`): `preflight()` blocks writes if live `buildid` != `version_baseline.steam_build_id` or `Overkill (Acoustic Version) - Colin Hay/Meta.json` fails `REQUIRED_KEYS` checks (`CANARY_SONG`). On patch: `revalidate` -> A/B test -> update `version_baseline` -> `restore`.
- **Backups** (`backup.py:21-48`): `backup_saved()` copies entire `Saved` tree to `backups/saved_<ts>/` and checks `(file_count, total_bytes)` match. Never prune across game versions.
- **Startup-only load**: Game reads `ImportedSongs`, `Playlists`, `UserChallenges`, `.lrc` once at launch — full restart required after writes.
- **Caches (`cache/`)**: `analysis_cache.json` keyed by `src:<originalAudioFileHash>` (fallback `ogg:<sha256[:32]>`) invalidated on `game_build_id`, `FORMAT.md` SHA-256[:16], or `ANALYZER_VERSION=10` (`analyzer.py:28`); `beat_cache.json` (~1.7 MB, coalesced flush in `beat_session`) keyed by `Audio.ogg` SHA-256[:24]; `challenge_profiles.json` keyed by folder + `Audio.ogg` `(size, mtime_ns)`; `lyrics_ost_asr.json` caches OST/FMOD ASR.

## 3. Windows, Network & Operational Hazards
- **Subprocess encoding**: Pass `encoding="utf-8", errors="replace"` on all `subprocess.run` calls (cp1252 crashes on non-ASCII paths).
- **PowerShell `[bracket]` trap**: Folders like `[DDR] Tsugaru` break PS wildcards; use Python for I/O or `-LiteralPath`. Call `gh.exe` via `& "<GH_CLI_PATH>"` (from `.env`, not on PATH).
- **Reaper (~18–20 min)**: Background tasks die silently around 18–20 min; chunk with `--limit N` (`watch --once`, `lyrics --all`, `lyrics --queue`) and verify disk counts. Dense tracks can hit the `1800s` ASR timeout.
- **AcoustID**: `0.34s` delay (~3 req/s, `cli.py:11`); rejects `score < 0.5` and variant mismatches (`live`/`remix`/`acoustic`/`instrumental`/`karaoke`/`cover`/`tribute`/`demo`).

## 4. Lyrics & Marquee Sister-Mod Contract (`dadtool-marquee-hud`)
- **Contract**: Writes `<key>.{lrc,txt,words.json,miss}` to `...\ue4ss\Mods\Marquee\Scripts\data\lyrics\`; `<key>` = `uniqueId` (imported) or asset short-name (built-in), matching `lyrics_resolver.lua cleanKey()`.
- **File rules**: `.lrc` MUST be **UTF-8 no BOM, LF** (BOM breaks `[ti:]`). **NEVER touch `<key>.offset`** (player live F9/F10/F11 nudge; `--remap` renames orphaned `<oldkey>.*`).
- **Timing**: `file` (ASR on trimmed `Audio.ogg`, 0-based) vs `subtract-start-offset` (online LRClib/syncedlyrics); `auto` chooses per source.
- **Pipeline**: Reads `_catalog.jsonl` (fallback `_requests.jsonl`) -> LRClib (`DURATION_TOLERANCE_S=8`, `lyrics.py:109`) -> `syncedlyrics` -> FMOD bank (`MX_<key[3:]>.streams.bank` via `fsb5` + ctypes preloading game `libogg_64.dll`/`libvorbis_64.dll`) or `soundtrack_dirs` ASR -> `.miss`. `--romaji` / `transliterate_lyrics` runs `pykakasi` Hepburn + `anyascii`.
- **Proofing & mod updates**: Outputs are drafts (proof `.txt`; for alternate arrangements run `--reference off` first, then `--reference "Artist - Title"`). Updates break UE4SS AOB scans (`UE4SS.log`); `CL-29008` crash (`dadtool-marquee-hud#2`) is upstream UE4SS — do not re-investigate.

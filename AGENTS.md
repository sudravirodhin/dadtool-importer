# AGENTS.md — dadtool (`dadtool-importer`)

Offline beat-sync, song importer, playlist/challenge builder, and `.lrc` lyrics producer for *Dead as Disco* (Brain Jar Games, UE5 early access). Rewrites undocumented per-song save files directly on Windows 11 / Python 3.12. Companion consumer: **Marquee** HUD mod (`sudravirodhin/dadtool-marquee-hud`).

---

## 1. Token-Efficiency & Reuse Rules (PRIORITY #1)

1. **Read `.cache/` FIRST**: Open `.cache/codebase_index.md` before scanning `dadtool/` or `scripts/`.
2. **Scope searches strictly**: Search only `dadtool/`, `scripts/`, and `.cache/`. Never search repo root blindly; `.ignore` excludes `backups/`, `audio/`, `lyrics_lab/`, `.venv/`, `cache/`, `previews/`, `tools/`, `dad_config.json`, media, binaries, and `.lrc`/`.miss`/`.offset`.
3. **Read targeted line ranges**: Use exact `sym:Line` slices from `.cache/codebase_index.md` or `.cache/format_index.md`. Avoid reading large files whole (`cli.py` 1100L, `lyrics.py` 804L, `analyzer.py` 379L).
4. **Reuse Before Creating**: Check **Shared Helpers** in `.cache/codebase_index.md` (`paths`, `meta`, `gamestate`, `backup`, `cache`, `overrides`, `sources`, `snapshot`) before writing new helpers or wrappers. Reuse/extend canonical utilities first.
5. **Batch parallel calls**: Group independent searches, reads, and edits in the same turn; never repeat unchanged reads.
6. **Refresh cache after source edits**: Run `.venv\Scripts\python.exe scripts/refresh_cache.py`. Update `.cache/runtime_limits.md` or `.cache/format_index.md` only when config, workers, or game formats change.

## 2. Cache Index

| Cache File | Purpose | Open When |
|---|---|---|
| `.cache/codebase_index.md` | Auto-generated map of all `.py` modules, exports (`sym:Line`), **Shared Helpers**, **Duplicate Radar**, CLI & boundaries | **Start of every code/audit task** |
| `.cache/runtime_limits.md` | Isolated envs (`dad-beat`, `lrcgen`), 18 config keys, safety gates, Windows hazards, Marquee `.lrc` contract | Before editing workers, paths, safety checks, lyrics, or subprocess/IO paths |
| `.cache/format_index.md` | Line directory into `FORMAT.md` & `challenge_vocab.json`, `.bjpl` binary layout, `.ucas` enemy pools | Before editing `meta`, `writer`, `playlist`, `challenge`, or `FORMAT.md` |

## 3. Non-Negotiable Safety Rules

1. **Direct-write is the whole point.** Beat-sync goes straight into each song's `Meta.json`; never pivot to an indirect/in-game-only approach.
2. **Never write while the game is running.** Check `Pagoda.exe` / `PagodaSteam-Win64-Shipping.exe` via `dadtool.gamestate.refuse_if_running()` (retried `tasklist`) and refuse if running.
3. **Back up the entire `Saved` dir before every write** (`dadtool.backup.backup_saved()`) into gitignored `backups/` with file+byte count verification. **Never prune backups across game versions.**
4. **Verify every write by re-reading** the target file and comparing written fields + encoding (`UTF-8` pure ASCII vs `UTF-16LE+BOM` non-ASCII).
5. **Gate writes on any game update.** `dad revalidate` checks live Steam `buildid` + `Meta.json` canary. Re-run Phase 1 A/B validation in-game and update `dad_config.json:version_baseline` before writing again.
6. **Human is hands in-game.** Give exact numbered steps and wait for in-game editor checks, playback, or HUD verification.
7. **Secrets, copyright & player state:** Never commit/echo `dad_config.json` (AcoustID key), `.env`, binaries, or copyrighted lyrics (`lyrics_lab/{models,out,backup_existing}`, `reference_lyrics*.txt`). **Never touch `<key>.offset`** (player live F9/F10/F11 nudge). **Never apply `DoubleTime` to `BPM >= 175`** (`challenge.py`).

## 4. Runtime Baseline, Commands & Conventions

- **Repo & Identity**: `github.com/sudravirodhin/dadtool-importer` (MIT); dev **Gregory Conroy** (`@sudravirodhin`); not affiliated with Brain Jar Games. Sister repo: `dadtool-marquee-hud` (`CL-29008` crash = `sudravirodhin/dadtool-marquee-hud#2`, upstream UE4SS — do not re-investigate here).
- **Version & Baseline**: **`v0.3.0`** (in-game validated on UE `5.8.4`, Steam build **`27436973`**, `CL-37485`, `2026-12-16` (prior `27311835` / `CL-37209`) with Marquee `v0.5.0`). Post-patch: `revalidate` -> `restore` -> `batch` -> `diagnose.py`.
- **Environments & CLI**: `.venv` (Python 3.12), `dad-beat` conda (`beat_this_python`), `lyrics_lab/.venv` (`lrcgen_python`). Run `.venv\Scripts\python.exe -m dadtool.cli <cmd>` (or `dad.cmd` / `watch.cmd`).
- **Windows & Long-Run Rules**: All subprocesses pass `encoding="utf-8", errors="replace"`. Use Python for `[bracket]` song paths (PS wildcard trap). Call `gh.exe` via `& "<GH_CLI_PATH>"` from `.env`. Chunk long jobs (`--limit N`) — background tasks die ~18–20 min in; verify disk counts.
- **Commits**: End commit messages dynamically with the active model/agent: `Co-Authored-By: <Model Name> <noreply@domain.com>`. Keep `README.md` and `AGENTS.md` build baseline in sync.

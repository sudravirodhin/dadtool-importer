<div align="center">
  <h1>dadtool-importer</h1>
  <p><i>Offline beat-sync, end-to-end song importer, procedural challenges &amp; synced lyrics CLI for <b>Dead as Disco</b></i></p>
  <p>
    <a href="#companion-mod">Companion Mod</a> ·
    <a href="#what-it-does">What It Does</a> ·
    <a href="#setup">Setup</a> ·
    <a href="#usage">Usage</a> ·
    <a href="#how-it-works">How It Works</a> ·
    <a href="#project-layout">Layout</a> ·
    <a href="FORMAT.md">Save Format</a>
  </p>
</div>

---

A Windows CLI (`dadtool`) that analyzes a track's beat **offline** and writes the sync data
**straight into *Dead as Disco*'s per-song save metadata** — so you never have to use the
in-game tap-calibration tool. It also imports songs end to end (transcode → auto-named →
loudness-normalized → beat-synced), generates procedural challenges and `.bjpl` playlists,
and builds synced `.lrc` lyrics for both imported and built-in songs.

While the game has its own built-in auto-BPM estimation and manual tap calibration,
**dadtool-importer** handles beat tracking externally using transformer neural nets and
drift-criterion multi-tempo section fitting, landing roughly **2× tighter than hand-tapping**
without drifting over a full song. It pairs directly with the companion
**[Marquee HUD mod](https://github.com/sudravirodhin/dadtool-marquee-hud)** to deliver synced
`.lrc` karaoke lyrics with optional Romaji/ASCII transliteration.

> ✅ **Status — Verified In-Game (`v0.3.0`, Steam build `27436973` / `CL-37485` hotfix & `27311835` / `CL-37209`, UE `5.8.4`).** Tested on Windows 11 / Python 3.12 with **[Marquee](https://github.com/sudravirodhin/dadtool-marquee-hud) `v0.5.0`** — beat-sync writes, native `DT_IncursionDefs` procedural challenges, `.bjpl` playlists, FMOD audio extraction, and built-in + imported synced `.lrc` lyrics verified in-game.

## Companion Mod

This tool works hand-in-hand with **[Marquee (`dadtool-marquee-hud`)](https://github.com/sudravirodhin/dadtool-marquee-hud)**. While `dadtool` handles offline beat tracking, song importing, procedural challenges, and `.lrc` generation, Marquee runs in-game to provide the synced karaoke lyrics bar, live Personal Best HUD, career stats, and progression.

## What it does

- **Writes beat-sync directly** into each song's `Meta.json` — tempo, beat offset,
  tempo-change sections, and silence trim — replacing in-game estimation and tap calibration.
- **Imports songs end to end:** transcodes audio to 48 kHz Ogg Vorbis, creates the
  `ImportedSongs/` folder the game expects, and writes a synced `Meta.json`.
- **Tracks tempo with high precision** using `beat_this` (CPJKU), including true
  downbeats, per-section tempo changes, and automatic half-time-shift correction.
- **Produces synced `.lrc` lyrics** for [Marquee](https://github.com/sudravirodhin/dadtool-marquee-hud):
  zero-trust audio-verified LRClib lookup (`faster-whisper` `small` 3-window word probes in
  game-time coordinates) or local `large-v3` ASR with Romaji/Korean/accented-Latin
  transliteration for imported songs, plus **FMOD-first timeline & splice extraction**
  (`.bank` + `.streams.bank`, including stereo `PCM16` stems, `WAIT`/`TLNB` trim-in offsets,
  and spliced Story / Boss Remix timelines) for built-in songs.
- **Generates custom challenges** procedurally with multi-feature musical-arc pacing (native UE `5.8.4` `DT_IncursionDefs` 19-enemy waves, `22` balanced arenas + color palettes, selective `ArenaSwap`, and curated Help/Hinder modifiers).
- **Auto-builds playlists (`.bjpl`)** grouped by embedded album tags.
- **Names songs automatically** via AcoustID audio fingerprinting (MusicBrainz majority vote),
  falling back to file tags and filename.
- **Normalizes loudness** cleanly to a consistent −14 LUFS.
- **Runs as a watch daemon** (`watch`) that auto-imports audio dropped into `audio/pending/`.
- **Enforces strict write safety gates:** game-running refusal, timestamped full `Saved`
  backups before every write, Steam build + format-canary checks, verify-by-reread, and
  per-song pins in `overrides.json`.

## Requirements

- **Windows 11** (Windows save paths, `tasklist` checks, FMOD Ogg/Vorbis DLLs) and **Python 3.12**.
- A **separate conda/Miniforge env for the beat tracker** (`dad-beat`) — `beat_this` needs PyTorch (CPU-only works fine).
- *Optional, for synced lyrics ASR:* an **isolated venv (`lyrics_lab/.venv`)** with `faster-whisper` (int8 CPU, no PyTorch), `fsb5`, `syncedlyrics`, `pykakasi`, and `anyascii`.
- **ffmpeg is bundled** via `imageio-ffmpeg`; no system install needed.
- *Optional, for auto-naming:* an **AcoustID API key** and Chromaprint **`fpcalc`**.

## Setup

```powershell
# 1. main environment
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

# 2. beat tracker in an isolated conda env (CPU torch is fine)
conda create -n dad-beat python=3.11
conda activate dad-beat
pip install beat_this torch soundfile

# 3. config — copy the example and fill in YOUR paths
copy dad_config.example.json dad_config.json

# 4. lyrics ASR (optional — isolated venv without torch)
python -m venv lyrics_lab\.venv
lyrics_lab\.venv\Scripts\pip install faster-whisper syncedlyrics fsb5 pykakasi anyascii
```

Then edit `dad_config.json`: set `saved_dir`, game install/exe paths (`game_install_dir`,
`game_exe`, `shipping_exe`), `beat_this_python`, and optionally `lrcgen_python`,
`lyrics_threads`, `acoustid_api_key`, and `fpcalc_path`. `dad_config.json` is git-ignored.
Game paths are resolved **only** in `dadtool/paths.py` (via `dad_config.json` or `DAD_SAVED_DIR`).

## Usage

Run through the venv (or the bundled `dad.cmd` / `watch.cmd` launchers):

```powershell
.\.venv\Scripts\python.exe -m dadtool.cli <command>
```

| command | what it does |
|---|---|
| `status` | resolved paths, game-running state, live Steam game build |
| `revalidate` | check live game build + format canary before writing |
| `analyze "<song>"` | print analysis JSON for an ImportedSongs name or audio file |
| `preview "<song>"` | render a click-track WAV to `previews/` to ear-check sync |
| `write "<song>"` | analyze + write one song (`--dry-run`, `--tempo/--offset/--start`) |
| `batch` | analyze + write every imported song (`--dry-run`, `--force`, `--limit N`) |
| `import-song <file>` | fabricate a full ImportedSongs entry from a source file |
| `list` | list every imported song with an index (for `remove --index`) |
| `remove` | bulk-delete songs by name, `--index 2,4,6-9`, `--match '*pattern*'`, or `--all` |
| `playlist list` | list playlists and their songs |
| `playlist create "<name>" <terms…>` | create a playlist from song-name matches |
| `playlist auto` | auto-create a playlist per album with 3+ songs (`--min N`, `--dry-run`) |
| `playlist delete "<name>"` | delete a playlist |
| `challenge plan "<song>"` | preview a procedural wave/difficulty plan (`--seed`, `--reseed`, no write) |
| `challenge generate "<song>"` | generate + write a Challenge (`--difficulty`, `--boss`/`--no-boss`, `--arena`, `--seed`, `--reseed`) |
| `challenge sync` | generate auto challenges for the whole library (`--purge`, `--seed`, `--reseed`, `--dry-run`) |
| `watch` | daemon: auto-import audio dropped into `audio/pending/` (`--once`, `--interval N`) |
| `lyrics <song>` \| `--all` \| `--queue` \| `--remap` | synced `.lrc` lyrics for Marquee (`--verify-sync`, `--apply`, `--fmod`, `--cache-fmod`, `--keys`, `--limit N`, `--offset N`, `--romaji`, `--purge`, `--retry-missing`, `--dry-run`) |
| `normalize` | LUFS-normalize every `Audio.ogg` to −14 (`--force`) |
| `rename` | set Song Name/Artist from AcoustID for all songs (`--dry-run`) |
| `relabel` | rewrite Song Names to `Artist - Title` so the in-game list sorts by artist (`--dry-run`) |
| `restore` | re-write cached metadata after a game patch wipes it |
| `collect` / `ingest` | file source audio into `audio/processed/` |
| `snapshot <label>` / `diff <a> <b>` | hash-manifest the save tree + diff (format work) |

### Helper Scripts

- **`scripts/verify_lyrics_sync.py`** (`dad lyrics --verify-sync`): Zero-trust audio verification against 3-window `faster-whisper` word probes in game-time coordinates (`--apply`, `--offset`, `--limit`, `--skip-asr-regen`), fixing shifted LRCs/ASRs and falling back to `large-v3` ASR when no online candidate aligns.
- **`scripts/revalidate_lyrics.py`**: Validates cached `.lrc` lyrics in the Marquee mod cache against duration-matched LRClib sources (`--imported-only`, `--upgrade-asr`, `--fix`).
  ```powershell
  .\.venv\Scripts\python.exe scripts/revalidate_lyrics.py --imported-only --upgrade-asr
  .\.venv\Scripts\python.exe scripts/revalidate_lyrics.py --imported-only --upgrade-asr --fix
  ```
- **`scripts/proof_lyrics_llm.py`**: Timestamp-locked ASR lyric proofing using a local/LAN Ollama LLM (dry-run by default; repairs phonetic mishears without shifting timestamps or `.offset` files).
  ```powershell
  .\.venv\Scripts\python.exe scripts/proof_lyrics_llm.py --builtins --imported --dry-run
  .\.venv\Scripts\python.exe scripts/proof_lyrics_llm.py --apply --keys <key1> <key2>
  ```
- **`scripts/refresh_cache.py`**: Regenerates `.cache/codebase_index.md` and enforces context budgets after code changes.

**Per-song overrides** live in `overrides.json`, keyed by the exact ImportedSongs folder
name: pin `tempo`, `beatOffset` (ms), `startSongOffset`/`endSongOffset` (s),
`customTempoSections`, or `skip: true`. Applied by `batch` and `write`.

**Managing the library:** `list` prints every song with an index; `remove` clears them in
bulk — `remove --index 2,4,6-9`, `remove --match '*Sleep Token*'`, or `remove --all`. It
previews the selection, **backs up the entire save folder first**, refuses while the game
is running, and takes effect on the next restart (`--dry-run`, `--yes`, `--with-source`).

**Typical flow:** drop audio into `audio/pending/` → `watch` (or `import-song <file>`)
transcodes, normalizes, analyzes, writes `Meta.json`, and files source audio into
`audio/processed/` → **restart the game** to see it. Ear-check flagged songs with `preview`;
pin adjustments in `overrides.json`. After a game patch: `revalidate`, then `restore`.

> [!NOTE]
> The game reads the imported-song list **once at startup** and caches it for the whole
> session — "Continue" doesn't reload it, and in-game "Add My Music" only appends its one
> song. **New songs and edits appear only after a full game restart.**

---

## How it works

<details>
<summary><b>The save format</b> — what we write, and where</summary>

Each imported song is a folder under `%LOCALAPPDATA%\Pagoda\Saved\ImportedSongs\<name>\`
containing **`Meta.json`** (plain JSON — no checksum or encryption) and **`Audio.ogg`**
(48 kHz Ogg Vorbis). Beat-sync data lives in `Meta.json`, **not** in GVAS `.sav` files. Key fields:

| field | meaning |
|---|---|
| `tempo` | BPM (float32; whole numbers stored as `int`, like the game) |
| `beatOffset` | grid anchor, in **milliseconds** (int) |
| `customTempoSections` | `[{tempo, startAbsoluteTime(seconds)}]` — tempo changes over time |
| `startSongOffset` / `endSongOffset` | seconds trimmed from start / end |
| `uniqueId` / `seed` | uint32 ids |
| `songName` / `performedBy` | display name + credits |
| `originalAudioFileHash` / `originalAudioFilePath` | MD5 + path of the source |

Encoding is UTF-8 for ASCII names and **UTF-16LE + BOM** for non-ASCII names, with CRLF
line endings and tab indent. The full reverse-engineered spec is in **[FORMAT.md](FORMAT.md)**.

</details>

<details>
<summary><b>The analysis pipeline</b> — beats → tempo → phase</summary>

1. **beat_this** (CPJKU, 2024 — a transformer tracker) produces beats **and true
   downbeats** as a subprocess inside the isolated `dad-beat` conda env
   (`scripts/beat_this_worker.py`). `librosa` serves as the in-process fallback.
2. Tempo and phase come from a **gap-robust line fit** over the beat sequence:
   inter-beat intervals are rounded to whole grid steps so a skipped or extra beat doesn't
   skew the slope, holding phase across the full song (~11–25 ms residual on clean tracks).
3. Beat tracks are cached by audio hash so re-analysis is instant.

</details>

<details>
<summary><b>Tempo floor &amp; per-section doubling</b></summary>

The game plays best at ≥120 BPM, so a slow detected tempo is multiplied by the
**smallest integer** that reaches 120 (90→180, 100→200). Because it's an integer
multiple, every original beat remains a beat and the grid stays aligned.

For multi-tempo songs, each section is floored **independently**: a half-time bridge
inside a fast song (e.g., 87 BPM inside a 175-BPM track) doubles to ~174 while sections
already in range stay untouched. Lifting past 200 BPM is intentional (a too-slow shift
hurts chart feel far more than a fast one).

</details>

<details>
<summary><b>Section detection &amp; the noise guard</b></summary>

Sections come from **drift-criterion segmentation**: a piecewise grid is kept only if it
cuts the worst beat drift by more than ~15 ms versus a single tempo, rejecting isolated
one-segment spikes. Steady tracks remain single-tempo while genuinely tempo-varying tracks
get accurate multi-section grids.

**The noise guard:** if even a sectioned grid drifts badly (>400 ms) *and* improves over
a single tempo by <20%, sections are discarded in favor of the robust global tempo.

</details>

<details>
<summary><b>End-to-end import &amp; the startup-cache quirk</b></summary>

The game discovers songs by scanning `ImportedSongs\` and reading each `Meta.json`
**at launch** (nothing song-specific sits in GVAS saves). `dadtool` fabricates the whole
entry directly: transcode via bundled ffmpeg (`librosa`/`soundfile` MP3 decode can
stack-overflow on Windows), assign `uniqueId`/`seed`, analyze, and write `Meta.json`.
Because the game caches the song list for the entire session, externally-added songs and
edits appear after a full game restart.

</details>

<details>
<summary><b>Naming, loudness &amp; safety gates</b></summary>

- **Naming:** AcoustID fingerprint + MusicBrainz majority-vote across candidate recordings,
  falling back to embedded tags (`mutagen`) and cleaned filename. Song Name is stored as
  `Artist - Title` (artist field blanked) so the in-game menu groups alphabetically by artist.
- **Loudness:** two-pass ffmpeg `loudnorm` to −14 LUFS (idempotent — skips tracks already on target).
- **Safety gates:** refuses while *Dead as Disco* (`Pagoda.exe` / `PagodaSteam-Win64-Shipping.exe`)
  is running; creates a verified timestamped full backup of `Saved` before writing; checks
  live Steam build ID + `Meta.json` format canary; and re-reads every written file to verify encoding and fields.

</details>

<details>
<summary><b>Playlists (.bjpl)</b></summary>

Playlists live in `Saved\Playlists\Playlist_<GUID>.bjpl` — Unreal's binary property format
(reverse-engineered and validated by byte-perfect round-trip in `dadtool/playlist.py`).
`playlist auto` reads embedded **album** tags and generates one `.bjpl` per album with 3+ tracks.

</details>

<details>
<summary><b>Procedural challenges (UserChallenges)</b></summary>

Generates custom challenges in `Saved\UserChallenges\<name>\Meta.json` (native UE `5.8.4` schema) directly from each track's audio features:

- **Multi-feature parallel profiler:** Extracts RMS curve, high-band onset flux, unweighted spectral brightness, dynamic contrast, percussiveness, and composite drive (`challenge_profiles.json` v3).
- **Musical-arc wave pacing & native `DT_IncursionDefs` roster:** Targets `~12 s/wave` + 3 Encore leeway waves, normalizing pre-boss clear time to `~78–85%` of song length (`1.5 s/reg`, `1.5×` Elite) so climax bosses land on the final chorus; emits native `nPCs` row handles across all 19 verified enemies (`Mosher`, `Mosher_Goober`, `Grunt`, `Grunt_Goober`, `Echo`, `Echo_Fire`, `Baton`, `Shield`, `MagicalGirl`, `DollClone`, Elites `Echo_Elite`/`Stardoll_Elite`/`Phantom_Partner`, `BouncerBoss`, and Idol Bosses `RebelBoss`/`DollBoss`/`ShredBoss`/`ProphetBoss`/`DancerBoss`), using grunt-forward rotating archetypes with Idol bias and selective `PagodaArcPatternData` formations (`{}` when unpatterned).
- **22 balanced arenas, swaps, modifiers & determinism:** Matches songs across all 22 public UE `5.8.4` arenas + valid `arenaColorIndex` palettes, enables selective `arenaSwapSettings`, picks curated Help/Hinder modifiers (`DoubleTime` strictly `< 110` BPM and never `>= 175`), sets deterministic per-song `userChallengeId` + `--seed`/`--reseed` support, and writes readable ASCII descriptions.
- `challenge generate`, `challenge sync --purge`, and automatic creation on import when `auto_generate_challenge: true`.

</details>

<details>
<summary><b>Lyrics &amp; Companion Mod integration</b> — FMOD extraction, duration matching &amp; ASR</summary>

Generates `.lrc` drafts and `.miss` markers directly into Marquee's `Scripts/data/lyrics/` folder:

- **FMOD-First Built-In Pipeline (`--fmod`, `--cache-fmod`, `--keys`, `--asr-only`):** Built-in songs extract their exact in-game audio stream straight from `Pagoda/Content/FMOD/Banks/Desktop/MX*.streams.bank` via `fsb5` (plus direct WAV writing for stereo `PCM16` banks and ctypes preloading of the game's bundled `libogg_64.dll` / `libvorbis_64.dll`) and cache encoded MP3s persistently under gitignored `cache/fmod_audio/`. `dadtool/fmod_timeline.py` parses each companion `.bank`'s RIFF chunks (`WAIT`/`INST` + `TLNB` + static `-80 dB` `GBUS` mutes) so built-in `PS_ED_*` trim-in offsets (`La Pantera`, `Echolokators`), spliced Boss Remixes, and 413–542 s Story Mode (`MXE_*`) timelines project accurately onto `GetTimelinePosition()`, with blank clear markers inserted before instrumental gaps.
- **Zero-Trust Audio Verification & Duration Matching (Imported Songs):** `dadtool/sync_verify.py` + `scripts/sync_probe_worker.py` sample 1–3 active vocal windows directly from `Audio.ogg` (shifted to `PagodaMusicSubsystem` game-time = `file_time - startSongOffset`), verify online LRClib candidates 1-to-1 before trusting them (`OK` / `SHIFTED` auto-aligned / `DRIFT` or `WRONG_SONG` rejected to `large-v3` ASR fallback), and apply `startSongOffset` consistently on untrimmed `Audio.ogg` ASR transcripts (`dad lyrics --verify-sync`). Preserves version tags (e.g., `(01.23)`) when ranking LRClib candidates.
- **Polite Offline Whisper ASR:** `scripts/lrcgen_worker.py` runs `faster-whisper` (`large-v3`, int8 CPU) with thread capping (`lyrics_threads`) and Windows `BELOW_NORMAL_PRIORITY_CLASS`, VAD off (to avoid dropping vocals over dense EDM), automatic peak normalization on low-headroom FMOD streams, automatic energy-island chunking (`--stem-chunk`) on mostly-silent isolated vocal stems (preventing 30-second digital-silence hallucinations from wiping out boss-phase choruses), stock hallucination filtering (including contraction/punctuation normalization and CJK/Korean YouTube outro phrases), bilingual-safe script filtering (keeping both Latin and CJK/Korean scripts on dual-language tracks), word-timestamp-backed splitting of merged multi-bar segments (`split_long_lines`), and optional word-level timings.
- **Romaji, Korean &amp; ASCII Transliteration:** `--romaji` (or `"transliterate_lyrics": true`) converts Japanese Kana/Kanji to Hepburn Romaji (`pykakasi`), Korean Hangul to phonetic Revised Romanization (`romanize_korean`), preserves UE5-renderable Latin accents (`U+0020–U+017F`, such as `á é í ó ú ü ñ ¡ ¿ ä ö ß`), and folds other non-Latin scripts via `anyascii`.
- **Ollama Proofing, EN Subtitles &amp; Overnight Hole Audit:** `scripts/proof_lyrics_llm.py` proofs ASR drafts against local/LAN Ollama on native Hangul/Spanish/Japanese script before transliterating (with `--translate-en` generating sparse `<key>.en.lrc` English subtitle sidecars for Marquee); `scripts/audit_asr_holes.py` scans built-in FMOD stems for active `300–3400 Hz` gaps and merges missing intro/verse lines non-destructively (`--apply`).
- **Live Playhead Sync:** Both linear tracks (imported songs and `PS_ED_*` Radio Edits) and spliced multi-clip built-in timelines (Boss Remixes and `MXE_*` Story Mode events) track `GetTimelinePosition()` cleanly across pauses, seeks, and loops. Tempo modifiers (`DoubleTime` / `HalfTime`) still scale gameplay playback relative to un-stretched audio (Marquee offers `LYRICS_DISABLE_ON_CHALLENGES` in `Scripts/config.lua` if desired).

</details>

<details>
<summary><b>Windows gotchas</b> (learned the hard way)</summary>

- Every subprocess call passes `encoding="utf-8", errors="replace"` — Windows `cp1252` reader threads crash on non-ASCII stderr.
- PowerShell mangles `[bracket]` paths in wildcards and non-ASCII native args; operations run directly through Python.
- `Meta.json` encoding matches content (UTF-16LE + BOM when non-ASCII, UTF-8 otherwise); `.lrc` files are always UTF-8 **no BOM**, LF.

</details>

## Project layout

```
dadtool/                 the package
  cli.py                 command-line entry point
  paths.py               resolves the game dir (the ONLY place the game path lives)
  tracker.py             beat_this subprocess + librosa fallback + beat cache
  analyzer.py            tempo/phase line-fit, sections, tempo floor, noise guard
  writer.py              AnalysisResult -> Meta.json, with the safety gates
  importer.py            transcode + fabricate a full ImportedSongs entry
  daemon.py              the watch loop
  metadata.py            AcoustID + tag naming
  loudness.py            two-pass loudnorm
  playlist.py            .bjpl playlist codec + album auto-grouping
  challenge.py           procedural Challenge generator (spectral -> waves/bosses/mods/arena)
  lyrics.py              FMOD/online/ASR synced-lyrics (.lrc) producer for Marquee
  sync_verify.py         zero-trust Whisper word-probe sync verification & alignment
  fmod_timeline.py       FMOD .bank timeline, trim-in, and vocal-slice parser
  lrc_common.py          shared LRClib + LRC/BOM utilities for CLI and worker venvs
  meta / snapshot / backup / overrides / sources / gamestate
scripts/
  beat_this_worker.py    beat tracker — runs inside the isolated dad-beat conda env
  lrcgen_worker.py       lyrics ASR (faster-whisper) — runs inside lyrics_lab/.venv
  sync_probe_worker.py   batch 3-window Whisper word prober — runs inside lyrics_lab/.venv
  verify_lyrics_sync.py  chunked zero-trust lyrics sync audit & repair CLI
  revalidate_lyrics.py   duration-matched check/fix tool for cached .lrc files
  proof_lyrics_llm.py    timestamp-locked Ollama ASR proofer & .en.lrc translator (dry-run by default)
  audit_asr_holes.py     deterministic 300-3400 Hz FMOD stem hole audit & targeted recovery
  refresh_cache.py       updates .cache/codebase_index.md and checks context budgets
diagnose.py              library diagnostic / beat-fit audit utility
FORMAT.md                reverse-engineered save format (source of truth for writes)
dad_config.example.json  copy to dad_config.json and fill in
overrides.json           per-song pinned fixes
```

## Caveats

- *Dead as Disco* (Brain Jar Games) is in early access, and `dadtool` reads and rewrites
  undocumented save files that can change on any patch. Despite the safety gates (game-running
  refusal, verified full `Saved` backups, live build + format canary, verify-by-reread), use
  this tool at your own risk — run `revalidate` after every game update before writing.
- The beat tracker is the accuracy ceiling. Rare mis-tracks are flagged for `preview` +
  per-song pins in `overrides.json`.
- `madmom` was evaluated but lacks a Windows wheel / conda-forge build; `beat_this` is
  more accurate and pip-installable.

---

## Development Methodology, AI Disclosure & Credits

**Credits:**
- [beat_this](https://github.com/CPJKU/beat_this) (CPJKU) · `librosa` · `ffmpeg` (`imageio-ffmpeg`) · [AcoustID](https://acoustid.org) + Chromaprint · MusicBrainz · `faster-whisper` · `fsb5` · `pykakasi` · `anyascii`.
- Companion in-game HUD & synced lyrics overlay: **[Marquee (`dadtool-marquee-hud`)](https://github.com/sudravirodhin/dadtool-marquee-hud)**.

**License & Disclaimer:**
- Released under the **MIT License** — see [`LICENSE`](LICENSE).
- *Dead as Disco* is a trademark of Brain Jar Games; this is an unofficial, fan-made tool with **no game assets and no copyrighted song lyrics bundled** and is not affiliated with or endorsed by them.

> **Disclosure — AI-Assisted Development:**  
> AI / LLMs were used in the development of this tool. I'm a developer by trade and worked on this with an LLM in my free time alongside hours of testing and polish. Included here for transparency — the full source, reverse-engineered format spec, and safety gates are open to inspect.

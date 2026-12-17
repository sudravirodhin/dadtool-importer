# Save Format & Schema Index
Raw specs: `FORMAT.md` (`107L`), `challenge_vocab.json` (`176L`), `dadtool/playlist.py` (`247L`), `dadtool/challenge.py` (`1388L`)

## 1. `FORMAT.md` Line Directory
- `L7-10`: Validated baseline (`appid 3404260`, `27436973`, `CL-37485`, `2026-12-16`).
- `L12-30`: Beat-sync sidecar (`<Saved>\ImportedSongs\<uEAssetName>\Meta.json` + `Audio.ogg`). Not in `SaveGames\*.sav` GVAS files; `MusicFiles\` unused. Direct-write proven via Phase 1 A/B test.
- `L32-68`: `Meta.json` schema/units — `tempo` float32/int BPM (default `120`); `customTempoSections` `[{tempo, startAbsoluteTime}]`; `beatOffset` **int ms** (`500` -> `0.500s`); `startSongOffset`/`endSongOffset` **float s**; `originalAudioFileHash` source MD5 (cache key, NOT `Audio.ogg`); `uEAssetName` folder name.
- `L70-82`: `beatOffset` phase `(first_downbeat_s - start_time_s) % period * 1000` + section precedence note.
- `L84-97`: Serialization — ASCII -> **UTF-8**; non-ASCII -> **UTF-16LE+BOM**; **CRLF**, tab indent, `": "` (`meta.py:write_meta`). Game re-muxes `Audio.ogg` on save.
- `L99-105`: Version-change revalidation gate (`revalidate` + Phase 1 A/B test).

## 2. Playlists (`.bjpl`, `dadtool/playlist.py:1-141`)
- Path: `<Saved>\Playlists\Playlist_<32hex>.bjpl` (UE binary v`2`).
- Layout: `i32(2)+0x00` | `UniqueID` (Guid 16B) | `Name` (`StrProperty`) | `Songs` (`ArrayProperty`: `PREFIX + uEAssetName`) | `None` | `i32(0) + i32(n) + n*(u32 uniqueId, i32 idx)`. Game populates from trailing `(uniqueId, idx)` table (`L16-17`); exact round-trip parity (`777B`) verified on UE `5.8.4`.

## 3. Custom Challenges (`dadtool/challenge.py`, `challenge_vocab.json`)
- Path: `<Saved>\UserChallenges\<name>\Meta.json` (plain UTF-8 or UTF-16LE+BOM JSON; `Auto - ` prefix = `sync --purge` scope). UE `5.8.4` emits `schemaVersion: 1`, `sharedListing`, deterministic 32-hex `userChallengeId`, ASCII `description`, `objectives` (`PagodaObjectives.WinOnSongEnd`), `modAssets`, `tunedModsData: []`, `arenaIdTag`, `arenaColorIndex`, `arenaSwapSettings`, and waves (`nPCs` referencing `DT_IncursionDefs` rows + `_NPCCounts: {}` + `bMaintainSpawnCount` + `{}` or `PagodaArcPatternData(...)` `patternData`).
- `challenge_vocab.json`: `L5-14` `incursionDefsTable`/`incursionRowNames_confirmed` (`19` rows) | `L15-31` `enemyTags_confirmed` | `L33-43` `enemyBlueprints` | `L45-57` `patternPresets` | `L59-65` `objectives` | `L67-101` `arenas_confirmed` (`22` public) & `arenas_excluded_internal` | `L103-106` `arenaSwap` | `L108-175` `modPaths_verified` (`help`, `hinder`).
- **Enemy weights (`DT_IncursionDefs`, `challenge.py:33-55`)**:
  - Regulars (`1.0x`): `Mosher`, `Mosher_Goober`, `Grunt`, `Grunt_Goober`, `Echo`, `Echo_Fire`, `Baton`, `Shield`, `MagicalGirl`, `DollClone`.
  - Elites (`1.5x`): `Echo_Elite`, `Stardoll_Elite`, `Phantom_Partner`. Mini-Boss (`2.5x`): `BouncerBoss`. Bosses (`5.0x`): `RebelBoss`, `DollBoss`, `ShredBoss`, `ProphetBoss`, `DancerBoss`.
  - Arenas (`challenge.py:260-305`): `22` public UE `5.8.4` arenas (`1–3` color variants); selective `arenaSwapSettings` (`OnEnemyKills`, `PlayerAction`, `OnWaveEnd`).
- **Modifier guardrails (`challenge.py:247-256,872-883`)**: NEVER apply `DoubleTime` when `BPM >= 110` (strictly banned `>= 175`); punishing mutators (`PlayerOneHitWonder`, `PlayerNoFocus`, `NoHealthPickups`, etc.) banned.

## 4. Lyrics & Sidecars (`dadtool/lyrics.py`)
- Target: `...\Pagoda\Binaries\Win64\ue4ss\Mods\Marquee\Scripts\data\lyrics\`.
- `<key>.lrc` (`[mm:ss.xx]`, **UTF-8 no BOM, LF**), `<key>.txt` (proof), `<key>.words.json`, `<key>.miss`, `<key>.offset` (player nudge — NEVER touch), `_catalog.jsonl` (`key/artist/title/songName/durationSec/isImported`).

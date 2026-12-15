# Save Format & Schema Index
Raw specs: `FORMAT.md` (`105L`), `challenge_vocab.json` (`89L`), `dadtool/playlist.py` (`250L`), `dadtool/challenge.py` (`238L`)

## 1. `FORMAT.md` Line Directory
- `L7-10`: Validated baseline (`appid 3404260`, `27311835`, `CL-37209`, `2026-12-15`).
- `L12-30`: Beat-sync sidecar (`<Saved>\ImportedSongs\<uEAssetName>\Meta.json` + `Audio.ogg`). Not in `SaveGames\*.sav` GVAS files; `MusicFiles\` unused. Direct-write proven via Phase 1 A/B test.
- `L32-68`: `Meta.json` schema/units — `tempo` float32/int BPM (default `120`); `customTempoSections` `[{tempo, startAbsoluteTime}]`; `beatOffset` **int ms** (`500` -> `0.500s`); `startSongOffset`/`endSongOffset` **float s**; `originalAudioFileHash` source MD5 (cache key, NOT `Audio.ogg`); `uEAssetName` folder name.
- `L70-82`: `beatOffset` phase `(first_downbeat_s - start_time_s) % period * 1000` + section precedence note.
- `L84-97`: Serialization — ASCII -> **UTF-8**; non-ASCII -> **UTF-16LE+BOM**; **CRLF**, tab indent, `": "` (`meta.py:write_meta`). Game re-muxes `Audio.ogg` on save.
- `L99-105`: Version-change revalidation gate (`revalidate` + Phase 1 A/B test).

## 2. Playlists (`.bjpl`, `dadtool/playlist.py:1-141`)
- Path: `<Saved>\Playlists\Playlist_<32hex>.bjpl` (UE binary v`2`).
- Layout: `i32(2)+0x00` | `UniqueID` (Guid 16B) | `Name` (`StrProperty`) | `Songs` (`ArrayProperty`: `PREFIX + uEAssetName`) | `None` | `i32(0) + i32(n) + n*(u32 uniqueId, i32 idx)`. Game populates from trailing `(uniqueId, idx)` table (`L16-17`); exact round-trip parity (`777B`) verified on UE `5.8.4`.

## 3. Custom Challenges (`dadtool/challenge.py:21-72`, `challenge_vocab.json:1-89`)
- Path: `<Saved>\UserChallenges\<name>\Meta.json` (plain JSON; `Auto - ` prefix = `sync --purge` scope). UE `5.8.4` keeps all `7` core keys & tags and adds optional UGC/arena-swap keys (`schemaVersion`, `sharedListing`, `userChallengeId`, `description`, `tunedModsData`, `arenaSwapSettings`).
- `challenge_vocab.json`: `L6-21` `enemyTags_confirmed` | `L24-34` `enemyBlueprints` | `L36-44` `patternClasses`/`objectiveTypes` | `L46-52` `arenaTags` | `L54-88` `mods` (`help`, `hinder`, `tempo`, `bossChallenge`).
- **Enemy pools (`.ucas`-verified, `challenge.py:26-38`)**:
  - `REGULAR_TAGS` (`1x`): `Grunt.Mosher` (`0.35`), `Grunt.Stan.Default` (`0.15`), `Grunt.Stan.Low` (`0.10`), `Grunt.Echo` (`0.10`), `Guard.Shield` (`0.12`), `Guard.Baton` (`0.10`), `Ranged.Fanatic` (`0.08`, NOT `Grunt.Fanatic`).
  - `BOUNCER_TAG` (`2.5x`): `Boss.Bouncer`. `BOSS_TAGS` (`5x`): `Rebel`, `Doll`, `Shred`, `Prophet`, `BigDoll` (finale wave).
  - Unplaceable/internal: `BP_Enemy_Homunculi` / `BT_Enemy_Homunculi`.
- **DoubleTime guardrail**: NEVER apply when `BPM >= 175` (350+ BPM unplayable); only applied when `tempo < 130` and `scale >= 1.0` (`challenge.py:108-109`).

## 4. Lyrics & Sidecars (`dadtool/lyrics.py`)
- Target: `...\Pagoda\Binaries\Win64\ue4ss\Mods\Marquee\Scripts\data\lyrics\`.
- `<key>.lrc` (`[mm:ss.xx]`, **UTF-8 no BOM, LF**), `<key>.txt` (proof), `<key>.words.json`, `<key>.miss`, `<key>.offset` (player nudge — NEVER touch), `_catalog.jsonl` (`key/artist/title/songName/durationSec/isImported`).

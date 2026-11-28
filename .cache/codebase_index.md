# dadtool Codebase Index (Auto-Generated)

Updated: 2026-11-28 07:00 UTC | 25 `.py` files | 5,210L / 211,327B (~52,831 tok) | Refresh: `python scripts/refresh_cache.py`

## 1. Shared Helpers & Canonical Utilities
- `dadtool/paths.py` (57L): `load_config:35`, `saved_dir:41`, `imported_songs_dir:52`, `savegames_dir:56`
- `dadtool/meta.py` (60L): `detect_encoding:14`, `read_meta:25`, `dumps_game_style:36`, `write_meta:41`
- `dadtool/gamestate.py` (107L): `is_game_running:24`, `detect_version:52`, `refuse_if_running:101`
- `dadtool/backup.py` (48L): `backup_saved:21`
- `dadtool/cache.py` (68L): `format_hash:21`, `load:27`, `save:36`, `key_for:41`, `get:49`, `fresh:53`, `put:59`
- `dadtool/overrides.py` (31L): `load:18`, `for_song:28`
- `dadtool/sources.py` (91L): `move_into:40`, `relocate_existing:47`, `ingest_pending:70`
- `dadtool/snapshot.py` (70L): `sha256_file:19`, `snapshot_tree:27`, `save_snapshot:45`, `diff_snapshots:56`, `load_snapshot:69`

## 2. Duplicate Symbol Radar (Consolidation Candidates)
- `_lrclib_get` (3x): `dadtool/lyrics.py:124`, `scripts/lrcgen_worker.py:148`, `scripts/revalidate_lyrics.py:80`
- `fetch_lrclib` (3x): `dadtool/lyrics.py:136`, `scripts/lrcgen_worker.py:159`, `scripts/revalidate_lyrics.py:89`
- `_md5` (2x): `dadtool/importer.py:24`, `dadtool/sources.py:23`
- `cache_dir` (2x): `dadtool/lyrics.py:46`, `scripts/revalidate_lyrics.py:45`
- `clean_title` (2x): `scripts/lrcgen_worker.py:111`, `scripts/revalidate_lyrics.py:134`
- `imported_songs_dir` (2x): `dadtool/paths.py:52`, `scripts/revalidate_lyrics.py:55`
- `load` (2x): `dadtool/cache.py:27`, `dadtool/overrides.py:18`
- `load_config` (2x): `dadtool/paths.py:35`, `scripts/revalidate_lyrics.py:29`

## 3. Module Map

| Module | L | Deps | Exports (`sym:Line`) |
|---|---:|---|---|
|`dadtool/__init__.py`|7|-|-|
|`dadtool/analyzer.py`|379|tracker|AnalysisResult:32,fit_line:116,clean_beats:124,local_bpm_curve:138,section_fit_residual:151,detect_sections:166,apply_tempo_floor:240,detect_silence_bounds:250,compute_confidence:272,analyze:300|
|`dadtool/backup.py`|48|paths|backup_saved:21|
|`dadtool/cache.py`|68|paths,snapshot|format_hash:21,load:27,save:36,key_for:41,get:49,fresh:53,put:59|
|`dadtool/challenge.py`|238|backup,gamestate,meta,paths|profile:74,auto_name:132,plan:142,build_challenge:189,write_challenge:225|
|`dadtool/cli.py`|1100|gamestate,paths,snapshot|cmd_status:14,cmd_snapshot:25,cmd_diff:35,cmd_analyze:60,cmd_preview:67,cmd_write:86,cmd_batch:141,cmd_restore:205,cmd_revalidate:239,cmd_collect:255,cmd_ingest:268,cmd_import_song:279,cmd_watch:291,cmd_rename:300,cmd_relabel:331,cmd_normalize:375 (+11)|
|`dadtool/daemon.py`|81|backup,importer,paths,sources|watch:68|
|`dadtool/gamestate.py`|107|paths|is_game_running:24,detect_version:52,refuse_if_running:101|
|`dadtool/importer.py`|270|analyzer,backup,gamestate,meta,metadata,paths,writer|transcode_to_ogg:37,existing_unique_ids:58,DuplicateSongError:81,existing_hashes:91,external_import:133,reimport:202|
|`dadtool/loudness.py`|51|-|measure:25,loudnorm_to_ogg:36|
|`dadtool/lyrics.py`|804|gamestate,meta,paths|cache_dir:46,mod_installed:68,purge_cache:78,fetch_lrclib:136,process_queue:356,remap:513,song_key:583,is_japanese:646,transliterate_line:651,transliterate_lrc:680,generate:722|
|`dadtool/meta.py`|60|-|detect_encoding:14,read_meta:25,dumps_game_style:36,write_meta:41|
|`dadtool/metadata.py`|182|-|from_tags:72,from_acoustid:88,lookup:144,display_label:165|
|`dadtool/overrides.py`|31|paths|load:18,for_song:28|
|`dadtool/paths.py`|57|-|load_config:35,saved_dir:41,imported_songs_dir:52,savegames_dir:56|
|`dadtool/playlist.py`|250|backup,gamestate,meta,paths|playlists_dir:31,parse:82,serialize:123,song_uid:144,song_album_track:155,read_all:186,build_blob:214,write:225,delete_by_name:244|
|`dadtool/preview.py`|57|-|make_click_preview:17|
|`dadtool/snapshot.py`|70|-|sha256_file:19,snapshot_tree:27,save_snapshot:45,diff_snapshots:56,load_snapshot:69|
|`dadtool/sources.py`|91|meta,paths|move_into:40,relocate_existing:47,ingest_pending:70|
|`dadtool/tracker.py`|116|paths|beats_from_beat_this:28,beats_from_librosa:62,get_beats:93|
|`dadtool/writer.py`|185|backup,gamestate,meta,paths|to_float32:37,tempo_json_value:41,beat_offset_ms:47,build_meta:53,version_status:114,canary_status:124,preflight:140,write_song:159|
|`diagnose.py`|234|paths,meta,cache,analyzer,writer,lyrics,gamestate,metadata|get_imported_songs:17,main:24|
|`scripts/beat_this_worker.py`|42|-|main:15|
|`scripts/lrcgen_worker.py`|369|-|log:35,normalize:53,is_hallucination:57,ts:104,clean_title:111,fetch_reference:117,fetch_lrclib:159,fetch_synced:191,reconcile:235,main:262|
|`scripts/revalidate_lyrics.py`|313|-|log:26,load_config:29,read_meta_json:37,cache_dir:45,imported_songs_dir:55,get_audio_duration:61,fetch_lrclib:89,parse_lrc_lines:118,clean_title:134,read_lrc_meta:139,main:152|

## 4. CLI Commands & Runtime Boundaries
- **CLI (`dadtool/cli.py`)**: `cmd_status:14`, `cmd_snapshot:25`, `cmd_diff:35`, `cmd_analyze:60`, `cmd_preview:67`, `cmd_write:86`, `cmd_batch:141`, `cmd_restore:205`, `cmd_revalidate:239`, `cmd_collect:255`, `cmd_ingest:268`, `cmd_import_song:279`, `cmd_watch:291`, `cmd_rename:300`, `cmd_relabel:331`, `cmd_normalize:375`, `cmd_list:412`, `cmd_remove:482`, `cmd_playlist_list:579`, `cmd_playlist_create:601`, `cmd_playlist_delete:619`, `cmd_playlist_auto:632`, `cmd_challenge_plan:671`, `cmd_challenge_generate:724`, `cmd_challenge_sync:745`, `cmd_lyrics:793`
- **Subprocess**: `gamestate.py`[subprocess.run:34,91]; `importer.py`[subprocess.run:49]; `loudness.py`[subprocess.run:28,44]; `lyrics.py`[subprocess.run:621]; `tracker.py`[subprocess.run:33]; `revalidate_lyrics.py`[subprocess.run:69]
- **Network**: `lyrics.py`[urlopen:128, syncedlyrics.search:181]; `metadata.py`[acoustid.match:103]; `lrcgen_worker.py`[syncedlyrics.search:125,208, urlopen:152]; `revalidate_lyrics.py`[urlopen:84]
- **Writes/Deletes**: `backup.py`[shutil.copytree:35]; `challenge.py`[write_meta:235, backup_saved:232]; `cli.py`[backup_saved:155,214,308,367,383,536,627,662,775, write_meta:326,371, os.replace:403, shutil.rmtree:543,778]; `daemon.py`[backup_saved:40]; `importer.py`[write_meta:183,252, backup_saved:160,225, shutil.rmtree:231]; `lyrics.py`[shutil.copytree:91, write_bytes:352,632, _write_no_bom:403,417,473,475,483,762,791-792,794]; `meta.py`[write_bytes:54,56,58,60]; `playlist.py`[write_bytes:239, backup_saved:234]; `writer.py`[write_meta:172, backup_saved:171]
- **Game Guards**: `challenge.py`[is_game_running:228]; `cli.py`[is_game_running:19,303,337,378,522,624,659,772,839,872,877, preflight:150,208]; `gamestate.py`[is_game_running:105]; `importer.py`[is_game_running:139,215]; `lyrics.py`[is_game_running:392,523,728]; `playlist.py`[is_game_running:230]; `writer.py`[is_game_running:142, preflight:161]

# dadtool Codebase Index (Auto-Generated)

Updated: 2026-12-01 00:11 UTC | 32 `.py` files | 9,116L / 369,313B (~92,328 tok) | Refresh: `python scripts/refresh_cache.py`

## 1. Shared Helpers & Canonical Utilities
- `dadtool/paths.py` (102L): `load_config:38`, `saved_dir:52`, `imported_songs_dir:63`, `imported_songs:67`, `savegames_dir:78`, `sanitize_filename:82`, `file_hash:88`, `md5_file:97`, `sha256_file:101`
- `dadtool/meta.py` (60L): `detect_encoding:14`, `read_meta:25`, `dumps_game_style:36`, `write_meta:41`
- `dadtool/gamestate.py` (107L): `is_game_running:24`, `detect_version:52`, `refuse_if_running:101`
- `dadtool/backup.py` (59L): `backup_saved:21`
- `dadtool/cache.py` (71L): `format_hash:22`, `load:28`, `save:37`, `key_for:44`, `get:52`, `fresh:56`, `put:62`
- `dadtool/overrides.py` (31L): `load:18`, `for_song:28`
- `dadtool/sources.py` (82L): `move_into:31`, `relocate_existing:38`, `ingest_pending:61`
- `dadtool/snapshot.py` (61L): `snapshot_tree:18`, `save_snapshot:36`, `diff_snapshots:47`, `load_snapshot:60`
- `dadtool/lrc_common.py` (559L): `clean_title:32`, `format_ts:40`, `lrclib_get:48`, `fetch_lrclib:63`, `fetch_lrclib_candidates:120`, `parse_lrc_lines:190`, `read_lrc_tags:208`, `write_no_bom:232`, `split_long_lines:521`

## 2. Duplicate Symbol Radar (Consolidation Candidates)
- `_line_script` (2x): `scripts/audit_asr_holes.py:172`, `scripts/lrcgen_worker.py:124`
- `load` (2x): `dadtool/cache.py:28`, `dadtool/overrides.py:18`

## 3. Module Map

| Module | L | Deps | Exports (`sym:Line`) |
|---|---:|---|---|
|`dadtool/__init__.py`|7|-|-|
|`dadtool/analyzer.py`|380|tracker|AnalysisResult:31,fit_line:115,clean_beats:123,local_bpm_curve:137,section_fit_residual:150,detect_sections:165,apply_tempo_floor:239,detect_silence_bounds:249,compute_confidence:272,analyze:300|
|`dadtool/backup.py`|59|paths|backup_saved:21|
|`dadtool/cache.py`|71|paths,snapshot|format_hash:22,load:28,save:37,key_for:44,get:52,fresh:56,put:62|
|`dadtool/challenge.py`|233|backup,gamestate,meta,paths|profile:74,auto_name:132,plan:140,build_challenge:187,write_challenge:223|
|`dadtool/cli.py`|1111|gamestate,paths,snapshot|cmd_status:14,cmd_snapshot:25,cmd_diff:35,cmd_analyze:62,cmd_preview:69,cmd_write:88,cmd_batch:128,cmd_restore:195,cmd_revalidate:232,cmd_collect:248,cmd_ingest:261,cmd_import_song:272,cmd_watch:284,cmd_rename:295,cmd_relabel:325,cmd_normalize:368 (+11)|
|`dadtool/daemon.py`|85|backup,importer,paths,sources|watch:72|
|`dadtool/fmod_timeline.py`|498|-|VocalSlice:39,BankTimeline:52,resolve_bank_stem:217,parse_bank_timeline:361,project_lines_to_timeline:421|
|`dadtool/gamestate.py`|107|paths|is_game_running:24,detect_version:52,refuse_if_running:101|
|`dadtool/importer.py`|249|analyzer,backup,gamestate,meta,metadata,paths,writer|transcode_to_ogg:23,existing_unique_ids:65,DuplicateSongError:76,existing_hashes:86,external_import:115,reimport:183|
|`dadtool/loudness.py`|51|-|measure:25,loudnorm_to_ogg:36|
|`dadtool/lrc_common.py`|559|-|clean_title:32,format_ts:40,lrclib_get:48,fetch_lrclib:63,fetch_lrclib_candidates:120,parse_lrc_lines:190,read_lrc_tags:208,write_no_bom:232,split_long_lines:521|
|`dadtool/lyrics.py`|1466|fmod_timeline,gamestate,meta,paths,lrc_common|cache_dir:58,mod_installed:80,purge_cache:90,cache_fmod_audio:626,process_queue:700,remap:953,song_key:1023,is_japanese:1106,romanize_korean:1111,transliterate_line:1219,transliterate_lrc:1252,generate:1290|
|`dadtool/meta.py`|60|-|detect_encoding:14,read_meta:25,dumps_game_style:36,write_meta:41|
|`dadtool/metadata.py`|182|-|from_tags:72,from_acoustid:88,lookup:144,display_label:165|
|`dadtool/overrides.py`|31|paths|load:18,for_song:28|
|`dadtool/paths.py`|102|-|load_config:38,saved_dir:52,imported_songs_dir:63,imported_songs:67,savegames_dir:78,sanitize_filename:82,file_hash:88,md5_file:97,sha256_file:101|
|`dadtool/playlist.py`|247|backup,gamestate,meta,paths|playlists_dir:31,parse:82,serialize:123,song_uid:144,song_album_track:155,read_all:186,build_blob:214,write:225,delete_by_name:241|
|`dadtool/preview.py`|57|-|make_click_preview:17|
|`dadtool/snapshot.py`|61|paths|snapshot_tree:18,save_snapshot:36,diff_snapshots:47,load_snapshot:60|
|`dadtool/sources.py`|82|meta,paths|move_into:31,relocate_existing:38,ingest_pending:61|
|`dadtool/sync_verify.py`|377|lyrics,paths|norm_words:38,probe_tracks:45,probe_one:128,evaluate_sync:246,shift_lrc_lines:372|
|`dadtool/tracker.py`|129|paths|beats_from_beat_this:29,beats_from_librosa:63,get_beats:98|
|`dadtool/writer.py`|188|backup,gamestate,meta,paths|to_float32:37,tempo_json_value:41,beat_offset_ms:47,build_meta:53,version_status:114,canary_status:124,preflight:140,write_song:159|
|`diagnose.py`|224|analyzer,cache,gamestate,lyrics,meta,paths,writer,lrc_common,metadata|main:23|
|`scripts/audit_asr_holes.py`|480|gamestate,lyrics,paths,lrc_common|log:40,scan_stem_holes:72,main:269|
|`scripts/beat_this_worker.py`|42|-|main:15|
|`scripts/lrcgen_worker.py`|452|lrc_common|log:46,normalize:79,is_hallucination:83,fetch_reference:203,fetch_synced:229,reconcile:264,main:291|
|`scripts/proof_lyrics_llm.py`|630|fmod_timeline,gamestate,lyrics,meta,paths,lrc_common|log:74,resolve_ollama:89,validate_fixes:185,proof_one:307,translate_one:366,main:444|
|`scripts/revalidate_lyrics.py`|269|gamestate,lyrics,meta,paths,lrc_common|log:28,get_audio_duration:32,main:62|
|`scripts/sync_probe_worker.py`|249|-|log:26,vocal_band_energy_1s:30,pick_windows:46,probe_audio:119,main:196|
|`scripts/verify_lyrics_sync.py`|378|gamestate,lyrics,meta,paths,sync_verify,lrc_common|log:27,run_audit:118,main:349|

## 4. CLI Commands & Runtime Boundaries
- **CLI (`dadtool/cli.py`)**: `cmd_status:14`, `cmd_snapshot:25`, `cmd_diff:35`, `cmd_analyze:62`, `cmd_preview:69`, `cmd_write:88`, `cmd_batch:128`, `cmd_restore:195`, `cmd_revalidate:232`, `cmd_collect:248`, `cmd_ingest:261`, `cmd_import_song:272`, `cmd_watch:284`, `cmd_rename:295`, `cmd_relabel:325`, `cmd_normalize:368`, `cmd_list:404`, `cmd_remove:474`, `cmd_playlist_list:569`, `cmd_playlist_create:591`, `cmd_playlist_delete:609`, `cmd_playlist_auto:620`, `cmd_challenge_plan:657`, `cmd_challenge_generate:699`, `cmd_challenge_sync:720`, `cmd_lyrics:766`
- **Subprocess**: `gamestate.py`[subprocess.run:34,91]; `importer.py`[subprocess.run:35]; `loudness.py`[subprocess.run:28,44]; `lyrics.py`[subprocess.run:534,1059]; `sync_verify.py`[subprocess.Popen:85]; `tracker.py`[subprocess.run:34]; `audit_asr_holes.py`[subprocess.run:47,61]; `revalidate_lyrics.py`[subprocess.run:49]
- **Network**: `lrc_common.py`[urlopen:53]; `lyrics.py`[syncedlyrics.search:143]; `metadata.py`[acoustid.match:103]; `lrcgen_worker.py`[syncedlyrics.search:211,247]; `proof_lyrics_llm.py`[urlopen:85]
- **Writes/Deletes**: `backup.py`[shutil.copytree:36, shutil.rmtree:45,52]; `cache.py`[os.replace:41]; `challenge.py`[write_meta:230, backup_saved:227]; `cli.py`[backup_saved:142,204,302,360,375,526,615,648,748, write_meta:320,364, os.replace:395, shutil.rmtree:533,751]; `daemon.py`[backup_saved:40]; `importer.py`[write_meta:164,231, backup_saved:141,204, shutil.rmtree:210]; `lyrics.py`[shutil.copytree:103, os.replace:132,493,542, write_bytes:474,1070, _write_no_bom:748,766,838-839,852,928,930,943,1406,1452-1453,1455]; `meta.py`[write_bytes:54,56,58,60]; `playlist.py`[write_bytes:236, backup_saved:231]; `tracker.py`[os.replace:123]; `writer.py`[write_meta:175, backup_saved:174]
- **Game Guards**: `challenge.py`[refuse_if_running:225]; `cli.py`[is_game_running:19,869, preflight:137,198, refuse_if_running:45]; `gamestate.py`[is_game_running:105]; `importer.py`[refuse_if_running:121,196]; `lyrics.py`[refuse_if_running:734,964,1296, is_game_running:739]; `playlist.py`[refuse_if_running:229]; `writer.py`[is_game_running:142, preflight:164]; `audit_asr_holes.py`[refuse_if_running:296, is_game_running:360]; `proof_lyrics_llm.py`[refuse_if_running:462,559,607]; `revalidate_lyrics.py`[refuse_if_running:78]; `verify_lyrics_sync.py`[refuse_if_running:134, is_game_running:195]

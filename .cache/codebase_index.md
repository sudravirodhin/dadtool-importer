# dadtool Codebase Index (Auto-Generated)

Updated: 2026-12-15 20:21 UTC | 33 `.py` files | 11,578L / 463,208B (~115,802 tok) | Refresh: `python scripts/refresh_cache.py`

## 1. Shared Helpers & Canonical Utilities
- `dadtool/paths.py` (102L): `load_config:38`, `saved_dir:52`, `imported_songs_dir:63`, `imported_songs:67`, `savegames_dir:78`, `sanitize_filename:82`, `file_hash:88` *(+2)*
- `dadtool/meta.py` (60L): `detect_encoding:14`, `read_meta:25`, `dumps_game_style:36`, `write_meta:41`
- `dadtool/gamestate.py` (107L): `is_game_running:24`, `detect_version:52`, `refuse_if_running:101`
- `dadtool/backup.py` (59L): `backup_saved:21`
- `dadtool/cache.py` (147L): `JsonFileCache:24`, `format_hash:98`, `load:104`, `save:113`, `key_for:120`, `get:128`, `fresh:132` *(+1)*
- `dadtool/overrides.py` (31L): `load:18`, `for_song:28`
- `dadtool/sources.py` (82L): `move_into:31`, `relocate_existing:38`, `ingest_pending:61`
- `dadtool/snapshot.py` (61L): `snapshot_tree:18`, `save_snapshot:36`, `diff_snapshots:47`, `load_snapshot:60`
- `dadtool/lrc_common.py` (671L): `clean_title:36`, `format_ts:44`, `lrclib_get:88`, `lrc_candidate_signature:157`, `fetch_lrclib:165`, `iter_lrclib_candidates:210`, `fetch_lrclib_candidates:280` *(+4)*

## 2. Duplicate Symbol Radar (Consolidation Candidates)
- `_line_script` (2x): `scripts/audit_asr_holes.py:172`, `scripts/lrcgen_worker.py:124`
- `load` (2x): `dadtool/cache.py:104`, `dadtool/overrides.py:18`

## 3. Module Map

| Module | L | Deps | Exports (`sym:Line`) |
|---|---:|---|---|
|`dadtool/__init__.py`|7|-|-|
|`dadtool/analyzer.py`|461|tracker|AnalysisResult:31,fit_line:115,clean_beats:123,local_bpm_curve:137,section_fit_residual:150,detect_sections:165,apply_tempo_floor:239 (+4)|
|`dadtool/backup.py`|59|paths|backup_saved:21|
|`dadtool/cache.py`|147|paths,snapshot|JsonFileCache:24,format_hash:98,load:104,save:113,key_for:120,get:128,fresh:132 (+1)|
|`dadtool/challenge.py`|1388|backup,cache,gamestate,meta,paths|profile_session:330,profile:532,build_library_context:586,auto_name:989,plan:997,build_challenge:1281,write_challenge:1369|
|`dadtool/cli.py`|1203|gamestate,paths,snapshot|cmd_status:14,cmd_snapshot:25,cmd_diff:35,cmd_analyze:62,cmd_preview:69,cmd_write:88,cmd_batch:128 (+20)|
|`dadtool/daemon.py`|86|backup,importer,paths,sources,tracker|watch:73|
|`dadtool/fmod_timeline.py`|528|-|VocalSlice:39,BankTimeline:52,resolve_bank_stem:244,parse_bank_timeline:391,project_lines_to_timeline:451|
|`dadtool/gamestate.py`|107|paths|is_game_running:24,detect_version:52,refuse_if_running:101|
|`dadtool/importer.py`|255|analyzer,backup,gamestate,meta,metadata,paths,writer|transcode_to_ogg:23,existing_unique_ids:65,DuplicateSongError:76,existing_hashes:86,external_import:115,reimport:184|
|`dadtool/loudness.py`|51|-|measure:25,loudnorm_to_ogg:36|
|`dadtool/lrc_common.py`|671|-|clean_title:36,format_ts:44,lrclib_get:88,lrc_candidate_signature:157,fetch_lrclib:165,iter_lrclib_candidates:210,fetch_lrclib_candidates:280 (+4)|
|`dadtool/lyrics.py`|1643|fmod_timeline,gamestate,meta,paths,worker,lrc_common|cache_dir:65,mod_installed:87,purge_cache:97,iter_online_candidates:172,cache_fmod_audio:744,process_queue:825,remap:1085 (+7)|
|`dadtool/meta.py`|60|-|detect_encoding:14,read_meta:25,dumps_game_style:36,write_meta:41|
|`dadtool/metadata.py`|182|-|from_tags:72,from_acoustid:88,lookup:144,display_label:165|
|`dadtool/overrides.py`|31|paths|load:18,for_song:28|
|`dadtool/paths.py`|102|-|load_config:38,saved_dir:52,imported_songs_dir:63,imported_songs:67,savegames_dir:78,sanitize_filename:82,file_hash:88 (+2)|
|`dadtool/playlist.py`|247|backup,gamestate,meta,paths|playlists_dir:31,parse:82,serialize:123,song_uid:144,song_album_track:155,read_all:186,build_blob:214 (+2)|
|`dadtool/preview.py`|57|-|make_click_preview:17|
|`dadtool/snapshot.py`|61|paths|snapshot_tree:18,save_snapshot:36,diff_snapshots:47,load_snapshot:60|
|`dadtool/sources.py`|82|meta,paths|move_into:31,relocate_existing:38,ingest_pending:61|
|`dadtool/sync_verify.py`|467|lyrics,paths,worker|norm_words:52,probe_session:70,probe_tracks:75,probe_one:152,evaluate_sync:328,shift_lrc_lines:462|
|`dadtool/tracker.py`|146|cache,paths,worker|beat_session:34,beats_from_beat_this:49,beats_from_librosa:94,flush_beat_cache:119,get_beats:124|
|`dadtool/worker.py`|227|-|JsonlWorkerSession:22,active_session:205|
|`dadtool/writer.py`|188|backup,gamestate,meta,paths|to_float32:37,tempo_json_value:41,beat_offset_ms:47,build_meta:53,version_status:114,canary_status:124,preflight:140 (+1)|
|`diagnose.py`|225|analyzer,cache,gamestate,lyrics,meta,paths,tracker,writer,lrc_common,metadata|main:23|
|`scripts/audit_asr_holes.py`|480|gamestate,lyrics,paths,lrc_common|log:40,scan_stem_holes:72,main:269|
|`scripts/beat_this_worker.py`|94|-|main:36|
|`scripts/lrcgen_worker.py`|514|lrc_common|log:46,normalize:79,is_hallucination:83,fetch_reference:203,fetch_synced:229,reconcile:264,main:431|
|`scripts/proof_lyrics_llm.py`|889|fmod_timeline,gamestate,lyrics,meta,paths,lrc_common|log:141,resolve_ollama:156,validate_fixes:254,proof_one:456,translate_one:565,main:696|
|`scripts/revalidate_lyrics.py`|269|gamestate,lyrics,meta,paths,lrc_common|log:28,get_audio_duration:32,main:62|
|`scripts/sync_probe_worker.py`|273|-|log:26,vocal_band_energy_1s:30,pick_windows:46,probe_audio:119,main:196|
|`scripts/verify_lyrics_sync.py`|378|gamestate,lyrics,meta,paths,sync_verify,lrc_common|log:27,run_audit:117,main:349|

## 4. CLI Commands & Runtime Boundaries
- **CLI (`dadtool/cli.py`)**: `cmd_status:14`, `cmd_snapshot:25`, `cmd_diff:35`, `cmd_analyze:62`, `cmd_preview:69`, `cmd_write:88`, `cmd_batch:128`, `cmd_restore:196`, `cmd_revalidate:233`, `cmd_collect:249`, `cmd_ingest:262`, `cmd_import_song:273`, `cmd_watch:285`, `cmd_rename:296`, `cmd_relabel:326`, `cmd_normalize:369`, `cmd_list:405`, `cmd_remove:475`, `cmd_playlist_list:570`, `cmd_playlist_create:592`, `cmd_playlist_delete:610`, `cmd_playlist_auto:621`, `cmd_challenge_plan:680`, `cmd_challenge_generate:755`, `cmd_challenge_sync:782`, `cmd_lyrics:844`
- **Subprocess**: `gamestate.py`[subprocess.run:34,91]; `importer.py`[subprocess.run:35]; `loudness.py`[subprocess.run:28,44]; `lyrics.py`[subprocess.run:643,1217]; `sync_verify.py`[subprocess.Popen:109]; `tracker.py`[subprocess.run:65]; `worker.py`[subprocess.Popen:80]; `audit_asr_holes.py`[subprocess.run:47,61]; `revalidate_lyrics.py`[subprocess.run:49]
- **Network**: `lyrics.py`[syncedlyrics.search:150]; `metadata.py`[acoustid.match:103]; `lrcgen_worker.py`[syncedlyrics.search:211,247]; `proof_lyrics_llm.py`[urlopen:152]
- **Writes/Deletes**: `backup.py`[shutil.copytree:36, shutil.rmtree:45,52]; `cache.py`[os.replace:61,117]; `challenge.py`[write_meta:1381, backup_saved:1378]; `cli.py`[backup_saved:142,205,303,361,376,527,616,649,823, write_meta:321,365, os.replace:396, shutil.rmtree:534,826]; `daemon.py`[backup_saved:41]; `importer.py`[write_meta:165,237, backup_saved:141,205, shutil.rmtree:212]; `lyrics.py`[shutil.copytree:110, os.replace:139,596,651, write_bytes:572,1228, _write_no_bom:874,892,970-971,984,1060,1062,1075,1583,1629-1630,1632]; `meta.py`[write_bytes:54,56,58,60]; `playlist.py`[write_bytes:236, backup_saved:231]; `writer.py`[write_meta:175, backup_saved:174]
- **Game Guards**: `challenge.py`[refuse_if_running:1376]; `cli.py`[is_game_running:19,955, preflight:137,199, refuse_if_running:45]; `gamestate.py`[is_game_running:105]; `importer.py`[refuse_if_running:121,197]; `lyrics.py`[refuse_if_running:859,1096,1473, is_game_running:865]; `playlist.py`[refuse_if_running:229]; `writer.py`[is_game_running:142, preflight:164]; `audit_asr_holes.py`[refuse_if_running:296, is_game_running:360]; `proof_lyrics_llm.py`[refuse_if_running:720,818,866]; `revalidate_lyrics.py`[refuse_if_running:78]; `verify_lyrics_sync.py`[refuse_if_running:133, is_game_running:195]

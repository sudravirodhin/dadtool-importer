"""Read-only FMOD Studio .bank timeline, trim-in, and vocal-slice extractor.

Dead as Disco's FMOD events frequently trim leading bars off a raw FSB5 audio
stream (WAIT/INST + TLNB) or splice vocal stem slices out-of-order on a multi-clip
timeline (Boss Remixes and Story Mode ``MXE_*`` banks). Because Marquee tracks
``PagodaMusicSubsystem:GetTimelinePosition()`` directly in FMOD timeline seconds,
projecting raw stem ASR timestamps through each vocal slice's ``(tl_start, tl_end,
trim_in)`` keeps built-in ``.lrc`` files locked to in-game playback.
"""
from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass
from pathlib import Path

FMOD_CLOCK_HZ = 48000.0

STORY_BANK_MAP: dict[str, str] = {
    "PS_LAPANTERA_132": "MXE_LADENTERA_132",
    "PS_Doll_AltStruct_123": "MXE_Doll_AltStruct_123",
    "PS_Echolokators_152": "MXE_SHRED_152",
    "PS_Maniac_165": "MXE_REBEL_165",
    "PS_Mission_155": "MXE_PROPHET_155",
    "PS_REBEL_Authority_165": "MXE_REBEL_Authority_165",
}

_EXCLUDED_KEYS = {"PS_PROPHET_TUTORIAL_155"}

_NON_VOCAL_TOKENS = frozenset({
    "inst", "novox", "drums", "drum", "bass", "gtrs", "gits", "guitars",
    "syn", "synhi", "synbs", "synth", "other", "extras", "bs", "dr", "sfx", "orch",
})
_EXPLICIT_VOCAL_TOKENS = frozenset({"vox", "vocals", "endingtempvox"})


@dataclass(frozen=True)
class VocalSlice:
    """Single active vocal/mix clip placed onto an FMOD event timeline."""

    tl_start: float
    tl_end: float
    trim_in: float
    sample_index: int
    sample_name: str
    sample_dur: float
    bus_guid: str


@dataclass(frozen=True)
class BankTimeline:
    """Resolved FMOD timeline and vocal slices for one built-in song key."""

    bank_stem: str
    event_bank: Path
    streams_bank: Path
    total_len: float
    slices: list[VocalSlice]
    is_spliced: bool


def _norm_tokens(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _split_tokens(s: str) -> set[str]:
    return set(re.split(r"[^a-z0-9]+", (s or "").lower())) - {""}


def _key_core_tokens(key: str) -> str:
    s = key
    if s.startswith("PS_"):
        s = s[3:]
    if s.startswith(("ED_", "MC_")):
        s = s[3:]
    s = re.sub(r"_\d+(?:p\d+)?(?:BPM)?$", "", s, flags=re.I)
    return _norm_tokens(s)


def _is_non_vocal_name(name: str) -> bool:
    low = (name or "").lower()
    if low.endswith("_mx"):
        return True
    return bool(_split_tokens(name) & _NON_VOCAL_TOKENS)


def _is_explicit_vocal_name(name: str) -> bool:
    if _is_non_vocal_name(name):
        return False
    toks = _split_tokens(name)
    return bool(toks & _EXPLICIT_VOCAL_TOKENS) or any(
        t.endswith(("voxsolo", "tempvox")) for t in toks
    )


def _iter_riff_locations(f, start: int = 0, end: int | None = None):
    """Stream ``(cid, payload_offset, payload_size)`` across RIFF/LIST chunks without reading leaf payloads."""
    if end is None:
        f.seek(0, 2)
        end = f.tell()
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            break
        cid = hdr[:4].decode("ascii", "replace")
        size = struct.unpack_from("<I", hdr, 4)[0]
        ps = pos + 8
        pe = min(end, ps + size)
        if cid in ("RIFF", "LIST") and ps + 4 <= pe:
            f.seek(ps)
            _ftype = f.read(4)
            yield from _iter_riff_locations(f, ps + 4, pe)
        else:
            yield (cid, ps, pe - ps)
        pos = ps + size + (size % 2)


def _parse_riff(data: bytes, start: int = 0, end: int | None = None) -> list[tuple]:
    if end is None:
        end = len(data)
    pos = start
    out: list[tuple] = []
    while pos + 8 <= end:
        cid = data[pos:pos + 4].decode("ascii", "replace")
        size = struct.unpack_from("<I", data, pos + 4)[0]
        ps = pos + 8
        pe = min(end, ps + size)
        if cid in ("RIFF", "LIST") and ps + 4 <= pe:
            ftype = data[ps:ps + 4].decode("ascii", "replace")
            out.append((cid, ftype, _parse_riff(data, ps + 4, pe)))
        else:
            out.append((cid, None, data[ps:pe]))
        pos = ps + size + (size % 2)
    return out


def _find_chunks(nodes: list[tuple], target_cid: str) -> list[bytes]:
    out: list[bytes] = []
    for cid, ftype, val in nodes:
        if cid == target_cid and ftype is None:
            out.append(val)
        elif ftype is not None:
            out.extend(_find_chunks(val, target_cid))
    return out


def _find_lists(nodes: list[tuple], target_ftype: str) -> list[list[tuple]]:
    out: list[list[tuple]] = []
    for _cid, ftype, val in nodes:
        if ftype == target_ftype:
            out.append(val)
        if ftype is not None:
            out.extend(_find_lists(val, target_ftype))
    return out


def _sguid_to_fsb_map(bank_stem: str, banks_dir: Path) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for ext in (".assets.bank", ".streams.bank"):
        p = banks_dir / f"{bank_stem}{ext}"
        if not p.exists():
            continue
        try:
            with open(p, "rb") as f:
                for cid, ps, plen in _iter_riff_locations(f):
                    if cid == "WAV " and plen >= 24:
                        f.seek(ps)
                        wav = f.read(24)
                        if len(wav) >= 24:
                            mapping[wav[:16].hex()] = struct.unpack_from("<H", wav, 22)[0]
        except Exception:  # noqa: BLE001
            continue
    return mapping


def _parse_muted_guids_and_buses(tree: list[tuple]) -> tuple[set[str], set[str]]:
    muted: set[str] = set()
    for mc in _find_chunks(tree, "MUTE"):
        for off in range(0, len(mc) - 15, 16):
            muted.add(mc[off:off + 16].hex())

    muted_buses: set[str] = set()
    for gb in _find_lists(tree, "GBUS"):
        gbsb = _find_chunks(gb, "GBSB")
        bus = _find_chunks(gb, "BUS ")
        if not (gbsb and bus) or len(gbsb[0]) < 16 or len(bus[0]) < 18:
            continue
        # Only treat static -80dB buses as muted; automated buses (PROP present) swell up dynamically.
        if _find_chunks(gb, "PROP"):
            continue
        vol = struct.unpack_from("<f", bus[0], 14)[0]
        if math.isfinite(vol) and -120.0 <= vol <= -79.0:
            muted_buses.add(gbsb[0][:16].hex())
    return muted, muted_buses


def _parse_waits(tree: list[tuple]) -> dict[str, tuple[str, float, str]]:
    """Map ``wait_guid -> (sound_guid, trim_in_sec, bus_guid)``."""
    waits: dict[str, tuple[str, float, str]] = {}
    for w in _find_lists(tree, "WAIT"):
        waibs = _find_chunks(w, "WAIB")
        insts = _find_chunks(w, "INST")
        if not (waibs and insts) or len(waibs[0]) < 32:
            continue
        wb, ib = waibs[0], insts[0]
        trim_in = struct.unpack_from("<I", ib, 114)[0] / FMOD_CLOCK_HZ if len(ib) >= 118 else 0.0
        bus_guid = ib[86:102].hex() if len(ib) >= 102 else ""
        waits[wb[:16].hex()] = (wb[16:32].hex(), trim_in, bus_guid)
    return waits


def _extract_tlnb_triggers(
    tb: bytes,
    waits: dict[str, tuple[str, float, str]],
) -> list[tuple[float, float, float, str, str, str]]:
    """Return ``(tl_start, tl_end, trim_in, wait_guid, sound_guid, bus_guid)`` entries."""
    hits: list[tuple[float, float, float, str, str, str]] = []
    for wguid_hex, (sguid, trim_in, bus_guid) in waits.items():
        wb = bytes.fromhex(wguid_hex)
        start = 0
        while True:
            idx = tb.find(wb, start)
            if idx == -1:
                break
            if idx + 24 <= len(tb):
                tp, tl = struct.unpack_from("<II", tb, idx + 16)
                if tl > 0:
                    hits.append((
                        tp / FMOD_CLOCK_HZ,
                        (tp + tl) / FMOD_CLOCK_HZ,
                        trim_in,
                        wguid_hex,
                        sguid,
                        bus_guid,
                    ))
            start = idx + 1
    hits.sort()
    return hits


def resolve_bank_stem(
    key: str,
    banks_dir: Path,
    *,
    fmod_event: str | None = None,
    samples_index: list[tuple[Path, list[tuple[int, str, float]]]] | None = None,
    samples_index_fn=None,
) -> str | None:
    """Resolve the FMOD bank stem (without ``.bank``) owning ``key``, if paired banks exist."""
    if not key.startswith("PS_") or key in _EXCLUDED_KEYS:
        return None
    if not banks_dir or not banks_dir.exists():
        return None

    def _has_pair(stem: str) -> bool:
        return (banks_dir / f"{stem}.bank").exists() and (banks_dir / f"{stem}.streams.bank").exists()

    if fmod_event:
        ev_stem = fmod_event.strip().rsplit(".", 1)[-1].rsplit("/", 1)[-1]
        if ev_stem and _has_pair(ev_stem):
            return ev_stem

    if key in STORY_BANK_MAP:
        stem = STORY_BANK_MAP[key]
        return stem if _has_pair(stem) else None

    candidates = [f"MX_{key[3:]}"]
    if key.startswith("PS_ED_"):
        candidates.append(f"MX_{key[6:]}")
    for stem in candidates:
        if _has_pair(stem):
            return stem

    core = _key_core_tokens(key)
    if core and len(core) >= 4:
        idx_list = samples_index if samples_index is not None else (samples_index_fn() if samples_index_fn is not None else None)
        if idx_list:
            is_ed = key.startswith("PS_ED_")
            for bp, samples in idx_list:
                if not is_ed and bp.name.startswith("MX_ED_"):
                    continue
                stem = bp.name[:-len(".streams.bank")] if bp.name.endswith(".streams.bank") else bp.stem
                if not _has_pair(stem):
                    continue
                if any(core in _norm_tokens(s[1]) and not _is_non_vocal_name(s[1]) for s in samples):
                    return stem
    return None


def _pick_timeline_slices(
    tlnbs: list[bytes],
    waits: dict[str, tuple[str, float, str]],
    sguid_to_fsb: dict[str, int],
    samples: list[tuple[int, str, float]],
    muted: set[str],
    muted_buses: set[str],
    target_key: str | None,
) -> tuple[list[VocalSlice], float]:
    """Select the active timeline and convert triggers into filtered active slices."""
    core = _key_core_tokens(target_key) if target_key else ""
    best_score = (-1, -1.0)
    chosen_slices: list[VocalSlice] = []
    chosen_end = 0.0

    for tb in tlnbs:
        trigs = _extract_tlnb_triggers(tb, waits)
        active: list[VocalSlice] = []
        max_end = 0.0
        for tl_start, tl_end, trim_in, wg, sg, bg in trigs:
            max_end = max(max_end, tl_end)
            if wg in muted or bg in muted or bg in muted_buses:
                continue
            fsb_idx = sguid_to_fsb.get(sg)
            if fsb_idx is None or fsb_idx < 0 or fsb_idx >= len(samples):
                continue
            _i, sname, sdur = samples[fsb_idx]
            active.append(VocalSlice(
                tl_start=tl_start,
                tl_end=tl_end,
                trim_in=trim_in,
                sample_index=fsb_idx,
                sample_name=sname,
                sample_dur=sdur,
                bus_guid=bg,
            ))
        key_hit = 1 if (core and len(core) >= 4 and any(core in _norm_tokens(s.sample_name) for s in active)) else 0
        score = (key_hit, max_end)
        if score > best_score:
            best_score = score
            chosen_slices = active
            chosen_end = max_end
    return chosen_slices, chosen_end


def _filter_vocal_slices(slices: list[VocalSlice], target_key: str | None) -> list[VocalSlice]:
    if not slices:
        return []
    if len(slices) == 1:
        return [] if _is_non_vocal_name(slices[0].sample_name) else list(slices)

    explicit = [s for s in slices if _is_explicit_vocal_name(s.sample_name)]
    if explicit:
        return explicit

    non_inst = [s for s in slices if not _is_non_vocal_name(s.sample_name)]
    if non_inst:
        core = _key_core_tokens(target_key) if target_key else ""
        if core and len(core) >= 4:
            matched = [s for s in non_inst if core in _norm_tokens(s.sample_name)]
            if matched:
                return matched
        return non_inst
    return []


def _slice_rank(s: VocalSlice) -> tuple[int, float, int]:
    """Higher rank wins when two vocal slices overlap (prefer non-Streamer-Mode, longer)."""
    is_sw = 1 if ("sw" in _split_tokens(s.sample_name)) else 0
    return (0 if is_sw else 1, round(s.tl_end - s.tl_start, 3), -s.sample_index)


def _dedupe_overlapping_slices(slices: list[VocalSlice]) -> list[VocalSlice]:
    """Drop redundant parallel vocal stems (e.g., Streamer Mode ``_SW_VOX`` stacking over ``_VOX``)."""
    ordered = sorted(slices, key=lambda s: (s.tl_start, -(s.tl_end - s.tl_start)))
    kept: list[VocalSlice] = []
    for cand in ordered:
        cand_dur = cand.tl_end - cand.tl_start
        if cand_dur <= 0:
            continue
        replaced = False
        drop = False
        for idx, prev in enumerate(kept):
            ov = min(cand.tl_end, prev.tl_end) - max(cand.tl_start, prev.tl_start)
            shorter = min(cand_dur, prev.tl_end - prev.tl_start)
            if shorter > 0 and (ov / shorter) > 0.50:
                if _slice_rank(cand) > _slice_rank(prev):
                    kept[idx] = cand
                    replaced = True
                else:
                    drop = True
                break
        if not drop and not replaced:
            kept.append(cand)
    kept.sort(key=lambda s: (s.tl_start, s.tl_end))
    return kept


def parse_bank_timeline(
    bank_stem: str,
    banks_dir: Path,
    *,
    target_key: str | None = None,
    list_samples_fn=None,
) -> BankTimeline | None:
    """Parse ``<bank_stem>.bank`` and resolve ordered active vocal slices on its timeline."""
    ebank = banks_dir / f"{bank_stem}.bank"
    sbank = banks_dir / f"{bank_stem}.streams.bank"
    if not ebank.exists() or not sbank.exists() or list_samples_fn is None:
        return None

    samples = list_samples_fn(sbank)
    if not samples:
        return None
    tree = _parse_riff(ebank.read_bytes())
    waits = _parse_waits(tree)
    muted, muted_buses = _parse_muted_guids_and_buses(tree)
    sguid_to_fsb = _sguid_to_fsb_map(bank_stem, banks_dir)
    tlnbs = _find_chunks(tree, "TLNB")
    if not tlnbs:
        return None

    active, total_len = _pick_timeline_slices(
        tlnbs, waits, sguid_to_fsb, samples, muted, muted_buses, target_key,
    )
    vocal = _dedupe_overlapping_slices(_filter_vocal_slices(active, target_key))
    is_spliced = len(vocal) > 1 or any(
        s.trim_in > 0.01 or s.tl_start > 0.01 for s in vocal
    )
    return BankTimeline(
        bank_stem=bank_stem,
        event_bank=ebank,
        streams_bank=sbank,
        total_len=round(total_len, 3),
        slices=vocal,
        is_spliced=is_spliced,
    )


def _estimate_line_end(
    line_t: float,
    next_line_t: float | None,
    words: list[dict] | None,
    slice_src_hi: float,
) -> float:
    upper = min(slice_src_hi, next_line_t if next_line_t is not None else line_t + 5.0)
    if words:
        ends = [
            float(w["end"])
            for w in words
            if (line_t - 0.15) <= float(w.get("start", -1)) < (upper - 0.02)
            and "end" in w
        ]
        if ends:
            return min(upper, max(ends))
    return min(upper, line_t + 3.5)


def project_lines_to_timeline(
    slices: list[VocalSlice],
    lines_by_sample: dict[int, list[dict]],
    *,
    words_by_sample: dict[int, list[dict]] | None = None,
    emit_clear_markers: bool = True,
) -> list[dict]:
    """Project raw stem ASR lines onto an FMOD timeline, deduplicating seams & adding clears."""
    projected: list[tuple[float, float, str, float]] = []
    ordered_slices = sorted(slices, key=lambda s: (s.tl_start, s.tl_end))

    for sl in ordered_slices:
        raw_lines = lines_by_sample.get(sl.sample_index) or []
        raw_words = (words_by_sample or {}).get(sl.sample_index)
        src_lo = sl.trim_in
        src_hi = sl.trim_in + (sl.tl_end - sl.tl_start)
        for idx, ln in enumerate(raw_lines):
            t = float(ln["t"])
            text = (ln.get("text") or "").strip()
            if not text:
                continue
            if not (src_lo - 0.35 <= t < src_hi - 0.65):
                continue
            out_t = round(max(sl.tl_start, sl.tl_start + (t - sl.trim_in)), 2)
            if out_t < 0.0 or out_t >= sl.tl_end:
                continue
            if "end" in ln:
                raw_end = float(ln["end"])
            else:
                nxt_t = float(raw_lines[idx + 1]["t"]) if idx + 1 < len(raw_lines) else None
                raw_end = _estimate_line_end(t, nxt_t, raw_words, src_hi)
            out_end = round(min(sl.tl_end, max(out_t + 0.3, sl.tl_start + (raw_end - sl.trim_in))), 2)
            projected.append((out_t, out_end, text, sl.tl_end))

    projected.sort(key=lambda item: item[0])

    # Deduplicate identical normalized lines repeated across <1.5s slice crossfades
    deduped: list[tuple[float, float, str, float]] = []
    for item in projected:
        out_t, out_end, text, sl_end = item
        norm = _norm_tokens(text)
        if deduped and norm and norm == _norm_tokens(deduped[-1][2]) and (out_t - deduped[-1][0]) < 1.5:
            continue
        deduped.append(item)

    if not deduped:
        return []

    has_long_gap = len(ordered_slices) > 1 or any(
        deduped[i + 1][0] - deduped[i][1] >= 8.0 for i in range(len(deduped) - 1)
    )
    do_clear = emit_clear_markers and has_long_gap

    # Only cap clear markers at sl_end when there is an actual timeline gap after that slice.
    slice_gap_after: dict[float, bool] = {}
    for si, sl in enumerate(ordered_slices):
        gap = (si + 1 == len(ordered_slices)) or (ordered_slices[si + 1].tl_start - sl.tl_end >= 1.5)
        slice_gap_after[sl.tl_end] = gap

    out: list[dict] = []
    for idx, (out_t, out_end, text, sl_end) in enumerate(deduped):
        out.append({"t": out_t, "text": text})
        if not do_clear:
            continue
        nxt_t = deduped[idx + 1][0] if idx + 1 < len(deduped) else None
        is_long_pause = nxt_t is None or (nxt_t - out_end) >= 5.0
        if not is_long_pause:
            continue
        if nxt_t is None:
            cap = sl_end
        elif slice_gap_after.get(sl_end, True):
            cap = min(sl_end, nxt_t - 0.5)
        else:
            cap = nxt_t - 0.5
        clear_t = round(min(cap, max(out_t + 1.5, out_end + 0.5)), 2)
        if clear_t > out_t + 0.25 and (nxt_t is None or (nxt_t - clear_t) >= 2.0):
            out.append({"t": clear_t, "text": ""})
    return out

r"""Challenge generator -- UE 5.8.4 multi-feature musical-arc planner & emitter.

Lays out paced enemy waves calibrated to land the climax Boss around ~80% of
the song duration (plus 3 Encore leeway waves so fast runs never run dry),
driven by RMS + high-band onset flux, grunt-forward rotating wave archetypes
with Idol theme bias, selective PagodaArcPatternData spawn formations, balanced
22-arena selection with palette color variants, selective ArenaSwap, and
curated vibe-matched DataMods.

All confirmed tags, paths, and ArenaSwap enum values are harvested from UE
5.8.4 (CL-37209) live UE4SS reflection and documented in challenge_vocab.json.
"""
from __future__ import annotations

import hashlib
import math
import os
import random
import re
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import backup, cache as cm, gamestate, meta, paths

CHALLENGE_PROFILE_CACHE = paths.CACHE_DIR / "challenge_profiles.json"
_PROFILE_STORE = cm.JsonFileCache(CHALLENGE_PROFILE_CACHE)
PROFILE_SCHEMA_VER = 3

# Confirmed DT_IncursionDefs row names (harvested from UE 5.8.4 TEST_TAGS/Meta.json)
INCURSION_DEFS_TABLE = "/Script/Engine.DataTable'/Game/Pagoda/Levels/Test/DT_IncursionDefs.DT_IncursionDefs'"

WEIGHTS = {"regular": 1.0, "elite": 1.5, "bouncer": 2.5, "boss": 5.0}

GRUNT_ROWS = ("Mosher", "Mosher_Goober", "Grunt", "Grunt_Goober", "Echo", "Echo_Fire")
GUARD_ROWS = ("Baton", "Shield")
RANGED_ROWS = ("MagicalGirl", "DollClone")
ELITE_ROWS = ("Echo_Elite", "Stardoll_Elite", "Phantom_Partner")

REGULAR_TAGS = {
    "Mosher": 0.26,
    "Echo": 0.14,
    "Grunt": 0.13,
    "Mosher_Goober": 0.08,
    "Grunt_Goober": 0.07,
    "Echo_Fire": 0.06,
    "Baton": 0.09,
    "Shield": 0.05,
    "MagicalGirl": 0.07,
    "DollClone": 0.05,
}
BOUNCER_TAG = "BouncerBoss"
BOSS_TAGS = ["RebelBoss", "DollBoss", "ShredBoss", "ProphetBoss", "DancerBoss"]

IDOL_TO_BOSS = {
    "Rebel": "RebelBoss",
    "Doll": "DollBoss",
    "Shred": "ShredBoss",
    "Prophet": "ProphetBoss",
    "Dancer": "DancerBoss",
}

IDOL_TO_ELITE = {
    "Doll": "Stardoll_Elite",
    "Dancer": "Phantom_Partner",
    "Shred": "Echo_Elite",
}

IDOL_ENEMY_BIAS = {
    "Doll": {
        "DollClone": 1.55,
        "MagicalGirl": 1.25,
        "Echo": 1.20,
    },
    "Dancer": {
        "Echo_Fire": 1.65,
        "Echo": 1.25,
        "MagicalGirl": 1.20,
        "Grunt": 1.15,
    },
    "Shred": {
        "Echo_Fire": 1.40,
        "Echo": 1.30,
        "Baton": 1.25,
        "Mosher": 1.25,
    },
    "Rebel": {
        "Mosher": 1.40,
        "Mosher_Goober": 1.45,
        "Grunt_Goober": 1.35,
        "Baton": 1.25,
    },
    "Prophet": {
        "Shield": 1.25,
        "Baton": 1.30,
        "Grunt": 1.35,
        "Grunt_Goober": 1.25,
    },
    "Custom": {},
}

ARCHETYPE_WEIGHTS = {
    "Warmup": {
        "Mosher": 0.30,
        "Grunt": 0.22,
        "Mosher_Goober": 0.16,
        "Grunt_Goober": 0.14,
        "Echo": 0.18,
    },
    "Groove": {
        "Mosher": 0.26,
        "Echo": 0.14,
        "Grunt": 0.13,
        "Mosher_Goober": 0.08,
        "Grunt_Goober": 0.07,
        "Echo_Fire": 0.06,
        "Baton": 0.09,
        "Shield": 0.05,
        "MagicalGirl": 0.07,
        "DollClone": 0.05,
    },
    "Swarm": {
        "Mosher": 0.28,
        "Echo": 0.18,
        "Echo_Fire": 0.14,
        "Mosher_Goober": 0.12,
        "Grunt_Goober": 0.08,
        "Grunt": 0.06,
        "Baton": 0.06,
        "Shield": 0.03,
        "MagicalGirl": 0.05,
    },
    "Guard Phalanx": {
        "Shield": 0.22,
        "Baton": 0.20,
        "Mosher": 0.20,
        "Grunt": 0.14,
        "Echo": 0.10,
        "Echo_Fire": 0.04,
        "MagicalGirl": 0.06,
        "DollClone": 0.04,
    },
    "Ranged Crossfire": {
        "MagicalGirl": 0.20,
        "DollClone": 0.18,
        "Mosher": 0.20,
        "Echo": 0.12,
        "Grunt": 0.10,
        "Echo_Fire": 0.06,
        "Shield": 0.08,
        "Baton": 0.06,
    },
    "Bouncer Drop": {
        "Mosher": 0.24,
        "Echo": 0.16,
        "Echo_Fire": 0.10,
        "Grunt": 0.12,
        "Baton": 0.16,
        "Shield": 0.10,
        "MagicalGirl": 0.06,
        "DollClone": 0.06,
    },
    "Elite Mix": {
        "Mosher": 0.20,
        "Echo": 0.14,
        "Echo_Fire": 0.10,
        "Grunt": 0.10,
        "Mosher_Goober": 0.04,
        "Baton": 0.13,
        "Shield": 0.09,
        "MagicalGirl": 0.11,
        "DollClone": 0.09,
    },
    "Finale": {
        "Mosher": 0.22,
        "Echo": 0.14,
        "Echo_Fire": 0.10,
        "Grunt": 0.12,
        "Baton": 0.14,
        "Shield": 0.08,
        "MagicalGirl": 0.11,
        "DollClone": 0.09,
    },
}

PATTERN_PRESETS = {
    "Warmup": {},
    "Groove": {},
    "Swarm": "/Script/Pagoda.PagodaArcPatternData(Radius=140.000000,ArcAngleStartDegrees=0.000000,ArcAngleEndDegrees=360.000000,bSpawnRelativeToPlayer=True)",
    "Guard Phalanx": "/Script/Pagoda.PagodaArcPatternData(Radius=125.000000,ArcAngleStartDegrees=-60.000000,ArcAngleEndDegrees=60.000000,bSpawnRelativeToPlayer=True)",
    "Ranged Crossfire": "/Script/Pagoda.PagodaArcPatternData(Radius=185.000000,ArcAngleStartDegrees=0.000000,ArcAngleEndDegrees=360.000000,bSpawnRelativeToPlayer=True)",
    "Bouncer Drop": "/Script/Pagoda.PagodaArcPatternData(Radius=130.000000,ArcAngleStartDegrees=-80.000000,ArcAngleEndDegrees=80.000000,bSpawnRelativeToPlayer=True)",
    "Elite Mix": {},
    "Finale": {},
}

def _mod(folder: str, name: str) -> str:
    return f"/Game/Pagoda/DataMod/{folder}/DA_DataMod_{name}.DA_DataMod_{name}"


# Curated, playtest-safe modifiers verified against UE 5.8.4 DA_DataMod_*
HELP_MODS = {
    "AddFeverBar": _mod("Help", "AddFeverBar"),
    "IncreasedFeverRegen_50Percent": _mod("Help", "IncreasedFeverRegen_50Percent"),
    "IncreasedFeverRegen_75Percent": _mod("Help", "IncreasedFeverRegen_75Percent"),
    "FasterTakedownTokenRegen_50Percent": _mod("Help", "FasterTakedownTokenRegen_50Percent"),
    "AddTakedownToken": _mod("Help", "AddTakedownToken"),
    "PlayerHealthRegen": _mod("Help", "PlayerHealthRegen"),
    "IncreasedHealthPickupChance_50Percent": _mod("Help", "IncreasedHealthPickupChance_50Percent"),
}
HINDER_MODS = {
    "EnemyIncreasedHealth": _mod("Hinder", "EnemyIncreasedHealth"),
    "Enemy10PercentArmor": _mod("Hinder", "Enemy10PercentArmor"),
    "BossIncreasedHealth": _mod("Hinder", "BossIncreasedHealth"),
    "BouncerFullArmor": _mod("Hinder", "BouncerFullArmor"),
    "GuardFullArmor": _mod("Hinder", "GuardFullArmor"),
    "MosherFullArmor": _mod("Hinder", "MosherFullArmor"),
    "EliteEcho": _mod("Hinder", "EliteEcho"),
    "DecreasedHealthPickupChance": _mod("Hinder", "DecreasedHealthPickupChance"),
    "DoubleTime": _mod("Hinder", "DoubleTime"),
    "HalfTime": _mod("Hinder", "HalfTime"),
}
ALL_MODS = {**HINDER_MODS, **HELP_MODS}

MOD_LABELS = {
    "AddFeverBar": "+Fever Bar",
    "IncreasedFeverRegen_50Percent": "+50% Fever Regen",
    "IncreasedFeverRegen_75Percent": "+75% Fever Regen",
    "FasterTakedownTokenRegen_50Percent": "+50% Takedown Regen",
    "AddTakedownToken": "+1 Takedown Token",
    "PlayerHealthRegen": "HP Regen",
    "IncreasedHealthPickupChance_50Percent": "+50% Heal Drops",
    "EnemyIncreasedHealth": "Enemy +HP",
    "Enemy10PercentArmor": "10% Armor",
    "BossIncreasedHealth": "Boss +HP",
    "BouncerFullArmor": "Armored Bouncers",
    "GuardFullArmor": "Armored Guards",
    "MosherFullArmor": "Armored Moshers",
    "EliteEcho": "Elite Echoes",
    "DecreasedHealthPickupChance": "Fewer Heal Drops",
    "DoubleTime": "DoubleTime",
    "HalfTime": "HalfTime",
}

BANNED_MUTATORS = frozenset({
    "PlayerOneHitWonder",
    "PlayerNoFocus",
    "NoHealthPickups",
    "RemoveFeverBar",
    "RemoveFeverRush",
    "PlayerDoubleIncomingDamage",
    "EnemyFullArmor",
    "DecreasedPerfectWindow",
})

# All 22 public playable arenas harvested from UE 5.8.4 DA_Arenas (excl. Internal & Greenscreen)
# vibe = (drive, brightness, tempo, contrast) in [0, 1]
ARENA_CATALOG = [
    {"tag": "Environment.Arena.Default", "label": "Default", "idol": "Custom", "colors": 2,
     "tier": "core", "vibe": (0.45, 0.50, 0.45, 0.45), "keywords": ()},
    {"tag": "Environment.Arena.Bubblepop", "label": "Bubblepop", "idol": "Custom", "colors": 2,
     "tier": "core", "vibe": (0.62, 0.85, 0.55, 0.35), "keywords": ("pop", "candy", "bubble")},
    {"tag": "Environment.Arena.AstralWaters", "label": "Astral Waters", "idol": "Custom", "colors": 2,
     "tier": "core", "vibe": (0.25, 0.55, 0.28, 0.72), "keywords": ("astral", "dream", "ocean", "sea")},
    {"tag": "Environment.Arena.Beach", "label": "Beach", "idol": "Custom", "colors": 2,
     "tier": "core", "vibe": (0.48, 0.78, 0.38, 0.38), "keywords": ("beach", "summer", "surf", "island", "tropical")},
    {"tag": "Environment.Arena.TVRoom", "label": "TV Room", "idol": "Custom", "colors": 1,
     "tier": "novelty", "vibe": (0.52, 0.68, 0.62, 0.58), "keywords": ("arcade", "pixel", "retro", "tv", "video", "game")},
    {"tag": "Environment.Arena.Halloween", "label": "Halloween", "idol": "Custom", "colors": 2,
     "tier": "seasonal", "vibe": (0.65, 0.28, 0.55, 0.65), "keywords": ("halloween", "spooky", "ghost", "monster", "zombie", "vampire", "thriller", "nightmare")},
    {"tag": "Environment.Arena.Winter", "label": "Winter", "idol": "Custom", "colors": 2,
     "tier": "seasonal", "vibe": (0.35, 0.62, 0.35, 0.55), "keywords": ("winter", "christmas", "jingle", "snow", "holiday", "santa", "frost", "xmas")},
    {"tag": "Environment.Arena.Idol.Doll.WaterArena", "label": "Dark Water", "idol": "Doll", "colors": 2,
     "tier": "core", "vibe": (0.38, 0.35, 0.35, 0.78), "keywords": ("rain", "drown", "abyss", "shadow")},
    {"tag": "Environment.Arena.Idol.Doll.WaterArena.Day", "label": "Bright Lake", "idol": "Doll", "colors": 2,
     "tier": "core", "vibe": (0.32, 0.76, 0.40, 0.60), "keywords": ("lake", "river", "sky", "sunrise")},
    {"tag": "Environment.Arena.Idol.Doll.Planetarium", "label": "Planetarium", "idol": "Doll", "colors": 2,
     "tier": "core", "vibe": (0.42, 0.65, 0.42, 0.74), "keywords": ("space", "star", "stars", "galaxy", "moon", "cosmic", "planet", "orbit")},
    {"tag": "Environment.Arena.Idol.Prophet.RecordingStudio", "label": "Recording Studio", "idol": "Prophet", "colors": 2,
     "tier": "core", "vibe": (0.30, 0.42, 0.30, 0.52), "keywords": ("studio", "mic", "jazz", "blues")},
    {"tag": "Environment.Arena.Idol.Prophet.RecordingStudioGilded", "label": "Gilded Studio", "idol": "Prophet", "colors": 2,
     "tier": "core", "vibe": (0.50, 0.60, 0.45, 0.55), "keywords": ("gold", "golden", "funk", "soul", "crown")},
    {"tag": "Environment.Arena.Idol.Prophet.ParkingLot", "label": "Parking Lot", "idol": "Prophet", "colors": 2,
     "tier": "core", "vibe": (0.55, 0.40, 0.48, 0.35), "keywords": ("car", "drive", "highway", "midnight")},
    {"tag": "Environment.Arena.Idol.Prophet.ColosseumHall", "label": "Concert Hall", "idol": "Prophet", "colors": 2,
     "tier": "core", "vibe": (0.68, 0.58, 0.58, 0.68), "keywords": ("symphony", "concert", "stage", "opera")},
    {"tag": "Environment.Arena.Idol.Prophet.ColosseumArena.Phase3", "label": "Gold Coliseum", "idol": "Prophet", "colors": 2,
     "tier": "core", "vibe": (0.80, 0.62, 0.72, 0.62), "keywords": ("champion", "king", "arena", "legend", "glory")},
    {"tag": "Environment.Arena.Idol.Rebel.Platform", "label": "Subway Platform", "idol": "Rebel", "colors": 2,
     "tier": "core", "vibe": (0.74, 0.42, 0.72, 0.32), "keywords": ("subway", "train", "street", "punk", "riot", "rebel")},
    {"tag": "Environment.Arena.Idol.Rebel.Abstract", "label": "Abstract", "idol": "Rebel", "colors": 2,
     "tier": "core", "vibe": (0.68, 0.55, 0.76, 0.72), "keywords": ("cyber", "glitch", "neon", "acid")},
    {"tag": "Environment.Arena.Idol.Shred.Reactor", "label": "Reactor", "idol": "Shred", "colors": 3,
     "tier": "core", "vibe": (0.88, 0.48, 0.85, 0.30), "keywords": ("metal", "rock", "shred", "power", "machine")},
    {"tag": "Environment.Arena.Idol.Shred.BrokenReactor", "label": "Broken Reactor", "idol": "Shred", "colors": 3,
     "tier": "core", "vibe": (0.90, 0.30, 0.82, 0.58), "keywords": ("broken", "chaos", "wreck", "doom", "rage")},
    {"tag": "Environment.Arena.Idol.Dancer.Nightclub", "label": "Nightclub", "idol": "Dancer", "colors": 2,
     "tier": "core", "vibe": (0.76, 0.72, 0.65, 0.40), "keywords": ("disco", "club", "dance", "party", "boogie", "groove")},
    {"tag": "Environment.Arena.Idol.Dancer.Ashlands", "label": "Ashlands", "idol": "Dancer", "colors": 2,
     "tier": "core", "vibe": (0.78, 0.25, 0.62, 0.48), "keywords": ("ash", "dark", "dust", "ember")},
    {"tag": "Environment.Arena.Idol.Dancer.Volcano", "label": "Volcano", "idol": "Dancer", "colors": 2,
     "tier": "core", "vibe": (0.92, 0.52, 0.78, 0.45), "keywords": ("fire", "burn", "volcano", "inferno", "flame", "lava", "hell")},
]

ARENAS = [a["tag"] for a in ARENA_CATALOG]
ARENA_BY_TAG = {a["tag"]: a for a in ARENA_CATALOG}
DEFAULT_ARENA = ARENAS[0]

BASE_CLEAR_S = 1.5
REF_TEMPO = 145.0
LEEWAY_WAVES = 3
SECS_PER_WAVE = 12.0
MIN_WAVES = 8
MAX_REAL_WAVES = 32
MAX_WAVE_ENEMIES = 12
DIFF_SCALE = {"easy": 0.72, "normal": 1.00, "hard": 1.25}
PRE_BOSS_FRAC_BY_DIFF = {"easy": 0.72, "normal": 0.80, "hard": 0.86}

_ANCHORS = {
    "energy": (0.35, 0.72),
    "brightness": (0.18, 0.72),
    "tempo": (120.0, 215.0),
    "contrast": (0.18, 0.65),
    "percussiveness": (0.15, 0.70),
}


def profile_session(*, flush_every: int = 25):
    """Coalesce ``challenge_profiles.json`` writes across multi-song challenge sync runs."""
    return _PROFILE_STORE.batch(flush_every=flush_every)


def _bin_100(arr: np.ndarray, *, smooth_divisor: int = 100, peak_norm: bool = True) -> list[float]:
    f = np.asarray(arr, dtype=float)
    if f.size == 0:
        return []
    if peak_norm:
        mx = float(np.max(f))
        if mx > 0:
            f = f / mx
    k = max(1, len(f) // smooth_divisor)
    smoothed = np.convolve(f, np.ones(k) / k, mode="same")
    if len(smoothed) > 100:
        idx = np.linspace(0, len(smoothed) - 1, 100).round().astype(int)
        binned = smoothed[idx]
    else:
        binned = smoothed
    return [round(float(v), 4) for v in binned]


def _extract_audio_features(path: str) -> dict:
    """Single-pass vectorized RMS + unweighted centroid/mid-high brightness + flux."""
    fft_n = 2048
    hann = np.hanning(fft_n).astype(np.float32)

    try:
        import soundfile as sf

        with sf.SoundFile(str(path)) as f:
            sr = int(f.samplerate)
            duration = f.frames / float(sr) if sr > 0 else 0.0
            hop = max(1, round(sr * (512 / 22050.0)))
            freqs = np.fft.rfftfreq(fft_n, 1.0 / float(sr))
            hi_mask = freqs >= 1400.0
            stride = max(1, round(0.08 * sr / hop))
            win_offsets = np.arange(fft_n)[None, :]

            hop_ms: list[np.ndarray] = []
            cent_parts: list[np.ndarray] = []
            hi_ratio_parts: list[np.ndarray] = []
            flux_t_parts: list[np.ndarray] = []
            flux_v_parts: list[np.ndarray] = []
            prev_hi: np.ndarray | None = None
            frame_offset = 0

            for blk in f.blocks(blocksize=hop * 256, dtype="float32", always_2d=True):
                mono = blk.mean(axis=1) if blk.shape[1] > 1 else blk[:, 0]
                n_full = len(mono) // hop
                if n_full:
                    hop_ms.append((mono[: n_full * hop].reshape(n_full, hop) ** 2).mean(axis=1))
                rem = mono[n_full * hop :]
                if len(rem):
                    hop_ms.append(np.array([float((rem ** 2).mean())], dtype=np.float32))

                if len(mono) >= fft_n:
                    starts = np.arange(0, len(mono) - fft_n + 1, hop * stride)
                    if len(starts):
                        frames = mono[starts[:, None] + win_offsets] * hann[None, :]
                        mag = np.abs(np.fft.rfft(frames, axis=1))
                        tot = mag.sum(axis=1)
                        active = tot > 1e-4
                        if np.any(active):
                            cents = (mag[active] @ freqs) / tot[active]
                            hi_ratio = mag[active][:, hi_mask].sum(axis=1) / tot[active]
                            cent_parts.append(cents)
                            hi_ratio_parts.append(hi_ratio)

                        hi_mag = mag[:, hi_mask]
                        if prev_hi is not None:
                            combined_hi = np.vstack([prev_hi[None, :], hi_mag])
                            diffs = np.maximum(0.0, np.diff(combined_hi, axis=0)).sum(axis=1)
                        else:
                            first_z = np.zeros((1,), dtype=np.float32)
                            rest_d = (
                                np.maximum(0.0, np.diff(hi_mag, axis=0)).sum(axis=1)
                                if len(hi_mag) > 1
                                else np.zeros(0, dtype=np.float32)
                            )
                            diffs = np.concatenate([first_z, rest_d])
                        prev_hi = hi_mag[-1]
                        hf_arr = diffs / np.maximum(tot, 1e-4)
                        flux_t_parts.append((frame_offset + starts) / float(sr))
                        flux_v_parts.append(hf_arr)

                frame_offset += len(mono)

            ms = np.concatenate(hop_ms) if hop_ms else np.zeros(0, dtype=np.float32)
            rms = (
                np.sqrt(np.convolve(np.pad(ms, (2, 2)), [0.25, 0.25, 0.25, 0.25], mode="valid")[:-1]).astype(np.float32)
                if ms.size
                else ms
            )
    except Exception:  # noqa: BLE001
        from . import analyzer

        summary = analyzer.audio_rms_summary(str(path))
        duration = float(summary["duration"])
        rms = np.asarray(summary["rms"], dtype=np.float32)
        cent_parts, hi_ratio_parts, flux_t_parts, flux_v_parts = [], [], [], []

    curve = _bin_100(rms, peak_norm=True)
    if len(rms):
        rms_max = float(np.max(rms)) or 1.0
        rms_n = rms / rms_max
        pos_rms = np.maximum(0.0, np.diff(rms_n, prepend=rms_n[:1]))
        if flux_t_parts and duration > 0:
            sf_t = np.concatenate(flux_t_parts)
            sf_v = np.concatenate(flux_v_parts)
            t_grid = np.linspace(0.0, duration, len(pos_rms))
            sf_interp = np.interp(t_grid, sf_t, sf_v)
            sf_p95 = float(np.percentile(sf_interp, 95)) or 1.0
            pr_p95 = float(np.percentile(pos_rms, 95)) or 1.0
            raw_onset = 0.5 * np.clip(pos_rms / pr_p95, 0.0, 2.0) + 0.5 * np.clip(sf_interp / sf_p95, 0.0, 2.0)
            sf_mean = float(np.mean(sf_v))
            raw_perc = 0.5 * (float(np.mean(pos_rms)) / 0.035) + 0.5 * (sf_mean / 0.35)
        else:
            raw_onset = pos_rms
            raw_perc = float(np.mean(pos_rms)) / 0.035
        onset_curve = _bin_100(raw_onset, peak_norm=True)
        percussiveness = float(np.clip(raw_perc, 0.0, 1.0))
    else:
        onset_curve = []
        percussiveness = 0.4

    c_arr = np.asarray(curve, dtype=float)
    if c_arr.size:
        overall = float(np.mean(c_arr))
        p25, p75, p90 = [float(np.percentile(c_arr, q)) for q in (25, 75, 90)]
        energy = float(0.55 * overall + 0.45 * p75)
        contrast = float(np.clip((p90 - p25) / max(p90, 1e-6), 0.0, 1.0))
    else:
        overall, energy, contrast = 0.0, 0.0, 0.0

    if cent_parts and hi_ratio_parts:
        mean_cent = float(np.mean(np.concatenate(cent_parts)))
        mean_hi = float(np.mean(np.concatenate(hi_ratio_parts)))
        brightness = float(np.clip(
            0.5 * ((mean_cent - 1000.0) / 3200.0) + 0.5 * ((mean_hi - 0.12) / 0.45),
            0.0,
            1.0,
        ))
    else:
        brightness = 0.45

    return {
        "audio_dur": round(float(duration), 4),
        "overall": round(overall, 5),
        "energy": round(energy, 5),
        "contrast": round(contrast, 5),
        "brightness": round(brightness, 5),
        "percussiveness": round(percussiveness, 5),
        "curve": curve,
        "onset_curve": onset_curve,
    }


def _features_from_summary(audio_summary: dict) -> dict:
    """Fast fallback when a caller passes precomputed audio_summary without an OGG read."""
    rms = np.asarray(audio_summary.get("rms", []), dtype=float)
    dur = float(audio_summary.get("duration") or 0.0)
    curve = _bin_100(rms, peak_norm=True)
    if rms.size:
        rmx = float(np.max(rms)) or 1.0
        pos_rms = np.maximum(0.0, np.diff(rms / rmx, prepend=rms[:1] / rmx))
        onset_curve = _bin_100(pos_rms, peak_norm=True)
        perc = float(np.clip(np.mean(pos_rms) / 0.035, 0.0, 1.0))
    else:
        onset_curve, perc = [], 0.4
    c_arr = np.asarray(curve, dtype=float)
    if c_arr.size:
        overall = float(np.mean(c_arr))
        p25, p75, p90 = [float(np.percentile(c_arr, q)) for q in (25, 75, 90)]
        energy = float(0.55 * overall + 0.45 * p75)
        contrast = float(np.clip((p90 - p25) / max(p90, 1e-6), 0.0, 1.0))
    else:
        overall, energy, contrast = 0.0, 0.0, 0.0
    return {
        "audio_dur": round(dur, 4),
        "overall": round(overall, 5),
        "energy": round(energy, 5),
        "contrast": round(contrast, 5),
        "brightness": 0.45,
        "percussiveness": round(perc, 5),
        "curve": curve,
        "onset_curve": onset_curve,
    }


def _is_fresh_v3_rec(rec: object, size: int, mtime_ns: int) -> bool:
    return (
        isinstance(rec, dict)
        and rec.get("schema_ver") == PROFILE_SCHEMA_VER
        and rec.get("size") == size
        and rec.get("mtime_ns") == mtime_ns
        and isinstance(rec.get("curve"), list)
        and isinstance(rec.get("onset_curve"), list)
    )


def profile(folder: str, *, audio_summary: dict | None = None) -> dict:
    """Multi-feature spectral + dynamic + tempo profile (cached in challenge_profiles.json v3)."""
    base = paths.imported_songs_dir() / folder
    data, _ = meta.read_meta(base / "Meta.json")
    tempo = float(data.get("tempo") or REF_TEMPO)
    ogg = base / "Audio.ogg"
    st = ogg.stat() if ogg.exists() else None

    cache_data = _PROFILE_STORE.load()
    rec = cache_data.get(folder)
    if audio_summary is None and st is not None and _is_fresh_v3_rec(rec, st.st_size, st.st_mtime_ns):
        feats = rec
    else:
        if audio_summary is not None and (st is None or not ogg.exists()):
            feats = _features_from_summary(audio_summary)
        elif st is not None and ogg.exists():
            feats = _extract_audio_features(str(ogg))
        else:
            feats = _features_from_summary(audio_summary or {"duration": 180.0, "rms": []})

        if audio_summary is None and st is not None:
            cache_data[folder] = {
                "schema_ver": PROFILE_SCHEMA_VER,
                "size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
                **feats,
            }
            _PROFILE_STORE.mark_dirty(cache_data)

    audio_dur = float(feats.get("audio_dur") or 0.0)
    dur = max(30.0, audio_dur - float(data.get("startSongOffset") or 0) - float(data.get("endSongOffset") or 0))
    return {
        "folder": folder,
        "unique_id": data.get("uniqueId"),
        "name": data.get("songName", folder),
        "tempo": tempo,
        "duration": dur,
        "has_tempo_shifts": bool(data.get("customTempoSections")),
        "curve": np.asarray(feats["curve"], dtype=float),
        "onset_curve": np.asarray(feats["onset_curve"], dtype=float),
        "overall": float(feats["overall"]),
        "energy": float(feats["energy"]),
        "contrast": float(feats["contrast"]),
        "brightness": float(feats["brightness"]),
        "percussiveness": float(feats["percussiveness"]),
    }


def _extract_worker(folder: str) -> tuple[str, int, int, dict]:
    ogg = paths.imported_songs_dir() / folder / "Audio.ogg"
    st = ogg.stat()
    return folder, st.st_size, st.st_mtime_ns, _extract_audio_features(str(ogg))


def build_library_context(folders: list[str]) -> dict:
    """Pre-extract stale profiles in parallel and compute library quantile tables."""
    cache_data = _PROFILE_STORE.load()
    base_dir = paths.imported_songs_dir()
    stale: list[str] = []
    for folder in folders:
        ogg = base_dir / folder / "Audio.ogg"
        if not ogg.exists():
            continue
        st = ogg.stat()
        if not _is_fresh_v3_rec(cache_data.get(folder), st.st_size, st.st_mtime_ns):
            stale.append(folder)

    if stale:
        workers = min(8, os.cpu_count() or 4, len(stale))
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for folder, size, mtime_ns, feats in pool.map(_extract_worker, stale):
                    cache_data[folder] = {
                        "schema_ver": PROFILE_SCHEMA_VER,
                        "size": size,
                        "mtime_ns": mtime_ns,
                        **feats,
                    }
        except Exception:  # noqa: BLE001 (fallback to sequential extraction if thread I/O fails)
            for folder in stale:
                f_out, size, mtime_ns, feats = _extract_worker(folder)
                cache_data[f_out] = {
                    "schema_ver": PROFILE_SCHEMA_VER,
                    "size": size,
                    "mtime_ns": mtime_ns,
                    **feats,
                }
        _PROFILE_STORE.mark_dirty(cache_data)

    profs = [profile(f) for f in folders]
    quantiles: dict[str, tuple[list[float], list[float]]] = {}
    q_probs = [5, 20, 40, 60, 80, 95]
    y_knots = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
    if len(profs) >= 5:
        for key in ("energy", "brightness", "tempo", "contrast", "percussiveness"):
            vals = np.array([p[key] for p in profs], dtype=float)
            knots = [float(np.percentile(vals, q)) for q in q_probs]
            if knots[-1] - knots[0] > 1e-6:
                quantiles[key] = (knots, y_knots)
    return {
        "quantiles": quantiles,
        "arena_counts": Counter(),
        "boss_counts": Counter(),
        "expected_per_arena": max(1.0, len(folders) / float(len(ARENA_CATALOG))),
        "total_songs": len(folders),
    }


def _norm_feature(val: float, key: str, library_context: dict | None) -> float:
    if library_context and key in library_context.get("quantiles", {}):
        knots, y_knots = library_context["quantiles"][key]
        return float(np.clip(np.interp(val, knots, y_knots), 0.0, 1.0))
    lo, hi = _ANCHORS[key]
    if hi <= lo:
        return 0.5
    return float(np.clip((val - lo) / (hi - lo), 0.0, 1.0))


def _norm_features(prof: dict, library_context: dict | None) -> dict[str, float]:
    n_energy = _norm_feature(prof["energy"], "energy", library_context)
    n_bright = _norm_feature(prof["brightness"], "brightness", library_context)
    n_tempo = _norm_feature(prof["tempo"], "tempo", library_context)
    n_contrast = _norm_feature(prof["contrast"], "contrast", library_context)
    n_perc = _norm_feature(prof["percussiveness"], "percussiveness", library_context)
    drive = float(np.clip(0.45 * n_energy + 0.30 * n_perc + 0.25 * n_tempo, 0.0, 1.0))
    return {
        "energy": n_energy,
        "drive": drive,
        "brightness": n_bright,
        "tempo": n_tempo,
        "contrast": n_contrast,
        "percussiveness": n_perc,
    }


def _song_rng(unique_id_or_folder, seed: int = 0) -> random.Random:
    digest = hashlib.blake2b(f"{unique_id_or_folder}:{seed}".encode("utf-8"), digest_size=8).digest()
    return random.Random(int.from_bytes(digest, "big"))


def _challenge_guid(unique_id_or_folder, seed: int = 0) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"dadtool-challenge:{unique_id_or_folder}:{seed}").hex.upper()


def _curve_at(curve: np.ndarray, frac: float, default: float = 0.5) -> float:
    if len(curve) == 0:
        return default
    return float(curve[min(len(curve) - 1, max(0, int(frac * len(curve))))])


def _select_arena(
    prof: dict,
    norms: dict[str, float],
    rng: random.Random,
    library_context: dict | None = None,
) -> tuple[dict, int]:
    """Select an arena + color palette index balanced across the 22-arena pool."""
    song_vec = (norms["drive"], norms["brightness"], norms["tempo"], norms["contrast"])
    title_low = f"{prof.get('name', '')} {prof.get('folder', '')}".lower()
    counts = library_context["arena_counts"] if library_context else None
    exp_per = library_context["expected_per_arena"] if library_context else 1.0

    scored: list[tuple[float, dict]] = []
    for arena in ARENA_CATALOG:
        av = arena["vibe"]
        dist = math.sqrt(sum((a - b) ** 2 for a, b in zip(song_vec, av)))
        cost = dist
        if arena["tier"] == "novelty":
            cost += 0.16
        elif arena["tier"] == "seasonal":
            cost += 0.17
        if any(re.search(rf"\b{re.escape(kw)}\b", title_low) for kw in arena["keywords"]):
            cost -= 0.35
        if counts is not None:
            cost += 0.18 * (counts[arena["tag"]] / max(1.0, exp_per))
        scored.append((cost, arena))

    scored.sort(key=lambda item: item[0])
    top = scored[:4]
    min_c = top[0][0]
    temp = 0.12
    weights = [math.exp(-(c - min_c) / temp) for c, _ in top]
    chosen = rng.choices([a for _, a in top], weights=weights, k=1)[0]
    if counts is not None:
        counts[chosen["tag"]] += 1
    color_idx = rng.randrange(chosen["colors"])
    return chosen, color_idx


def _select_arena_swap(prof: dict, norms: dict[str, float], rng: random.Random) -> dict:
    """Enable mid-song ArenaSwap selectively on dramatic, high-contrast, or variable-BPM tracks."""
    disabled = {
        "enabledSwapModes": [],
        "enabledSwapPlayerActions": [],
        "arenaSwapExposedProperties": {"requiredRounds": 0, "requiredEnemyKills": 0},
    }
    if not ((prof["has_tempo_shifts"] and norms["contrast"] >= 0.45) or norms["contrast"] >= 0.82):
        return disabled

    if prof["has_tempo_shifts"] or norms["drive"] >= 0.65:
        kills = rng.choice([14, 16, 18, 20])
        return {
            "enabledSwapModes": ["OnEnemyKills"],
            "enabledSwapPlayerActions": [],
            "arenaSwapExposedProperties": {"requiredRounds": 0, "requiredEnemyKills": kills},
        }
    if prof["duration"] < 185 and rng.random() < 0.45:
        return {
            "enabledSwapModes": ["OnWaveEnd"],
            "enabledSwapPlayerActions": [],
            "arenaSwapExposedProperties": {"requiredRounds": 0, "requiredEnemyKills": 0},
        }
    actions = rng.choice([["Finisher", "Takedown"], ["PerfectCounter", "Finisher"], ["Takedown"]])
    return {
        "enabledSwapModes": ["PlayerAction"],
        "enabledSwapPlayerActions": actions,
        "arenaSwapExposedProperties": {"requiredRounds": 0, "requiredEnemyKills": 0},
    }


def _boss_label(row_name: str) -> str:
    return row_name.removesuffix("Boss").split(".")[-1]


def _select_elite(idol: str, rng: random.Random) -> str:
    if idol in IDOL_TO_ELITE:
        return IDOL_TO_ELITE[idol]
    return rng.choice(ELITE_ROWS)


def _select_bosses(
    arena: dict,
    prof: dict,
    norms: dict[str, float],
    boss_mode: str,
    rng: random.Random,
    library_context: dict | None = None,
) -> list[str]:
    if boss_mode == "none":
        return []

    if boss_mode == "auto" and ((norms["drive"] < 0.35 and prof["duration"] < 245) or norms["drive"] < 0.22):
        return []

    n_boss = 2 if boss_mode == "force" else 1
    idol = arena["idol"]
    boss_counts = library_context["boss_counts"] if library_context else None

    if idol in IDOL_TO_BOSS:
        primary = IDOL_TO_BOSS[idol]
    else:
        if boss_counts is not None:
            exp_b = max(1.0, library_context.get("total_songs", 10) / float(len(BOSS_TAGS)) * 0.35)
            min_used = min(boss_counts[b] for b in BOSS_TAGS)
            candidates = sorted(
                BOSS_TAGS,
                key=lambda b: (boss_counts[b] - min_used) / max(1.0, exp_b) + rng.random() * 0.25,
            )
            primary = candidates[0]
        else:
            primary = rng.choice(BOSS_TAGS)

    selected = [primary]
    if n_boss > 1:
        others = [b for b in BOSS_TAGS if b != primary]
        selected.append(rng.choice(others))

    if boss_counts is not None:
        for b in selected:
            boss_counts[b] += 1
    return selected


def _select_mods(
    prof: dict,
    norms: dict[str, float],
    has_bouncers: bool,
    n_boss: int,
    difficulty: str,
    rng: random.Random,
) -> list[str]:
    """Select 0-2 playtest-safe vibe-matched modifiers (never DoubleTime >= 110 BPM)."""
    drv = norms["drive"]
    roll = rng.random()
    picks: list[str] = []

    help_pool = [
        "IncreasedFeverRegen_50Percent",
        "AddFeverBar",
        "FasterTakedownTokenRegen_50Percent",
        "PlayerHealthRegen",
        "AddTakedownToken",
        "IncreasedHealthPickupChance_50Percent",
    ]
    light_hinder_pool = [
        "Enemy10PercentArmor",
        "EliteEcho",
        "GuardFullArmor",
        "MosherFullArmor",
    ]
    heavy_hinder_pool = [
        "EnemyIncreasedHealth",
        "Enemy10PercentArmor",
        "GuardFullArmor",
        "EliteEcho",
    ]
    if has_bouncers:
        heavy_hinder_pool.append("BouncerFullArmor")
    if n_boss > 0:
        heavy_hinder_pool.append("BossIncreasedHealth")

    if difficulty == "easy":
        if rng.random() < 0.70:
            picks.append(rng.choice(help_pool))
    elif difficulty == "hard" or drv >= 0.70:
        if roll < 0.15:
            pass
        elif roll < 0.70:
            picks.append(rng.choice(heavy_hinder_pool))
        else:
            first = rng.choice(heavy_hinder_pool)
            picks.append(first)
            if rng.random() < 0.50:
                picks.append(rng.choice(help_pool))
            else:
                sec = [m for m in heavy_hinder_pool if m != first and m != "DecreasedHealthPickupChance"]
                if sec:
                    picks.append(rng.choice(sec))
    elif drv < 0.36:
        if roll >= 0.40:
            picks.append(rng.choice(help_pool))
    else:
        if roll < 0.35:
            pass
        elif roll < 0.75:
            picks.append(rng.choice(help_pool if rng.random() < 0.5 else light_hinder_pool))
        else:
            picks.append(rng.choice(help_pool))
            picks.append(rng.choice(light_hinder_pool))

    out: list[str] = []
    for k in picks:
        if k in BANNED_MUTATORS:
            continue
        if k == "DoubleTime" and (prof["tempo"] >= 110 or prof["tempo"] >= 175):
            continue
        if k == "BossIncreasedHealth" and n_boss == 0:
            continue
        if k == "BouncerFullArmor" and not has_bouncers:
            continue
        if k not in out and k in ALL_MODS:
            out.append(k)
    return out[:2]


def _pick_archetype(
    rel: float,
    local_onset: float,
    contrast: float,
    prev_arch: str | None,
    rng: random.Random,
) -> str:
    choices = ["Groove", "Swarm", "Guard Phalanx", "Ranged Crossfire", "Elite Mix"]
    scores = {
        "Groove": 1.35 + 0.35 * (1.0 - rel),
        "Swarm": 1.15 + 0.85 * local_onset,
        "Guard Phalanx": 0.75 + 0.45 * (1.0 - local_onset) + 0.30 * rel,
        "Ranged Crossfire": 0.72 + 0.55 * contrast + 0.20 * (1.0 - rel),
        "Elite Mix": 1.05 + 0.75 * rel,
    }
    pool = [c for c in choices if c != prev_arch]
    wts = [max(0.05, scores[c]) for c in pool]
    return rng.choices(pool, weights=wts, k=1)[0]


def _allocate_regulars(n: int, archetype: str, idol: str, rng: random.Random) -> dict[str, int]:
    """Split ``n`` regular enemies using archetype ratios + Idol bias + seeded variation."""
    if n <= 0:
        return {}
    base = ARCHETYPE_WEIGHTS.get(archetype, REGULAR_TAGS)
    bias = IDOL_ENEMY_BIAS.get(idol, {})
    weighted = {tag: w * bias.get(tag, 1.0) for tag, w in base.items()}
    total_w = sum(weighted.values()) or 1.0
    probs = {tag: w / total_w for tag, w in weighted.items()}

    out: dict[str, int] = {}
    if archetype == "Ranged Crossfire" and n >= 2:
        r_tag = "DollClone" if (idol == "Doll" or rng.random() < 0.45) else "MagicalGirl"
        out[r_tag] = 1
    elif archetype == "Guard Phalanx" and n >= 2:
        out["Shield"] = 1

    remaining = n - sum(out.values())
    for tag, p in probs.items():
        if remaining <= 0:
            break
        expected = n * p - out.get(tag, 0)
        whole = int(expected * 0.65)
        if whole > 0:
            take = min(remaining, whole)
            out[tag] = out.get(tag, 0) + take
            remaining -= take

    tags = list(probs.keys())
    wts = [probs[t] for t in tags]
    for _ in range(remaining):
        pick = rng.choices(tags, weights=wts, k=1)[0]
        out[pick] = out.get(pick, 0) + 1
    return {t: c for t, c in out.items() if c > 0}


def _describe_arena_swap(swap: dict) -> str:
    modes = swap.get("enabledSwapModes") or []
    if not modes:
        return ""
    if "OnEnemyKills" in modes:
        rk = swap.get("arenaSwapExposedProperties", {}).get("requiredEnemyKills", 0)
        return f"Swap: Every {rk} Kills"
    if "OnWaveEnd" in modes:
        return "Swap: Every Wave"
    if "PlayerAction" in modes:
        acts = "/".join(swap.get("enabledSwapPlayerActions") or ["Action"])
        return f"Swap: {acts}"
    return f"Swap: {', '.join(modes)}"


def _build_description(
    tempo: float,
    arena: dict,
    color_idx: int,
    norms: dict[str, float],
    bosses: list[str],
    mods: list[str],
    swap: dict,
) -> str:
    if norms["drive"] >= 0.70 or tempo >= 185:
        pace_lbl = "High-Drive"
    elif norms["drive"] >= 0.38 or tempo >= 145:
        pace_lbl = "Upbeat"
    else:
        pace_lbl = "Chill Groove"

    parts = [f"{round(tempo)} BPM {pace_lbl}", f"{arena['label']} (P{color_idx + 1})"]
    if bosses:
        bnames = ", ".join(_boss_label(b) for b in bosses)
        parts.append(f"Boss: {bnames}")
    else:
        parts.append("Finale: Bouncer Elite")
    if mods:
        parts.append("Mods: " + ", ".join(MOD_LABELS.get(m, m) for m in mods))
    swap_str = _describe_arena_swap(swap)
    if swap_str:
        parts.append(swap_str)
    desc = " | ".join(parts)
    return desc.encode("ascii", "ignore").decode("ascii")


def auto_name(song_name: str) -> str:
    """Canonical name for an auto-generated challenge ('Auto - ' marks it for sync --purge)."""
    return paths.sanitize_filename(f"Auto - {song_name}", replacement="", fallback="Auto Challenge")


AUTO_PREFIX = "Auto - "


def plan(
    prof: dict,
    difficulty: str = "auto",
    *,
    arena: str | None = None,
    boss: str = "auto",
    seed: int = 0,
    library_context: dict | None = None,
) -> dict:
    """Plan musical-arc wave pacing normalized to land the Boss around ~80% of song length."""
    uid_key = prof.get("unique_id") if prof.get("unique_id") is not None else prof["folder"]
    rng = _song_rng(uid_key, seed)
    norms = _norm_features(prof, library_context)

    if arena and arena in ARENA_BY_TAG:
        chosen_arena = ARENA_BY_TAG[arena]
        color_idx = rng.randrange(chosen_arena["colors"])
    elif arena:
        chosen_arena = {"tag": arena, "label": arena.split(".")[-1], "idol": "Custom", "colors": 2, "tier": "core"}
        color_idx = 0
    else:
        chosen_arena, color_idx = _select_arena(prof, norms, rng, library_context)

    tf = float(np.clip((prof["tempo"] / REF_TEMPO) ** 0.35, 0.85, 1.22))
    dur = prof["duration"]
    target = max(MIN_WAVES, min(MAX_REAL_WAVES, round(dur / (SECS_PER_WAVE / tf))))
    scale = (0.85 + norms["drive"] * 0.40) if difficulty == "auto" else DIFF_SCALE.get(difficulty, 1.00)
    pre_boss_frac = (0.78 + 0.07 * norms["drive"]) if difficulty == "auto" else PRE_BOSS_FRAC_BY_DIFF.get(difficulty, 0.80)
    pre_boss_frac = min(0.87, pre_boss_frac + 0.05 * float(np.clip((dur - 260.0) / 120.0, 0.0, 1.0)))
    target_pre_boss_wt = (pre_boss_frac * dur * tf) / BASE_CLEAR_S

    c_arr = prof["curve"]
    o_arr = prof["onset_curve"]
    if c_arr.size:
        combined_curve = 0.65 * c_arr + 0.35 * (o_arr if len(o_arr) == len(c_arr) else c_arr)
        p15 = float(np.percentile(combined_curve, 15))
        p95 = float(np.percentile(combined_curve, 95))
    else:
        combined_curve, p15, p95 = np.array([0.5]), 0.3, 0.7
    span = max(p95 - p15, 0.08)

    mid_indices = list(range(2, max(2, target - 1)))
    mid_window = [i for i in mid_indices if 0.45 <= (i + 0.5) / target <= 0.72]
    bouncer_drop_idx = None
    if mid_window and (dur >= 180 or norms["drive"] >= 0.45 or difficulty == "hard"):
        bouncer_drop_idx = max(mid_window, key=lambda idx: _curve_at(combined_curve, (idx + 0.5) / target))

    bosses = _select_bosses(chosen_arena, prof, norms, boss, rng, library_context)
    n_boss = len(bosses)

    # First pass across middle waves: determine Bouncers, archetypes, Elites, and raw weights
    mid_bnc: dict[int, int] = {}
    mid_arch: dict[int, str] = {}
    mid_elite: dict[int, list[str]] = {}
    mid_raw_w: dict[int, float] = {}
    mid_rel: dict[int, float] = {}
    mid_onset: dict[int, float] = {}
    mid_loc: dict[int, float] = {}
    last_bnc_idx = -10
    last_elite_idx = -10
    prev_arch: str | None = None
    idol = chosen_arena.get("idol", "Custom")

    for i in mid_indices:
        frac = (i + 0.5) / target
        loc = _curve_at(combined_curve, frac)
        onset_loc = _curve_at(o_arr, frac, 0.4)
        rel = float(np.clip((loc - p15) / span, 0.0, 1.0))
        mid_loc[i] = loc
        mid_onset[i] = onset_loc
        mid_rel[i] = rel

        n_bnc = 0
        if bouncer_drop_idx is not None and i == bouncer_drop_idx:
            n_bnc = 2 if (difficulty == "hard" and norms["drive"] >= 0.85) else 1
            last_bnc_idx = i
        elif target >= 16 and rel >= 0.86 and scale >= 1.0 and (i - last_bnc_idx) >= 4 and i < target - 2:
            n_bnc = 1
            last_bnc_idx = i
        mid_bnc[i] = n_bnc

        if n_bnc:
            arch = "Bouncer Drop"
        else:
            arch = _pick_archetype(rel, onset_loc, norms["contrast"], prev_arch, rng)
        mid_arch[i] = arch
        prev_arch = arch

        elites: list[str] = []
        if arch == "Elite Mix" and rel >= 0.55 and (i - last_elite_idx) >= 2:
            elites = [_select_elite(idol, rng)]
            last_elite_idx = i
        mid_elite[i] = elites

        raw = 0.70 + 0.65 * rel
        if n_bnc:
            raw *= 0.78
        elif elites:
            raw *= 0.85
        mid_raw_w[i] = raw

    # Warmups: i=0 and i=1
    w0_rel = float(np.clip((_curve_at(combined_curve, 0.5 / target) - p15) / span, 0.0, 1.0))
    w1_rel = float(np.clip((_curve_at(combined_curve, 1.5 / target) - p15) / span, 0.0, 1.0))
    w0_reg = max(3, min(5, round((3.2 + 1.3 * w0_rel) * min(scale, 1.1))))
    w1_reg = max(4, min(6, round((4.2 + 1.5 * w1_rel) * min(scale, 1.15))))
    warmup_wt = float(w0_reg + w1_reg)
    special_mid_wt = sum(
        mid_bnc[i] * WEIGHTS["bouncer"] + len(mid_elite[i]) * WEIGHTS["elite"]
        for i in mid_indices
    )

    sum_raw = sum(mid_raw_w.values()) or 1.0
    rem_wt = max(4.0 * len(mid_indices), target_pre_boss_wt - warmup_wt - special_mid_wt)

    waves: list[dict] = []
    total_bouncers = 0
    total_elites = 0
    pre_boss_wt = 0.0

    for i in range(target):
        frac = (i + 0.5) / target
        loc = _curve_at(combined_curve, frac)

        n_bnc = 0
        wave_elites: list[str] = []
        wave_bosses: list[str] = []

        if i == 0:
            arch = "Warmup"
            n_reg = w0_reg
            use_pattern = False
        elif i == 1:
            arch = "Warmup"
            n_reg = w1_reg
            use_pattern = False
        elif i == target - 1:
            if n_boss > 0:
                arch = "Finale"
                wave_bosses = bosses
                if scale >= 0.98:
                    wave_elites = [_select_elite(idol, rng)]
                    n_reg = max(3, min(4, round(3.6 * min(scale, 1.15))))
                else:
                    n_reg = max(4, min(5, round(4.4 * min(scale, 1.15))))
                n_reg = min(n_reg, MAX_WAVE_ENEMIES - n_boss - len(wave_elites))
                use_pattern = False
            else:
                arch = "Bouncer Drop"
                n_bnc = 1 if difficulty == "easy" else 2
                n_reg = max(5, min(6, round(5.4 * min(scale, 1.15))))
                n_reg = min(n_reg, MAX_WAVE_ENEMIES - n_bnc)
                use_pattern = True
        else:
            n_bnc = mid_bnc[i]
            wave_elites = mid_elite[i]
            arch = mid_arch[i]
            scaled_reg = round(mid_raw_w[i] * rem_wt / sum_raw)
            cap_reg = (7 if n_bnc else 10) - len(wave_elites)
            n_reg = max(4, min(cap_reg, scaled_reg))
            n_reg = min(n_reg, MAX_WAVE_ENEMIES - n_bnc - len(wave_elites))
            if n_bnc:
                use_pattern = True
            else:
                use_pattern = (arch in ("Guard Phalanx", "Ranged Crossfire")) or (arch == "Swarm" and mid_rel[i] >= 0.68)

        total_bouncers += n_bnc
        total_elites += len(wave_elites)
        weight = (
            n_reg * WEIGHTS["regular"]
            + len(wave_elites) * WEIGHTS["elite"]
            + n_bnc * WEIGHTS["bouncer"]
            + len(wave_bosses) * WEIGHTS["boss"]
        )
        if i < target - 1:
            pre_boss_wt += weight
        waves.append({
            "i": len(waves) + 1,
            "at": round(frac * dur),
            "intensity": round(loc, 2),
            "regular": n_reg,
            "elites": wave_elites,
            "elite": len(wave_elites),
            "bouncer": n_bnc,
            "bosses": wave_bosses,
            "archetype": arch,
            "use_pattern": use_pattern,
            "weight": round(weight, 1),
            "clear_s": round(BASE_CLEAR_S * weight / tf, 1),
            "leeway": False,
        })

    # Finale wave contributes to total_s
    finale_wt = waves[-1]["weight"] if waves else 0.0

    # 3 Encore leeway waves: baseline (6-8 reg), (5-7 reg + 1 Elite + 1 Bnc), (7-9 reg + 1 Bnc),
    # gently scaling up only on extra-long tracks so total clear >= 1.07x song_s
    lw1_reg = max(6, min(8, round(7.0 * scale)))
    lw2_reg = max(5, min(7, round(6.0 * scale)))
    lw3_reg = max(7, min(9, round(7.8 * scale)))
    lw2_elite = _select_elite(idol, rng)
    leeway_specs = [
        ["Groove" if norms["drive"] < 0.55 else "Swarm", lw1_reg, 0, False, []],
        ["Elite Mix", lw2_reg, 1, False, [lw2_elite]],
        ["Swarm", lw3_reg, 1, True, []],
    ]
    min_total_wt = (1.10 * dur * tf) / BASE_CLEAR_S
    cur_leeway_wt = sum(
        r * WEIGHTS["regular"] + b * WEIGHTS["bouncer"] + len(el) * WEIGHTS["elite"]
        for _, r, b, _, el in leeway_specs
    )
    deficit = min_total_wt - (pre_boss_wt + finale_wt + cur_leeway_wt)
    if deficit > 0:
        for spec in leeway_specs:
            if deficit <= 0:
                break
            max_r = MAX_WAVE_ENEMIES - spec[2] - len(spec[4])
            add_r = min(max_r - spec[1], math.ceil(deficit))
            if add_r > 0:
                spec[1] += add_r
                deficit -= add_r
        for idx_l in (2, 1, 0):
            if deficit <= 0:
                break
            spec = leeway_specs[idx_l]
            while deficit > 0 and spec[2] < 3:
                if spec[1] + spec[2] + len(spec[4]) >= MAX_WAVE_ENEMIES:
                    spec[1] -= 1
                    deficit += 1.0
                spec[2] += 1
                deficit -= WEIGHTS["bouncer"]
                if spec[2] >= 2:
                    spec[3] = True

    for lw_idx, (lw_arch, lw_reg, lw_bnc, lw_pat, lw_elites) in enumerate(leeway_specs, start=1):
        lw_reg = min(lw_reg, MAX_WAVE_ENEMIES - lw_bnc - len(lw_elites))
        total_bouncers += lw_bnc
        total_elites += len(lw_elites)
        wt = lw_reg * WEIGHTS["regular"] + len(lw_elites) * WEIGHTS["elite"] + lw_bnc * WEIGHTS["bouncer"]
        waves.append({
            "i": len(waves) + 1,
            "at": round(dur),
            "intensity": round(norms["drive"], 2),
            "regular": lw_reg,
            "elites": lw_elites,
            "elite": len(lw_elites),
            "bouncer": lw_bnc,
            "bosses": [],
            "archetype": lw_arch,
            "use_pattern": lw_pat,
            "weight": round(wt, 1),
            "clear_s": round(BASE_CLEAR_S * wt / tf, 1),
            "leeway": True,
            "leeway_n": lw_idx,
        })

    mods = _select_mods(prof, norms, total_bouncers > 0, n_boss, difficulty, rng)
    swap = _select_arena_swap(prof, norms, rng)

    return {
        "name": prof["name"],
        "unique_id": uid_key,
        "waves": waves,
        "mods": mods,
        "arena": chosen_arena["tag"],
        "arena_label": chosen_arena["label"],
        "idol": idol,
        "color_index": color_idx,
        "bosses": bosses,
        "n_boss": n_boss,
        "n_elites": total_elites,
        "arena_swap": swap,
        "norms": {k: round(v, 3) for k, v in norms.items()},
        "scale": round(scale, 2),
        "tempo": prof["tempo"],
        "tempo_factor": round(tf, 2),
        "song_s": round(dur, 1),
        "pre_boss_clear_s": round(BASE_CLEAR_S * pre_boss_wt / tf, 1),
        "est_total_s": round(sum(w["clear_s"] for w in waves), 1),
        "overall_intensity": round(prof["overall"], 2),
        "rng_seed": seed,
    }


def build_challenge(
    folder: str,
    name: str,
    difficulty: str = "auto",
    arena: str | None = None,
    boss: str = "auto",
    *,
    audio_summary: dict | None = None,
    seed: int = 0,
    library_context: dict | None = None,
) -> tuple[dict, dict]:
    """Build a native UE 5.8.4 Challenge dict (DT_IncursionDefs nPCs) for an imported song folder."""
    prof = profile(folder, audio_summary=audio_summary)
    song_meta, _ = meta.read_meta(paths.imported_songs_dir() / folder / "Meta.json")
    pl = plan(prof, difficulty, arena=arena, boss=boss, seed=seed, library_context=library_context)

    uid_key = pl["unique_id"]
    rng = _song_rng(f"{uid_key}:emit", seed)
    idol = pl["idol"]

    waves_out = []
    for w in pl["waves"]:
        arch = w["archetype"]
        counts: dict[str, int] = {}
        for bt in w.get("bosses", []):
            counts[bt] = counts.get(bt, 0) + 1
        if w["bouncer"]:
            counts[BOUNCER_TAG] = counts.get(BOUNCER_TAG, 0) + w["bouncer"]
        for el in w.get("elites", []):
            counts[el] = counts.get(el, 0) + 1
        for row_name, cnt in _allocate_regulars(w["regular"], arch, idol, rng).items():
            counts[row_name] = counts.get(row_name, 0) + cnt

        npc_entries = [
            {
                "nPCRowHandle": {
                    "dataTable": INCURSION_DEFS_TABLE,
                    "rowName": row_name,
                },
                "spawnCount": int(cnt),
            }
            for row_name, cnt in counts.items()
            if cnt > 0
        ]
        preset = PATTERN_PRESETS.get(arch)
        pat = preset if (w.get("use_pattern", False) and isinstance(preset, str)) else {}
        waves_out.append({
            "nPCs": npc_entries,
            "_NPCCounts": {},
            "bMaintainSpawnCount": False,
            "patternData": pat,
        })

    arena_meta = ARENA_BY_TAG.get(pl["arena"], {"label": pl["arena_label"]})
    desc = _build_description(
        pl["tempo"],
        arena_meta,
        pl["color_index"],
        pl["norms"],
        pl["bosses"],
        pl["mods"],
        pl["arena_swap"],
    )
    pl["description"] = desc

    challenge = {
        "schemaVersion": 1,
        "sharedListing": {"modId": 0},
        "userChallengeId": _challenge_guid(uid_key, seed),
        "challengeName": name,
        "description": desc,
        "songMetadata": song_meta,
        "enemyWaves": waves_out,
        "objectives": [
            {
                "objectiveDefTag": {"tagName": "PagodaObjectives.WinOnSongEnd"},
                "metadataAsJson": "",
            }
        ],
        "modAssets": [ALL_MODS[k] for k in pl["mods"] if k in ALL_MODS],
        "tunedModsData": [],
        "arenaIdTag": {"tagName": pl["arena"]},
        "arenaColorIndex": pl["color_index"],
        "arenaSwapSettings": pl["arena_swap"],
    }
    return challenge, pl


def write_challenge(
    name: str,
    challenge: dict,
    *,
    do_backup: bool = True,
    allow_running: bool = False,
) -> dict:
    gamestate.refuse_if_running(allow=allow_running)
    if do_backup:
        backup.backup_saved(reason=f"challenge '{name}'")
    dest = paths.saved_dir() / "UserChallenges" / name / "Meta.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    meta.write_meta(dest, challenge, "utf-8")
    verified = meta.read_meta(dest)[0].get("challengeName") == name
    return {
        "name": name,
        "file": str(dest),
        "waves": len(challenge["enemyWaves"]),
        "verified": verified,
    }

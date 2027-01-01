# NIMO — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/kawaii_expressions.py — Complete Anime Emotion, Facial Expression, Cheek-Hugging 3D Tear
Physics, Emotion Progression Engine, and Full-Body Procedural Animation System for NIMO.

Architecture (extending the existing 36-shape-key Blender rig — zero duplicate engines):
  - EmotionManager              : Context-aware Tamil/Tanglish/English emotion classification,
                                  intensity, confidence, cooldowns, turn deduplication, gradual
                                  progression (Neutral -> Disappointed -> Sad -> Crying -> Deep Crying;
                                  Neutral -> Happy -> Shy -> Blushing -> Affectionate), mood recovery,
                                  and playful-teasing / factual-query safety guards.
  - TearEffectController        : Physically grounded 3D anime teardrops attached directly to the
                                  actual Head_Mesh curved cheek surface z(x, y) with eyelid pooling,
                                  gravity sliding, micro-trail beads, smooth fall fade-out, and a
                                  strict Intel-iGPU-friendly cap (max 18 droplets).
  - BodyAnimationController     : Bottom-anchored squash-and-stretch & full-body motion controller
                                  (squeeze, bounce, float, laugh, cry, smile, angry, sad, blush,
                                  surprised, think, sleep, wave, nod, shake_head, tilt_head, dance,
                                  cheer, stop) with smooth easing and automatic return to idle.
  - AnimationTransitionManager  : Priority arbiter (Direct User Command > Active Emotional Override
                                  > Base System State) + smooth exponential blending & interruption.
  - KawaiiExpressionController  : Unified facade preserving 100% backward compatibility with
                                  KawaiiAvatar, KawaiiGLRenderer, HudCanvas, and Gemini Live lip-sync.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import random
import re
import time
from typing import Any, Callable, Optional


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if abs(edge1 - edge0) < 1e-6:
        return 1.0 if x >= edge1 else 0.0
    t = _clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


# All 36 Blender shape-key names verified in White_Emoji_Expressive_Character_Colored.blend
ALL_SHAPE_KEYS: tuple[str, ...] = (
    "Eye_Blink_Left", "Eye_Blink_Right", "Eye_Blink_Both",
    "Eye_Wide_Open", "Eye_Half_Closed", "Eye_Squint",
    "Eye_Happy_Closed", "Eye_Sad", "Eye_Surprised", "Eye_Angry",
    "Eye_Heart", "Eye_Tears",
    "Brow_Raise_Left", "Brow_Raise_Right", "Brow_Raise_Both",
    "Brow_Angry", "Brow_Sad", "Brow_Confused", "Brow_Relaxed",
    "Mouth_Smile", "Mouth_Big_Smile", "Mouth_Laugh", "Mouth_Open",
    "Mouth_O", "Mouth_Surprised", "Mouth_Sad", "Mouth_Frown",
    "Mouth_Angry", "Mouth_Pout", "Mouth_Tongue", "Mouth_Crying", "Mouth_Grin",
    "Cheek_Blush", "Cheek_Puff_Left", "Cheek_Puff_Right", "Cheek_Puff_Both",
)

_MOUTH_KEYS = {
    "Mouth_Smile", "Mouth_Big_Smile", "Mouth_Laugh", "Mouth_Open",
    "Mouth_O", "Mouth_Surprised", "Mouth_Sad", "Mouth_Frown",
    "Mouth_Angry", "Mouth_Pout", "Mouth_Tongue", "Mouth_Crying", "Mouth_Grin",
}

# Standard blush palettes (preserving exact approved Kawaii visual identity)
_BLUSH_PINK  = (1.00, 0.30, 0.68)
_BLUSH_DEEP  = (1.00, 0.22, 0.60)
_BLUSH_SAD   = (0.96, 0.42, 0.78)
_BLUSH_ANGRY = (1.00, 0.24, 0.50)

# Ordered 30-cell Image 1 Showcase Order (24 expressions + 6 bodyless cube animations)
IMAGE1_EXPRESSION_ORDER: tuple[str, ...] = (
    "neutral", "happy", "laughing", "excited", "surprised", "curious",
    "thinking", "sad", "crying", "angry", "blushing", "shy",
    "pouting", "disappointed", "worried", "embarrassed", "sleeping", "awake_yawning",
    "love", "proud", "cheerful", "relaxed", "frustrated", "determined",
)
IMAGE1_ANIMATION_ORDER: tuple[str, ...] = (
    "squeeze", "bounce", "stretch", "float", "dance", "wave",
)

# Background mood tints
_MOOD_DEFAULT = (0.42, 0.34, 0.96)
_MOOD_HAPPY   = (0.76, 0.36, 1.00)
_MOOD_BLUSH   = (1.00, 0.34, 0.76)
_MOOD_SAD     = (0.18, 0.34, 0.88)
_MOOD_ANGRY   = (0.95, 0.18, 0.48)
_MOOD_EXCITED = (0.24, 0.82, 1.00)
_MOOD_CALM    = (0.34, 0.52, 0.96)

# Expression-driven Kawaii eye glow (intensity, RGB tint): smoothly interpolated in step()!
_EYE_GLOW_DEFAULT: tuple[float, tuple[float, float, float]] = (0.90, (0.76, 0.44, 1.00))
_EXPRESSION_EYE_GLOW: dict[str, tuple[float, tuple[float, float, float]]] = {
    "neutral":       (0.90, (0.76, 0.44, 1.00)),  # Gentle natural purple-pink eye shine
    "listening":     (0.98, (0.78, 0.46, 1.00)),  # Attentive natural glossy shine
    "speaking":      (1.02, (0.80, 0.46, 1.00)),  # Lively conversational shine
    "happy":         (1.26, (0.90, 0.42, 1.00)),  # Bright eye sparkles
    "smiling":       (1.20, (0.92, 0.44, 0.98)),  # Warm gentle smiling eye shine
    "very_happy":    (1.34, (0.94, 0.46, 1.00)),
    "cheerful":      (1.32, (0.92, 0.46, 1.00)),
    "cute_smile":    (1.16, (0.94, 0.44, 0.96)),
    "laughing":      (0.85, (0.90, 0.44, 1.00)),  # Eyes closed during laugh
    "laughing_open": (1.30, (0.94, 0.44, 1.00)),
    "excited":       (1.30, (0.76, 0.34, 1.00)),  # Rich dark-purple glow + crisp golden star inside black pupil!
    "love":          (1.24, (0.82, 0.32, 0.98)),  # Rich dark-purple glow + crisp pink heart inside black pupil!
    "in_love":       (1.24, (0.82, 0.32, 0.98)),
    "affectionate":  (1.20, (0.84, 0.34, 0.98)),
    "shy":           (1.14, (1.00, 0.42, 0.88)),  # Soft pink-violet eye glow
    "blushing":      (1.30, (1.00, 0.42, 0.92)),  # Bright glowing compliment eyes + vivid pink blush!
    "embarrassed":   (1.10, (1.00, 0.42, 0.88)),
    "surprised":     (1.36, (0.74, 0.72, 1.00)),  # Bright wide-eyed reflections
    "shocked":       (1.40, (0.72, 0.78, 1.00)),
    "curious":       (1.18, (0.76, 0.58, 1.00)),
    "thinking":      (0.88, (0.72, 0.52, 1.00)),
    "confused":      (0.84, (0.74, 0.50, 1.00)),
    "sad":           (0.46, (0.50, 0.40, 0.92)),  # Softer, less intense eye glow
    "disappointed":  (0.48, (0.52, 0.42, 0.92)),
    "worried":       (0.62, (0.56, 0.48, 0.94)),
    "nervous":       (0.86, (0.74, 0.52, 0.98)),
    "crying":        (1.22, (0.62, 0.84, 1.00)),  # Glossy watery reflections and tears
    "deep_crying":   (1.28, (0.60, 0.86, 1.00)),
    "angry":         (1.16, (0.92, 0.34, 0.96)),  # Slightly stronger focused eye highlights
    "playfully_annoyed": (1.14, (0.94, 0.36, 0.94)),  # Cute offended sparkling narrowed eyes!
    "frustrated":    (1.10, (0.90, 0.36, 0.94)),
    "pouting":       (1.06, (0.94, 0.40, 0.92)),
    "determined":    (1.22, (0.82, 0.56, 1.00)),
    "playful":       (1.24, (0.92, 0.46, 1.00)),
    "proud":         (1.00, (0.86, 0.48, 1.00)),
    "sarcastic":     (0.86, (0.76, 0.46, 0.98)),
    "calm":          (0.82, (0.72, 0.52, 1.00)),
    "relieved":      (0.76, (0.74, 0.54, 1.00)),
    "relaxed":       (0.45, (0.68, 0.54, 0.98)),
    "awake_yawning": (0.78, (0.74, 0.54, 1.00)),
    "sleepy":        (0.38, (0.60, 0.48, 0.96)),
    "sleeping":      (0.00, (0.58, 0.46, 0.96)),  # Eyes closed, ZERO active pupil sparkles!
}


# ── Cheek Surface Geometry Fallback (calibrated to actual Head_Mesh 3,554 verts) ──
def _default_cheek_surface_z(abs_x: float, y: float) -> float:
    """Accurate superellipsoid approximation of Head_Mesh front surface when GL grid isn't bound yet.
    Measured Head_Mesh vertices: x_max=1.34, y_min=-1.0, z_max=0.70;
    at x~0.65: y=-0.55 -> z=0.657, y=-0.75 -> z=0.583, y=-0.90 -> z=0.443."""
    xn = _clamp(abs(abs_x) / 1.34, 0.0, 0.985)
    yn = _clamp(abs(y) / 1.00, 0.0, 0.985)
    rem = max(0.002, 1.0 - (xn ** 3.6) - (yn ** 3.6))
    return 0.702 * (rem ** (1.0 / 3.6))


@dataclass
class TearDrop:
    """One 3D glass-like anime teardrop hugging the curved Head_Mesh cheek surface."""
    side: float           # +1.0 = Left eye (+X), -1.0 = Right eye (-X)
    x: float
    y: float
    z: float
    vy: float = 0.0
    vx: float = 0.0
    size: float = 0.014
    target_size: float = 0.040
    stretch_y: float = 1.05
    alpha: float = 0.0
    stage: str = "pool"   # "pool" -> "cheek" -> "fall"
    age: float = 0.0
    pool_dur: float = 0.50
    anchor_x: float = 0.65
    is_trail: bool = False
    trail_timer: float = 0.0
    surface_gap: float = 0.0  # diagnostic: z - surface_z(abs(x), y)
    tilt_deg: float = 0.0     # organic falling/sliding droplet tilt angle (degrees)


# ── ALL 33 FULL-FACE EXPRESSIONS ──────────────────────────────────────────────
# Preserves exact approved neutral/listening/speaking defaults while covering every
# requested emotional state across eyes, eyelids, brows, mouth, cheeks, blush,
# gaze, head pose, tears, mood aura, sleep Zzz, and speech mouth bias.
EXPRESSIONS: dict[str, dict[str, Any]] = {
    # 1. Neutral (clearly cute visible soft pink blush — strictly contained inside cheek anchor!)
    "neutral": {
        "keys": {"Mouth_Big_Smile": 0.76, "Cheek_Blush": 0.72, "Brow_Relaxed": 0.10},
        "pose": (0.0, 0.0, 0.0),
        "sparkle": 1.18,
        "gaze_bias": (0.0, 0.0),
        "blush": 0.72,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.00,
        "sleep_z": 0.0,
        "mood": (_MOOD_DEFAULT, 0.0),
        "motion": "idle",
        "speech_bias": {"Mouth_Smile": 0.26, "Mouth_Big_Smile": 0.18},
    },
    # 2. Happy (bright sparkling eyes, joyful smile, rich cute pink blush + 6 glowing white strokes!)
    "happy": {
        "keys": {"Mouth_Big_Smile": 0.96, "Mouth_Smile": 0.34, "Eye_Happy_Closed": 0.24, "Brow_Raise_Both": 0.44, "Cheek_Blush": 1.00},
        "pose": (0.0, -0.025, 0.06),
        "sparkle": 1.44,
        "gaze_bias": (0.0, 0.02),
        "blush": 1.28,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.03,
        "sleep_z": 0.0,
        "happy_sparkles": 0.85,
        "mood": (_MOOD_HAPPY, 0.40),
        "motion": "happy",
        "speech_bias": {"Mouth_Smile": 0.38, "Mouth_Big_Smile": 0.30},
    },
    # 3. Very Happy
    "very_happy": {
        "keys": {"Mouth_Big_Smile": 0.80, "Mouth_Grin": 0.72, "Eye_Happy_Closed": 0.50, "Brow_Raise_Both": 0.60, "Cheek_Blush": 1.00},
        "pose": (0.02, -0.04, 0.08),
        "sparkle": 1.54,
        "gaze_bias": (0.0, 0.03),
        "blush": 1.26,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.03,
        "sleep_z": 0.0,
        "happy_sparkles": 1.0,
        "mood": (_MOOD_HAPPY, 0.55),
        "motion": "happy_bounce",
        "speech_bias": {"Mouth_Big_Smile": 0.36, "Mouth_Grin": 0.26},
    },
    # 4. Laughing (clean unstacked Eye_Happy_Closed curve + open laughing mouth + warm pink blush + 6 white strokes!)
    "laughing": {
        "keys": {"Eye_Happy_Closed": 0.96, "Mouth_Laugh": 1.00, "Mouth_Big_Smile": 0.28, "Brow_Raise_Both": 0.68, "Cheek_Blush": 1.00},
        "pose": (0.0, -0.055, 0.075),
        "sparkle": 1.54,
        "gaze_bias": (0.0, 0.0),
        "blush": 1.08,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.00,
        "sleep_z": 0.0,
        "happy_sparkles": 0.90,
        "mood": (_MOOD_HAPPY, 0.65),
        "motion": "laugh",
        "speech_bias": {"Mouth_Laugh": 0.40, "Mouth_Big_Smile": 0.30},
    },
    # 4b. Laughing (open-eye sparkling variant)
    "laughing_open": {
        "keys": {"Eye_Happy_Closed": 0.28, "Mouth_Laugh": 0.96, "Brow_Raise_Both": 0.60, "Cheek_Blush": 1.00},
        "pose": (0.0, -0.045, 0.065),
        "sparkle": 1.55,
        "gaze_bias": (0.0, 0.03),
        "blush": 1.04,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.03,
        "sleep_z": 0.0,
        "happy_sparkles": 0.85,
        "mood": (_MOOD_HAPPY, 0.60),
        "motion": "laugh",
        "speech_bias": {"Mouth_Laugh": 0.38, "Mouth_Big_Smile": 0.28},
    },
    # 5. Excited (large sparkling eyes + crisp golden 5-point star highlights + bright attractive pink glow!)
    "excited": {
        "keys": {"Eye_Wide_Open": 0.94, "Brow_Raise_Both": 0.94, "Mouth_Big_Smile": 0.90, "Mouth_Grin": 0.52, "Cheek_Blush": 1.00},
        "pose": (0.0, -0.05, 0.05),
        "sparkle": 1.60,
        "gaze_bias": (0.0, 0.04),
        "blush": 1.20,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.05,
        "sleep_z": 0.0,
        "eye_star": 1.0,
        "happy_sparkles": 1.0,
        "mood": (_MOOD_EXCITED, 0.65),
        "motion": "excited",
        "speech_bias": {"Mouth_Grin": 0.32, "Mouth_Big_Smile": 0.28},
    },
    # 6. Cute Smile
    "cute_smile": {
        "keys": {"Mouth_Smile": 0.92, "Mouth_Big_Smile": 0.16, "Brow_Relaxed": 0.20, "Cheek_Blush": 1.00},
        "pose": (0.04, -0.015, 0.10),
        "sparkle": 1.28,
        "gaze_bias": (0.02, 0.01),
        "blush": 1.26,
        "blush_tint": _BLUSH_DEEP,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.02,
        "sleep_z": 0.0,
        "happy_sparkles": 0.45,
        "mood": (_MOOD_BLUSH, 0.38),
        "motion": "idle",
        "speech_bias": {"Mouth_Smile": 0.38},
    },
    # 6b. Smiling (warm sweet gentle smile, bright open galaxy eyes, soft cute blush — distinct from wide-open Happy!)
    "smiling": {
        "keys": {"Mouth_Smile": 0.96, "Mouth_Big_Smile": 0.26, "Brow_Raise_Both": 0.24, "Cheek_Blush": 1.00},
        "pose": (0.03, -0.018, 0.075),
        "sparkle": 1.32,
        "gaze_bias": (0.0, 0.01),
        "blush": 1.18,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.02,
        "sleep_z": 0.0,
        "happy_sparkles": 0.55,
        "mood": (_MOOD_HAPPY, 0.32),
        "motion": "happy",
        "speech_bias": {"Mouth_Smile": 0.36, "Mouth_Big_Smile": 0.20},
    },
    # 7. Shy (GENUINELY shy: relaxed brows, sideways/downward gaze, soft smile, intense rich pink blush + rosy glow!)
    "shy": {
        "keys": {"Eye_Half_Closed": 0.30, "Brow_Relaxed": 0.78, "Mouth_Smile": 0.78, "Mouth_Pout": 0.12, "Cheek_Blush": 1.00},
        "pose": (0.12, 0.042, 0.12),
        "sparkle": 1.28,
        "gaze_bias": (-0.42, -0.14),
        "blush": 1.58,
        "blush_tint": _BLUSH_DEEP,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.02,
        "sleep_z": 0.0,
        "blush_band": 0.66,
        "shy_hearts": 0.85,
        "mood": (_MOOD_BLUSH, 0.64),
        "motion": "shy",
        "speech_bias": {"Mouth_Smile": 0.34, "Mouth_Pout": 0.12},
    },
    # 8. Blushing (compliment-ready: bright pink blush contained inside cube + all 6 glowing white strokes +
    #              glowing open galaxy eyes + slightly raised brows + cute happy smile + optional hearts/sparkles!)
    "blushing": {
        "keys": {"Eye_Wide_Open": 0.14, "Brow_Raise_Both": 0.36, "Mouth_Big_Smile": 0.78, "Mouth_Smile": 0.38, "Cheek_Blush": 1.00},
        "pose": (0.07, -0.018, 0.095),
        "sparkle": 1.46,
        "gaze_bias": (-0.12, 0.02),
        "blush": 1.68,
        "blush_tint": _BLUSH_DEEP,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.04,
        "sleep_z": 0.0,
        "blush_band": 0.65,
        "shy_hearts": 0.95,
        "happy_sparkles": 0.72,
        "mood": (_MOOD_BLUSH, 0.78),
        "motion": "shy",
        "speech_bias": {"Mouth_Smile": 0.36, "Mouth_Big_Smile": 0.24},
    },
    # 9. Embarrassed (deep warm rosy blush + clean bashful closed arches + small shy smile)
    "embarrassed": {
        "keys": {"Eye_Happy_Closed": 0.92, "Brow_Relaxed": 0.55, "Brow_Sad": 0.22, "Mouth_Smile": 0.52, "Mouth_Pout": 0.24, "Cheek_Blush": 1.00},
        "pose": (0.13, 0.052, 0.13),
        "sparkle": 1.34,
        "gaze_bias": (-0.36, -0.14),
        "blush": 1.70,
        "blush_tint": _BLUSH_DEEP,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.02,
        "sleep_z": 0.0,
        "blush_band": 0.82,
        "shy_hearts": 0.65,
        "mood": (_MOOD_BLUSH, 0.85),
        "motion": "embarrassed",
        "speech_bias": {"Mouth_Smile": 0.26, "Mouth_Pout": 0.22},
    },
    # 9b. Pouting (extremely adorable symmetrical puffy cheeks + slightly narrowed sparkling eyes +
    #              cute lowered brows + tiny compressed pout + rich boosted pink blush + 6 crisp white strokes!)
    "pouting": {
        "keys": {"Cheek_Puff_Both": 1.00, "Eye_Squint": 0.52, "Brow_Angry": 0.62, "Mouth_Pout": 1.00, "Cheek_Blush": 1.00},
        "pose": (-0.06, 0.032, 0.085),
        "sparkle": 1.18,
        "gaze_bias": (-0.14, 0.04),
        "blush": 1.42,
        "blush_tint": _BLUSH_DEEP,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.00,
        "sleep_z": 0.0,
        "frust_puff": 0.65,
        "mood": (_MOOD_BLUSH, 0.52),
        "motion": "pout",
        "speech_bias": {"Mouth_Pout": 0.48},
    },
    # 10. Disappointed (clean unstacked lowered eyelids + small downturned mouth)
    "disappointed": {
        "keys": {"Eye_Half_Closed": 0.66, "Brow_Sad": 0.65, "Brow_Relaxed": 0.35, "Mouth_Sad": 0.72, "Mouth_Frown": 0.36, "Cheek_Blush": 0.40},
        "pose": (-0.03, 0.075, -0.055),
        "sparkle": 0.80,
        "gaze_bias": (0.0, -0.22),
        "blush": 0.42,
        "blush_tint": _BLUSH_SAD,
        "eye_wet": 0.14,
        "tear_rate": 0.0,
        "iris_scale": 1.00,
        "sleep_z": 0.0,
        "mood": (_MOOD_SAD, 0.34),
        "motion": "sad",
        "speech_bias": {"Mouth_Sad": 0.34, "Mouth_Frown": 0.24},
    },
    # 11. Sad — Stage A: Holding Back Tears (watery glossy eyes + crystal tear beads gathering on lower eyelids + sad brows!)
    "sad": {
        "keys": {"Eye_Sad": 0.84, "Brow_Sad": 1.00, "Mouth_Sad": 0.96, "Mouth_Frown": 0.30, "Cheek_Blush": 0.62, "Eye_Tears": 0.45},
        "pose": (0.0, 0.085, -0.055),
        "sparkle": 1.04,
        "gaze_bias": (0.0, -0.18),
        "blush": 0.62,
        "blush_tint": _BLUSH_SAD,
        "eye_wet": 0.78,
        "tear_rate": 0.0,
        "iris_scale": 1.02,
        "sleep_z": 0.0,
        "mood": (_MOOD_SAD, 0.52),
        "motion": "sad",
        "speech_bias": {"Mouth_Sad": 0.42, "Mouth_Frown": 0.22},
    },
    # 12. Crying — Stage B: Full Crying (brimming crystal pools + transparent 3D crystal teardrops rolling & detaching!)
    "crying": {
        "keys": {"Eye_Sad": 0.78, "Brow_Sad": 1.00, "Mouth_Crying": 0.96, "Cheek_Blush": 0.78, "Eye_Tears": 0.96},
        "pose": (0.0, 0.078, -0.068),
        "sparkle": 1.56,
        "gaze_bias": (0.0, -0.14),
        "blush": 0.84,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 1.00,
        "tear_rate": 1.85,
        "iris_scale": 1.04,
        "sleep_z": 0.0,
        "mood": (_MOOD_SAD, 0.74),
        "motion": "cry",
        "speech_bias": {"Mouth_Crying": 0.36, "Mouth_Sad": 0.38},
    },
    # 13. Deep Crying (intense anime sobbing + streaming & falling transparent crystal droplets + tremble)
    "deep_crying": {
        "keys": {"Eye_Sad": 0.88, "Brow_Sad": 1.00, "Mouth_Crying": 1.00, "Cheek_Blush": 0.88, "Eye_Tears": 1.00},
        "pose": (0.0, 0.095, -0.085),
        "sparkle": 1.66,
        "gaze_bias": (0.0, -0.18),
        "blush": 0.92,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 1.00,
        "tear_rate": 2.65,
        "iris_scale": 1.05,
        "sleep_z": 0.0,
        "mood": (_MOOD_SAD, 0.88),
        "motion": "deep_cry",
        "speech_bias": {"Mouth_Crying": 0.45, "Mouth_Frown": 0.24},
    },
    # 14. Surprised (clean round O mouth + wide eyes + glowing exclamation marks !!)
    "surprised": {
        "keys": {"Eye_Wide_Open": 0.96, "Brow_Raise_Both": 1.00, "Mouth_O": 0.92, "Cheek_Blush": 0.48},
        "pose": (0.0, -0.065, 0.0),
        "sparkle": 1.50,
        "gaze_bias": (0.0, 0.05),
        "blush": 0.48,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 0.98,
        "sleep_z": 0.0,
        "exclam_mark": 1.0,
        "mood": (_MOOD_EXCITED, 0.42),
        "motion": "surprised",
        "speech_bias": {"Mouth_O": 0.34, "Mouth_Open": 0.22},
    },
    # 15. Shocked
    "shocked": {
        "keys": {"Eye_Wide_Open": 1.00, "Eye_Surprised": 0.45, "Brow_Raise_Both": 1.00, "Mouth_Surprised": 0.96, "Cheek_Blush": 0.24},
        "pose": (0.0, -0.085, 0.02),
        "sparkle": 1.54,
        "gaze_bias": (0.0, 0.06),
        "blush": 0.24,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 0.93,
        "sleep_z": 0.0,
        "exclam_mark": 1.0,
        "mood": (_MOOD_EXCITED, 0.50),
        "motion": "shock",
        "speech_bias": {"Mouth_Surprised": 0.38, "Mouth_O": 0.24},
    },
    # 16. Angry (adorable playful anime anger: lowered brows + cleanly narrowed purple galaxy eyes +
    #            cute puffy cheeks + tiny compressed pout mouth + rich warm cheek blush + forehead anger mark!)
    "angry": {
        "keys": {"Eye_Angry": 0.88, "Brow_Angry": 1.00, "Mouth_Pout": 0.92, "Mouth_Frown": 0.22, "Cheek_Puff_Both": 0.88, "Cheek_Blush": 1.00},
        "pose": (0.0, 0.060, 0.03),
        "sparkle": 1.15,
        "gaze_bias": (0.0, 0.02),
        "blush": 1.38,
        "blush_tint": _BLUSH_ANGRY,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 0.97,
        "sleep_z": 0.0,
        "anger_mark": 1.0,
        "mood": (_MOOD_ANGRY, 0.58),
        "motion": "angry",
        "speech_bias": {"Mouth_Pout": 0.44, "Mouth_Frown": 0.24},
    },
    # 16a. Playfully Annoyed (cute offended teasing reaction: puffed cheeks + narrowed eyes + playful angry pout + blush!)
    "playfully_annoyed": {
        "keys": {"Cheek_Puff_Both": 0.78, "Eye_Squint": 0.44, "Eye_Angry": 0.46, "Brow_Angry": 0.80, "Mouth_Pout": 0.92, "Mouth_Frown": 0.16, "Cheek_Blush": 1.00},
        "pose": (-0.07, 0.042, 0.095),
        "sparkle": 1.16,
        "gaze_bias": (-0.18, 0.03),
        "blush": 1.38,
        "blush_tint": _BLUSH_DEEP,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 0.99,
        "sleep_z": 0.0,
        "anger_mark": 0.60,
        "frust_puff": 0.55,
        "mood": (_MOOD_ANGRY, 0.42),
        "motion": "pout",
        "speech_bias": {"Mouth_Pout": 0.46, "Mouth_Frown": 0.18},
    },
    # 16b. Frustrated (adorable puffy cheeks + lowered brows + cleanly narrowed eyes + tiny pout + rich pink blush!)
    "frustrated": {
        "keys": {"Eye_Squint": 0.72, "Brow_Angry": 0.96, "Mouth_Pout": 0.98, "Mouth_Frown": 0.20, "Cheek_Puff_Both": 0.96, "Cheek_Blush": 1.00},
        "pose": (0.02, 0.068, -0.045),
        "sparkle": 1.08,
        "gaze_bias": (0.0, 0.0),
        "blush": 1.26,
        "blush_tint": _BLUSH_DEEP,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 0.98,
        "sleep_z": 0.0,
        "anger_mark": 0.85,
        "frust_puff": 0.72,
        "mood": (_MOOD_ANGRY, 0.48),
        "motion": "angry",
        "speech_bias": {"Mouth_Pout": 0.44, "Mouth_Frown": 0.22},
    },
    # 17. Confused
    "confused": {
        "keys": {"Eye_Squint": 0.34, "Brow_Confused": 1.00, "Mouth_Pout": 0.72, "Mouth_Sad": 0.16, "Cheek_Blush": 0.40},
        "pose": (-0.06, 0.015, -0.14),
        "sparkle": 0.92,
        "gaze_bias": (-0.18, 0.10),
        "blush": 0.42,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 0.98,
        "sleep_z": 0.0,
        "quest_mark": 0.85,
        "mood": (_MOOD_DEFAULT, 0.15),
        "motion": "idle",
        "speech_bias": {"Mouth_Pout": 0.28},
    },
    # 18. Curious (slight head tilt + one eyebrow distinctly raised + bright interested eyes + subtle ?)
    "curious": {
        "keys": {"Eye_Wide_Open": 0.48, "Brow_Raise_Left": 0.86, "Brow_Confused": 0.62, "Mouth_O": 0.44, "Cheek_Blush": 0.70},
        "pose": (0.08, -0.025, 0.16),
        "sparkle": 1.34,
        "gaze_bias": (0.12, 0.06),
        "blush": 0.74,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.03,
        "sleep_z": 0.0,
        "quest_mark": 0.75,
        "mood": (_MOOD_EXCITED, 0.24),
        "motion": "idle",
        "speech_bias": {"Mouth_O": 0.22, "Mouth_Open": 0.18},
    },
    # 19. Worried (raised inner eyebrows + wide concerned eyes + small nervous mouth + glossy sweatdrop)
    "worried": {
        "keys": {"Eye_Sad": 0.42, "Brow_Sad": 0.96, "Mouth_Frown": 0.64, "Mouth_Sad": 0.30, "Cheek_Blush": 0.42},
        "pose": (-0.045, 0.052, -0.08),
        "sparkle": 0.98,
        "gaze_bias": (0.0, -0.08),
        "blush": 0.46,
        "blush_tint": _BLUSH_SAD,
        "eye_wet": 0.26,
        "tear_rate": 0.0,
        "iris_scale": 1.00,
        "sleep_z": 0.0,
        "sweat_drop": 0.92,
        "mood": (_MOOD_SAD, 0.36),
        "motion": "sad",
        "speech_bias": {"Mouth_Frown": 0.34, "Mouth_Sad": 0.24},
    },
    # 20. Nervous
    "nervous": {
        "keys": {"Eye_Wide_Open": 0.32, "Brow_Sad": 0.68, "Brow_Raise_Both": 0.26, "Mouth_Frown": 0.38, "Mouth_O": 0.18, "Cheek_Blush": 0.78},
        "pose": (0.05, 0.03, -0.06),
        "sparkle": 1.05,
        "gaze_bias": (-0.22, 0.04),
        "blush": 0.86,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.08,
        "tear_rate": 0.0,
        "iris_scale": 0.97,
        "sleep_z": 0.0,
        "sweat_drop": 0.65,
        "mood": (_MOOD_SAD, 0.22),
        "motion": "nervous",
        "speech_bias": {"Mouth_Frown": 0.24, "Mouth_O": 0.14},
    },
    # 21. Sleepy (clean unstacked drowsy eyelids + subtle pink cheeks)
    "sleepy": {
        "keys": {"Eye_Half_Closed": 0.86, "Brow_Relaxed": 1.00, "Mouth_O": 0.22, "Cheek_Blush": 0.44},
        "pose": (0.035, 0.085, 0.082),
        "sparkle": 0.64,
        "gaze_bias": (0.0, -0.18),
        "blush": 0.44,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.00,
        "sleep_z": 0.45,
        "mood": (_MOOD_SAD, 0.20),
        "motion": "sleepy",
        "speech_bias": {"Mouth_O": 0.22},
    },
    # 22. Sleeping (UNSTACKED smooth curved Eye_Blink_Both=0.98 + relaxed brows + peaceful mouth + soft subtle pink cheeks + Zzz!)
    "sleeping": {
        "keys": {"Eye_Blink_Both": 0.98, "Brow_Relaxed": 1.00, "Mouth_Smile": 0.16, "Mouth_O": 0.08, "Cheek_Blush": 0.60},
        "pose": (0.02, 0.088, 0.078),
        "sparkle": 0.48,
        "gaze_bias": (0.0, -0.16),
        "blush": 0.60,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.00,
        "sleep_z": 1.0,
        "mood": (_MOOD_CALM, 0.34),
        "motion": "sleeping",
        "speech_bias": {"Mouth_O": 0.16},
    },
    # 22b. Awake / Yawning (UNSTACKED drowsy Eye_Half_Closed + clean wide oval Mouth_Surprised yawn — zero Zzz!)
    "awake_yawning": {
        "keys": {"Eye_Half_Closed": 0.62, "Brow_Raise_Both": 0.36, "Brow_Relaxed": 0.65, "Mouth_Surprised": 0.94, "Cheek_Blush": 0.56},
        "pose": (0.02, -0.075, 0.055),
        "sparkle": 0.96,
        "gaze_bias": (0.0, -0.06),
        "blush": 0.56,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.16,
        "tear_rate": 0.0,
        "iris_scale": 1.00,
        "sleep_z": 0.0,
        "mood": (_MOOD_CALM, 0.22),
        "motion": "yawning",
        "speech_bias": {"Mouth_O": 0.42, "Mouth_Open": 0.42},
    },
    # 23. Thinking (eyes glancing upward/sideways + one raised brow + thoughtful mouth + glowing ?)
    "thinking": {
        "keys": {"Eye_Squint": 0.24, "Brow_Raise_Left": 0.76, "Brow_Confused": 0.58, "Mouth_Pout": 0.74, "Mouth_Frown": 0.14, "Cheek_Blush": 0.40},
        "pose": (0.10, -0.065, -0.11),
        "sparkle": 0.98,
        "gaze_bias": (0.36, 0.34),
        "blush": 0.40,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 0.99,
        "sleep_z": 0.0,
        "quest_mark": 1.0,
        "mood": (_MOOD_DEFAULT, 0.20),
        "motion": "thinking",
        "speech_bias": {"Mouth_Pout": 0.24},
    },
    # 24. Relieved
    "relieved": {
        "keys": {"Eye_Happy_Closed": 0.88, "Brow_Relaxed": 0.80, "Mouth_Smile": 0.78, "Cheek_Blush": 0.62},
        "pose": (0.0, 0.025, 0.05),
        "sparkle": 1.18,
        "gaze_bias": (0.0, -0.04),
        "blush": 0.62,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.01,
        "sleep_z": 0.0,
        "relax_glow": 0.65,
        "mood": (_MOOD_CALM, 0.32),
        "motion": "relieved",
        "speech_bias": {"Mouth_Smile": 0.34},
    },
    # 25. Proud (UNSTACKED smooth closed confident smile + slightly raised brows)
    "proud": {
        "keys": {"Eye_Blink_Both": 0.94, "Brow_Raise_Both": 0.54, "Mouth_Smile": 0.92, "Cheek_Blush": 0.76},
        "pose": (-0.05, -0.075, 0.055),
        "sparkle": 1.38,
        "gaze_bias": (0.0, 0.06),
        "blush": 0.76,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.02,
        "sleep_z": 0.0,
        "happy_sparkles": 0.65,
        "mood": (_MOOD_HAPPY, 0.44),
        "motion": "happy",
        "speech_bias": {"Mouth_Smile": 0.36, "Mouth_Big_Smile": 0.24},
    },
    # 25b. Cheerful (big joyful smile + bright sparkling eyes + rich cute blush + sparkles!)
    "cheerful": {
        "keys": {"Eye_Wide_Open": 0.42, "Brow_Raise_Both": 0.62, "Mouth_Big_Smile": 1.00, "Mouth_Laugh": 0.36, "Cheek_Blush": 1.00},
        "pose": (0.03, -0.04, 0.09),
        "sparkle": 1.54,
        "gaze_bias": (0.02, 0.03),
        "blush": 1.22,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.04,
        "sleep_z": 0.0,
        "happy_sparkles": 0.95,
        "mood": (_MOOD_HAPPY, 0.56),
        "motion": "happy_bounce",
        "speech_bias": {"Mouth_Big_Smile": 0.38, "Mouth_Grin": 0.26},
    },
    # 25c. Relaxed (UNSTACKED smooth peaceful closed eyelids + soft smile + tranquil ambient glow!)
    "relaxed": {
        "keys": {"Eye_Blink_Both": 0.96, "Brow_Relaxed": 1.00, "Mouth_Smile": 0.80, "Cheek_Blush": 0.48},
        "pose": (0.0, 0.015, 0.03),
        "sparkle": 1.08,
        "gaze_bias": (0.0, 0.0),
        "blush": 0.48,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.00,
        "sleep_z": 0.0,
        "relax_glow": 1.0,
        "mood": (_MOOD_CALM, 0.34),
        "motion": "calm",
        "speech_bias": {"Mouth_Smile": 0.32},
    },
    # 26. Playful
    "playful": {
        "keys": {"Eye_Blink_Left": 0.96, "Brow_Raise_Right": 0.58, "Mouth_Tongue": 0.92, "Cheek_Blush": 1.00},
        "pose": (0.06, -0.02, 0.12),
        "sparkle": 1.36,
        "gaze_bias": (0.10, 0.02),
        "blush": 1.20,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.02,
        "sleep_z": 0.0,
        "mood": (_MOOD_HAPPY, 0.45),
        "motion": "happy",
        "speech_bias": {"Mouth_Smile": 0.28},
    },
    # 27. Sarcastic (sly half-lidded smirk + arched eyebrow + side-eye)
    "sarcastic": {
        "keys": {"Eye_Half_Closed": 0.52, "Eye_Squint": 0.30, "Brow_Confused": 0.88, "Brow_Raise_Left": 0.42, "Mouth_Smile": 0.48, "Mouth_Pout": 0.22, "Cheek_Blush": 0.45},
        "pose": (-0.08, -0.02, -0.11),
        "sparkle": 0.96,
        "gaze_bias": (-0.34, 0.06),
        "blush": 0.46,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 0.98,
        "sleep_z": 0.0,
        "mood": (_MOOD_DEFAULT, 0.20),
        "motion": "idle",
        "speech_bias": {"Mouth_Smile": 0.26, "Mouth_Pout": 0.16},
    },
    # 28. Calm
    "calm": {
        "keys": {"Brow_Relaxed": 0.70, "Mouth_Smile": 0.68, "Cheek_Blush": 0.46},
        "pose": (0.0, 0.0, 0.02),
        "sparkle": 1.08,
        "gaze_bias": (0.0, 0.0),
        "blush": 0.46,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.00,
        "sleep_z": 0.0,
        "mood": (_MOOD_CALM, 0.22),
        "motion": "calm",
        "speech_bias": {"Mouth_Smile": 0.28},
    },
    # 29. Affectionate
    "affectionate": {
        "keys": {"Eye_Heart": 0.72, "Eye_Happy_Closed": 0.16, "Brow_Raise_Both": 0.36, "Mouth_Big_Smile": 0.84, "Mouth_Smile": 0.28, "Cheek_Blush": 1.00},
        "pose": (0.04, -0.02, 0.105),
        "sparkle": 1.44,
        "gaze_bias": (0.0, 0.02),
        "blush": 1.34,
        "blush_tint": _BLUSH_DEEP,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.03,
        "sleep_z": 0.0,
        "eye_heart_glow": 0.85,
        "blush_band": 0.28,
        "shy_hearts": 0.70,
        "mood": (_MOOD_BLUSH, 0.68),
        "motion": "happy",
        "speech_bias": {"Mouth_Big_Smile": 0.34, "Mouth_Smile": 0.26},
    },
    # 30. Determined (focused eyes + slightly lowered eyebrows + confident firm smile)
    "determined": {
        "keys": {"Eye_Squint": 0.38, "Eye_Angry": 0.34, "Brow_Angry": 0.64, "Mouth_Smile": 0.68, "Mouth_Grin": 0.26, "Cheek_Blush": 0.50},
        "pose": (0.0, -0.05, 0.0),
        "sparkle": 1.38,
        "gaze_bias": (0.0, 0.04),
        "blush": 0.50,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 0.99,
        "sleep_z": 0.0,
        "mood": (_MOOD_EXCITED, 0.34),
        "motion": "determined",
        "speech_bias": {"Mouth_Grin": 0.26, "Mouth_Smile": 0.26},
    },
    # 31. Listening (clearly cute visible pink blush + 6 glowing white cheek strokes matching beloved Kawaii resting look!)
    "listening": {
        "keys": {"Eye_Wide_Open": 0.16, "Brow_Raise_Both": 0.16, "Mouth_Big_Smile": 0.74, "Cheek_Blush": 0.94},
        "pose": (0.0, -0.010, 0.030),
        "sparkle": 1.24,
        "gaze_bias": (0.0, 0.0),
        "blush": 0.94,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.01,
        "sleep_z": 0.0,
        "mood": (_MOOD_DEFAULT, 0.12),
        "motion": "idle",
        "speech_bias": {"Mouth_Smile": 0.26, "Mouth_Big_Smile": 0.20},
    },
    # 32. Speaking (clearly cute visible pink blush + 6 glowing white cheek strokes!)
    "speaking": {
        "keys": {"Mouth_Big_Smile": 0.56, "Brow_Raise_Both": 0.16, "Cheek_Blush": 0.94},
        "pose": (0.0, 0.0, 0.0),
        "sparkle": 1.26,
        "gaze_bias": (0.0, 0.0),
        "blush": 0.94,
        "blush_tint": _BLUSH_PINK,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.01,
        "sleep_z": 0.0,
        "mood": (_MOOD_DEFAULT, 0.12),
        "motion": "idle",
        "speech_bias": {"Mouth_Smile": 0.26, "Mouth_Big_Smile": 0.18},
    },
    # 33. Love (crisp pink-magenta heart eyes inside purple galaxy + warm happy smile + rich pink blush + 6 white strokes!)
    "love": {
        "keys": {"Eye_Wide_Open": 0.28, "Eye_Heart": 1.00, "Brow_Raise_Both": 0.44, "Mouth_Big_Smile": 0.92, "Mouth_Smile": 0.28, "Cheek_Blush": 1.00},
        "pose": (0.0, -0.03, 0.075),
        "sparkle": 1.48,
        "gaze_bias": (0.0, 0.02),
        "blush": 1.38,
        "blush_tint": _BLUSH_DEEP,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.04,
        "sleep_z": 0.0,
        "eye_heart_glow": 1.0,
        "blush_band": 0.34,
        "shy_hearts": 1.0,
        "mood": (_MOOD_BLUSH, 0.72),
        "motion": "happy_bounce",
        "speech_bias": {"Mouth_Big_Smile": 0.34, "Mouth_Smile": 0.26},
    },
    # 34. In Love (alias-compatible twin of Love!)
    "in_love": {
        "keys": {"Eye_Wide_Open": 0.28, "Eye_Heart": 1.00, "Brow_Raise_Both": 0.44, "Mouth_Big_Smile": 0.92, "Mouth_Smile": 0.28, "Cheek_Blush": 1.00},
        "pose": (0.0, -0.03, 0.075),
        "sparkle": 1.48,
        "gaze_bias": (0.0, 0.02),
        "blush": 1.38,
        "blush_tint": _BLUSH_DEEP,
        "eye_wet": 0.0,
        "tear_rate": 0.0,
        "iris_scale": 1.04,
        "sleep_z": 0.0,
        "eye_heart_glow": 1.0,
        "blush_band": 0.34,
        "shy_hearts": 1.0,
        "mood": (_MOOD_BLUSH, 0.72),
        "motion": "happy_bounce",
        "speech_bias": {"Mouth_Big_Smile": 0.34, "Mouth_Smile": 0.26},
    },
}

_EXPRESSION_ALIASES: dict[str, str] = {
    "smile": "happy",
    "smiling": "smiling",
    "small_smile": "cute_smile",
    "big_smile": "very_happy",
    "blush": "blushing",
    "cry": "crying",
    "sobbing": "deep_crying",
    "sob": "deep_crying",
    "tears": "crying",
    "laugh": "laughing",
    "giggle": "laughing_open",
    "mad": "angry",
    "furious": "angry",
    "pout": "pouting",
    "cute_pout": "pouting",
    "cute_pouting": "pouting",
    "puffed": "pouting",
    "annoyed": "playfully_annoyed",
    "playful_annoyed": "playfully_annoyed",
    "playfully_angry": "playfully_annoyed",
    "offended": "playfully_annoyed",
    "frustrate": "frustrated",
    "shock": "shocked",
    "surprise": "surprised",
    "tired": "sleepy",
    "sleep": "sleeping",
    "asleep": "sleeping",
    "yawn": "awake_yawning",
    "yawning": "awake_yawning",
    "awake": "awake_yawning",
    "wake_up": "awake_yawning",
    "awake_yawn": "awake_yawning",
    "affection": "love",
    "loving": "affectionate",
    "apologetic": "worried",
    "wink": "playful",
    "teasing": "playful",
    "idle": "neutral",
    "normal": "neutral",
    "think": "thinking",
    "hurt": "disappointed",
    "upset": "sad",
    "relief": "relieved",
    "relax": "relaxed",
    "chill": "relaxed",
    "sarcasm": "sarcastic",
    "anxious": "nervous",
    "focused": "determined",
    "confident": "proud",
    "joyful": "cheerful",
    "joy": "happy",
    "empathetic": "worried",
    "calm_nod": "calm",
    "gentle": "calm",
    "sweet": "cute_smile",
    "warm": "happy",
    "peaceful": "relaxed",
}


def resolve_expression_name(name: str) -> Optional[str]:
    """Normalize an expression name or friendly alias to a valid EXPRESSIONS key."""
    key = re.sub(r"[\s\-]+", "_", (name or "").strip().lower())
    key = _EXPRESSION_ALIASES.get(key, key)
    return key if key in EXPRESSIONS else None


# ── DIRECT BODY & EXPRESSION ANIMATION COMMAND PARSER (English + Tamil + Tanglish) ──

ALL_BODY_ANIMATIONS: tuple[str, ...] = (
    "squeeze", "bounce", "stretch", "float", "dance", "wave",
    "laugh", "cry", "deep_cry", "smile", "angry", "sad", "blush", "pout",
    "surprised", "think", "sleep", "wake_up", "wake_up_quick", "relax",
    "nod", "shake_head", "tilt_left", "tilt_right", "tilt_head", "cheer", "react", "stop",
)

# Guard so media/app commands like "play dance song" or "open sleep timer" NEVER hijack body animations!
_NON_ANIM_MEDIA_GUARD = re.compile(
    r"\b(?:play\s+.+\s*(?:song|video|music|track)|open\s+|close\s+|search\s+|send\s+.+\s*message|"
    r"whatsapp|youtube|chrome|notepad|timer|alarm|weather|news|meaning\s+of|define)\b",
    re.I,
)

# Extract exact repetition count ("Bounce 3 times", "Bounce three times", "twice", "மூன்று முறை", "moonu thadava")
_REP_WORD_MAP: dict[str, int] = {
    "once": 1, "one": 1, "1": 1, "oru": 1, "ஒரு": 1,
    "twice": 2, "two": 2, "2": 2, "rendu": 2, "irandu": 2, "இரண்டு": 2, "ரெண்டு": 2,
    "thrice": 3, "three": 3, "3": 3, "moonu": 3, "moondru": 3, "மூன்று": 3, "மூணு": 3,
    "four": 4, "4": 4, "naalu": 4, "nangu": 4, "நான்கு": 4, "நாலு": 4,
    "five": 5, "5": 5, "anju": 5, "ainthu": 5, "ஐந்து": 5, "அஞ்சு": 5,
    "six": 6, "6": 6, "aaru": 6, "ஆறு": 6,
    "seven": 7, "7": 7, "ezhu": 7, "ஏழு": 7,
    "eight": 8, "8": 8, "ettu": 8, "எட்டு": 8,
    "nine": 9, "9": 9, "ombadhu": 9, "ஒன்பது": 9,
    "ten": 10, "10": 10, "paththu": 10, "பத்து": 10,
}

_REP_EXTRACT_RE = re.compile(
    r"(?:\b(once|twice|thrice)\b|"
    r"\b(10|[1-9]|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"oru|rendu|irandu|moonu|moondru|naalu|nangu|anju|ainthu|aaru|ezhu|ettu|ombadhu|paththu)\s*"
    r"(?:times?|bounces?|jumps?|hops?|squeezes?|stretches?|waves?|nods?|thadava|thadavai|murai)\b|"
    r"(ஒரு|இரண்டு|ரெண்டு|மூன்று|மூணு|நான்கு|நாலு|ஐந்து|அஞ்சு|ஆறு|ஏழு|எட்டு|ஒன்பது|பத்து)\s*(?:முறை|தடவை))",
    re.I,
)

_SPEED_FAST_RE = re.compile(r"(?:\b(?:fast|faster|quickly|quick|rapidly|speedy|vegama)\b|வேகமா|சீக்கிரம்)", re.I)
_SPEED_SLOW_RE = re.compile(r"(?:\b(?:slow|slowly|gently|gentle|softly|medhuva)\b|மெதுவா)", re.I)

# Compound override ("Stop crying and smile", "Stop floating and bounce 3 times", "அழுவதை நிறுத்திவிட்டு சிரி")
_COMPOUND_STOP_RE = re.compile(
    r"^(?:nimo[\s,!]*)?(?:please\s+)?(?:"
    r"stop(?:\s+(?:crying|being\s+\w+|floating|bouncing|dancing|sleeping|squeezing|stretching|pouting|it|that|this|now))?\s*(?:and|then|,)\s*(.+)$|"
    r"(?:அழுவதை|தூங்குவதை|மிதப்பதை|ஆடுவதை)?\s*(?:நிறுத்திவிட்டு|நிறுத்திட்டு)\s*(.+)$)",
    re.I,
)


def _extract_repetitions_and_speed(s: str) -> tuple[int, float]:
    reps = 1
    m = _REP_EXTRACT_RE.search(s)
    if m:
        tok = (m.group(1) or m.group(2) or m.group(3) or "").strip().lower()
        reps = max(1, min(10, _REP_WORD_MAP.get(tok, 1)))
    speed = 1.0
    if _SPEED_FAST_RE.search(s):
        speed = 1.40
    elif _SPEED_SLOW_RE.search(s):
        speed = 0.72
    return reps, speed


# Strip optional conversational wrappers so "Hey NIMO, get angry please!" or "Can you pout now?" matches cleanly!
_CMD_PREFIX_RE = re.compile(
    r"^(?:(?:hey|hi|hello|ok|okay|yo|nimo|jarvis|please|plz|can\s+you|could\s+you|will\s+you|"
    r"now|right\s+now|just|let'?s|ippo|konjam|டேய்|ஹே|நிமோ|ப்ளீஸ்)[\s,!?]+)+",
    re.I,
)
_CMD_SUFFIX_RE = re.compile(
    r"(?:[\s,!?]+(?:please|plz|now|right\s+now|for\s+me|boss|nimo|jarvis|a\s+bit|da|pa|டா|பா|ப்ளீஸ்|இப்போ))+[\s!?.]*$",
    re.I,
)

# Ordered direct command patterns -> (action_name, optional_expression, default_duration)
# Covers English, Tamil, Tanglish, AND Tamil-script English ASR transliterations!
_DIRECT_ANIM_PATTERNS: tuple[tuple[re.Pattern[str], str, Optional[str], float], ...] = (
    # Wake up / yawn -> dedicated Awake/Yawning transition (distinct from bare Stop!)
    (re.compile(
        r"^(?:wake\s+up|yawn(?:\s+pannu)?|do\s+a\s+yawn|show\s+(?:me\s+)?(?:awake|yawning|yawn)(?:\s+face)?|"
        r"எழுந்திரு|முழி|கொட்டாவி(?:\s*விடு)?|ezhundhiru|வேக்\s*அப்|வெய்க்\s*அப்)[\s!?.]*$",
        re.I,
    ), "wake_up", "awake_yawning", 3.80),

    # Stop / reset current animation
    (re.compile(
        r"^(?:stop(?:\s+(?:it|that|this|floating|bouncing|dancing|crying|sleeping|squeezing|stretching|pouting|animation))?|"
        r"come\s+down|land|be\s+normal|calm\s+down|reset(?:\s+(?:face|expression|animation))?|"
        r"நிறுத்து|போதும்|இயல்பா\s*இரு|ஸ்டாப்)[\s!?.]*$",
        re.I,
    ), "stop", "neutral", 0.0),

    # Squeeze / squish
    (re.compile(
        r"(?:\b(?:squeeze(?:\s+(?:your\s*body|yourself|pannu))?|squish(?:\s+(?:your\s*body|yourself|pannu))?)\b|"
        r"நசுக்கு|ஸ்க்விஷ்|ஸ்க்வீஸ்)",
        re.I,
    ), "squeeze", "cute_smile", 2.00),

    # Bounce / jump (supports exact repetitions: "Bounce 3 times", "Bounce three times", "மூன்று முறை குதி", "பவுன்ஸ் பண்ணு")
    (re.compile(
        r"(?:\b(?:do\s+a\s+(?:cute\s+)?(?:bounce|jump)|bounce(?:\s+(?:pannu|up))?|jump(?:\s+(?:up|pannu))?|hop(?:\s+up)?)\b|"
        r"குதி(?:ச்சு\s*காட்டு)?|பவுன்ஸ்(?:\s*பண்ணு)?)",
        re.I,
    ), "bounce", "happy", 1.15),

    # Stretch (elongate vertically & smoothly return)
    (re.compile(
        r"(?:\b(?:stretch(?:\s+(?:your\s*body|yourself|up|out|pannu))?|do\s+a\s+(?:big\s+)?stretch|elongate)\b|"
        r"நீட்டு|ஸ்ட்ரெட்ச்(?:\s*பண்ணு)?)",
        re.I,
    ), "stretch", "shocked", 2.15),

    # Float / hover
    (re.compile(
        r"(?:\b(?:start\s+floating|float(?:\s+(?:up|around|pannu))?|hover(?:\s+up)?|levitate)\b|"
        r"மித(?:ந்து\s*காட்டு)?|ஃப்ளோட்(?:\s*பண்ணு)?)",
        re.I,
    ), "float", "relaxed", 14.0),

    # Wave (cute tilted cube wiggle + friendly wink — ZERO hands!)
    (re.compile(
        r"(?:\b(?:wave(?:\s+(?:hello|hi|at\s+me|your\s+hand|pannu))?|do\s+a\s+wave)\b|கை\s*ஆட்டு|வேவ்(?:\s*பண்ணு)?)",
        re.I,
    ), "wave", "cheerful", 2.40),

    # Nod
    (re.compile(
        r"(?:\b(?:nod(?:\s+(?:your\s+head|yes|pannu))?)\b|தலை\s*ஆட்டு|தலையாட்டு)",
        re.I,
    ), "nod", "happy", 1.45),

    # Shake head
    (re.compile(
        r"(?:\b(?:shake\s+(?:your\s+)?head|head\s+shake)\b|தலை\s*அசை)",
        re.I,
    ), "shake_head", "confused", 1.55),

    # Tilt Left — explicit character-relative leftward roll (character's LEFT = +X -> roll < 0 around +Z)
    (re.compile(
        r"(?:\b(?:tilt(?:\s+(?:your\s+)?(?:head|body))?\s+(?:to\s+(?:the\s+)?)?left|"
        r"lean(?:\s+(?:your\s+)?(?:head|body))?\s+(?:to\s+(?:the\s+)?)?left|"
        r"left\s+tilt)\b|"
        r"இடது\s*பக்கம்\s*சாய்|இடப்பக்கம்\s*சாய்|லெஃப்ட்\s*சாய்|டில்ட்\s*லெஃப்ட்)",
        re.I,
    ), "tilt_left", "neutral", 3.20),

    # Tilt Right — explicit character-relative rightward roll (character's RIGHT = -X -> roll > 0 around +Z)
    (re.compile(
        r"(?:\b(?:tilt(?:\s+(?:your\s+)?(?:head|body))?\s+(?:to\s+(?:the\s+)?)?right|"
        r"lean(?:\s+(?:your\s+)?(?:head|body))?\s+(?:to\s+(?:the\s+)?)?right|"
        r"right\s+tilt)\b|"
        r"வலது\s*பக்கம்\s*சாய்|வலப்பக்கம்\s*சாய்|ரைட்\s*சாய்|டில்ட்\s*ரைட்)",
        re.I,
    ), "tilt_right", "neutral", 3.20),

    # Tilt head (generic)
    (re.compile(
        r"(?:\b(?:tilt\s+(?:your\s+)?head|head\s+tilt|do\s+a\s+head\s+tilt)\b|தலை\s*சாய்)",
        re.I,
    ), "tilt_head", "curious", 2.60),

    # Dance (activates temporary Disco Environment + floating music notes!)
    (re.compile(
        r"(?:\b(?:do\s+a\s+(?:cute\s+)?dance|dance(?:\s+(?:pannu))?|start\s+dancing)\b|"
        r"ஆடு|டான்ஸ்\s*ஆடு|டான்ஸ்\s*பண்ணு|டான்ஸ்)",
        re.I,
    ), "dance", "cheerful", 6.50),

    # Cheer / celebrate / get excited
    (re.compile(
        r"(?:\b(?:cheer(?:\s+up)?|celebrate|do\s+a\s+cheer|(?:get|be|act|look)\s+excited|excited(?:\s+face|\s+aagu)?|show\s+(?:me\s+)?excited(?:\s+face)?)\b|"
        r"கொண்டாடு|உற்சாகமா\s*இரு|எக்சைட்(?:\s*ஆகு)?|கெட்\s*எக்சைட்டட்)",
        re.I,
    ), "cheer", "excited", 5.50),

    # Pout / Get annoyed / Get frustrated (visibly puffed cheeks + squeezed eyes + tight pout!)
    (re.compile(
        r"^(?:pout(?:\s+pannu)?|make\s+a\s+pout|be\s+pouting|do\s+a\s+pout|show\s+(?:me\s+)?pout(?:ing)?(?:\s+face)?|"
        r"(?:get|be|act|look)\s+(?:annoyed|pouty)|annoyed(?:\s+face)?|"
        r"கன்னத்தை\s*உப்ப\s*வை|கன்னம்\s*உப்பி\s*காட்டு|கன்னம்\s*உப்பு|கோச்சிக்கோ|கோபமா\s*மூஞ்சை\s*வை|மூஞ்சி\s*தூக்கு|பவுட்(?:\s*பண்ணு)?|கோவம்\s*மாதிரி\s*மூஞ்சி\s*வை)[\s!?.]*$",
        re.I,
    ), "pout", "pouting", 7.0),

    # Get frustrated
    (re.compile(
        r"^(?:(?:get|be|act|look)\s+frustrated|frustrated(?:\s+face)?|show\s+(?:me\s+)?frustrated(?:\s+face)?|எரிச்சல்)[\s!?.]*$",
        re.I,
    ), "angry", "frustrated", 7.0),

    # Relax / be relaxed
    (re.compile(
        r"^(?:relax(?:\s+pannu)?|(?:be|get|act|look)\s+relaxed|show\s+(?:me\s+)?relaxed(?:\s+face)?|"
        r"ரிலாக்ஸ்(?:\s*ஆகு|\s*பண்ணு)?|அமைதியா\s*இரு)[\s!?.]*$",
        re.I,
    ), "relax", "relaxed", 6.8),

    # Direct expression + body triggers (English + Tamil + Tanglish + Tamil ASR transliterations!)
    (re.compile(
        r"^(?:deep\s+cry|cry\s+hard|sob|அழுது\s*காட்டு|அழு|azhu|cry(?:\s+pannu)?|(?:be|get|act)\s+crying|show\s+(?:me\s+)?crying(?:\s+face)?|க்ரை(?:\s*பண்ணு)?)[\s!?.]*$",
        re.I,
    ), "cry", "crying", 8.2),
    (re.compile(
        r"^(?:laugh(?:\s+out\s+loud|\s+pannu)?|do\s+a\s+laugh|show\s+(?:me\s+)?laughing(?:\s+face)?|சிரி(?:ச்சு\s*காட்டு)?|siri|லாஃப்|லாக்)[\s!?.]*$",
        re.I,
    ), "laugh", "laughing", 5.2),
    (re.compile(
        r"^(?:smile(?:\s+pannu)?|(?:be|get|look)\s+happy|show\s+(?:me\s+)?(?:a\s+)?(?:happy|smile)(?:\s+face)?|புன்னகை|ஸ்மைல்(?:\s*பண்ணு)?|ஹேப்பி(?:\s*ஆகு)?)[\s!?.]*$",
        re.I,
    ), "smile", "happy", 5.6),
    (re.compile(
        r"^(?:(?:be|get|act|look)\s+angry|angry(?:\s+face|\s+aagu|\s+pannu)?|show\s+(?:me\s+)?angry(?:\s+face)?|"
        r"கோபப்படு|கோவப்படு|கோபமா\s*இரு|கோவமா\s*இரு|கெட்\s*ஆங்கிரி|ஆங்கிரி(?:\s*ஆகு|\s*பண்ணு)?|kopappadu|kovama\s*iru)[\s!?.]*$",
        re.I,
    ), "angry", "angry", 7.2),
    (re.compile(
        r"^(?:(?:be|get|act|look)\s+sad|sad(?:\s+face|\s+aagu)?|show\s+(?:me\s+)?sad(?:\s+face)?|சோகமா\s*இரு|சோகம்|சாட்(?:\s*ஆகு)?)[\s!?.]*$",
        re.I,
    ), "sad", "sad", 6.2),
    # Separate "Be shy" (genuinely shy!) from "Blush" (wide rosy blushing!)
    (re.compile(
        r"^(?:(?:be|get|act|look)\s+shy|shy(?:\s+face|\s+aagu|\s+pannu)?|show\s+(?:me\s+)?shy(?:\s+face)?|கூச்சப்படு|வெக்கப்படு|ஷை(?:\s*ஆகு)?)[\s!?.]*$",
        re.I,
    ), "blush", "shy", 6.2),
    (re.compile(
        r"^(?:blush(?:\s+pannu)?|(?:be|get)\s+blushing|show\s+(?:me\s+)?blushing(?:\s+face)?|வெட்கப்படு|vetkappadu|பிளஷ்(?:\s*பண்ணு)?)[\s!?.]*$",
        re.I,
    ), "blush", "blushing", 6.2),
    (re.compile(
        r"^(?:(?:be|get|act|look)\s+surprised|surprised(?:\s+face)?|show\s+(?:me\s+)?surprised(?:\s+face)?|ஆச்சரியப்படு|சர்ப்ரைஸ்(?:\s*ஆகு)?)[\s!?.]*$",
        re.I,
    ), "surprised", "surprised", 5.0),
    (re.compile(
        r"^(?:think(?:\s+hard)?|act\s+thinking|show\s+(?:me\s+)?thinking(?:\s+face)?|யோசி|சிந்தி|திங்க்(?:\s*பண்ணு)?)[\s!?.]*$",
        re.I,
    ), "think", "thinking", 5.8),
    (re.compile(
        r"^(?:sleep(?:\s+pannu)?|go\s+to\s+sleep|take\s+a\s+nap|(?:be|fall)\s+asleep|be\s+sleeping|தூங்கு|thoongu|ஸ்லீப்(?:\s*பண்ணு)?)[\s!?.]*$",
        re.I,
    ), "sleep", "sleeping", 24.0),
    (re.compile(
        r"^(?:show\s+(?:me\s+)?love|be\s+in\s+love|heart\s+eyes|love\s+face|லவ்\s*ஃபேஸ்)[\s!?.]*$",
        re.I,
    ), "smile", "love", 6.0),
)

# Explicit test/demo expression requests ("show crying face", "be frustrated", "be cheerful", "be determined", "be proud")
_EXPLICIT_EXPR_RE = re.compile(
    r"\b(?:show|test|display|make|do|try|preview|set|be|act|look|get)\s+(?:me\s+)?(?:a\s+|your\s+|the\s+)?"
    r"(deep\s+crying|very\s+happy|cute\s+smile|cute\s+pouting|playfully\s+annoyed|laughing\s+open|in\s+love|awake\s+yawning|"
    r"neutral|normal|happy|smiling|laughing|laugh|excited|shy|blushing|blush|embarrassed|"
    r"pouting|pout|disappointed|sad|crying|cry|surprised|shocked|angry|frustrated|"
    r"confused|curious|worried|nervous|sleepy|sleeping|sleep|yawning|yawn|"
    r"thinking|think|relieved|relaxed|relax|proud|cheerful|love|affection|"
    r"playful|sarcastic|calm|affectionate|determined|listening)"
    r"(?:\s+(?:face|expression|emotion|mood|animation))?\b",
    re.I,
)


def parse_character_animation_command_full(text: str) -> Optional[dict[str, Any]]:
    """Rich parser for direct user animation/expression commands (English, Tamil, Tanglish).

    Supports compound overrides ("Stop crying and smile"), exact repetitions ("Bounce 3 times"),
    and speed modifiers ("Bounce 3 times fast").
    Returns dict `{action, emotion, duration, repetitions, speed, clear_previous}` or `None`.
    """
    s = (text or "").strip()
    if not s or len(s) > 140:
        return None
    if _NON_ANIM_MEDIA_GUARD.search(s):
        return None

    clear_previous = False
    m_comp = _COMPOUND_STOP_RE.match(s)
    if m_comp:
        tail = (m_comp.group(1) or m_comp.group(2) or "").strip()
        if tail:
            sub = parse_character_animation_command_full(tail)
            if sub is not None:
                sub["clear_previous"] = True
                return sub

    reps, speed = _extract_repetitions_and_speed(s)
    # Strip polite/conversational wrappers ("Hey NIMO, get angry please!" -> "get angry")
    s_core = _CMD_SUFFIX_RE.sub("", _CMD_PREFIX_RE.sub("", s)).strip(" .!?,")

    for pat, action, emo, dur in _DIRECT_ANIM_PATTERNS:
        if pat.search(s_core) or pat.search(s):
            if action == "stop":
                clear_previous = True
            return {
                "action": action,
                "emotion": emo,
                "duration": dur,
                "repetitions": reps,
                "speed": speed,
                "clear_previous": clear_previous,
            }

    m = _EXPLICIT_EXPR_RE.search(s_core) or _EXPLICIT_EXPR_RE.search(s)
    if m:
        resolved = resolve_expression_name(m.group(1))
        if resolved:
            act_map = {
                "laughing": "laugh", "laughing_open": "laugh",
                "crying": "cry", "deep_crying": "deep_cry",
                "happy": "smile", "very_happy": "smile", "cheerful": "smile",
                "excited": "cheer",
                "angry": "angry", "frustrated": "angry", "playfully_annoyed": "pout",
                "sad": "sad", "pouting": "pout", "smiling": "smile",
                "blushing": "blush", "shy": "blush", "embarrassed": "blush",
                "surprised": "surprised", "shocked": "surprised",
                "thinking": "think", "sleeping": "sleep",
                "awake_yawning": "wake_up", "relaxed": "relax",
            }
            return {
                "action": act_map.get(resolved, "react"),
                "emotion": resolved,
                "duration": 6.5,
                "repetitions": reps,
                "speed": speed,
                "clear_previous": clear_previous,
            }

    return None


def parse_character_animation_command(text: str) -> Optional[tuple[str, Optional[str], float]]:
    """Backward-compatible wrapper returning `(action_name, expression_name_or_None, duration_s)`."""
    res = parse_character_animation_command_full(text)
    if res is None:
        return None
    return str(res["action"]), res["emotion"], float(res["duration"])


# ── CONTEXT-SAFE EMOTION CLASSIFICATION & PROGRESSION ENGINE ──────────────────

_NON_EMOTIONAL_CONTEXT_RE = re.compile(
    r"(?:\b(?:what\s+(?:is|does)|define|meaning\s+of|definition\s+of|translate|spelling\s+of|"
    r"why\s+do|how\s+do|wikipedia|search\s+for|play\s+(?:the\s+|a\s+)?|song\s+called|movie\s+called|"
    r"lyrics|meme|video\s+of|images?\s+of|photos?\s+of)\b|"
    r"(?<!can't\s)(?<!cannot\s)\b(?:not|never|don'?t|do\s+not|no\s+need\s+to|without)\s+(?:be\s+|feel\s+|get\s+)?(?:crying|cry|sad|angry|upset|mad|worried|confused)\b)",
    re.I,
)

# Playful teasing / joking guard: prevents hostile escalation on friendly jokes!
_PLAYFUL_JOKE_GUARD_RE = re.compile(
    r"(?:\b(?:haha+|hehe+|lol|lmao|rofl|jk|just\s+kidding|i'?m\s+joking|only\s+joking|just\s+teasing|"
    r"playful|joking\s+with\s+you|summa\s+sonnen|vilayattuku)\b|😂|🤣|😜|😜|😉|சும்மா\s*சொன்னேன்|விளையாட்டுக்கு)",
    re.I,
)

# Apology / reassurance / mood recovery cues
_RECOVERY_RE = re.compile(
    r"\b(?:sorry|i'?m\s+sorry|my\s+bad|apologize|forgive\s+me|didn'?t\s+mean\s+(?:it|that)|"
    r"it'?s\s+okay|you'?re\s+good|don'?t\s+cry|cheer\s+up|mannichidu|மன்னிச்சிடு|சாரி|அழாத|பரவாயில்ல)\b",
    re.I,
)

# Playful teasing / name-calling directed at NIMO (1st -> cute playfully_annoyed puffed cheeks,
# 2nd -> sad Stage A rim crystal tears, 3rd -> crying Stage B crystal tears, 4th+ -> deep_crying!)
_TEASE_MOCK_RE = re.compile(
    r"(?:\b(?:you(?:'re| are)\s+(?:such\s+)?(?:a\s+)?(?:fool|silly|dummy|idiot|stupid|dumb|clown|noob|weirdo|annoying|funny\s+looking|crazy|nut)|"
    r"what\s+a\s+fool|such\s+a\s+fool|you\s+fool|little\s+fool|silly\s+(?:nimo|robot|cube|ai)|"
    r"you\s+know\s+nothing|don'?t\s+act\s+smart|waste\s+fellow|comedy\s+piece|"
    r"muttaal|loosu|paithiyam|makku)\b|"
    r"முட்டாள்|லூசு|பைத்தியம்|மக்கு|காமெடி\s*பீஸ்|வேஸ்ட்\s*ஃபெலோ)",
    re.I,
)

# Mild criticism / dissatisfaction / harsh dismissal (1st -> disappointed, 2nd -> sad, 3rd -> crying!)
_CRITICISM_RE = re.compile(
    r"(?:\b(?:you(?:'re| are)\s+(?:so\s+|totally\s+|completely\s+|really\s+)?(?:useless|worthless|terrible|horrible|awful|trash|garbage|pathetic|the\s+worst|hopeless|no\s+good)|"
    r"i\s+hate\s+you|shut\s+up|go\s+away|you\s+suck|"
    r"i\s+don'?t\s+like\s+(?:what\s+you\s+did|this|that|it|you)|you\s+messed\s+up|not\s+good\s+enough|"
    r"that'?s\s+wrong|that\s+was\s+(?:terrible|bad|awful|wrong)|you\s+made\s+a\s+mistake|made\s+a\s+mistake|"
    r"i'?m\s+disappointed|i\s+am\s+disappointed|bad\s+job|disappoint(?:ed|ing)|you\s+failed|"
    r"unakku\s+onnum\s+theriyadhu|nee\s+waste|pidikkala|sariyilla)\b|"
    r"நீ\s*ஒண்ணுக்கும்\s*உதவ\s*மாட்ட|வேஸ்ட்|பிடிக்கல|சரியில்ல|நல்லா\s*இல்ல|தப்பு\s*பண்ணிட்ட|ஏமாற்றம்|உனக்கு\s*ஒண்ணும்\s*தெரியாது)",
    re.I,
)

# Combined negative-remark helper for joke-guard checking
_HOSTILE_INSULT_RE = re.compile(
    r"(?:" + _TEASE_MOCK_RE.pattern + r"|" + _CRITICISM_RE.pattern + r")",
    re.I,
)

_LOVE_COMPLIMENT_RE = re.compile(
    r"\b(?:i\s+love\s+you|love\s+you(?:\s+so\s+much)?|love\s+u|you'?re\s+the\s+cutest|my\s+favorite|"
    r"உன்னை\s*ரொம்ப\s*பிடிக்கும்|லவ்\s*யூ)\b",
    re.I,
)

_COMPLIMENT_CUTE_RE = re.compile(
    r"\b(?:you(?:'re| are| look| seem)\s+(?:so\s+|very\s+|really\s+|super\s+|extremely\s+|too\s+)?(?:cute|adorable|sweet|pretty|beautiful|gorgeous|lovely|precious|charming|kawaii)|"
    r"(?:so|very|really|super)\s+(?:cute|adorable|sweet|pretty|beautiful|lovely)|"
    r"adorable|sweetheart|azhaga\s+irukka|romba\s+cute|romba\s+azhaga|"
    r"அழகா\s*இருக்க|ரொம்ப\s*க்யூட்|நீ\s*க்யூட்டா|காதல்|லவ்)\b",
    re.I,
)

_PRAISE_WORK_RE = re.compile(
    r"\b(?:you\s+did\s+(?:an?\s+)?(?:amazing|awesome|great|wonderful|fantastic|excellent)\s+job|"
    r"excellent(?:\s+work|\s+job)?!|"
    r"you(?:'re| are)\s+(?:so\s+|really\s+|truly\s+)?(?:amazing|awesome|brilliant|wonderful|fantastic|incredible|the\s+best)|"
    r"(?:great|good|amazing|awesome|nice|excellent)\s+job|well\s+done|nailed\s+it|"
    r"proud\s+of\s+you|super\s+work|சபாஷ்|சூப்பரா\s*பண்ண)\b",
    re.I,
)

_GIFT_SURPRISE_RE = re.compile(
    r"\b(?:bought\s+you\s+(?:a\s+)?(?:gift|present)|got\s+you\s+(?:a\s+)?(?:gift|present|surprise)|"
    r"have\s+a\s+(?:gift|present|surprise)\s+for\s+you|gift\s+for\s+you|surprise\s+for\s+you|கிஃப்ட்|பரிசு|சர்ப்ரைஸ்\s*இருக்கு)\b",
    re.I,
)

_GOOD_NEWS_EXCITED_RE = re.compile(
    r"\b(?:i\s+have\s+good\s+news|good\s+news|great\s+news|guess\s+what|that'?s\s+(?:amazing|wonderful|awesome|fantastic)|"
    r"wonderful|amazing|awesome|incredible|fantastic|brilliant|woohoo|yay+|wow+|mass|சூப்பர்|அருமை|வாவ்|நல்ல\s*செய்தி)\b",
    re.I,
)

_USER_GENERAL_RULES: tuple[tuple[re.Pattern[str], str, float, float, str], ...] = (
    (re.compile(r"\b(?:can'?t\s+stop\s+crying|sobbing|heartbroken|i'?m\s+crying|i\s+am\s+crying|breaking\s+down|அழுகை|அழுறேன்)\b", re.I), "crying", 0.90, 6.5, "sad"),
    (re.compile(r"\b(?:thank\s+you|thanks|thx|tysm|appreciate\s+it|nandri|நன்றி|ரொம்ப\s*நன்றி)\b", re.I), "cute_smile", 0.80, 4.5, "positive"),
    (re.compile(r"\b(?:tell\s+(?:me\s+)?a\s+joke|say\s+something\s+funny|make\s+me\s+laugh|ஜோக்\s+சொல்லு)\b", re.I), "curious", 0.78, 4.2, "curious"),
    (re.compile(r"\b(?:hilarious|so\s+funny|சிரிப்பு)\b", re.I), "laughing", 0.88, 4.8, "positive"),
    (re.compile(r"\b(?:hi+|hello+|hey+|good\s+morning|good\s+afternoon|good\s+evening|vanakkam|how\s+are\s+you|epdi\s+irukka|வணக்கம்|எப்படி\s*இருக்க)\b", re.I), "happy", 0.80, 4.5, "positive"),
    (re.compile(r"\b(?:what\s+happened|what'?s\s+going\s+on|what\s+is\s+happening|enna\s+aachu|என்ன\s*ஆச்சு)\b", re.I), "curious", 0.86, 4.5, "curious"),
    (re.compile(r"\b(?:i(?:'m| am)\s+(?:so\s+|really\s+|feeling\s+)?(?:sad|down|depressed|lonely|upset|hurt|miserable)|sad\s+today|bad\s+day|miss\s+you|கவலை|சோகம்|கஷ்டமா\s*இருக்கு)\b", re.I), "worried", 0.82, 5.5, "sad"),
    (re.compile(r"\b(?:i(?:'m| am)\s+(?:so\s+)?confused|confused|don'?t\s+understand|makes\s+no\s+sense|what\s+do\s+you\s+mean|huh\?|புரியல|குழப்பம்)\b", re.I), "confused", 0.82, 4.8, "curious"),
    (re.compile(r"\b(?:shocked|unbelievable|no\s+way!|what\s+the|omg|oh\s+my\s+god|அதிர்ச்சி)\b", re.I), "shocked", 0.88, 4.4, "excitement"),
    (re.compile(r"\b(?:really\?|seriously\?|surpris|whoa+)\b", re.I), "surprised", 0.82, 4.2, "excitement"),
    (re.compile(r"\b(?:nervous|anxious|scared|afraid|worried|something\s+broke|error|crash|பயம்)\b", re.I), "nervous", 0.78, 4.8, "sad"),
    (re.compile(r"\b(?:i(?:'m| am)\s+(?:so\s+)?(?:angry|mad|furious|annoyed)|so\s+frustrating|hate\s+this|கோபம்|கடுப்பா\s*இருக்கு)\b", re.I), "angry", 0.82, 4.8, "negative"),
    (re.compile(r"\b(?:sleepy|so\s+tired|exhausted|good\s+night|bedtime|going\s+to\s+sleep|yawn|தூக்கம்)\b", re.I), "sleepy", 0.82, 5.5, "calm"),
    (re.compile(r"\b(?:think\s+about|calculate|analyze|solve|figure\s+out|explain\s+step\s+by\s+step|யோசி|சிந்தி)\b", re.I), "thinking", 0.80, 5.0, "curious"),
    (re.compile(r"\b(?:relieved|phew|thank\s+goodness|finally\s+worked)\b", re.I), "relieved", 0.82, 4.5, "positive"),
    (re.compile(r"\b(?:let'?s\s+do\s+this|we\s+got\s+this|focus|stay\s+strong|determined)\b", re.I), "determined", 0.82, 4.5, "positive"),
    (re.compile(r"\b(?:have\s+a\s+question|curious|tell\s+me\s+about|how\s+does|why\s+does|எப்படி|ஏன்)\b", re.I), "curious", 0.76, 4.0, "curious"),
)

_ASSISTANT_EMOTION_RULES: tuple[tuple[re.Pattern[str], str, float, float], ...] = (
    # Teased / playfully offended reply -> cute puffed-cheek playfully_annoyed!
    (re.compile(r"(?:\b(?:don'?t\s+tease\s+me|hey!?\s+don'?t|not\s+a\s+fool|stop\s+teasing|that'?s\s+not\s+nice|meanie|kindal\s+pannadheenga)\b|கிண்டல்\s*பண்ணாதீங்க|கேலி\s*பண்ணாதீங்க|முட்டாள்\s*இல்ல|கோச்சிக்க)", re.I), "playfully_annoyed", 0.88, 5.2),
    # Angry spoken reply -> angry face!
    (re.compile(r"(?:\b(?:i'?m\s+(?:so\s+)?angry|getting\s+angry|makes\s+me\s+(?:so\s+)?mad|hmph|grrr|kovama\s+irukk)\b|கோபமா\s*இரு|கோவமா\s*இரு|கோவம்\s*வருது|கோபம்\s*வருது)", re.I), "angry", 0.88, 5.4),
    # Crying spoken reply -> crying face with crystal tears!
    (re.compile(r"(?:\b(?:i'?m\s+crying|makes\s+me\s+cry|tears\s+are\s+falling|sobbing|azhugai\s+varudhu|azhuren)\b|அழுகை\s*வருது|அழுறேன்|கண்ணீர்)", re.I), "crying", 0.90, 6.0),
    # Sad / hurt spoken reply -> sad face!
    (re.compile(r"(?:\b(?:that\s+makes\s+me\s+(?:so\s+|really\s+|very\s+|feel\s+)?(?:sad|hurt|down)|i\s+feel\s+(?:so\s+|really\s+|very\s+)?(?:sad|hurt|down)|i'?m\s+(?:so\s+|really\s+)?sad|that\s+hurts|so\s+disappointed|sogama\s+irukk)\b|சோகமா\s*இரு|மனசு\s*கஷ்டமா|வருத்தமா\s*இரு|ஏமாற்றமா\s*இரு)", re.I), "sad", 0.86, 5.2),
    # Apologetic / empathetic sorry reply -> gentle worried/apologetic expression!
    (re.compile(r"(?:\b(?:i'?m\s+(?:so\s+|really\s+)?sorry|sorry\s+to\s+hear|sorry\s+boss|apologize|my\s+apologies|forgive\s+me|that\s+sounds\s+tough|i'?m\s+here\s+for\s+you|sending\s+a\s+hug|mannichikkonga)\b|கவலைப்படாதீங்க|மன்னிச்சுக்கோங்க|மன்னிச்சிடுங்க|சாரி\s*பாஸ்)", re.I), "worried", 0.84, 5.0),
    # Laughing spoken reply -> open-eye laughing!
    (re.compile(r"(?:\b(?:haha+|hehe+|funny|joke|punchline)\b|😂|🤣|சிரிப்பு|ஹாஹா)", re.I), "laughing_open", 0.85, 4.8),
    # Sweet blushing / warm thank-you compliment reply -> bright blushing smile!
    (re.compile(r"(?:\b(?:aww+|blush|flatter|you'?re\s+making\s+me\s+(?:shy|blush)|thank\s+you(?:\s+so\s+much)?|so\s+sweet\s+of\s+you|you'?re\s+too\s+kind|romba\s+nandri|vekkama\s+irukku)\b|ரொம்ப\s*நன்றி|ஐயோ|வெக்கமா\s*இருக்கு|வெட்கமா\s*இருக்கு)", re.I), "blushing", 0.88, 5.2),
    # Sleepy / drowsy spoken reply -> sleepy face!
    (re.compile(r"(?:\b(?:so\s+sleepy|feeling\s+sleepy|getting\s+sleepy|good\s+night|sweet\s+dreams|rest\s+well|yawn|thookkam\s+varudhu)\b|தூக்கம்\s*வருது|தூங்குறேன்|குட்\s*நைட்)", re.I), "sleepy", 0.84, 4.8),
    # Surprised spoken reply -> surprised wide-eyed expression!
    (re.compile(r"(?:\b(?:whoa+|no\s+way!?|really\?!|what\s+a\s+surprise)\b|ஆச்சரியமா|அடடே)", re.I), "surprised", 0.84, 4.4),
    # Excited / enthusiastic spoken reply -> excited starry eyes!
    (re.compile(r"(?:\b(?:exciting|amazing|awesome|fantastic|congratulations|woohoo|yay+)\b|வாவ்|அருமை|சூப்பர்|உற்சாகமா)", re.I), "excited", 0.85, 4.6),
    # Completed task -> proud smile!
    (re.compile(r"(?:\b(?:done|completed|sent|opened|ready|all\s+set|finished)\b|முடிந்தது|அனுப்பப்பட்டது|தயார்)", re.I), "proud", 0.76, 3.8),
    # Warm happy greeting -> happy smile!
    (re.compile(r"(?:\b(?:good\s+morning|hello|hi\s+|vanakkam|welcome\s+back|glad\s+to\s+help|happy\s+to\s+help)\b|வணக்கம்|சந்தோஷமா)", re.I), "happy", 0.78, 4.2),
    # Thinking -> thinking gaze!
    (re.compile(r"(?:\b(?:let\s+me\s+think|analyzing|calculating|checking|hmm)\b|யோசிக்கிறேன்|பார்க்கிறேன்)", re.I), "thinking", 0.76, 3.8),
)


_EMOTION_EYE_EFFECT: dict[str, str] = {
    "neutral": "natural",
    "listening": "natural",
    "speaking": "natural",
    "happy": "sparkle",
    "smiling": "sparkle",
    "very_happy": "sparkle",
    "cheerful": "sparkle",
    "cute_smile": "sparkle",
    "excited": "star",
    "love": "heart",
    "in_love": "heart",
    "affectionate": "heart",
    "blushing": "sparkle",
    "shy": "soft_pink",
    "embarrassed": "closed",
    "surprised": "wide_bright",
    "shocked": "wide_bright",
    "curious": "bright",
    "thinking": "gaze_up",
    "confused": "narrowed",
    "sad": "watery",
    "disappointed": "soft",
    "worried": "soft",
    "nervous": "wide_soft",
    "crying": "tears",
    "deep_crying": "tears",
    "angry": "narrowed",
    "playfully_annoyed": "narrowed",
    "frustrated": "narrowed",
    "pouting": "narrowed",
    "laughing": "closed_happy",
    "laughing_open": "sparkle",
    "sleepy": "drowsy",
    "sleeping": "closed_sleep",
    "awake_yawning": "drowsy",
    "relaxed": "closed_calm",
    "relieved": "closed_calm",
    "proud": "closed_happy",
    "determined": "focused",
}

_EMOTION_SPEECH_STYLE: dict[str, str] = {
    "happy": "cheerful",
    "smiling": "warm_sweet",
    "very_happy": "cheerful",
    "cheerful": "cheerful",
    "cute_smile": "warm_sweet",
    "excited": "excited",
    "laughing": "playful_laugh",
    "laughing_open": "playful_laugh",
    "blushing": "warm_sweet",
    "shy": "shy_sweet",
    "embarrassed": "shy_sweet",
    "love": "warm_sweet",
    "in_love": "warm_sweet",
    "affectionate": "warm_sweet",
    "playfully_annoyed": "playful_offended",
    "pouting": "playful_offended",
    "angry": "angry_cute",
    "frustrated": "angry_cute",
    "disappointed": "gentle_sad",
    "sad": "gentle_sad",
    "crying": "gentle_sad",
    "deep_crying": "gentle_sad",
    "worried": "apologetic",
    "nervous": "apologetic",
    "surprised": "surprised",
    "shocked": "surprised",
    "curious": "curious",
    "confused": "curious",
    "thinking": "thoughtful",
    "sleepy": "sleepy",
    "sleeping": "sleepy",
    "awake_yawning": "sleepy",
    "relaxed": "calm",
    "relieved": "warm_sweet",
    "neutral": "normal",
    "listening": "normal",
    "speaking": "normal",
}


@dataclass
class EmotionPlan:
    """Structured output produced by the centralized Emotion Engine for the renderer & voice sync."""
    emotion: str
    intensity: float
    facial_expression: str
    animation: Optional[str]
    eye_effect: str
    speech_style: str
    priority: int = 1
    hold_s: float = 4.8
    confidence: float = 0.88
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "emotion": self.emotion,
            "intensity": round(float(self.intensity), 2),
            "facial_expression": self.facial_expression,
            "animation": self.animation,
            "eye_effect": self.eye_effect,
            "speech_style": self.speech_style,
            "priority": int(self.priority),
            "hold_s": round(float(self.hold_s), 2),
            "confidence": round(float(self.confidence), 2),
            "reason": self.reason,
        }


def build_emotion_plan(
    emotion: str,
    *,
    intensity: float = 0.90,
    animation: Optional[str] = None,
    priority: int = 1,
    hold_s: float = 4.8,
    confidence: float = 0.90,
    reason: str = "",
) -> EmotionPlan:
    resolved = resolve_expression_name(emotion) or "neutral"
    return EmotionPlan(
        emotion=resolved,
        intensity=_clamp(float(intensity), 0.1, 1.0),
        facial_expression=resolved,
        animation=animation,
        eye_effect=_EMOTION_EYE_EFFECT.get(resolved, "natural"),
        speech_style=_EMOTION_SPEECH_STYLE.get(resolved, "normal"),
        priority=int(priority),
        hold_s=float(hold_s),
        confidence=_clamp(float(confidence), 0.0, 1.0),
        reason=reason,
    )


@dataclass
class EmotionAssessment:
    emotion: str
    intensity: float = 0.85
    confidence: float = 0.85
    hold_s: float = 4.8
    category: str = "neutral"
    suggested_action: Optional[str] = None
    reason: str = ""
    eye_effect: str = "natural"
    speech_style: str = "normal"

    def to_plan(self, priority: int = 1) -> EmotionPlan:
        return build_emotion_plan(
            self.emotion,
            intensity=self.intensity,
            animation=self.suggested_action,
            priority=priority,
            hold_s=self.hold_s,
            confidence=self.confidence,
            reason=self.reason,
        )


class EmotionManager:
    """Context-aware emotion classifier with intensity, confidence, cooldowns,
    gradual progression ladders, and organic mood recovery."""

    def __init__(self) -> None:
        self.mood_valence: float = 0.15       # -1.0 (distressed) .. +1.0 (delighted)
        self.negative_streak: int = 0
        self.compliment_streak: int = 0
        self.excitement_streak: int = 0
        self.last_emotion: str = "neutral"
        self.last_intensity: float = 0.50
        self.last_confidence: float = 1.0
        self._last_interaction_ts: float = time.monotonic()
        self._last_switch_ts: float = 0.0
        self._last_user_norm: str = ""
        self._last_user_ts: float = 0.0
        self._last_user_result: Optional[EmotionAssessment] = None
        self.cooldown_s: float = 0.50
        self.decay_half_life_s: float = 65.0

    def reset_mood(self) -> None:
        self.mood_valence = 0.15
        self.negative_streak = 0
        self.compliment_streak = 0
        self.excitement_streak = 0
        self.last_emotion = "neutral"
        self.last_intensity = 0.50
        self.last_confidence = 1.0

    def _apply_time_decay(self, now: float) -> None:
        elapsed = max(0.0, now - self._last_interaction_ts)
        if elapsed > 8.0:
            factor = 0.5 ** (elapsed / max(15.0, self.decay_half_life_s))
            self.mood_valence = 0.15 + (self.mood_valence - 0.15) * factor
            if elapsed > self.decay_half_life_s * 1.4:
                self.negative_streak = max(0, self.negative_streak - 1)
                self.compliment_streak = max(0, self.compliment_streak - 1)
                self.excitement_streak = max(0, self.excitement_streak - 1)

    def _is_same_streaming_turn(self, norm: str, now: float) -> bool:
        """Prevent partial-transcript streaming from advancing progression streaks multiple times per sentence."""
        if not self._last_user_norm or (now - self._last_user_ts) > 2.8:
            return False
        return (
            norm == self._last_user_norm
            or norm.startswith(self._last_user_norm)
            or self._last_user_norm.startswith(norm)
        )

    def classify(
        self,
        text: str,
        role: str = "user",
        *,
        now: Optional[float] = None,
        allow_same_turn_repeat: bool = False,
    ) -> Optional[EmotionAssessment]:
        s = (text or "").strip()
        if not s:
            return None
        ts = time.monotonic() if now is None else float(now)
        self._apply_time_decay(ts)

        norm = re.sub(r"\s+", " ", s.lower()).strip()

        if role == "user":
            if not allow_same_turn_repeat and self._is_same_streaming_turn(norm, ts):
                self._last_user_norm = norm
                return self._last_user_result

            # 1. Apology / reassurance ("I'm sorry, don't cry!", "cheer up") -> natural mood recovery!
            #    Checked BEFORE negated-keyword guard so "don't cry" comforts NIMO instead of being ignored.
            if _RECOVERY_RE.search(s):
                was_upset = self.negative_streak > 0 or self.last_emotion in ("disappointed", "sad", "crying", "deep_crying", "angry", "playfully_annoyed", "pouting")
                self.negative_streak = 0
                self.mood_valence = _clamp(self.mood_valence + 0.45, -1.0, 1.0)
                emo = "relieved" if was_upset else "cute_smile"
                res = EmotionAssessment(emo, 0.82, 0.88, 5.0, "positive", None, "mood_recovery")
                self._remember_user(norm, ts, res)
                return res

            # 2. Non-emotional / factual / dictionary / media-search / negated guard
            if _NON_EMOTIONAL_CONTEXT_RE.search(s):
                res = (
                    EmotionAssessment("curious", 0.65, 0.72, 3.8, "curious", None, "factual_question")
                    if ("?" in s or re.match(r"^\s*(?:what|why|how|define|meaning)\b", s, re.I))
                    else None
                )
                self._remember_user(norm, ts, res)
                return res

            # 3. Playful teasing / joking guard (NEVER cry/anger on friendly teasing!)
            has_joke = bool(_PLAYFUL_JOKE_GUARD_RE.search(s))
            if has_joke:
                self.negative_streak = max(0, self.negative_streak - 1)
                self.mood_valence = _clamp(self.mood_valence + 0.20, -1.0, 1.0)
                emo = "playful" if (_HOSTILE_INSULT_RE.search(s) or _CRITICISM_RE.search(s)) else "laughing"
                act = "laugh" if emo == "laughing" else None
                res = EmotionAssessment(emo, 0.84, 0.88, 4.8, "positive", act, "playful_joke_guard")
                self._remember_user(norm, ts, res)
                return res

            # 4a. Deep affection / lovely compliment ("I love you") -> heart eyes + glowing hearts!
            if _LOVE_COMPLIMENT_RE.search(s):
                self.negative_streak = 0
                self.compliment_streak = min(5, self.compliment_streak + 2)
                self.mood_valence = _clamp(self.mood_valence + 0.45, -1.0, 1.0)
                res = EmotionAssessment("love", 1.00, 0.96, 6.2, "compliment", "smile", "love_compliment")
                self._remember_user(norm, ts, res)
                return res

            # 4. Cute compliments -> Neutral -> Blushing -> Shy/Blushing -> Love (Heart eyes!)
            if _COMPLIMENT_CUTE_RE.search(s):
                self.negative_streak = 0
                self.compliment_streak = min(5, self.compliment_streak + 1)
                self.mood_valence = _clamp(self.mood_valence + 0.35, -1.0, 1.0)
                if self.compliment_streak == 1:
                    emo, inten, act = "blushing", 0.92, "blush"
                elif self.compliment_streak == 2:
                    emo, inten, act = "shy", 1.00, "blush"
                else:
                    emo, inten, act = "love", 1.00, "tilt_head"
                res = EmotionAssessment(emo, inten, 0.93, 5.8, "compliment", act, f"compliment_step_{self.compliment_streak}")
                self._remember_user(norm, ts, res)
                return res

            # 4b. Gift / special surprise for NIMO -> very excited starry galaxy eyes + big smile + bounce!
            if _GIFT_SURPRISE_RE.search(s):
                self.negative_streak = 0
                self.excitement_streak = min(5, self.excitement_streak + 2)
                self.mood_valence = _clamp(self.mood_valence + 0.45, -1.0, 1.0)
                res = EmotionAssessment("excited", 1.00, 0.96, 6.2, "excitement", "bounce", "gift_surprise")
                self._remember_user(norm, ts, res)
                return res

            # 5. Work / admiration praise ("You are amazing!", "You did an amazing job!") -> Excited + sparkling eyes + small happy bounce!
            if _PRAISE_WORK_RE.search(s):
                self.negative_streak = 0
                self.compliment_streak = min(5, self.compliment_streak + 1)
                self.excitement_streak = min(5, self.excitement_streak + 1)
                self.mood_valence = _clamp(self.mood_valence + 0.36, -1.0, 1.0)
                res = EmotionAssessment("excited", 0.96, 0.94, 5.6, "positive", "bounce", "work_praise_excited")
                self._remember_user(norm, ts, res)
                return res

            # 6. Good news & excitement ("That's wonderful!") -> Excited with starry eye highlights!
            if _GOOD_NEWS_EXCITED_RE.search(s):
                self.negative_streak = 0
                self.excitement_streak = min(5, self.excitement_streak + 1)
                self.mood_valence = _clamp(self.mood_valence + 0.30, -1.0, 1.0)
                emo = "excited"
                act = "bounce" if "good news" in norm or "great news" in norm or self.excitement_streak >= 2 else None
                res = EmotionAssessment(emo, min(1.0, 0.88 + 0.06 * self.excitement_streak), 0.91, 5.4, "excitement", act, f"excitement_step_{self.excitement_streak}")
                self._remember_user(norm, ts, res)
                return res

            # 7. Playful teasing / name-calling ("You are a fool!", "முட்டாள்", etc.):
            #    Gradual companion progression:
            #    1st -> playfully_annoyed (cute puffed cheeks + narrowed eyes + playful pout — NEVER instant crying!)
            #    2nd -> sad (Stage A watery glossy eyes with crystal rim beads)
            #    3rd -> crying (Stage B transparent 3D crystal tears)
            #    4th+ -> deep_crying
            if _TEASE_MOCK_RE.search(s):
                self.compliment_streak = 0
                self.excitement_streak = 0
                self.negative_streak = min(6, self.negative_streak + 1)
                self.mood_valence = _clamp(self.mood_valence - 0.30, -1.0, 1.0)
                if self.negative_streak == 1:
                    res = EmotionAssessment("playfully_annoyed", 0.88, 0.92, 5.8, "teasing", "pout", "teasing_step_1_playfully_annoyed")
                elif self.negative_streak == 2:
                    res = EmotionAssessment("sad", 0.88, 0.90, 6.2, "teasing", "sad", "teasing_step_2_sad")
                elif self.negative_streak == 3:
                    res = EmotionAssessment("crying", 0.94, 0.93, 7.6, "teasing", "cry", "teasing_step_3_crying")
                else:
                    res = EmotionAssessment("deep_crying", 1.00, 0.95, 9.0, "teasing", "deep_cry", "teasing_step_4_deep_crying")
                self._remember_user(norm, ts, res)
                return res

            # 8. Criticism / dismissal ("You are so useless.", "I don't like what you did"):
            #    1st -> disappointed (lowered eyebrows + sad mouth)
            #    2nd -> sad (Stage A watery crystal rim beads)
            #    3rd -> crying (Stage B 3D crystal tears)
            #    4th+ -> deep_crying
            if _CRITICISM_RE.search(s):
                self.compliment_streak = 0
                self.excitement_streak = 0
                self.negative_streak = min(6, self.negative_streak + 1)
                self.mood_valence = _clamp(self.mood_valence - 0.28, -1.0, 1.0)
                if self.negative_streak == 1:
                    res = EmotionAssessment("disappointed", 0.84, 0.90, 5.6, "negative", None, "criticism_step_1_disappointed")
                elif self.negative_streak == 2:
                    res = EmotionAssessment("sad", 0.88, 0.90, 6.2, "negative", "sad", "criticism_step_2_sad")
                elif self.negative_streak == 3:
                    res = EmotionAssessment("crying", 0.94, 0.92, 7.6, "negative", "cry", "criticism_step_3_crying")
                else:
                    res = EmotionAssessment("deep_crying", 1.00, 0.95, 9.0, "negative", "deep_cry", "criticism_step_4_deep_crying")
                self._remember_user(norm, ts, res)
                return res

            # 9. General user conversational rules
            for pat, emo, conf, hold, cat in _USER_GENERAL_RULES:
                if pat.search(s):
                    if cat == "positive":
                        self.negative_streak = max(0, self.negative_streak - 1)
                        self.mood_valence = _clamp(self.mood_valence + 0.18, -1.0, 1.0)
                    res = EmotionAssessment(emo, 0.84, conf, hold, cat, None, "user_rule")
                    self._remember_user(norm, ts, res)
                    return res

            if s.endswith("?"):
                res = EmotionAssessment("curious", 0.72, 0.72, 3.8, "curious", None, "question_mark")
                self._remember_user(norm, ts, res)
                return res

            self._remember_user(norm, ts, None)
            return None

        # Assistant speech rules (synchronize spoken response with facial expression without
        # clobbering freshly triggered user crying/teasing/blushing states with generic 'happy/proud'!)
        if (ts - self._last_switch_ts) < self.cooldown_s:
            return None
        for pat, emo, conf, hold in _ASSISTANT_EMOTION_RULES:
            if pat.search(s):
                if (
                    self.last_emotion in ("crying", "deep_crying", "sad", "disappointed", "playfully_annoyed", "angry", "pouting", "blushing", "love")
                    and emo in ("happy", "proud")
                ):
                    return None
                return EmotionAssessment(
                    emo,
                    0.86,
                    conf,
                    hold,
                    "assistant",
                    None,
                    "assistant_speech_sync",
                    eye_effect=_EMOTION_EYE_EFFECT.get(emo, "natural"),
                    speech_style=_EMOTION_SPEECH_STYLE.get(emo, "normal"),
                )
        return None

    def classify_plan(
        self,
        text: str,
        role: str = "user",
        *,
        now: Optional[float] = None,
        allow_same_turn_repeat: bool = False,
    ) -> Optional[EmotionPlan]:
        """Centralized EmotionEngine entry returning a structured EmotionPlan."""
        if role == "user":
            cmd = parse_character_animation_command_full(text)
            if cmd is not None:
                emo = str(cmd.get("emotion") or "neutral")
                act = str(cmd.get("action") or "react")
                return build_emotion_plan(
                    emo,
                    intensity=1.0,
                    animation=None if act in ("react", "stop") else act,
                    priority=2,
                    hold_s=float(cmd.get("duration") or 5.0),
                    confidence=1.0,
                    reason="explicit_user_command",
                )
        assessment = self.classify(text, role=role, now=now, allow_same_turn_repeat=allow_same_turn_repeat)
        if assessment is None:
            return None
        return assessment.to_plan(priority=1)

    def _remember_user(self, norm: str, ts: float, res: Optional[EmotionAssessment]) -> None:
        self._last_user_norm = norm
        self._last_user_ts = ts
        self._last_user_result = res
        self._last_interaction_ts = ts
        if res is not None:
            res.eye_effect = _EMOTION_EYE_EFFECT.get(res.emotion, "natural")
            res.speech_style = _EMOTION_SPEECH_STYLE.get(res.emotion, "normal")
            self.last_emotion = res.emotion
            self.last_intensity = res.intensity
            self.last_confidence = res.confidence
            self._last_switch_ts = ts


# Backward-compatible helper
def detect_emotion_from_text(text: str, role: str = "user") -> tuple[Optional[str], float]:
    """Stateless compatibility helper returning `(emotion_name, hold_seconds)`."""
    cmd = parse_character_animation_command(text) if role == "user" else None
    if cmd is not None and cmd[1]:
        return cmd[1], max(3.5, cmd[2])
    mgr = EmotionManager()
    res = mgr.classify(text, role=role)
    if res is not None:
        return res.emotion, res.hold_s
    return None, 0.0


# ── TEAR EFFECT CONTROLLER (Cheek-Geometry-Attached 3D Crystal Tears!) ────────

class TearEffectController:
    """Physically grounded 3D anime teardrop controller attached to the real Head_Mesh cheek surface."""

    MAX_DROPS: int = 18

    def __init__(self, surface_z_fn: Optional[Callable[[float, float], float]] = None) -> None:
        self._surface_z_fn: Callable[[float, float], float] = surface_z_fn or _default_cheek_surface_z
        self.tear_drops: list[TearDrop] = []
        self._spawn_l: float = 0.10
        self._spawn_r: float = 0.24
        self._rng = random.Random(2026)

    def set_surface_sampler(self, fn: Callable[[float, float], float]) -> None:
        self._surface_z_fn = fn

    def seed_fresh_crying(self) -> None:
        self._spawn_l = 0.04
        self._spawn_r = 0.14
        # Release any Stage-A rim-held beads smoothly into full crying stream & seed immediate crystal drops!
        for dr in self.tear_drops:
            if dr.stage == "hold_rim":
                dr.stage = "cheek"
                dr.vy = -0.11
                dr.target_size = max(dr.target_size, 0.058)
        if len(self.tear_drops) < 4:
            self.spawn_drop(+1.0, intense=False, outer_bias=True)
            self.spawn_drop(-1.0, intense=False, outer_bias=True)

    def clear(self) -> None:
        self.tear_drops.clear()

    def _cheek_z(self, abs_x: float, y: float, size: float) -> tuple[float, float]:
        surf_z = float(self._surface_z_fn(abs(abs_x), y))
        # Embed slightly into cheek meniscus so zero air gap is visible from any viewing angle!
        z = surf_z + size * 0.42
        return z, z - surf_z

    def _ensure_sad_rim_tears(self) -> None:
        """Stage A (Sad / Holding Back Tears): gather delicate crystal tear beads along both lower eyelids."""
        existing = [d for d in self.tear_drops if d.stage == "hold_rim"]
        if len(existing) >= 4:
            return
        eye_cx = 0.668 - 0.016
        eye_cy = -0.354 + 0.028
        eye_r = 0.232 * 0.865
        specs = (
            (+1.0, eye_cx + 0.125, 0.046, -14.0),
            (-1.0, eye_cx + 0.125, 0.046,  14.0),
            (+1.0, eye_cx - 0.025, 0.032,  -4.0),
            (-1.0, eye_cx - 0.025, 0.032,   4.0),
        )
        for side, anchor, sz, tdeg in specs:
            if any(d.stage == "hold_rim" and d.side == side and abs(d.anchor_x - anchor) < 0.04 for d in self.tear_drops):
                continue
            if len(self.tear_drops) >= self.MAX_DROPS:
                break
            dx = anchor - eye_cx
            rim_y = eye_cy - math.sqrt(max(0.008, eye_r * eye_r - dx * dx)) - 0.006
            z, gap = self._cheek_z(anchor, rim_y, sz)
            self.tear_drops.append(TearDrop(
                side=side,
                x=side * anchor,
                y=rim_y,
                z=z + 0.012,
                vy=0.0,
                vx=0.0,
                size=0.014,
                target_size=sz,
                stretch_y=0.92,
                alpha=0.10,
                stage="hold_rim",
                age=0.0,
                pool_dur=0.65,
                anchor_x=anchor,
                is_trail=False,
                trail_timer=99.0,
                surface_gap=gap,
                tilt_deg=tdeg,
            ))

    def spawn_drop(self, side: float, intense: bool = False, outer_bias: bool = False) -> None:
        if len(self.tear_drops) >= self.MAX_DROPS:
            return
        # Compact 0.865x anime eye lower-eyelid rim coordinates (natural formation at lower outer corners & rim!)
        eye_cx = 0.668 - 0.016
        eye_cy = -0.354 + 0.028
        eye_r = 0.232 * 0.865
        if outer_bias or self._rng.random() < 0.68:
            # Outer lower corner crystal tear stream + occasional airborne detached crystal droplet!
            anchor = self._rng.uniform(eye_cx + 0.045, eye_cx + 0.165)
            detach_air = (self._rng.random() < (0.48 if intense else 0.36))
        else:
            anchor = self._rng.uniform(eye_cx - 0.080, eye_cx + 0.055)
            detach_air = False
        dx = max(-eye_r * 0.92, min(eye_r * 0.92, anchor - eye_cx))
        rim_y = eye_cy - math.sqrt(max(0.006, eye_r * eye_r - dx * dx)) - 0.008
        if detach_air:
            tgt_sz = self._rng.uniform(0.048, 0.072) if intense else self._rng.uniform(0.042, 0.062)
            vx0 = side * self._rng.uniform(0.32, 0.56)
        else:
            tgt_sz = self._rng.uniform(0.072, 0.100) if intense else self._rng.uniform(0.064, 0.088)
            vx0 = side * self._rng.uniform(0.024, 0.068)
        pool_d = self._rng.uniform(0.20, 0.38) if intense else self._rng.uniform(0.28, 0.52)
        z, gap = self._cheek_z(anchor, rim_y, 0.018)
        self.tear_drops.append(TearDrop(
            side=side,
            x=side * anchor,
            y=rim_y,
            z=z + 0.010,
            vy=0.0,
            vx=vx0,
            size=0.018,
            target_size=tgt_sz,
            stretch_y=1.06,
            alpha=0.18,
            stage="pool",
            age=0.0,
            pool_dur=pool_d,
            anchor_x=anchor,
            is_trail=detach_air,  # tag airborne-detaching corner drops cleanly
            trail_timer=0.16,
            surface_gap=gap,
            tilt_deg=-side * (16.0 if detach_air else 6.0),
        ))

    def _spawn_trail_bead(self, parent: TearDrop) -> None:
        if len(self.tear_drops) >= self.MAX_DROPS:
            return
        sz = max(0.012, parent.size * self._rng.uniform(0.36, 0.50))
        by = parent.y + parent.size * 1.1
        z, gap = self._cheek_z(abs(parent.x), by, sz)
        self.tear_drops.append(TearDrop(
            side=parent.side,
            x=parent.x + self._rng.uniform(-0.004, 0.004),
            y=by,
            z=z,
            vy=parent.vy * 0.35,
            vx=parent.vx * 0.4,
            size=sz,
            target_size=sz,
            stretch_y=1.18,
            alpha=0.74,
            stage="cheek",
            age=0.0,
            pool_dur=0.0,
            anchor_x=parent.anchor_x,
            is_trail=True,
            trail_timer=99.0,
            surface_gap=gap,
        ))

    def step(self, dt: float, t: float, tear_rate: float, active_emo: str) -> list[TearDrop]:
        intense = (active_emo == "deep_crying")
        is_sad_stage = (active_emo == "sad" and tear_rate <= 0.01)
        if is_sad_stage:
            self._ensure_sad_rim_tears()
        elif tear_rate > 0.01:
            self._spawn_l -= dt * tear_rate
            self._spawn_r -= dt * tear_rate
            if self._spawn_l <= 0.0:
                self.spawn_drop(+1.0, intense=intense)
                self._spawn_l = self._rng.uniform(0.42, 0.78)
            if self._spawn_r <= 0.0:
                self.spawn_drop(-1.0, intense=intense)
                self._spawn_r = self._rng.uniform(0.42, 0.78)

        alive: list[TearDrop] = []
        new_trails: list[TearDrop] = []
        for dr in self.tear_drops:
            dr.age += dt
            if dr.stage == "hold_rim":
                # Stage A — Sad / Holding Back Tears: gently shimmer & swell along lower eyelid without streaming down!
                if is_sad_stage:
                    u = _clamp(dr.age / max(0.20, dr.pool_dur), 0.0, 1.0)
                    shimmer_s = 1.0 + 0.06 * math.sin(t * 3.2 + dr.anchor_x * 9.0)
                    dr.size = (0.014 + (dr.target_size - 0.014) * (u ** 0.7)) * shimmer_s
                    dr.alpha = _clamp(0.18 + 0.74 * u, 0.0, 0.92)
                    dr.z, dr.surface_gap = self._cheek_z(abs(dr.x), dr.y, dr.size)
                    dr.z += 0.010
                elif tear_rate > 0.01:
                    # Smooth promotion from Stage A (holding back) -> Stage B (full crying)!
                    dr.stage = "cheek"
                    dr.vy = -0.10
                    dr.vx = dr.side * 0.03
                    dr.target_size = max(dr.target_size, 0.056)
                else:
                    dr.alpha -= dt * 2.2
                    if dr.alpha <= 0.02:
                        continue
            elif dr.stage == "pool":
                if tear_rate <= 0.01:
                    dr.alpha -= dt * 1.95
                    if dr.alpha <= 0.02:
                        continue
                else:
                    u = _clamp(dr.age / max(0.15, dr.pool_dur), 0.0, 1.0)
                    dr.size = 0.018 + (dr.target_size - 0.018) * (u ** 0.72)
                    dr.alpha = _clamp(0.22 + 0.74 * u, 0.0, 0.96)
                    dr.stretch_y = 1.02 + 0.18 * u
                    dr.x = dr.side * dr.anchor_x + 0.0022 * math.sin(t * 15.0 + dr.anchor_x * 10.0)
                    dr.z, dr.surface_gap = self._cheek_z(abs(dr.x), dr.y, dr.size)
                    dr.z += 0.008
                    if u >= 1.0:
                        if dr.is_trail:
                            # Outer corner crystal droplet detaches gently into a graceful arc!
                            dr.stage = "fall"
                            dr.vy = -0.18 if intense else -0.12
                        else:
                            dr.stage = "cheek"
                            dr.vy = -0.15 if intense else -0.10
            elif dr.stage == "cheek":
                accel = (-0.36 if intense else -0.24)
                dr.vy = max(-0.58, dr.vy + accel * dt)
                dr.y += dr.vy * dt
                dr.x += dr.vx * dt
                dr.z, dr.surface_gap = self._cheek_z(abs(dr.x), dr.y, dr.size)
                t_c = _clamp((-0.56 - dr.y) / 0.36, 0.0, 1.0)
                dr.stretch_y = 1.18 + 0.28 * t_c
                dr.tilt_deg = max(-24.0, min(24.0, math.degrees(math.atan2(dr.vx, max(0.12, -dr.vy)))))
                if tear_rate > 0.01:
                    dr.alpha = 0.95
                    dr.trail_timer -= dt
                    if dr.trail_timer <= 0.0 and len(self.tear_drops) + len(new_trails) < self.MAX_DROPS:
                        dr.trail_timer = 0.28 if intense else 0.44
                        if dr.y < -0.56 and dr.y > -0.84:
                            # Small glistening crystal moisture bead trailing behind main teardrop
                            sz = max(0.018, dr.size * 0.38)
                            by = dr.y + dr.size * 1.10
                            bz, bgap = self._cheek_z(abs(dr.x), by, sz)
                            new_trails.append(TearDrop(
                                side=dr.side, x=dr.x + self._rng.uniform(-0.008, 0.008), y=by, z=bz,
                                vy=dr.vy * 0.30, vx=dr.vx * 0.40,
                                size=sz, target_size=sz, stretch_y=1.18,
                                alpha=0.82, stage="cheek", age=0.0, pool_dur=0.0,
                                anchor_x=dr.anchor_x, is_trail=False, trail_timer=99.0,
                                surface_gap=bgap, tilt_deg=dr.tilt_deg * 0.7,
                            ))
                else:
                    dr.alpha = max(0.0, dr.alpha - dt * 1.65)
                if dr.y <= -0.915 or abs(dr.x) > 1.16:
                    dr.stage = "fall"
                    dr.vy = min(dr.vy, -0.34)
            else:
                # Natural gravity fall for detached airborne crystal droplets (both outer-corner arcs & lower-cheek drops!)
                dr.vy -= 1.55 * dt
                dr.vx *= max(0.0, 1.0 - dt * 1.2)
                dr.x += dr.vx * dt
                dr.y += dr.vy * dt
                dr.stretch_y = min(1.62, dr.stretch_y + dt * 0.65)
                dr.tilt_deg = max(-36.0, min(36.0, math.degrees(math.atan2(dr.vx, max(0.14, -dr.vy)))))
                fade_u = _clamp((-0.90 - dr.y) / 0.22, 0.0, 1.0)
                if tear_rate > 0.01:
                    dr.alpha = _clamp(0.94 * (1.0 - fade_u), 0.0, 0.95)
                else:
                    dr.alpha = max(0.0, min(dr.alpha - dt * 1.90, 0.94 * (1.0 - fade_u)))
                if dr.y <= -1.12 or dr.alpha <= 0.02:
                    continue

            if dr.alpha > 0.02:
                alive.append(dr)

        if new_trails:
            room = max(0, self.MAX_DROPS - len(alive))
            alive.extend(new_trails[:room])
        self.tear_drops = alive
        return self.tear_drops


# ── FULL-BODY PROCEDURAL ANIMATION CONTROLLER ─────────────────────────────────

@dataclass
class BodyTransform:
    scale_x: float = 1.0
    scale_y: float = 1.0
    scale_z: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0
    offset_z: float = 0.0
    yaw: float = 0.0
    pitch: float = 0.0
    roll: float = 0.0


class BodyAnimationController:
    """Procedural full-body squash-and-stretch, bounce (exact repetitions & speed), stretch,
    float, wave (bodyless wink-wiggle), nod, shake, tilt, dance, cheer, pout, wake_up,
    laugh-shake, angry-stomp, and recoil controller with smooth return to idle."""

    def __init__(self) -> None:
        self.active_action: Optional[str] = None
        self.elapsed: float = 0.0
        self.duration: float = 0.0
        self.repetitions: int = 1
        self.speed: float = 1.0
        self.completed_cycles: int = 0
        self.continuous: bool = False
        self.priority: int = 0          # 0=idle/auto, 1=emotion-linked, 2=direct user command
        self._cur = BodyTransform()

    @property
    def is_active(self) -> bool:
        return self.active_action is not None

    def trigger(
        self,
        action: str,
        *,
        duration: Optional[float] = None,
        repetitions: int = 1,
        speed: float = 1.0,
        priority: int = 2,
    ) -> bool:
        act = re.sub(r"[\s\-]+", "_", (action or "").strip().lower())
        if act == "stop":
            self.stop()
            return True
        if act not in ALL_BODY_ANIMATIONS:
            return False
        if self.active_action is not None and priority < self.priority:
            return False

        reps = max(1, min(10, int(repetitions or 1)))
        spd = max(0.45, min(2.5, float(speed or 1.0)))

        # Per-cycle durations for repeatable cube actions so N repetitions execute EXACTLY N clean cycles!
        cycle_durs = {
            "bounce": 0.92,
            "squeeze": 1.80,
            "stretch": 1.85,
            "wave": 1.60,
            "nod": 0.90,
            "shake_head": 1.05,
            "cheer": 1.65,
        }
        default_durs = {
            "squeeze": 1.85, "bounce": 0.92, "stretch": 1.90, "float": 14.0,
            "laugh": 4.8, "cry": 7.5, "deep_cry": 9.0,
            "smile": 4.5, "angry": 7.2, "sad": 5.5, "blush": 5.4, "pout": 7.0,
            "surprised": 3.4, "think": 5.0, "sleep": 26.0, "wake_up": 3.8, "wake_up_quick": 1.45, "relax": 6.0,
            "wave": 2.20, "nod": 1.45, "shake_head": 1.55,
            "tilt_left": 3.20, "tilt_right": 3.20,
            "tilt_head": 2.60, "dance": 4.60, "cheer": 2.80, "react": 2.5,
        }
        if act in cycle_durs and (reps > 1 or duration is None or act == "bounce"):
            # Exact N full cycles scaled by speed (ignoring single-cycle default dur when reps > 1!)
            eff_dur = (cycle_durs[act] * reps) / spd
        else:
            base_dur = float(duration if duration is not None else default_durs.get(act, 2.5))
            eff_dur = max(0.55, (base_dur * reps if reps > 1 and act == "dance" else base_dur) / spd)

        self.active_action = act
        self.elapsed = 0.0
        self.duration = max(0.55, eff_dur)
        self.repetitions = reps
        self.speed = spd
        self.completed_cycles = 0
        self.continuous = act in ("float", "sleep")
        self.priority = priority
        return True

    def stop(self) -> None:
        self.active_action = None
        self.elapsed = 0.0
        self.duration = 0.0
        self.repetitions = 1
        self.speed = 1.0
        self.completed_cycles = 0
        self.continuous = False
        self.priority = 0

    def step(self, dt: float) -> tuple[BodyTransform, dict[str, float], dict[str, float]]:
        """Advance active body animation; returns (BodyTransform, extra_keys, stage_scales)."""
        tgt = BodyTransform()
        extra_keys: dict[str, float] = {}
        stage_scales: dict[str, float] = {}

        if self.active_action is not None:
            self.elapsed += dt
            act = self.active_action
            t = self.elapsed
            ts = t * self.speed
            dur = max(0.5, self.duration)
            u = _clamp(t / dur, 0.0, 1.0)
            reps = max(1, self.repetitions)
            cyc_pos = u * reps
            self.completed_cycles = min(reps, int(cyc_pos))
            cu = min(0.9999, cyc_pos - math.floor(cyc_pos)) if u < 1.0 else 1.0

            if act == "squeeze":
                # C1-continuous, butter-smooth marshmallow squash-and-stretch (ZERO jumps, ZERO eye/mouth stacking!):
                # 1. Gentle anticipation (0..0.12) -> 2. Smooth vertical squish & fuller cheeks (0.12..0.38)
                # -> 3. Adorable squished hold w/ soft jiggle (0.38..0.62) -> 4. Silky elastic expand back (0.62..1.00)
                if cu < 0.12:
                    k = _smoothstep(0.0, 0.12, cu)
                    tgt.scale_y = 1.0 + 0.035 * k
                    tgt.scale_x = 1.0 - 0.020 * k
                    tgt.scale_z = 1.0 - 0.015 * k
                    sq_k = 0.0
                elif cu < 0.62:
                    sq_k = _smoothstep(0.12, 0.36, cu)
                    jiggle = 0.014 * math.sin((cu - 0.36) * 24.0) * _smoothstep(0.32, 0.42, cu) * (1.0 - _smoothstep(0.54, 0.62, cu))
                    tgt.scale_y = 1.035 - 0.255 * sq_k + jiggle   # smooth squish to 0.78 (cute, zero eye distortion!)
                    tgt.scale_x = 0.980 + 0.170 * sq_k - jiggle * 0.65  # gentle mochi widen to 1.15
                    tgt.scale_z = 0.985 + 0.135 * sq_k
                    tgt.pitch = 0.042 * sq_k
                    tgt.roll = 0.048 * math.sin((cu - 0.12) * math.pi * 2.0) * sq_k
                else:
                    # Continuous elastic return starting smoothly from exact held squish (0.78, 1.15, 1.12)!
                    r = (cu - 0.62) / 0.38
                    # Damped cosine starts at 1.0 when r=0 (exact continuity!) and settles smoothly to 0.0 with gentle rebound!
                    spring = math.exp(-4.2 * r) * math.cos(r * math.pi * 1.85)
                    sq_k = max(0.0, 1.0 - _smoothstep(0.0, 0.42, r))
                    tgt.scale_y = 1.0 - 0.220 * spring
                    tgt.scale_x = 1.0 + 0.150 * spring
                    tgt.scale_z = 1.0 + 0.120 * spring
                    tgt.pitch = 0.042 * sq_k

                if sq_k > 0.005:
                    # Unstacked cute facial squeeze: fuller mochi cheeks + soft happy-closed eye squeeze + squished pout!
                    stage_scales["Mouth_Smile"] = 1.0 - sq_k
                    stage_scales["Mouth_Big_Smile"] = 1.0 - sq_k
                    extra_keys["Cheek_Puff_Both"] = 0.88 * sq_k
                    extra_keys["Eye_Happy_Closed"] = 0.62 * sq_k
                    extra_keys["Mouth_Pout"] = 0.86 * sq_k

            elif act == "bounce":
                # Exact N-cycle cartoon bounce: each cycle has 1 crisp crouch -> parabolic jump peak -> landing squash!
                if cu < 0.20:
                    k = _smoothstep(0.0, 0.20, cu)
                    tgt.scale_y = 1.0 - 0.18 * k
                    tgt.scale_x = 1.0 + 0.14 * k
                    tgt.scale_z = 1.0 + 0.10 * k
                    tgt.pitch = 0.055 * k
                elif cu < 0.76:
                    v = (cu - 0.20) / 0.56  # single clean parabolic flight arc (peak at v=0.5, framed cleanly inside viewport!)
                    arc = 4.0 * v * (1.0 - v)
                    vel = 1.0 - 2.0 * v
                    tgt.offset_y = 0.28 * arc
                    stretch = 0.14 * abs(vel) * (1.0 - 0.30 * arc) + 0.05 * arc
                    tgt.scale_y = 1.0 + stretch
                    tgt.scale_x = 1.0 - stretch * 0.62
                    tgt.scale_z = 1.0 - stretch * 0.48
                    tgt.pitch = -0.065 * arc
                    sgn = 1.0 if (self.completed_cycles % 2 == 0) else -1.0
                    tgt.roll = sgn * 0.065 * math.sin(v * math.pi)
                    extra_keys["Eye_Happy_Closed"] = 0.62 * arc
                    extra_keys["Mouth_Big_Smile"] = 0.96
                else:
                    v = (cu - 0.76) / 0.24
                    sq = math.sin(v * math.pi)
                    tgt.scale_y = 1.0 - 0.20 * sq
                    tgt.scale_x = 1.0 + 0.16 * sq
                    tgt.scale_z = 1.0 + 0.11 * sq
                    tgt.pitch = 0.06 * sq

            elif act == "stretch":
                # Elongate vertically -> hold cute tall stretch -> smooth elastic return to cube proportions!
                if cu < 0.14:
                    k = _smoothstep(0.0, 0.14, cu)
                    tgt.scale_y = 1.0 - 0.10 * k
                    tgt.scale_x = 1.0 + 0.08 * k
                    tgt.scale_z = 1.0 + 0.06 * k
                elif cu < 0.62:
                    k = _smoothstep(0.14, 0.36, cu) * (1.0 - 0.12 * _smoothstep(0.50, 0.62, cu))
                    tgt.scale_y = 1.0 + 0.22 * k   # stretches tall to 1.22 (stays cleanly inside frame!)
                    tgt.scale_x = 1.0 - 0.15 * k   # narrows smoothly to 0.85!
                    tgt.scale_z = 1.0 - 0.11 * k
                    tgt.offset_y = 0.02 * k
                    tgt.pitch = -0.05 * k
                    extra_keys["Eye_Wide_Open"] = 0.92 * k
                    extra_keys["Brow_Raise_Both"] = 0.85 * k
                    extra_keys["Mouth_Surprised"] = 0.92 * k
                else:
                    r = (cu - 0.62) / 0.38
                    env = math.exp(-4.5 * r)
                    osc = math.sin(r * math.pi * 2.0) * env
                    tgt.scale_y = 1.0 - 0.11 * osc
                    tgt.scale_x = 1.0 + 0.08 * osc
                    tgt.scale_z = 1.0 + 0.05 * osc

            elif act == "float":
                rise = _smoothstep(0.0, 0.90, t)
                descend = 1.0 - _smoothstep(dur - 1.05, dur, t)
                env = rise * descend
                hover = 0.045 * math.sin(ts * 2.15) + 0.015 * math.sin(ts * 3.7)
                tgt.offset_y = (0.21 + hover) * env
                tgt.offset_x = 0.040 * math.sin(ts * 1.15) * env
                tgt.roll = 0.060 * math.sin(ts * 1.35) * env
                tgt.yaw = 0.070 * math.cos(ts * 0.95) * env
                tgt.pitch = -0.030 * math.sin(ts * 2.15) * env
                tgt.scale_y = 1.0 + 0.022 * math.sin(ts * 2.15) * env
                tgt.scale_x = 1.0 - 0.014 * math.sin(ts * 2.15) * env

            elif act == "wake_up":
                # Smooth non-stacking transition: closed sleeping eyes -> drowsy yawn -> gradually opening wide awake!
                if u < 0.22:
                    k = _smoothstep(0.0, 0.22, u)
                    tgt.pitch = 0.08 * (1.0 - k) - 0.03 * k
                    extra_keys["Eye_Blink_Both"] = 0.94 * (1.0 - k)
                elif u < 0.68:
                    k = math.sin(((u - 0.22) / 0.46) * math.pi)
                    tgt.scale_y = 1.0 + 0.08 * k
                    tgt.scale_x = 1.0 - 0.05 * k
                    tgt.pitch = -0.085 * k
                    tgt.roll = 0.060 * k
                    extra_keys["Eye_Half_Closed"] = 0.66 * k
                    extra_keys["Mouth_Surprised"] = 0.96 * k
                else:
                    r = (u - 0.68) / 0.32
                    open_k = _smoothstep(0.0, 0.75, r)
                    tgt.scale_y = 1.0 + 0.025 * math.sin(r * math.pi)
                    extra_keys["Eye_Half_Closed"] = 0.35 * (1.0 - open_k)
                    extra_keys["Eye_Wide_Open"] = 0.32 * open_k
                    extra_keys["Mouth_Smile"] = 0.78 * open_k

            elif act == "wake_up_quick":
                # Smooth auto-wake transition when user speaks during 10s sleep:
                # 0.00..0.32: eyes gradually open into a cute sleepy gaze
                # 0.32..0.74: brief adorable sleepy stretch + tiny happy wake-up bounce
                # 0.74..1.00: bright wide attentive eyes settling smoothly into normal listening!
                if u < 0.32:
                    k = _smoothstep(0.0, 0.32, u)
                    tgt.pitch = 0.075 * (1.0 - k) - 0.02 * k
                    tgt.roll = 0.060 * (1.0 - k)
                    extra_keys["Eye_Blink_Both"] = 0.92 * (1.0 - k)
                    extra_keys["Eye_Half_Closed"] = 0.56 * k
                    extra_keys["Mouth_O"] = 0.24 * math.sin(k * math.pi)
                elif u < 0.74:
                    v = (u - 0.32) / 0.42
                    arc = math.sin(v * math.pi)
                    tgt.offset_y = 0.095 * arc
                    tgt.scale_y = 1.0 + 0.085 * arc
                    tgt.scale_x = 1.0 - 0.052 * arc
                    tgt.pitch = -0.055 * arc
                    tgt.roll = 0.050 * math.sin(v * math.pi * 2.0) * arc
                    extra_keys["Eye_Half_Closed"] = 0.52 * (1.0 - _smoothstep(0.0, 0.85, v))
                    extra_keys["Mouth_Smile"] = 0.78 * _smoothstep(0.15, 0.95, v)
                else:
                    r = (u - 0.74) / 0.26
                    open_k = _smoothstep(0.0, 0.80, r)
                    tgt.scale_y = 1.0 + 0.018 * math.sin(r * math.pi)
                    extra_keys["Eye_Wide_Open"] = 0.26 * math.sin(open_k * math.pi)
                    extra_keys["Mouth_Big_Smile"] = 0.76 * open_k

            elif act == "pout":
                # Staged 7-step adorable puffy-cheek pout (NO cube stretching!):
                # 1. Brows lower -> 2. Eyes narrow -> 3. Mouth pouts -> 4. Both cheeks puff -> 5. Hold -> 6. Smooth deflate
                exit_env = 1.0 - _smoothstep(dur - 0.65, dur, t)
                k_brow  = _smoothstep(0.00, 0.14, t) * exit_env
                k_eye   = _smoothstep(0.05, 0.22, t) * exit_env
                k_mouth = _smoothstep(0.10, 0.28, t) * exit_env
                k_puff  = _smoothstep(0.14, 0.36, t) * exit_env
                stage_scales["Brow_Angry"] = k_brow
                stage_scales["Eye_Squint"] = k_eye
                stage_scales["Eye_Angry"] = k_eye
                stage_scales["Mouth_Pout"] = k_mouth
                stage_scales["Mouth_Frown"] = k_mouth
                stage_scales["Cheek_Puff_Both"] = k_puff
                huff = math.sin(ts * 2.8)
                # Subtle natural breath huff only (never stretches overall cube proportions!)
                tgt.scale_x = 1.0 + 0.012 * (0.5 + 0.5 * huff) * k_puff
                tgt.scale_y = 1.0 - 0.010 * (0.5 + 0.5 * huff) * k_puff
                tgt.roll = (0.075 + 0.022 * huff) * k_puff
                tgt.yaw = -0.065 * k_puff
                tgt.pitch = 0.035 * k_eye

            elif act == "relax":
                # Deep calming exhale & peaceful floaty settle
                env = _smoothstep(0.0, 0.18, u) * (1.0 - _smoothstep(0.84, 1.0, u))
                br = math.sin(ts * 1.1)
                tgt.scale_y = 1.0 + 0.022 * br * env
                tgt.scale_x = 1.0 - 0.014 * br * env
                tgt.roll = 0.03 * math.sin(ts * 0.7) * env

            elif act == "laugh":
                env = _smoothstep(0.0, 0.12, u) * (1.0 - _smoothstep(0.84, 1.0, u))
                beat = abs(math.sin(ts * 8.8))
                tgt.offset_y = 0.068 * beat * env
                tgt.scale_y = 1.0 + (0.07 * beat - 0.05 * (1.0 - beat)) * env
                tgt.scale_x = 1.0 + (0.05 * (1.0 - beat) - 0.04 * beat) * env
                tgt.roll = 0.07 * math.sin(ts * 8.8) * env
                tgt.pitch = -0.045 * beat * env

            elif act in ("cry", "deep_cry"):
                env = _smoothstep(0.0, 0.10, u) * (1.0 - _smoothstep(0.88, 1.0, u))
                freq = 7.2 if act == "deep_cry" else 5.2
                amp_c = 1.0 if act == "deep_cry" else 0.65
                sob = math.sin(ts * freq)
                shiver = math.sin(ts * 23.0) * 0.012 * amp_c
                tgt.scale_y = 1.0 - 0.038 * amp_c * (0.5 + 0.5 * sob) * env
                tgt.scale_x = 1.0 + 0.026 * amp_c * (0.5 + 0.5 * sob) * env
                tgt.pitch = (0.032 * amp_c * sob + shiver) * env
                tgt.yaw = (0.035 * amp_c * math.sin(ts * freq * 0.5) + shiver) * env

            elif act == "angry":
                # Staged 7-step cute playful anime anger (NO cube stretching, adorable puffy cheeks + pout!):
                # 1. Brows lower -> 2. Eyes narrow -> 3. Mouth pouts -> 4. Cheeks puff -> 5. Hold -> 6. Smooth return
                exit_env = 1.0 - _smoothstep(dur - 0.65, dur, t)
                k_brow  = _smoothstep(0.00, 0.14, t) * exit_env
                k_eye   = _smoothstep(0.05, 0.22, t) * exit_env
                k_mouth = _smoothstep(0.10, 0.28, t) * exit_env
                k_puff  = _smoothstep(0.14, 0.36, t) * exit_env
                stage_scales["Brow_Angry"] = k_brow
                stage_scales["Eye_Angry"] = k_eye
                stage_scales["Eye_Squint"] = k_eye
                stage_scales["Mouth_Pout"] = k_mouth
                stage_scales["Mouth_Frown"] = k_mouth
                stage_scales["Cheek_Puff_Both"] = k_puff
                # Cute tiny initial huff hop (0.2..1.0s), then calm adorable huffy breathing!
                hop = max(0.0, math.sin((t - 0.18) * 6.5)) if (0.18 < t < 1.05) else 0.0
                huff = math.sin(ts * 3.4)
                tgt.offset_y = 0.048 * hop * exit_env
                tgt.scale_y = 1.0 + (0.016 * hop - 0.010 * (0.5 + 0.5 * huff)) * k_puff
                tgt.scale_x = 1.0 + (0.012 * (0.5 + 0.5 * huff) - 0.010 * hop) * k_puff
                tgt.roll = 0.024 * math.sin(ts * 5.2) * k_puff
                tgt.pitch = 0.036 * k_eye

            elif act == "surprised":
                # Quick crisp recoil back & startled micro-hop, then settle
                if u < 0.35:
                    k = math.sin((u / 0.35) * math.pi)
                    tgt.offset_y = 0.14 * k
                    tgt.offset_z = -0.10 * k
                    tgt.scale_y = 1.0 + 0.10 * k
                    tgt.scale_x = 1.0 - 0.07 * k
                    tgt.pitch = -0.10 * k
                else:
                    r = (u - 0.35) / 0.65
                    env = math.exp(-4.5 * r)
                    tgt.scale_y = 1.0 - 0.04 * math.sin(r * math.pi * 2.0) * env
                    tgt.scale_x = 1.0 + 0.03 * math.sin(r * math.pi * 2.0) * env

            elif act == "smile":
                env = _smoothstep(0.0, 0.14, u) * (1.0 - _smoothstep(0.82, 1.0, u))
                b = abs(math.sin(ts * 4.6)) * math.exp(-0.7 * t)
                tgt.offset_y = 0.07 * b * env
                tgt.scale_y = 1.0 + 0.045 * b * env
                tgt.scale_x = 1.0 - 0.03 * b * env
                tgt.roll = 0.055 * math.sin(ts * 2.4) * env

            elif act == "blush":
                env = _smoothstep(0.0, 0.14, u) * (1.0 - _smoothstep(0.84, 1.0, u))
                tgt.roll = 0.09 * math.sin(ts * 2.6) * env
                tgt.yaw = 0.07 * math.sin(ts * 1.4) * env
                tgt.scale_y = 1.0 - 0.035 * env
                tgt.scale_x = 1.0 + 0.025 * env

            elif act == "sad":
                env = _smoothstep(0.0, 0.18, u) * (1.0 - _smoothstep(0.84, 1.0, u))
                tgt.scale_y = 1.0 - 0.045 * env
                tgt.scale_x = 1.0 + 0.030 * env
                tgt.pitch = 0.06 * env

            elif act == "think":
                env = _smoothstep(0.0, 0.16, u) * (1.0 - _smoothstep(0.84, 1.0, u))
                tgt.roll = -0.10 * env
                tgt.yaw = 0.08 * env
                tgt.pitch = -0.05 * env

            elif act == "sleep":
                # Natural multi-stage sleep:
                # 0.0..2.2s: cute sleepy yawn before drifting off -> 2.2s+: peaceful deep rhythmic sleep!
                exit_env = 1.0 - _smoothstep(dur - 0.9, dur, t)
                if t < 2.2:
                    # Phase 1: sleepy eyes -> tiny cozy yawn -> smooth eye closure into sleep
                    yawn_u = _clamp((t - 0.30) / 1.35, 0.0, 1.0)
                    yawn_k = math.sin(yawn_u * math.pi) if 0.30 <= t <= 1.65 else 0.0
                    drift_k = _smoothstep(1.50, 2.20, t)
                    stage_scales["Eye_Blink_Both"] = drift_k
                    stage_scales["Mouth_O"] = drift_k
                    stage_scales["Mouth_Smile"] = drift_k
                    extra_keys["Eye_Half_Closed"] = 0.78 * (1.0 - drift_k)
                    extra_keys["Mouth_Surprised"] = 0.68 * yawn_k
                    tgt.scale_y = 1.0 + 0.042 * yawn_k
                    tgt.scale_x = 1.0 - 0.025 * yawn_k
                    tgt.pitch = -0.055 * yawn_k + 0.075 * drift_k
                    tgt.roll = 0.045 * yawn_k + 0.068 * drift_k
                else:
                    # Phase 2: peaceful deep sleep with slow breathing, gentle float bob & tiny cozy snuggle shift!
                    st_s = t - 2.2
                    br = math.sin(st_s * 0.82)
                    # Occasional very gentle cozy micro-movement every ~9.5s (peaceful sigh / head nestle)
                    cyc9 = (st_s % 9.5) / 9.5
                    snug = math.sin(_clamp((cyc9 - 0.62) / 0.24, 0.0, 1.0) * math.pi) if (0.62 <= cyc9 <= 0.86) else 0.0
                    tgt.offset_y = (0.012 + 0.010 * (0.5 + 0.5 * br)) * exit_env
                    tgt.scale_y = 1.0 + (0.020 * br + 0.008 * snug) * exit_env
                    tgt.scale_x = 1.0 - (0.012 * br + 0.005 * snug) * exit_env
                    tgt.pitch = (0.078 + 0.022 * br + 0.016 * snug) * exit_env
                    tgt.roll = (0.072 + 0.018 * math.sin(st_s * 0.42) + 0.024 * snug) * exit_env
                    tgt.yaw = (0.018 * math.sin(st_s * 0.30) - 0.022 * snug) * exit_env
                    # Gentle peaceful breathing mouth + subtle dreamy smile curl during snuggle
                    extra_keys["Mouth_O"] = (0.06 + 0.07 * max(0.0, br)) * exit_env
                    if snug > 0.02:
                        extra_keys["Mouth_Smile"] = (0.16 + 0.14 * snug) * exit_env

            elif act == "wave":
                # Adorable bodyless cube greeting wiggle + cheerful tilt + friendly wink (ZERO hands!)
                env = _smoothstep(0.0, 0.12, u) * (1.0 - _smoothstep(0.82, 1.0, u))
                w = math.sin(cu * math.pi * 4.0)
                tgt.roll = 0.18 * w * env
                tgt.yaw = 0.10 * math.cos(cu * math.pi * 2.0) * env
                tgt.offset_y = 0.09 * abs(w) * env
                tgt.scale_y = 1.0 + 0.05 * abs(w) * env
                tgt.scale_x = 1.0 - 0.03 * abs(w) * env
                extra_keys["Eye_Blink_Left"] = 0.90 * env
                extra_keys["Brow_Raise_Right"] = 0.45 * env
                extra_keys["Mouth_Big_Smile"] = 0.94 * env

            elif act == "nod":
                env = _smoothstep(0.0, 0.10, u) * (1.0 - _smoothstep(0.85, 1.0, u))
                nd = math.sin(cu * math.pi * 4.0)
                tgt.pitch = 0.16 * max(0.0, nd) * env
                tgt.scale_y = 1.0 - 0.045 * max(0.0, nd) * env
                tgt.scale_x = 1.0 + 0.030 * max(0.0, nd) * env

            elif act == "shake_head":
                env = _smoothstep(0.0, 0.10, u) * (1.0 - _smoothstep(0.85, 1.0, u))
                sh = math.sin(cu * math.pi * 4.0)
                tgt.yaw = 0.22 * sh * env
                tgt.roll = -0.05 * sh * env

            elif act == "tilt_left":
                # Character-relative LEFT tilt: OpenGL +X is Character's LEFT (Eye_Iris_L = +X);
                # rotating -roll around +Z tilts top of cube toward +X (Character's LEFT), exact center pivot, zero drift!
                env = _smoothstep(0.0, 0.16, u) * (1.0 - _smoothstep(0.78, 1.0, u))
                tgt.roll = -0.30 * env

            elif act == "tilt_right":
                # Character-relative RIGHT tilt: OpenGL -X is Character's RIGHT (Eye_Iris_R = -X);
                # rotating +roll around +Z tilts top of cube toward -X (Character's RIGHT), exact center pivot, zero drift!
                env = _smoothstep(0.0, 0.16, u) * (1.0 - _smoothstep(0.78, 1.0, u))
                tgt.roll = +0.30 * env

            elif act == "tilt_head":
                env = _smoothstep(0.0, 0.18, u) * (1.0 - _smoothstep(0.78, 1.0, u))
                tgt.roll = -0.21 * env
                tgt.yaw = 0.05 * env

            elif act == "dance":
                env = _smoothstep(0.0, 0.10, u) * (1.0 - _smoothstep(0.86, 1.0, u))
                beat = math.sin(ts * 6.4)
                hop = abs(math.sin(ts * 6.4))
                tgt.offset_x = 0.13 * beat * env
                tgt.offset_y = 0.18 * hop * env
                tgt.roll = 0.16 * beat * env
                tgt.yaw = 0.11 * math.cos(ts * 3.2) * env
                tgt.scale_y = 1.0 + (0.095 * hop - 0.07 * (1.0 - hop)) * env
                tgt.scale_x = 1.0 + (0.065 * (1.0 - hop) - 0.05 * hop) * env
                # Playful rhythmic wink on alternate beats
                if beat > 0.35:
                    extra_keys["Eye_Blink_Left"] = 0.85 * env
                elif beat < -0.35:
                    extra_keys["Eye_Blink_Right"] = 0.85 * env

            elif act == "cheer":
                env = _smoothstep(0.0, 0.08, u) * (1.0 - _smoothstep(0.86, 1.0, u))
                hop = abs(math.sin(cu * math.pi * 3.0))
                tgt.offset_y = 0.26 * hop * env
                tgt.scale_y = 1.0 + (0.11 * hop - 0.09 * (1.0 - hop)) * env
                tgt.scale_x = 1.0 + (0.08 * (1.0 - hop) - 0.06 * hop) * env
                tgt.roll = 0.10 * math.sin(cu * math.pi * 6.0) * env
                tgt.pitch = -0.06 * hop * env

            if t >= dur:
                self.stop()

        # Silky exponential smoothing for buttery transitions & instant calm return to idle
        r = 1.0 - math.exp(-dt / 0.055)
        c = self._cur
        c.scale_x += (tgt.scale_x - c.scale_x) * r
        c.scale_y += (tgt.scale_y - c.scale_y) * r
        c.scale_z += (tgt.scale_z - c.scale_z) * r
        c.offset_x += (tgt.offset_x - c.offset_x) * r
        c.offset_y += (tgt.offset_y - c.offset_y) * r
        c.offset_z += (tgt.offset_z - c.offset_z) * r
        c.yaw += (tgt.yaw - c.yaw) * r
        c.pitch += (tgt.pitch - c.pitch) * r
        c.roll += (tgt.roll - c.roll) * r
        return c, extra_keys, stage_scales


# Map phonetic viseme tags (from core/viseme.py) directly to real Blender mouth shape keys
_VISEME_TO_MOUTH_KEYS: dict[str, dict[str, float]] = {
    "AA":  {"Mouth_Open": 0.92, "Mouth_Laugh": 0.24},
    "E":   {"Mouth_Grin": 0.64, "Mouth_Open": 0.42},
    "I":   {"Mouth_Smile": 0.58, "Mouth_Grin": 0.54, "Mouth_Open": 0.16},
    "O":   {"Mouth_O": 0.95, "Mouth_Open": 0.18},
    "U":   {"Mouth_O": 0.52, "Mouth_Pout": 0.72},
    "MBP": {"Mouth_Pout": 0.15},
    "FV":  {"Mouth_Pout": 0.28, "Mouth_Smile": 0.22, "Mouth_Open": 0.08},
    "S":   {"Mouth_Grin": 0.42, "Mouth_Open": 0.12},
    "L":   {"Mouth_Open": 0.34, "Mouth_Tongue": 0.24},
    "TD":  {"Mouth_Open": 0.24, "Mouth_Smile": 0.18},
    "K":   {"Mouth_Open": 0.32, "Mouth_O": 0.14},
    "R":   {"Mouth_O": 0.32, "Mouth_Open": 0.24},
    "REST": {},
}


class KawaiiExpressionController:
    """Unified 33-expression facial controller + EmotionManager + TearEffectController +
    BodyAnimationController + Gemini Live DAC lip-sync (100% backward compatible)."""

    def __init__(self) -> None:
        self.t: float = 0.0
        self.weights: dict[str, float] = {k: 0.0 for k in ALL_SHAPE_KEYS}
        self.weights["Mouth_Big_Smile"] = 0.76
        self.weights["Cheek_Blush"] = 0.82
        self.weights["Brow_Relaxed"] = 0.10

        # Sub-controllers
        self.emotion_manager = EmotionManager()
        self.tears = TearEffectController()
        self.body = BodyAnimationController()

        # Active emotion state (Layer 1 base + Layer 2 override + priority)
        self._base_emotion: str = "neutral"
        self._override_emotion: Optional[str] = None
        self._override_ttl: float = 0.0
        self._override_priority: int = 0   # 1=auto emotion, 2=direct command
        self._override_intensity: float = 1.0
        self.active_emotion: str = "neutral"
        self._companion_asleep: bool = False
        self._current_plan: EmotionPlan = build_emotion_plan("neutral", intensity=0.5, priority=0, reason="init")

        # Head & body transform (idle values remain pixel-identical to approved screenshot!)
        self.yaw: float = 0.0
        self.pitch: float = 0.0
        self.roll: float = 0.0
        self.bob_y: float = 0.0
        self.breath_scale: float = 1.0
        self.scale_x: float = 1.0
        self.scale_y: float = 1.0
        self.scale_z: float = 1.0
        self.offset_x: float = 0.0
        self.offset_y: float = 0.0
        self.offset_z: float = 0.0

        # Shader / Special FX controls (all 0.0 at neutral -> 100% pixel-identical Image 2 rest state!)
        self.sparkle: float = 1.18
        self.eye_glow: float = _EYE_GLOW_DEFAULT[0]
        self.eye_glow_tint: tuple[float, float, float] = _EYE_GLOW_DEFAULT[1]
        self.blush_intensity: float = 0.82
        self.blush_tint: tuple[float, float, float] = _BLUSH_PINK
        self.eye_wetness: float = 0.0
        self.iris_scale: float = 1.00
        self.sleep_z: float = 0.0
        self._sleep_bubble_t: float = 0.0
        self._sleep_bubble_active: bool = False
        self.sleep_bubble: tuple[float, float, float, float, float] = (0.0, 0.0, 0.0, 0.0, 0.0)
        self.eye_star: float = 0.0
        self.eye_heart_glow: float = 0.0
        self.blush_band: float = 0.0
        self.anger_mark: float = 0.0
        self.sweat_drop: float = 0.0
        self.hover_ring: float = 0.0
        self.happy_sparkles: float = 0.0
        self.shy_hearts: float = 0.0
        self.exclam_mark: float = 0.0
        self.quest_mark: float = 0.0
        self.frust_puff: float = 0.0
        self.relax_glow: float = 0.0
        self.disco_fx: float = 0.0
        self.music_beat: float = 0.0
        self.mood_tint: tuple[float, float, float] = _MOOD_DEFAULT
        self.mood_strength: float = 0.0

        # Eye gaze (-1..+1)
        self.gaze_x: float = 0.0
        self.gaze_y: float = 0.0
        self._idle_gaze_x: float = 0.0
        self._idle_gaze_y: float = 0.0
        self._idle_gaze_timer: float = random.uniform(2.0, 4.2)
        self._glance_x: float = 0.0
        self._glance_y: float = 0.0
        self._glance_ttl: float = 0.0

        # Cursor tracking
        self._cursor_active: bool = False
        self._cursor_x: float = 0.0
        self._cursor_y: float = 0.0
        self._cursor_ttl: float = 0.0

        # Natural randomized blinking
        self._blink_timer: float = random.uniform(2.2, 4.8)
        self._blink_phase: float = -1.0
        self._blink_dur: float = 0.16
        self._double_blink_pending: bool = False
        self.blink_val: float = 0.0

        # Smoothed lip-sync state
        self.mouth_open: float = 0.0
        self.mouth_wide: float = 0.0
        self.mouth_closure: float = 0.0
        self.active_viseme: str = "REST"
        self._amp: float = 0.0
        self._speech_active: bool = False

    @property
    def tear_drops(self) -> list[TearDrop]:
        return self.tears.tear_drops

    def set_cheek_surface_sampler(self, fn: Callable[[float, float], float]) -> None:
        self.tears.set_surface_sampler(fn)

    def set_emotion(
        self,
        emotion: str,
        hold: float = 4.8,
        trigger_blink: bool = False,
        *,
        intensity: float = 1.0,
        priority: int = 1,
        clear_tears: bool = False,
    ) -> bool:
        key = resolve_expression_name(emotion)
        if not key:
            return False
        if self._override_emotion is not None and self._override_ttl > 0.0 and priority < self._override_priority:
            return False
        prev = self._override_emotion
        self._override_emotion = key
        self._override_ttl = max(0.5, float(hold))
        self._override_priority = priority
        self._override_intensity = _clamp(float(intensity), 0.35, 1.0)
        if key in ("crying", "deep_crying") and prev not in ("crying", "deep_crying"):
            self.tears.seed_fresh_crying()
        elif clear_tears or (priority >= 2 and key not in ("sad", "crying", "deep_crying")):
            self.tears.clear()
            if key not in ("sad", "crying", "deep_crying", "worried", "awake_yawning"):
                self.eye_wetness = 0.0
        if trigger_blink and self._blink_phase < 0.0 and key not in ("laughing", "playful", "sleepy", "sleeping", "relaxed", "proud", "blushing"):
            self._blink_phase = 0.0
            self._blink_dur = 0.15
        return True

    def clear_emotion(self) -> None:
        self._override_emotion = None
        self._override_ttl = 0.0
        self._override_priority = 0
        self._override_intensity = 1.0

    @property
    def is_companion_asleep(self) -> bool:
        return bool(self._companion_asleep or self.active_emotion == "sleeping" or self.body.active_action == "sleep")

    def enter_companion_sleep(self) -> bool:
        """Smoothly transition into automatic sleeping mode (gradual eye close, Zzz, transparent nose bubble)."""
        if self._override_priority >= 2 and self._override_ttl > 0.0 and self._override_emotion != "sleeping":
            return False
        self._companion_asleep = True
        self.active_emotion = "sleeping"
        self.tears.clear()
        self.eye_wetness = 0.0
        self.clear_emotion()
        self.body.trigger("sleep", duration=86400.0, priority=0)
        self._current_plan = build_emotion_plan(
            "sleeping",
            intensity=1.0,
            animation="sleep",
            priority=0,
            hold_s=86400.0,
            confidence=1.0,
            reason="auto_sleep_inactivity",
        )
        return True

    def wake_companion(self, quick: bool = True) -> bool:
        """Wake smoothly from sleep: eyes open -> cute sleepy expression -> brief stretch/bounce -> listening."""
        was_asleep = self.is_companion_asleep
        self._companion_asleep = False
        if self.body.active_action == "sleep":
            self.body.stop()
        if self._override_emotion == "sleeping":
            self.clear_emotion()
        if not was_asleep:
            return False
        act = "wake_up_quick" if quick else "wake_up"
        dur = 1.45 if quick else 3.80
        next_emo = "listening" if quick else "awake_yawning"
        self.active_emotion = next_emo
        self.body.trigger(act, duration=dur, priority=1)
        self.set_emotion(next_emo, hold=dur, priority=1, clear_tears=True)
        self._current_plan = build_emotion_plan(
            next_emo,
            intensity=0.90,
            animation=act,
            priority=1,
            hold_s=dur,
            confidence=1.0,
            reason="auto_wake_on_speech",
        )
        return True

    def get_emotion_plan(self) -> dict[str, Any]:
        return self._current_plan.to_dict()

    def trigger_body_animation(
        self,
        action: str,
        *,
        duration: Optional[float] = None,
        emotion: Optional[str] = None,
        repetitions: int = 1,
        speed: float = 1.0,
        priority: int = 2,
        clear_previous: bool = False,
    ) -> bool:
        act = re.sub(r"[\s\-]+", "_", (action or "").strip().lower())
        if act == "stop":
            self.stop_animation()
            return True
        if clear_previous:
            self.body.stop()
            self.tears.clear()
            self.eye_wetness = 0.0
            self.clear_emotion()
        ok = self.body.trigger(
            act,
            duration=duration,
            repetitions=repetitions,
            speed=speed,
            priority=priority,
        )
        if not ok:
            return False
        # Pair direct body animation with matching expression if provided
        if emotion:
            emo_hold = max(2.5, float(self.body.duration))
            self.set_emotion(
                emotion,
                hold=emo_hold,
                priority=priority,
                clear_tears=(clear_previous or emotion not in ("crying", "deep_crying")),
            )
        return True

    def stop_animation(self) -> None:
        """Immediately stop active body animation, clear tears & expression override, and return to idle."""
        self._companion_asleep = False
        self.body.stop()
        self.tears.clear()
        self.eye_wetness = 0.0
        self.clear_emotion()
        self._current_plan = build_emotion_plan("neutral", intensity=0.5, priority=0, reason="stopped")

    def handle_user_command(self, text: str) -> Optional[dict[str, Any]]:
        """Highest-priority entry point for direct character animation commands (Tamil/Tanglish/English).

        Supports compound commands ("Stop crying and smile") and exact repetitions ("Bounce 3 times").
        Returns command metadata dict if a direct character command was executed, else None.
        """
        cmd = parse_character_animation_command_full(text)
        if cmd is None:
            return None
        action = str(cmd["action"])
        emo = cmd["emotion"]
        dur = float(cmd["duration"])
        reps = int(cmd.get("repetitions", 1))
        speed = float(cmd.get("speed", 1.0))
        clear_prev = bool(cmd.get("clear_previous", False))

        self._companion_asleep = (action == "sleep" or emo == "sleeping")
        if not self._companion_asleep and self.body.active_action == "sleep":
            self.body.stop()

        if action == "stop":
            self.stop_animation()
            return {
                "action": "stop", "emotion": "neutral", "duration": 0.0,
                "repetitions": 1, "speed": 1.0, "priority": "direct",
            }
        if action == "react" and emo:
            if clear_prev:
                self.body.stop()
                self.tears.clear()
                self.eye_wetness = 0.0
            self.set_emotion(emo, hold=dur, priority=2, clear_tears=(clear_prev or emo not in ("crying", "deep_crying")))
            self._current_plan = build_emotion_plan(
                emo, intensity=1.0, animation=None, priority=2, hold_s=dur, confidence=1.0, reason="explicit_user_command",
            )
            return {
                "action": "react", "emotion": emo, "duration": dur,
                "repetitions": reps, "speed": speed, "priority": "direct",
            }
        self.trigger_body_animation(
            action,
            duration=None if (action == "bounce" or reps > 1) else dur,
            emotion=emo,
            repetitions=reps,
            speed=speed,
            priority=2,
            clear_previous=clear_prev,
        )
        eff_emo = emo or self.active_emotion
        self._current_plan = build_emotion_plan(
            eff_emo, intensity=1.0, animation=action, priority=2,
            hold_s=self.body.duration, confidence=1.0, reason="explicit_user_command",
        )
        return {
            "action": action,
            "emotion": eff_emo,
            "duration": round(self.body.duration, 2),
            "repetitions": reps,
            "speed": speed,
            "priority": "direct",
        }

    def interrupt_speech(self) -> None:
        self._speech_active = False
        self._amp = 0.0
        self.mouth_open = 0.0
        self.mouth_wide = 0.0
        self.mouth_closure = 0.0
        self.active_viseme = "REST"

    def react_to_text(self, text: str, role: str = "user") -> Optional[str]:
        """Prioritize direct user animation commands; otherwise run EmotionManager progression."""
        if role == "user":
            direct = self.handle_user_command(text)
            if direct is not None:
                return str(direct.get("emotion") or direct.get("action"))
            if self._companion_asleep:
                self.wake_companion(quick=True)
        # Do not let automatic emotion detection override an active high-priority direct command
        if self._override_priority >= 2 and self._override_ttl > 0.0:
            return None
        assessment = self.emotion_manager.classify(text, role=role)
        if assessment is None:
            return None
        clear_tears = assessment.emotion not in ("sad", "crying", "deep_crying")
        self.set_emotion(
            assessment.emotion,
            hold=assessment.hold_s,
            trigger_blink=(assessment.emotion in ("happy", "smiling", "cute_smile", "relieved", "blushing")),
            intensity=assessment.intensity,
            priority=1,
            clear_tears=clear_tears,
        )
        if assessment.suggested_action and (not self.body.is_active or self.body.priority <= 1):
            self.body.trigger(assessment.suggested_action, duration=min(assessment.hold_s, 4.5), priority=1)
        self._current_plan = assessment.to_plan(priority=1)
        return assessment.emotion

    def get_state_snapshot(self) -> dict[str, Any]:
        return {
            "active_emotion": self.active_emotion,
            "base_emotion": self._base_emotion,
            "override_emotion": self._override_emotion,
            "override_ttl": round(self._override_ttl, 2),
            "override_priority": self._override_priority,
            "emotion_intensity": round(self._override_intensity, 2),
            "mood_valence": round(self.emotion_manager.mood_valence, 2),
            "negative_streak": self.emotion_manager.negative_streak,
            "compliment_streak": self.emotion_manager.compliment_streak,
            "active_body_animation": self.body.active_action,
            "animation_repetitions": self.body.repetitions,
            "animation_speed": round(self.body.speed, 2),
            "scale": (round(self.scale_x, 3), round(self.scale_y, 3), round(self.scale_z, 3)),
            "offset": (round(self.offset_x, 3), round(self.offset_y, 3), round(self.offset_z, 3)),
            "speech_active": self._speech_active,
            "active_viseme": self.active_viseme,
            "mouth_open": round(self.mouth_open, 3),
            "blush_intensity": round(self.blush_intensity, 3),
            "blush_band": round(self.blush_band, 2),
            "eye_wetness": round(self.eye_wetness, 3),
            "eye_star": round(self.eye_star, 2),
            "eye_heart_glow": round(self.eye_heart_glow, 2),
            "anger_mark": round(self.anger_mark, 2),
            "sweat_drop": round(self.sweat_drop, 2),
            "hover_ring": round(self.hover_ring, 2),
            "happy_sparkles": round(self.happy_sparkles, 2),
            "shy_hearts": round(self.shy_hearts, 2),
            "exclam_mark": round(self.exclam_mark, 2),
            "quest_mark": round(self.quest_mark, 2),
            "frust_puff": round(self.frust_puff, 2),
            "relax_glow": round(self.relax_glow, 2),
            "disco_fx": round(self.disco_fx, 2),
            "active_tears": len(self.tears.tear_drops),
            "sleep_z": round(self.sleep_z, 2),
            "sleep_bubble_scale": round(self.sleep_bubble[0], 3),
            "sleep_bubble_alpha": round(self.sleep_bubble[1], 3),
            "sparkle": round(self.sparkle, 3),
            "eye_glow": round(self.eye_glow, 3),
            "roll_deg": round(math.degrees(self.roll), 2),
            "companion_asleep": bool(self._companion_asleep),
            "emotion_plan": self._current_plan.to_dict(),
        }

    def set_cursor(self, nx: float, ny: float, active: bool = True) -> None:
        if active:
            self._cursor_active = True
            self._cursor_x = _clamp(float(nx), -1.0, 1.0)
            self._cursor_y = _clamp(float(ny), -1.0, 1.0)
            self._cursor_ttl = 1.6
        else:
            self._cursor_active = False

    def glance(self, dx: float, dy: float, duration: float = 0.8, hold: Optional[float] = None) -> None:
        self._glance_x = _clamp(float(dx), -0.65, 0.65)
        self._glance_y = _clamp(float(dy), -0.50, 0.50)
        self._glance_ttl = max(0.3, float(hold if hold is not None else duration))

    def _update_blink(self, dt: float, active_emo: str) -> float:
        if active_emo in ("laughing", "playful", "sleeping", "relaxed", "proud", "embarrassed", "pouting", "frustrated", "playfully_annoyed"):
            self._blink_phase = -1.0
            self.blink_val = 0.0
            return 0.0

        if self._blink_phase >= 0.0:
            self._blink_phase += dt
            u = self._blink_phase / max(0.08, self._blink_dur)
            if u >= 1.0:
                self._blink_phase = -1.0
                self.blink_val = 0.0
                if self._double_blink_pending:
                    self._double_blink_pending = False
                    self._blink_timer = random.uniform(0.11, 0.17)
                else:
                    self._blink_timer = random.uniform(2.4, 5.4) if active_emo != "sleepy" else random.uniform(4.0, 7.0)
            else:
                if u < 0.38:
                    self.blink_val = math.sin((u / 0.38) * (math.pi * 0.5))
                else:
                    self.blink_val = math.cos(((u - 0.38) / 0.62) * (math.pi * 0.5))
            return _clamp(self.blink_val, 0.0, 1.0)

        self._blink_timer -= dt
        if self._blink_timer <= 0.0:
            self._blink_phase = 0.0
            self._blink_dur = random.uniform(0.22, 0.32) if active_emo in ("sleepy", "crying", "deep_crying") else random.uniform(0.14, 0.19)
            self._double_blink_pending = (active_emo not in ("sleepy", "crying", "deep_crying") and random.random() < 0.18)
            if active_emo in ("crying", "deep_crying"):
                self.tears.spawn_drop(random.choice((-1.0, +1.0)), intense=(active_emo == "deep_crying"))
        return 0.0

    def step(
        self,
        dt: float,
        amp: float = 0.0,
        speaking: bool = False,
        muted: bool = False,
        state: str = "IDLE",
        v_open: float = 0.0,
        v_wide: float = 0.0,
        v_level: float = 0.0,
        v_seq: Any = None,
        cursor_x: Optional[float] = None,
        cursor_y: Optional[float] = None,
        cursor_active: Optional[bool] = None,
        music_beat: float = 0.0,
    ) -> dict[str, float]:
        dt = max(1e-4, min(0.1, float(dt) if dt is not None else 0.016))
        self.t += dt
        st = (state or "IDLE").upper()

        if cursor_x is not None and cursor_y is not None:
            self.set_cursor(cursor_x, cursor_y, active=True if cursor_active is None else bool(cursor_active))
        elif cursor_active is False:
            self.set_cursor(0.0, 0.0, active=False)

        # ── Layer 1: Base System State ────────────────────────────────────────
        _is_offline_idle = st in ("OFFLINE", "CONNECTING", "DISCONNECTING")
        if _is_offline_idle:
            self._base_emotion = "neutral"
            self._override_emotion = None
            self._override_priority = 0
            self._override_ttl = 0.0
            speaking = False
            amp = 0.0
        elif st == "SLEEPING" or muted:
            self._base_emotion = "sleeping" if st == "SLEEPING" else "sleepy"
        elif st in ("THINKING", "PROCESSING"):
            self._base_emotion = "thinking"
        elif st == "ERROR":
            self._base_emotion = "worried"
        elif speaking or st == "SPEAKING":
            self._base_emotion = "speaking"
        elif st == "LISTENING":
            self._base_emotion = "listening"
        else:
            self._base_emotion = "neutral"

        # ── Layer 2: Active Emotional Expression (Priority-Managed) ───────────
        if self._override_ttl > 0.0:
            self._override_ttl -= dt
            if self._override_ttl <= 0.0:
                self._override_emotion = None
                self._override_priority = 0
                self._override_intensity = 1.0

        if _is_offline_idle:
            active_emo = "neutral"
            emo_scale = 1.0
        elif (st == "SLEEPING" and self.body.active_action not in ("wake_up", "wake_up_quick")) or muted:
            active_emo = "sleeping" if st == "SLEEPING" else "sleepy"
            emo_scale = 1.0
        elif self._override_emotion is not None:
            active_emo = self._override_emotion
            emo_scale = self._override_intensity
        elif self._companion_asleep:
            active_emo = "sleeping"
            emo_scale = 1.0
        else:
            active_emo = self._base_emotion
            emo_scale = 1.0

        self.active_emotion = active_emo
        preset = EXPRESSIONS.get(active_emo, EXPRESSIONS["neutral"])

        # Advance body animation controller early so staged keys (e.g. angry/pout/sleep choreography) blend cleanly
        body_tf, body_extra_keys, body_stage_scales = self.body.step(dt)

        # ── Layer 4: Audio + Viseme Lip-Sync Extraction ───────────────────────
        amp_in = float(amp or 0.0)
        lerp_a = 0.56 if amp_in > self._amp else 0.28
        self._amp += (amp_in - self._amp) * lerp_a

        closure = 0.0
        vtag = ""
        seq_open = float(v_open or 0.0)
        seq_wide = float(v_wide or 0.0)
        seq_lvl = float(v_level or 0.0)
        if v_seq:
            last = v_seq[-1]
            if len(last) >= 5:
                seq_lvl, seq_open, seq_wide, closure, vtag = last[0], last[1], last[2], last[3], last[4]
            elif len(last) >= 3:
                seq_lvl, seq_open, seq_wide = last[0], last[1], last[2]
            for fr in v_seq:
                if len(fr) >= 4 and fr[3] >= 0.75:
                    closure = max(closure, float(fr[3]))
                    if len(fr) >= 5 and fr[4] == "MBP":
                        vtag = "MBP"

        if not speaking:
            effective_lvl = 0.0
            self._amp *= 0.35
        elif v_seq is not None:
            effective_lvl = seq_lvl
        else:
            effective_lvl = self._amp
        self._speech_active = bool(speaking and effective_lvl > 0.024)

        if self._speech_active:
            tgt_open = _clamp(max(seq_open * 0.88, effective_lvl * 1.05) * (1.0 - closure), 0.0, 0.88)
            tgt_wide = _clamp(seq_wide * 0.92, -0.92, 0.92)
            self.active_viseme = vtag or ("O" if tgt_wide < -0.25 else ("E" if tgt_wide > 0.25 else ("AA" if tgt_open > 0.45 else "TD")))
        else:
            tgt_open = 0.0
            tgt_wide = 0.0
            closure = 0.0
            self.active_viseme = "REST"

        tau_m = 0.024 if tgt_open > self.mouth_open else (0.028 if self._speech_active else 0.044)
        r_m = 1.0 - math.exp(-dt / tau_m)
        self.mouth_open += (tgt_open - self.mouth_open) * r_m
        self.mouth_wide += (tgt_wide - self.mouth_wide) * (1.0 - math.exp(-dt / 0.038))
        self.mouth_closure += (closure - self.mouth_closure) * (1.0 - math.exp(-dt / 0.022))
        if not self._speech_active and self.mouth_open < 0.008:
            self.mouth_open = 0.0
            self.mouth_wide = 0.0
            self.mouth_closure = 0.0

        # ── Build Layered Target Shape-Key Dictionary ─────────────────────────
        targets: dict[str, float] = {k: 0.0 for k in ALL_SHAPE_KEYS}
        base_neu = EXPRESSIONS["neutral"]["keys"]
        for k, v in preset["keys"].items():
            if k in targets:
                if active_emo in ("neutral", "listening", "speaking"):
                    targets[k] = float(v)
                else:
                    nv = float(base_neu.get(k, 0.0))
                    targets[k] = nv + (float(v) - nv) * emo_scale

        # Apply staged choreography scaling (e.g., 7-step angry/pout lead-in & sleep pre-yawn drift)
        for sk, sv in body_stage_scales.items():
            if sk in targets:
                targets[sk] *= _clamp(float(sv), 0.0, 1.0)

        # Blend body-animation synchronized facial accents (e.g. squeeze cheek puff, sleep yawn/snuggle)
        # Never stack Eye_Happy_Closed from bounce onto wide-open starry/heart expressions (prevents eyelid pinching!)
        for bk, bv in body_extra_keys.items():
            if bk in targets:
                if bk == "Eye_Happy_Closed" and targets.get("Eye_Wide_Open", 0.0) > 0.45:
                    continue
                targets[bk] = _clamp(max(targets[bk], float(bv)), 0.0, 1.0)

        # Peaceful breathing micro-movement whenever sleeping preset is shown directly (even without body action!)
        if active_emo == "sleeping" and self.body.active_action != "sleep" and not self._speech_active:
            br_s = math.sin(self.t * 0.82)
            targets["Mouth_O"] = _clamp(0.06 + 0.065 * max(0.0, br_s), 0.0, 1.0)
            cyc_s = (self.t % 9.5) / 9.5
            if 0.62 <= cyc_s <= 0.86:
                snug_s = math.sin(_clamp((cyc_s - 0.62) / 0.24, 0.0, 1.0) * math.pi)
                targets["Mouth_Smile"] = _clamp(targets["Mouth_Smile"] + 0.12 * snug_s, 0.0, 1.0)

        # Emotional micro-quiver for crying / deep crying (trembling lower lip & watery lid tremor!)
        if active_emo in ("crying", "deep_crying"):
            quiv = 0.065 * math.sin(self.t * 14.5) + 0.045 * math.sin(self.t * 22.0)
            targets["Eye_Sad"] = _clamp(targets["Eye_Sad"] + quiv * 0.65, 0.0, 1.0)
            if not self._speech_active:
                targets["Mouth_Crying"] = _clamp(targets["Mouth_Crying"] + quiv, 0.0, 1.0)
                targets["Mouth_Sad"] = _clamp(targets["Mouth_Sad"] - quiv * 0.45, 0.0, 1.0)

        # Subtle mouth movement in thinking
        if active_emo == "thinking" and not self._speech_active:
            targets["Mouth_Pout"] = _clamp(targets["Mouth_Pout"] + 0.08 * math.sin(self.t * 2.1), 0.0, 1.0)

        # Layer 3: Natural randomized blinking (with strict non-stacking eyelid safety!)
        blink = self._update_blink(dt, active_emo)
        if blink > 0.0:
            b_scale = 0.85 if active_emo in ("crying", "deep_crying") else 0.96
            b_eff = blink * b_scale
            # Dampen conflicting eyelid morphs proportionally during a blink so upper eyelids NEVER V-pinch!
            inv_b = max(0.0, 1.0 - b_eff)
            for ek in ("Eye_Half_Closed", "Eye_Sad", "Eye_Angry", "Eye_Squint", "Eye_Wide_Open", "Eye_Surprised", "Eye_Happy_Closed"):
                targets[ek] *= inv_b
            targets["Eye_Blink_Both"] = max(targets["Eye_Blink_Both"], b_eff)

        # Subtle reactive brow lift during emphasized spoken syllables
        if self._speech_active and active_emo in ("speaking", "neutral", "happy", "very_happy", "listening", "excited", "proud", "cute_smile", "affectionate"):
            targets["Brow_Raise_Both"] = _clamp(targets["Brow_Raise_Both"] + self._amp * 0.18, 0.0, 1.0)

        # Layer 4: Emotional Lip-Sync — blend visemes WITH active emotional mouth bias!
        if self._speech_active or self.mouth_open > 0.015:
            speech_blend = _clamp(effective_lvl * 5.2 + self.mouth_open * 1.45, 0.0, 1.0) if speaking else _clamp(self.mouth_open * 2.5, 0.0, 1.0)
            vis_mouth: dict[str, float] = {k: 0.0 for k in _MOUTH_KEYS}
            if self.active_viseme in _VISEME_TO_MOUTH_KEYS and self.active_viseme != "REST":
                gain = _clamp(0.42 + 0.72 * max(self.mouth_open, effective_lvl * 1.1), 0.25, 1.0)
                if self.active_viseme == "MBP":
                    gain = 1.0
                for mk, mv in _VISEME_TO_MOUTH_KEYS[self.active_viseme].items():
                    vis_mouth[mk] = _clamp(mv * gain, 0.0, 1.0)
            else:
                vis_mouth["Mouth_Open"] = _clamp(self.mouth_open * 0.92, 0.0, 1.0)
                if self.mouth_wide < -0.15:
                    vis_mouth["Mouth_O"] = _clamp(-self.mouth_wide * self.mouth_open * 1.35, 0.0, 1.0)
                elif self.mouth_wide > 0.15:
                    vis_mouth["Mouth_Grin"] = _clamp(self.mouth_wide * self.mouth_open * 1.15, 0.0, 1.0)
                    vis_mouth["Mouth_Smile"] = _clamp(self.mouth_wide * 0.45, 0.0, 1.0)

            if self.active_viseme != "MBP":
                sb = preset.get("speech_bias") or {}
                for bmk, bmv in sb.items():
                    if bmk in vis_mouth:
                        vis_mouth[bmk] = _clamp(max(vis_mouth[bmk], float(bmv)), 0.0, 1.0)

            for mk in _MOUTH_KEYS:
                targets[mk] = targets[mk] * (1.0 - speech_blend) + vis_mouth[mk] * speech_blend

        # Smooth exponential transition per key (fast mouth ONLY during active speech lip-sync;
        # synchronized with eyebrows/eyes at rest so mouth never snaps to smile while angry/pouting fades!)
        r_expr = 1.0 - math.exp(-dt / 0.12)
        r_mouth_speech = 1.0 - math.exp(-dt / 0.025)
        r_blink = 1.0 - math.exp(-dt / 0.016)
        speech_lips = self._speech_active or self.mouth_open > 0.02
        for k in ALL_SHAPE_KEYS:
            if k in _MOUTH_KEYS:
                r = r_mouth_speech if speech_lips else r_expr
            elif "Blink" in k:
                r = r_blink
            else:
                r = r_expr
            self.weights[k] += (targets[k] - self.weights[k]) * r

        # ── Layer 5: Shader Blushing, Eye Wetness, Iris Scale, Sleep Zzz & Tear Physics ──
        r_fx = 1.0 - math.exp(-dt / 0.18)
        r_blush = 1.0 - math.exp(-dt / 0.28)
        r_heart = 1.0 - math.exp(-dt / 0.24)
        tgt_blush = float(preset.get("blush", 0.56)) + (0.06 * self._amp if self._speech_active else 0.0)
        if self.body.active_action in ("angry", "pout") and self.body.elapsed < 0.44:
            # Stage 5 of puffy-cheek choreography: blush rises smoothly right after cheeks puff!
            blush_stage = _smoothstep(0.16, 0.42, self.body.elapsed)
            tgt_blush = 0.72 + (tgt_blush - 0.72) * blush_stage
        elif self.body.active_action == "squeeze":
            # Rich rosy blush boost while adorably squished with fuller cheeks!
            tgt_blush = min(1.52, tgt_blush + 0.32 * self.weights.get("Cheek_Puff_Both", 0.0))
        self.blush_intensity += (tgt_blush - self.blush_intensity) * r_blush

        bt = preset.get("blush_tint", _BLUSH_PINK)
        self.blush_tint = (
            self.blush_tint[0] + (bt[0] - self.blush_tint[0]) * r_blush,
            self.blush_tint[1] + (bt[1] - self.blush_tint[1]) * r_blush,
            self.blush_tint[2] + (bt[2] - self.blush_tint[2]) * r_blush,
        )

        tgt_wet = float(preset.get("eye_wet", 0.0)) * emo_scale
        r_wet = 1.0 - math.exp(-dt / (0.22 if tgt_wet > self.eye_wetness else 0.45))
        self.eye_wetness += (tgt_wet - self.eye_wetness) * r_wet

        tgt_iscale = float(preset.get("iris_scale", 1.0))
        self.iris_scale += (tgt_iscale - self.iris_scale) * r_fx

        tgt_sleep_z = float(preset.get("sleep_z", 0.0))
        if self.body.active_action == "sleep" and self.body.elapsed < 2.2:
            # Fade Zzz in gently right as the sleepy yawn finishes and character falls asleep!
            tgt_sleep_z *= _smoothstep(1.55, 2.20, self.body.elapsed)
        self.sleep_z += (tgt_sleep_z - self.sleep_z) * r_fx

        # Transparent crystal sleeping nose bubble (ONLY during deep sleep; strictly 0 during crying/wake-up/awake!)
        in_deep_sleep = (
            active_emo == "sleeping"
            and not (self.body.active_action == "sleep" and self.body.elapsed < 1.95)
        )
        if in_deep_sleep:
            if not self._sleep_bubble_active:
                self._sleep_bubble_active = True
                self._sleep_bubble_t = 1.45  # start smoothly mid-budding so bubble appears gently right away!
            self._sleep_bubble_t += dt
            u_b = (self._sleep_bubble_t % 6.0) / 6.0
            if u_b < 0.12:
                k_b = _smoothstep(0.0, 0.12, u_b)
                b_sc = 0.024 + 0.048 * k_b
                b_al = 0.90 * k_b
                b_wb = 0.018 * math.sin(self._sleep_bubble_t * 3.0)
                b_lf = 0.0
                b_pp = 0.0
            elif u_b < 0.64:
                k_b = (u_b - 0.12) / 0.52
                sm_b = k_b * k_b * (3.0 - 2.0 * k_b)
                b_sc = 0.072 + 0.102 * sm_b + 0.008 * math.sin(self._sleep_bubble_t * 2.2)
                b_al = 0.96
                b_wb = 0.036 * math.sin(self._sleep_bubble_t * 2.6)
                b_lf = 0.34 * sm_b
                b_pp = 0.0
            elif u_b < 0.78:
                k_b = (u_b - 0.64) / 0.14
                b_sc = 0.174 + 0.016 * k_b
                b_al = 0.96
                b_wb = 0.090 * math.sin(k_b * math.pi * 3.0)
                b_lf = 0.34 + 0.44 * k_b
                b_pp = 0.0
            elif u_b < 0.86:
                p_b = (u_b - 0.78) / 0.08
                b_sc = 0.190 + 0.028 * p_b
                b_al = 0.96 * (1.0 - p_b)
                b_wb = 0.10
                b_lf = 0.78 + 0.14 * p_b
                b_pp = p_b
            else:
                b_sc, b_al, b_wb, b_lf, b_pp = 0.0, 0.0, 0.0, 0.0, 0.0
            self.sleep_bubble = (b_sc, b_al, b_wb, b_lf, b_pp)
        else:
            self._sleep_bubble_active = False
            prev_s, prev_a, prev_w, prev_l, prev_p = self.sleep_bubble
            if prev_a > 0.01:
                self.sleep_bubble = (prev_s, max(0.0, prev_a - dt * 4.5), prev_w, prev_l, prev_p)
            else:
                self.sleep_bubble = (0.0, 0.0, 0.0, 0.0, 0.0)

        tgt_star = float(preset.get("eye_star", 0.0)) * emo_scale
        self.eye_star += (tgt_star - self.eye_star) * r_heart

        tgt_heart_g = float(preset.get("eye_heart_glow", 0.0)) * emo_scale
        self.eye_heart_glow += (tgt_heart_g - self.eye_heart_glow) * r_heart

        tgt_bband = float(preset.get("blush_band", 0.0)) * emo_scale
        self.blush_band += (tgt_bband - self.blush_band) * r_blush

        tgt_anger = float(preset.get("anger_mark", 0.0)) * emo_scale
        self.anger_mark += (tgt_anger - self.anger_mark) * r_fx

        tgt_sweat = float(preset.get("sweat_drop", 0.0)) * emo_scale
        self.sweat_drop += (tgt_sweat - self.sweat_drop) * r_fx

        tgt_hover = _clamp((body_tf.offset_y - 0.06) / 0.14, 0.0, 1.0) if self.body.active_action == "float" else 0.0
        self.hover_ring += (tgt_hover - self.hover_ring) * r_fx

        tgt_hspark = float(preset.get("happy_sparkles", 0.0)) * emo_scale
        self.happy_sparkles += (tgt_hspark - self.happy_sparkles) * r_fx

        tgt_sheart = float(preset.get("shy_hearts", 0.0)) * emo_scale
        self.shy_hearts += (tgt_sheart - self.shy_hearts) * r_fx

        tgt_excl = float(preset.get("exclam_mark", 0.0)) * emo_scale
        self.exclam_mark += (tgt_excl - self.exclam_mark) * r_fx

        tgt_qmk = float(preset.get("quest_mark", 0.0)) * emo_scale
        self.quest_mark += (tgt_qmk - self.quest_mark) * r_fx

        tgt_fpuff = float(preset.get("frust_puff", 0.0)) * emo_scale
        self.frust_puff += (tgt_fpuff - self.frust_puff) * r_fx

        tgt_rglow = float(preset.get("relax_glow", 0.0)) * emo_scale
        self.relax_glow += (tgt_rglow - self.relax_glow) * r_fx

        tgt_disco = 1.0 if self.body.active_action == "dance" else 0.0
        self.disco_fx += (tgt_disco - self.disco_fx) * (1.0 - math.exp(-dt / 0.22))
        if self.disco_fx > 0.01:
            # Use active music player beat pulse when available, else lively 124 BPM dance pulse!
            mb = float(music_beat or 0.0)
            if mb <= 0.01:
                mb = 0.5 + 0.5 * math.sin(self.t * 13.0)
            self.music_beat += (_clamp(mb, 0.0, 1.0) - self.music_beat) * (1.0 - math.exp(-dt / 0.06))
        else:
            self.music_beat *= 0.85

        mt, ms = preset.get("mood", (_MOOD_DEFAULT, 0.0))
        self.mood_tint = (
            self.mood_tint[0] + (mt[0] - self.mood_tint[0]) * r_fx,
            self.mood_tint[1] + (mt[1] - self.mood_tint[1]) * r_fx,
            self.mood_tint[2] + (mt[2] - self.mood_tint[2]) * r_fx,
        )
        self.mood_strength += (float(ms) - self.mood_strength) * r_fx

        tgt_sparkle = float(preset.get("sparkle", 1.18)) + (0.16 * self._amp if self._speech_active else 0.0)
        self.sparkle += (tgt_sparkle - self.sparkle) * r_fx

        eg_val, eg_tint = _EXPRESSION_EYE_GLOW.get(active_emo, _EYE_GLOW_DEFAULT)
        # Smoothly suppress active eye glow & pupil sparkles when eyes close during sleeping/blinking!
        eye_closed_amt = max(
            float(self.weights.get("Eye_Blink_Both", 0.0)),
            float(self.weights.get("Eye_Happy_Closed", 0.0)) * 0.85,
        )
        if active_emo == "sleeping":
            tgt_eg = 0.0
        else:
            tgt_eg = float(eg_val) * max(0.0, 1.0 - max(0.0, eye_closed_amt - 0.60) / 0.35)
            if self._speech_active and active_emo not in ("sad", "disappointed", "sleepy", "sleeping"):
                tgt_eg = min(1.58, tgt_eg + 0.08 * self._amp)
        self.eye_glow += (tgt_eg - self.eye_glow) * r_fx
        self.eye_glow_tint = (
            self.eye_glow_tint[0] + (eg_tint[0] - self.eye_glow_tint[0]) * r_fx,
            self.eye_glow_tint[1] + (eg_tint[1] - self.eye_glow_tint[1]) * r_fx,
            self.eye_glow_tint[2] + (eg_tint[2] - self.eye_glow_tint[2]) * r_fx,
        )

        # Real-time cheek-hugging 3D anime teardrop physics!
        self.tears.step(dt, self.t, float(preset.get("tear_rate", 0.0)) * emo_scale, active_emo)

        # ── Layer 6: Expressive Head + Full-Body Motion, Breathing & Gaze ─────
        motion = preset.get("motion", "idle")
        b_freq = (
            2.6 if motion == "excited"
            else (0.88 if motion == "sleeping"
            else (1.05 if motion in ("sleepy", "calm", "relieved") else 1.55))
        )
        breath_wave = math.sin(self.t * b_freq)
        sway_wave = math.sin(self.t * 0.72)

        base_bob = 0.008 * (0.5 + 0.5 * breath_wave)
        extra_yaw = 0.0
        extra_pitch = 0.0
        extra_roll = 0.0
        emo_sx, emo_sy, emo_sz = 1.0, 1.0, 1.0

        if motion == "laugh":
            b = abs(math.sin(self.t * 8.5))
            base_bob += 0.038 * b
            extra_roll = 0.048 * math.sin(self.t * 8.5)
            extra_pitch = -0.025 * math.sin(self.t * 8.5)
            emo_sy = 1.0 + 0.032 * b - 0.020 * (1.0 - b)
            emo_sx = 1.0 + 0.022 * (1.0 - b) - 0.016 * b
        elif motion == "happy_bounce":
            b = abs(math.sin(self.t * 5.2))
            base_bob += 0.030 * b
            extra_roll = 0.032 * math.sin(self.t * 2.6)
            emo_sy = 1.0 + 0.024 * b
            emo_sx = 1.0 - 0.014 * b
        elif motion == "happy":
            b = abs(math.sin(self.t * 3.2))
            base_bob += 0.014 * b
            extra_roll = 0.018 * math.sin(self.t * 1.6)
        elif motion == "excited":
            b = abs(math.sin(self.t * 6.8))
            base_bob += 0.036 * b
            extra_roll = 0.028 * math.sin(self.t * 3.4)
            emo_sy = 1.0 + 0.032 * b
            emo_sx = 1.0 - 0.020 * b
        elif motion == "cry":
            base_bob += 0.009 * abs(math.sin(self.t * 4.8))
            extra_pitch = 0.018 * math.sin(self.t * 4.8) + 0.006 * math.sin(self.t * 21.0)
            extra_roll = 0.016 * math.sin(self.t * 2.4)
        elif motion == "deep_cry":
            base_bob += 0.016 * abs(math.sin(self.t * 6.5))
            extra_pitch = 0.028 * math.sin(self.t * 6.5) + 0.010 * math.sin(self.t * 24.0)
            extra_yaw = 0.032 * math.sin(self.t * 3.2) + 0.008 * math.sin(self.t * 19.0)
        elif motion in ("shy", "embarrassed"):
            f_s = 3.6 if motion == "embarrassed" else 2.4
            extra_roll = 0.030 * math.sin(self.t * f_s)
            extra_yaw = 0.026 * math.sin(self.t * f_s * 0.5)
        elif motion == "nervous":
            extra_yaw = 0.014 * math.sin(self.t * 15.0)
            extra_roll = 0.010 * math.sin(self.t * 11.0)
        elif motion == "shock":
            extra_yaw = 0.018 * math.sin(self.t * 24.0)
        elif motion == "angry":
            # Gentle cute huff breathing only — NEVER stretches the cube!
            huff = 0.5 + 0.5 * math.sin(self.t * 4.2)
            base_bob += 0.008 * huff
            extra_roll = 0.012 * math.sin(self.t * 4.2)
            emo_sy = 1.0 - 0.010 * huff
            emo_sx = 1.0 + 0.008 * huff
        elif motion == "sleeping":
            # Gentle peaceful sleep breathing & subtle floating bob
            br_s = math.sin(self.t * 0.82)
            base_bob = 0.010 + 0.009 * (0.5 + 0.5 * br_s)
            emo_sy = 1.0 + 0.018 * br_s
            emo_sx = 1.0 - 0.011 * br_s
            extra_pitch = 0.018 * br_s
            extra_roll = 0.016 * math.sin(self.t * 0.42)
        elif motion == "yawning":
            yw = 0.5 + 0.5 * math.sin(self.t * 1.4)
            emo_sy = 1.0 + 0.048 * yw
            emo_sx = 1.0 - 0.028 * yw
            extra_pitch = -0.028 * yw
        elif motion == "pout":
            # Gentle cute pout sway — NEVER stretches overall cube proportions!
            pw = math.sin(self.t * 2.8)
            emo_sx = 1.0 + 0.010 * (0.5 + 0.5 * pw)
            emo_sy = 1.0 - 0.008 * (0.5 + 0.5 * pw)
            extra_roll = 0.020 * pw

        self.breath_scale = 1.0 + 0.008 * breath_wave
        self.bob_y = base_bob
        self.scale_x = self.breath_scale * emo_sx * body_tf.scale_x
        self.scale_y = self.breath_scale * emo_sy * body_tf.scale_y
        self.scale_z = self.breath_scale * emo_sz * body_tf.scale_z
        self.offset_x = body_tf.offset_x
        self.offset_y = max(0.0, base_bob + body_tf.offset_y)
        self.offset_z = body_tf.offset_z

        # Gaze target
        if self._cursor_active:
            self._cursor_ttl -= dt
            if self._cursor_ttl <= 0.0:
                self._cursor_active = False
        if self._glance_ttl > 0.0:
            self._glance_ttl -= dt

        gx_bias, gy_bias = preset["gaze_bias"]
        if self._glance_ttl > 0.0:
            tgt_gx, tgt_gy = self._glance_x, self._glance_y
        elif active_emo in ("thinking", "shy", "blushing", "embarrassed", "sarcastic", "nervous"):
            dart = 0.08 * math.sin(self.t * 4.5) if active_emo in ("embarrassed", "nervous") else 0.04 * math.sin(self.t * 0.9)
            tgt_gx = gx_bias + dart
            tgt_gy = gy_bias + 0.02 * math.cos(self.t * 0.7)
        elif self._cursor_active:
            tgt_gx = _clamp(self._cursor_x * 0.45 + gx_bias * 0.4, -0.58, 0.58)
            tgt_gy = _clamp(-self._cursor_y * 0.36 + gy_bias * 0.4, -0.40, 0.40)
        else:
            self._idle_gaze_timer -= dt
            if self._idle_gaze_timer <= 0.0:
                self._idle_gaze_timer = random.uniform(2.2, 4.8)
                if active_emo in ("listening", "speaking", "crying", "deep_crying"):
                    self._idle_gaze_x = random.uniform(-0.07, 0.07)
                    self._idle_gaze_y = random.uniform(-0.04, 0.05)
                else:
                    self._idle_gaze_x = random.uniform(-0.18, 0.18)
                    self._idle_gaze_y = random.uniform(-0.09, 0.11)
            tgt_gx = _clamp(self._idle_gaze_x + gx_bias, -0.58, 0.58)
            tgt_gy = _clamp(self._idle_gaze_y + gy_bias, -0.40, 0.40)

        r_gaze = 1.0 - math.exp(-dt / 0.070)
        self.gaze_x += (tgt_gx - self.gaze_x) * r_gaze
        self.gaze_y += (tgt_gy - self.gaze_y) * r_gaze

        # Head pose target (expression + motion + body animation + idle sway + speech nod + cursor)
        pyaw, ppitch, proll = preset["pose"]
        speech_nod = -0.022 * self._amp * math.sin(self.t * 13.5) if self._speech_active else 0.0
        c_yaw = self._cursor_x * 0.10 if self._cursor_active else 0.0
        c_pitch = self._cursor_y * 0.06 if self._cursor_active else 0.0

        # Keep explicit Tilt Left / Tilt Right 100% symmetric & drift-free around exact center pivot!
        if self.body.active_action in ("tilt_left", "tilt_right"):
            tgt_yaw = c_yaw * 0.25
            tgt_pitch = speech_nod * 0.3 + c_pitch * 0.25
            tgt_roll = body_tf.roll
        else:
            tgt_yaw = pyaw * emo_scale + extra_yaw + body_tf.yaw + 0.026 * sway_wave + c_yaw
            tgt_pitch = ppitch * emo_scale + extra_pitch + body_tf.pitch + 0.012 * breath_wave + speech_nod + c_pitch
            tgt_roll = proll * emo_scale + extra_roll + body_tf.roll + 0.014 * math.cos(self.t * 0.58)

        r_pose = 1.0 - math.exp(-dt / 0.12)
        self.yaw += (tgt_yaw - self.yaw) * r_pose
        self.pitch += (tgt_pitch - self.pitch) * r_pose
        self.roll += (tgt_roll - self.roll) * r_pose

        return self.weights

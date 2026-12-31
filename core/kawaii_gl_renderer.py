# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/kawaii_gl_renderer.py — Real-Time GPU OpenGL 3.3 Core Renderer for the
User's Blender Kawaii 3D Companion (`White_Emoji_Expressive_Character_Colored.blend`).

Zero external OpenGL packages required: uses PyQt6's built-in `QOpenGLContext`,
`QOffscreenSurface`, `QOpenGLFramebufferObject` (2x MSAA), `QOpenGLShaderProgram`,
`QOpenGLTexture`, and standard `ctypes` bindings to Windows `opengl32` / WGL procs.

Engineered to match the user's TARGET IMAGE 2 with vibrant HDR-style lighting:
  1. Deep midnight-indigo galaxy cosmos with vivid cyan & neon-purple diagonal
     light beams, sparkling 4-point diamond stars, glowing pink/blue/violet
     floating hearts, and a true silhouette-synced HDR outer neon bloom halo
     (electric cyan top -> vibrant violet sides -> glowing pastel pink bottom!).
  2. Vibrant colorful mirrored purple glass floor seamlessly kissing the bottom
     of the character with glowing pink-lavender reflection.
  3. All 26 real Blender meshes with real-time 36-shape-key vertex morphing:
     - Jewel-like translucent periwinkle-lavender glass-jelly body with bright
       electric-cyan crown wash, crisp curved upper-left glossy glass ribbon,
       and razor-clean illuminated white perimeter rim.
     - Adorable compact anime eyes (`0.865x` proportional framing) with deep
       velvet midnight-indigo upper iris, vibrant sapphire-blue/royal-violet
       ring, glowing neon-magenta lower crescent, crisp white catchlights,
       4-point stars, pink heart catchlight, and sleek `0.82x` dark-indigo brows.
     - Vivid glowing coral-pink cheek blush + crisp `///` ticks + outer mini heart.
     - Radiant glowing orchid-pink smiling mouth + soft pink lower-lip underglow.
     - Real-time 3D anime crying tears (watery lower-eyelid meniscus + 12 glossy
       crystal falling teardrops rolling down the cheeks).
"""
from __future__ import annotations

import ctypes
import math
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtGui import (
    QImage, QMatrix4x4, QOffscreenSurface, QOpenGLContext, QSurfaceFormat,
    QVector3D,
)
from PyQt6.QtOpenGL import (
    QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat,
    QOpenGLShader, QOpenGLShaderProgram, QOpenGLTexture,
)

from core.blend_loader import BlendScene, MeshPart, load_kawaii_scene

# OpenGL constants
GL_COLOR_BUFFER_BIT = 0x00004000
GL_DEPTH_BUFFER_BIT = 0x00000100
GL_DEPTH_TEST = 0x0B71
GL_BLEND = 0x0BE2
GL_SRC_ALPHA = 0x0302
GL_ONE_MINUS_SRC_ALPHA = 0x0303
GL_ONE = 0x0001
GL_CULL_FACE = 0x0B44
GL_TRIANGLES = 0x0004
GL_UNSIGNED_INT = 0x1405
GL_FLOAT = 0x1406
GL_FALSE = 0
GL_TRUE = 1
GL_ARRAY_BUFFER = 0x8892
GL_ELEMENT_ARRAY_BUFFER = 0x8893
GL_STATIC_DRAW = 0x88E4
GL_DYNAMIC_DRAW = 0x88E8
GL_TEXTURE0 = 0x84C0
GL_TEXTURE_2D = 0x0DE1
GL_MULTISAMPLE = 0x809D

# Eye, brow & facial anchor constants matching TARGET IMAGE 2's exact kawaii ratios
# All facial elements are anchored in Head_Mesh local 3D space so they follow scale/tilt/bounce/float!
_EYE_SCALE = 0.865
_EYE_SHIFT_Y = 0.028
_EYE_SHIFT_IN = 0.016   # gently tucked inward from outer cheeks for extra cute blush space!
_BROW_SCALE = 0.820
_BROW_SHIFT_Y = -0.042
_BLUSH_ANCHOR_X = 0.720 # symmetrical cheek apple anchor directly under each eye (safe 0.62 inside 1.34 edge!)
_BLUSH_ANCHOR_Y = -0.600
_FOREHEAD_ANGER_ANCHOR = (0.80, 0.56, 0.688)  # local 3D upper-right forehead space (hugs Head_Mesh!)
_NOSE_BUBBLE_ANCHOR = (0.022, -0.448, 0.720)  # anchored directly at actual Blender Nose mesh (0, -0.465, 0.689), clear of mouth!

# ── Shaders ───────────────────────────────────────────────────────────────────

_BG_VERT = """#version 330 core
layout(location = 0) in vec2 aPos;
out vec2 vUV;
void main() {
    vUV = aPos * 0.5 + 0.5;
    gl_Position = vec4(aPos, 0.999, 1.0);
}
"""


def _generate_galaxy_backdrop_image(w: int = 512, h: int = 384) -> QImage:
    """Pre-compute IMAGE 2's deep midnight royal-blue sky, silky neon aurora streaks & cosmic starfield."""
    xs = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
    ys = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]  # row 0 = bottom (v=0)

    def _sstep(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
        t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
        return t * t * (3.0 - 2.0 * t)

    # ── DEEP RICH MIDNIGHT SAPPHIRE-NAVY SKY (exact IMAGE 2 dark-blue depth & high contrast!) ──
    c_top = np.array([0.008, 0.010, 0.072], dtype=np.float32)   # Deep cosmic midnight navy-blue
    c_mid = np.array([0.020, 0.024, 0.155], dtype=np.float32)   # Rich dark sapphire night sky
    c_bot = np.array([0.062, 0.052, 0.315], dtype=np.float32)   # Luminous indigo-royal horizon mist
    k1 = _sstep(1.0, 0.34, ys)[:, :, None]
    k2 = _sstep(0.34, 0.105, ys)[:, :, None]
    col = c_top * (1.0 - k1) + c_mid * k1
    col = col * (1.0 - k2) + c_bot * k2
    col = np.broadcast_to(col, (h, w, 3)).copy()

    # Controlled atmospheric indigo-violet nebula clouds tucked along left/right sky (keeps deep dark navy intact!)
    neb_l = np.exp(-np.hypot((xs - 0.07) * 1.65, (ys - 0.50) * 1.25) * 2.55)[:, :, None]
    neb_r = np.exp(-np.hypot((xs - 0.93) * 1.65, (ys - 0.46) * 1.25) * 2.55)[:, :, None]
    neb_bl = np.exp(-np.hypot((xs - 0.14) * 1.85, (ys - 0.20) * 2.40) * 2.75)[:, :, None]
    neb_br = np.exp(-np.hypot((xs - 0.87) * 1.85, (ys - 0.20) * 2.40) * 2.75)[:, :, None]
    col += np.array([0.15, 0.05, 0.46], dtype=np.float32) * neb_l * 0.58
    col += np.array([0.19, 0.05, 0.52], dtype=np.float32) * neb_r * 0.62
    col += np.array([0.18, 0.08, 0.56], dtype=np.float32) * (neb_bl + neb_br) * 0.48

    # Silky, feathered glowing neon aurora ribbons matching IMAGE 2's dreamy left & right cosmic streaks!
    dl_v = np.abs((xs - 0.105) * 1.42 - (ys - 0.64) * 0.52)
    b_lv = (np.exp(-dl_v * 11.5) * _sstep(0.28, 0.66, ys) * _sstep(1.00, 0.56, ys))[:, :, None]
    dl_c = np.abs((xs - 0.068) * 1.50 - (ys - 0.57) * 0.56)
    b_lc = (np.exp(-dl_c * 24.0) * _sstep(0.38, 0.60, ys) * _sstep(0.84, 0.54, ys))[:, :, None]
    dl_arc = np.abs((xs - 0.09) * 0.88 + (ys - 0.22) * 1.10 - 0.05)
    b_larc = (np.exp(-dl_arc * 12.0) * _sstep(0.08, 0.22, ys) * _sstep(0.42, 0.20, ys) * _sstep(0.30, 0.05, xs))[:, :, None]
    col += np.array([0.34, 0.11, 0.78], dtype=np.float32) * b_lv * 0.56
    col += np.array([0.04, 0.76, 1.00], dtype=np.float32) * b_lc * 0.72
    col += np.array([0.30, 0.14, 0.76], dtype=np.float32) * b_larc * 0.46

    dr_v = np.abs((xs - 0.905) * 1.42 - (ys - 0.66) * 0.52)
    b_rv = (np.exp(-dr_v * 11.5) * _sstep(0.34, 0.68, ys) * _sstep(1.00, 0.58, ys))[:, :, None]
    dr_c = np.abs((xs - 0.880) * 1.50 - (ys - 0.62) * 0.56)
    b_rc = (np.exp(-dr_c * 24.0) * _sstep(0.44, 0.64, ys) * _sstep(0.88, 0.58, ys))[:, :, None]
    dr_m = np.abs((xs - 0.945) * 1.38 - (ys - 0.36) * 0.58)
    b_rm = (np.exp(-dr_m * 13.5) * _sstep(0.16, 0.42, ys) * _sstep(0.66, 0.34, ys))[:, :, None]
    col += np.array([0.38, 0.11, 0.82], dtype=np.float32) * b_rv * 0.56
    col += np.array([0.06, 0.74, 1.00], dtype=np.float32) * b_rc * 0.66
    col += np.array([0.52, 0.14, 0.92], dtype=np.float32) * b_rm * 0.58

    # Extend smooth deep sapphire-indigo mist smoothly down to y=0 (live glass floor & reflection rendered dynamically in _BG_FRAG!)
    bot_mist = _sstep(0.24, 0.0, ys)[:, :, None]
    col = col * (1.0 - 0.35 * bot_mist) + np.array([0.045, 0.050, 0.260], dtype=np.float32) * (0.35 * bot_mist)

    # Crisp sparkling cosmic starfield & glowing micro-stars (dense jewel-like dots in dark-blue sky & glass floor!)
    rng = np.random.default_rng(77)
    for _ in range(210):
        sx = float(rng.uniform(0.010, 0.990))
        sy = float(rng.uniform(0.012, 0.990))
        rad = float(rng.uniform(0.0014, 0.0044))
        bright = float(rng.uniform(0.55, 1.05))
        rv = rng.random()
        if rv > 0.64:
            halo_tint = np.array([0.22, 0.84, 1.00], dtype=np.float32)
        elif rv > 0.34:
            halo_tint = np.array([1.00, 0.52, 0.88], dtype=np.float32)
        elif rv > 0.14:
            halo_tint = np.array([1.00, 0.78, 0.68], dtype=np.float32)
        else:
            halo_tint = np.array([0.74, 0.62, 1.00], dtype=np.float32)
        ix0, ix1 = max(0, int((sx - rad * 5.2) * w)), min(w, int((sx + rad * 5.2) * w) + 1)
        iy0, iy1 = max(0, int((sy - rad * 5.2) * h)), min(h, int((sy + rad * 5.2) * h) + 1)
        dx = xs[0, ix0:ix1][None, :] - sx
        dy = ys[iy0:iy1, 0][:, None] - sy
        d2 = dx * dx + dy * dy
        core = np.exp(-d2 / (rad * rad * 0.18))[:, :, None]
        halo = np.exp(-d2 / (rad * rad * 2.15))[:, :, None]
        col[iy0:iy1, ix0:ix1] += (
            np.array([1.0, 0.98, 1.0], dtype=np.float32) * core * 0.95
            + halo_tint * halo * 0.44
        ) * bright

    rgb = np.clip(col * 255.0, 0.0, 255.0).astype(np.uint8)
    rgba = np.empty((h, w, 4), dtype=np.uint8)
    rgba[:, :, :3] = rgb
    rgba[:, :, 3] = 255
    rgba = np.ascontiguousarray(rgba)
    img = QImage(rgba.data, w, h, w * 4, QImage.Format.Format_RGBA8888)
    return img.copy()


_BG_FRAG = """#version 330 core
in vec2 vUV;
out vec4 FragColor;

uniform float uTime;
uniform float uAspect;
uniform float uAmp;
uniform float uSparkle;
uniform vec3 uMoodTint;
uniform float uMoodStrength;
uniform vec4 uHeadBox;
uniform float uFloorUV;
uniform float uBlush;
uniform float uSleepZ;
uniform float uAngerMark;
uniform float uSweatDrop;
uniform float uHoverRing;
uniform float uHappySparkles;
uniform float uShyHearts;
uniform float uExclamMark;
uniform float uQuestMark;
uniform float uFrustPuff;
uniform float uRelaxGlow;
uniform float uDisco;
uniform float uMusicBeat;
uniform sampler2D uBgTex;

float sdSeg2D(vec2 p, vec2 a, vec2 b) {
    vec2 pa = p - a, ba = b - a;
    float h = clamp(dot(pa, ba) / max(1e-5, dot(ba, ba)), 0.0, 1.0);
    return length(pa - ba * h);
}

float sdLetterZ(vec2 p, float r) {
    float d1 = sdSeg2D(p, vec2(-r,  r), vec2( r,  r));
    float d2 = sdSeg2D(p, vec2( r,  r), vec2(-r, -r));
    float d3 = sdSeg2D(p, vec2(-r, -r), vec2( r, -r));
    return min(d1, min(d2, d3));
}

// Lightweight glowing anime music note (eighth note) SDF for Disco Dance (0 cost unless uDisco > 0!)
float sdMusicNote(vec2 p, float s) {
    vec2 q = p / s;
    float head = length(vec2(q.x + 0.22, (q.y + 0.45) * 1.25)) - 0.30;
    float stem = sdSeg2D(q, vec2(0.05, -0.40), vec2(0.05, 0.58)) - 0.075;
    float flag = sdSeg2D(q, vec2(0.05, 0.56), vec2(0.46, 0.30)) - 0.08;
    return min(head, min(stem, flag)) * s;
}

// Lightweight glowing question mark SDF for Thinking / Curious (0 cost unless uQuestMark > 0!)
float sdQuestionMark(vec2 p, float s) {
    vec2 q = p / s;
    vec2 c = q - vec2(0.0, 0.36);
    float dArc = abs(length(c) - 0.34);
    if (c.y < -0.05 && c.x < 0.02) {
        dArc = min(length(c - vec2(-0.34, 0.0)), length(c - vec2(0.02, -0.34)));
    }
    float stem = sdSeg2D(q, vec2(0.0, 0.02), vec2(0.0, -0.26));
    float dotB = length(q - vec2(0.0, -0.58)) - 0.09;
    return min(min(dArc, stem) - 0.09, dotB) * s;
}

float sdHeart(vec2 p) {
    p.x = abs(p.x);
    if (p.y + p.x > 1.0)
        return sqrt(dot(p - vec2(0.25, 0.75), p - vec2(0.25, 0.75))) - sqrt(2.0) / 4.0;
    return sqrt(min(
        dot(p - vec2(0.0, 1.0), p - vec2(0.0, 1.0)),
        dot(p - 0.5 * max(p.x + p.y, 0.0), p - 0.5 * max(p.x + p.y, 0.0))
    )) * sign(p.x - p.y);
}

float sdRoundBox(vec2 p, vec2 b, float r) {
    vec2 q = abs(p) - b + vec2(r);
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

// Razor-sharp glowing neon 4-point star (bright luminous pinpoint core + sharp rays + diamond glint + soft outer glow!)
vec3 neonStar4(vec2 uv, vec2 pos, float sz, float twinkle, vec3 haloCol) {
    vec2 d = (uv - pos) * vec2(uAspect, 1.0);
    if (abs(d.x) > sz * 4.8 || abs(d.y) > sz * 4.8) return vec3(0.0);
    float dist2 = dot(d, d);
    float invSz2 = 1.0 / max(1e-6, sz * sz);
    // Bright luminous crisp center (never a blurry blob)
    float core      = exp(-dist2 * invSz2 * 21.0);
    float tightHalo = exp(-dist2 * invSz2 * 1.95);
    float outerGlow = exp(-dist2 * invSz2 * 0.42);
    // Sharp tapered 4-point primary rays + delicate 45-deg diamond micro-glint
    float rayX = exp(-abs(d.y) / (sz * 0.056)) * exp(-abs(d.x) / (sz * 1.32));
    float rayY = exp(-abs(d.x) / (sz * 0.056)) * exp(-abs(d.y) / (sz * 1.32));
    vec2 dd = vec2(d.x + d.y, d.x - d.y) * 0.70710678;
    float diag = exp(-abs(dd.y) / (sz * 0.072)) * exp(-abs(dd.x) / (sz * 0.40))
               + exp(-abs(dd.x) / (sz * 0.072)) * exp(-abs(dd.y) / (sz * 0.40));
    vec3 whiteSpark = vec3(1.00, 0.99, 1.00) * (core * 1.55 + 0.94 * (rayX + rayY) + 0.34 * diag);
    vec3 neonAura   = haloCol * (tightHalo * 0.88 + outerGlow * 0.40 + 0.46 * (rayX + rayY) + 0.16 * diag);
    return (whiteSpark + neonAura) * twinkle;
}

// Luminous 3D glowing neon heart (bright pink-white center + soft glossy lobe highlight + smooth layered outer glow!)
vec3 blendGlowingHeart(vec3 bgCol, vec2 hp, vec3 baseCol, vec3 glowCol, float pulseLum, float fade) {
    float sd = sdHeart(hp);
    float fill = smoothstep(0.055, -0.055, sd);
    float innerBright = smoothstep(-0.02, -0.44, sd);
    float rimLight = smoothstep(0.06, -0.10, sd) * (1.0 - smoothstep(-0.08, -0.26, sd));
    float specLobe = exp(-dot(hp - vec2(-0.26, 0.72), hp - vec2(-0.26, 0.72)) * 22.0);
    vec3 centerCol = mix(baseCol * 1.18, vec3(1.00, 0.93, 0.99), 0.60);
    vec3 heartBody = mix(baseCol * 0.96, centerCol, innerBright);
    heartBody += vec3(1.00, 0.96, 1.00) * specLobe * 0.56;
    heartBody += glowCol * rimLight * 0.36;
    heartBody *= (0.94 + 0.14 * pulseLum);
    float tightHalo = exp(-max(sd, 0.0) * 5.0) * 0.86;
    float softHalo  = exp(-max(sd, 0.0) * 1.85) * 0.42;
    vec3 outCol = mix(bgCol, clamp(heartBody, 0.0, 1.45), fill * fade * 0.96);
    outCol += glowCol * (tightHalo + softHalo) * pulseLum * fade * 0.72;
    return outCol;
}

void main() {
    vec2 uv = vUV;
    vec3 col = texture(uBgTex, uv).rgb;

    // ── SILKY NEON OUTER BLOOM HALO (tight jewel aura keeping IMAGE 2's deep dark-blue sky rich!) ──
    vec2 hpBox = (uv - uHeadBox.xy) * vec2(uAspect, 1.0);
    vec2 bExt = vec2(uHeadBox.z * uAspect, uHeadBox.w);
    float dBox = max(sdRoundBox(hpBox, bExt, min(bExt.x, bExt.y) * 0.34), 0.0);

    float tightBloom = exp(-dBox * 29.0);
    float midBloom   = exp(-dBox * 12.0);

    float yRel = clamp(hpBox.y / max(0.05, bExt.y), -1.0, 1.0);
    vec3 cyanTop  = vec3(0.02, 0.82, 1.00);
    vec3 blueMid  = mix(vec3(0.30, 0.20, 0.96), uMoodTint, uMoodStrength * 0.45);
    vec3 pinkBot  = vec3(0.98, 0.34, 0.88);

    vec3 haloCol = mix(blueMid, cyanTop, smoothstep(0.18, 0.86, yRel));
    haloCol = mix(haloCol, pinkBot, smoothstep(-0.22, -0.86, yRel));

    float pulse = 1.0 + 0.13 * uAmp;
    float aboveFloor = smoothstep(uFloorUV - 0.012, uFloorUV + 0.018, uv.y);
    col += haloCol * (tightBloom * 0.56 + midBloom * 0.19) * pulse * aboveFloor;

    // ── TEMPORARY DISCO ENVIRONMENT (ONLY active while Dancing; restores exact original galaxy when stopped!) ──
    if (uDisco > 0.02) {
        float beatP = 0.65 + 0.55 * uMusicBeat;
        vec2 pL = uv - vec2(0.06, 1.04);
        vec2 pR = uv - vec2(0.94, 1.04);
        vec2 pC = uv - vec2(0.50, 1.08);
        float aL = atan(pL.x, -pL.y);
        float aR = atan(pR.x, -pR.y);
        float aC = atan(pC.x, -pC.y);
        float beam1 = exp(-pow((aL - (0.38 + 0.28 * sin(uTime * 2.6))) / 0.14, 2.0));
        float beam2 = exp(-pow((aR - (-0.38 + 0.28 * cos(uTime * 2.9))) / 0.14, 2.0));
        float beam3 = exp(-pow((aC - (0.34 * sin(uTime * 3.4 + 1.2))) / 0.16, 2.0));
        vec3 dCol1 = mix(vec3(1.00, 0.18, 0.72), vec3(1.00, 0.78, 0.18), 0.5 + 0.5 * sin(uTime * 3.0));
        vec3 dCol2 = mix(vec3(0.08, 0.90, 1.00), vec3(0.72, 0.22, 1.00), 0.5 + 0.5 * cos(uTime * 2.7));
        vec3 dCol3 = mix(vec3(0.35, 1.00, 0.55), vec3(1.00, 0.30, 0.85), 0.5 + 0.5 * sin(uTime * 4.1));
        float vAtten = smoothstep(0.05, 0.85, uv.y);
        col += (dCol1 * beam1 + dCol2 * beam2 + dCol3 * beam3 * 0.82) * 0.42 * beatP * vAtten * uDisco;
        col += mix(dCol1, dCol2, 0.5 + 0.5 * sin(uTime * 4.5)) * midBloom * 0.32 * uMusicBeat * uDisco * aboveFloor;
    }

    // ── SOFT RELAXED AMBIENT GLOW & TRANQUIL FLOATING MOTES (0 cost unless Relaxed!) ──
    if (uRelaxGlow > 0.02) {
        col += vec3(0.24, 0.68, 0.96) * midBloom * 0.24 * uRelaxGlow * aboveFloor;
        for (int ri = 0; ri < 4; ri++) {
            float fr = float(ri);
            float cyc = fract(uTime * 0.14 + fr * 0.25);
            vec2 rpos = vec2(
                (ri < 2) ? (0.10 + 0.08 * fr + 0.02 * sin(uTime + fr)) : (0.82 + 0.06 * (fr - 2.0) + 0.02 * cos(uTime + fr)),
                0.24 + 0.62 * cyc
            );
            float fade = smoothstep(0.0, 0.25, cyc) * smoothstep(1.0, 0.72, cyc) * uRelaxGlow;
            vec2 dp = (uv - rpos) * vec2(uAspect, 1.0);
            float g = exp(-dot(dp, dp) / 0.00028);
            col += vec3(0.55, 0.92, 1.00) * g * 0.85 * fade;
        }
    }

    // ── TRUE DARK-BLUE POLISHED GLASS FLOOR + SOFT BLURRED TRANSLUCENT REFLECTION (ZERO "BODY/SHOULDERS" LOOK!) ──
    float floorY = uFloorUV;
    if (uv.y < floorY + 0.03) {
        float floorMask = smoothstep(floorY + 0.024, floorY - 0.014, uv.y);
        float dY = max(0.0, floorY - uv.y);
        float normY = clamp(dY / max(0.08, floorY), 0.0, 1.0);

        vec3 glassFloor = mix(vec3(0.072, 0.086, 0.375), vec3(0.012, 0.016, 0.130), sqrt(normY));
        float sl = (uv.x - 0.14) * 3.2;
        float sr = (uv.x - 0.86) * 3.2;
        glassFloor += vec3(0.10, 0.26, 0.74) * (exp(-sl * sl) + exp(-sr * sr)) * exp(-normY * 1.8) * 0.32;

        float rippleX = 0.0045 * sin(dY * 140.0 - uTime * 2.1) * smoothstep(0.0, 0.08, dY);
        float reflHH = uHeadBox.w * 0.74;
        vec2 reflHalf = vec2(uHeadBox.z * uAspect, reflHH);
        vec2 rp = (vec2(uv.x + rippleX, uv.y) - vec2(uHeadBox.x, floorY - reflHH)) * vec2(uAspect, 1.0);
        float sdRefl = sdRoundBox(rp, reflHalf, min(reflHalf.x, reflHalf.y) * 0.36);

        float blurR = 0.028 + normY * 0.140;
        float reflShape = smoothstep(blurR, -blurR * 0.52, sdRefl);
        float reflRim   = exp(-abs(sdRefl) / (0.016 + normY * 0.080));
        float vFade = exp(-normY * 1.95) * (1.0 - normY * 0.32);

        vec3 reflTint = mix(vec3(0.46, 0.38, 0.96), vec3(0.18, 0.22, 0.68), smoothstep(0.0, 0.78, normY));

        float cheekX = (abs(uv.x - uHeadBox.x) - uHeadBox.z * 0.53) / max(0.04, uHeadBox.z * 0.32);
        float cheekY = (normY - 0.22) / 0.34;
        float cheekRefl = exp(-(cheekX * cheekX + cheekY * cheekY)) * clamp(uBlush, 0.25, 1.10);
        reflTint = mix(reflTint, vec3(0.96, 0.36, 0.80), clamp(cheekRefl * 0.52, 0.0, 0.60));

        float mouthX = (uv.x - uHeadBox.x) / max(0.03, uHeadBox.z * 0.25);
        float mouthY = (normY - 0.14) / 0.26;
        reflTint += vec3(0.96, 0.44, 0.92) * exp(-(mouthX * mouthX + mouthY * mouthY)) * 0.38;

        vec3 rimGlow = mix(vec3(0.86, 0.68, 1.00), vec3(0.36, 0.58, 1.00), normY) * reflRim * 0.34;
        float waveGlint = 0.5 + 0.5 * sin(dY * 180.0 - uTime * 2.0 + uv.x * 9.0);
        vec3 glint = mix(vec3(0.16, 0.48, 1.00), vec3(0.92, 0.44, 0.96), reflShape) * waveGlint * (0.024 + 0.046 * reflShape) * vFade;

        vec3 finalFloor = glassFloor + col * 0.20 + (reflTint * reflShape * 0.52 + rimGlow) * vFade + glint;
        // Subtle glowing neon hover ring directly beneath floating cube (0 cost when uHoverRing == 0!)
        if (uHoverRing > 0.02) {
            vec2 hrp = vec2((uv.x - uHeadBox.x) / max(0.08, uHeadBox.z * 0.92), (floorY - uv.y - 0.018) / 0.032);
            float hrad = length(hrp);
            float pulseR = 1.0 + 0.05 * sin(uTime * 3.8);
            float ring1 = exp(-pow((hrad - 0.74 * pulseR) / 0.11, 2.0));
            float ring2 = exp(-pow((hrad - 1.10 * pulseR) / 0.14, 2.0)) * 0.75;
            float coreGlow = exp(-hrad * hrad * 1.35) * 0.48;
            vec3 hCol = mix(vec3(0.28, 0.92, 1.00), vec3(1.00, 0.46, 1.00), clamp(hrad * 0.68, 0.0, 1.0));
            finalFloor += hCol * (ring1 * 1.25 + ring2 * 0.95 + coreGlow) * uHoverRing;
        }
        // Pulsing disco reflection glow across floor while Dancing (0 cost unless uDisco > 0!)
        if (uDisco > 0.02) {
            float tile = 0.5 + 0.5 * sin(uv.x * 26.0 + uTime * 5.0) * cos(normY * 14.0 - uTime * 3.5);
            vec3 dFloor = mix(vec3(1.00, 0.22, 0.78), vec3(0.12, 0.88, 1.00), 0.5 + 0.5 * sin(uv.x * 9.0 - uTime * 3.2));
            finalFloor += dFloor * (0.12 + 0.22 * tile * (0.6 + 0.4 * uMusicBeat)) * exp(-normY * 1.4) * uDisco;
        }
        col = mix(col, finalFloor, floorMask * 0.93);
    }

    // Soft glowing horizon mist & delicate luminous white-pink contact seam ONLY directly beneath character width!
    float dyH = abs(uv.y - floorY);
    if (dyH < 0.12) {
        float underChar = smoothstep(uHeadBox.z * 1.10, uHeadBox.z * 0.60, abs(uv.x - uHeadBox.x));
        float hMist = exp(-dyH * 26.0);
        float hSeam = exp(-dyH * 88.0);
        col += vec3(0.14, 0.24, 0.72) * hMist * 0.14;
        col += vec3(0.92, 0.48, 1.00) * hMist * underChar * 0.30;
        col += vec3(1.00, 0.88, 1.00) * hSeam * underChar * 0.44;
    }

    // ── FEATURED GLOWING NEON JEWEL STARS (const table for zero GPU register spill; negative y = floorY fraction!) ──
    const vec3 sData[16] = vec3[16](
        vec3(0.078,  0.692, 0.015), vec3(0.196,  0.938, 0.014), vec3(0.785,  0.944, 0.012),
        vec3(0.968,  0.880, 0.011), vec3(0.106,  0.362, 0.013), vec3(0.966,  0.625, 0.011),
        vec3(0.876,  0.362, 0.015), vec3(0.128, -0.620, 0.013), vec3(0.848, -0.620, 0.013),
        vec3(0.285,  0.958, 0.010), vec3(0.948, -0.360, 0.010), vec3(0.042,  0.910, 0.010),
        vec3(0.058, -0.360, 0.010), vec3(0.918,  0.682, 0.012), vec3(0.702,  0.928, 0.010),
        vec3(0.898, -0.510, 0.009)
    );
    for (int i = 0; i < 16; i++) {
        float sz = sData[i].z;
        vec2 sp = vec2(sData[i].x, (sData[i].y < 0.0) ? (-sData[i].y * floorY) : sData[i].y);
        float rad = sz * 5.2;
        if (abs(uv.y - sp.y) > rad || abs(uv.x - sp.x) * uAspect > rad) continue;
        float fi = float(i);
        // Smooth gentle pulsing + occasional twinkling shimmer (zero abrupt flickering!)
        float pulse = 0.76 + 0.24 * sin(uTime * (1.45 + fi * 0.21) + fi * 2.1);
        float twWave = 0.5 + 0.5 * sin(uTime * (0.88 + fi * 0.16) + fi * 3.7);
        float twPeak = pow(twWave, 5.0) * 0.44;
        float tw = (pulse + twPeak) * clamp(uSparkle, 0.78, 1.48);
        float szAnim = sz * (0.94 + 0.12 * pulse + 0.10 * twPeak);
        // Cyan, white-ice, violet & pink background-matched neon lighting
        vec3 hCol = (i % 4 == 0) ? vec3(1.00, 0.46, 0.88)
                  : (i % 4 == 1) ? vec3(0.18, 0.90, 1.00)
                  : (i % 4 == 2) ? vec3(0.76, 0.44, 1.00)
                  :                vec3(0.84, 0.94, 1.00);
        col += neonStar4(uv, sp, szAnim, tw, hCol);
    }

    // ── VIBRANT GLOWING 3D LUMINOUS HEARTS (bright pink/purple/sky centers + soft outer glow + smooth pulse & twinkle!) ──
    const vec4 hearts[6] = vec4[6](
        vec4(0.124, 0.838, 0.024, 0.0),
        vec4(0.112, 0.585, 0.024, 1.0),
        vec4(0.076, 0.472, 0.021, 2.0),
        vec4(0.896, 0.895, 0.039, 0.0),
        vec4(0.820, 0.865, 0.016, 0.0),
        vec4(0.928, 0.505, 0.026, 2.0)
    );
    float heartBoost = 1.00 + 0.22 * clamp(uSparkle - 0.95, 0.0, 0.65);
    for (int i = 0; i < 6; i++) {
        float hz = hearts[i].z;
        if (abs(uv.y - hearts[i].y) > hz * 4.5 + 0.025 || abs(uv.x - hearts[i].x) * uAspect > hz * 4.0 + 0.025) continue;
        float fi = float(i);
        float driftY = 0.016 * sin(uTime * (0.85 + fi * 0.19) + fi * 1.7);
        float driftX = 0.006 * cos(uTime * (0.65 + fi * 0.13) + fi);
        float pulseScale = 1.0 + 0.052 * sin(uTime * (1.70 + fi * 0.24) + fi * 1.9);
        float twWaveH = 0.5 + 0.5 * sin(uTime * (0.82 + fi * 0.15) + fi * 4.1);
        float twH = (0.88 + 0.14 * sin(uTime * (1.35 + fi * 0.21) + fi * 2.5) + 0.24 * pow(twWaveH, 5.0)) * heartBoost;
        vec2 hp = (uv - vec2(hearts[i].x + driftX, hearts[i].y + driftY)) * vec2(uAspect, 1.0);
        hp /= (hz * pulseScale);
        hp.y += 0.45;
        if (abs(hp.x) > 3.2 || abs(hp.y) > 3.2) continue;
        vec3 baseCol = (hearts[i].w < 0.5) ? vec3(1.00, 0.40, 0.84)
                     : (hearts[i].w < 1.5) ? vec3(0.28, 0.72, 1.00)
                     :                       vec3(0.82, 0.38, 1.00);
        vec3 glowCol = (hearts[i].w < 0.5) ? vec3(1.00, 0.26, 0.80)
                     : (hearts[i].w < 1.5) ? vec3(0.22, 0.80, 1.00)
                     :                       vec3(0.84, 0.30, 1.00);
        col = blendGlowingHeart(col, hp, baseCol, glowCol, twH, 1.0);
    }

    // ── GRACEFUL FLOATING SLEEPING "Zzz" + SOFT FADING DREAM PARTICLES (0 cost when awake!) ──
    if (uSleepZ > 0.02) {
        for (int zi = 0; zi < 3; zi++) {
            float fz = float(zi);
            float cyc = fract(uTime * 0.24 + fz * 0.333);
            float fade = smoothstep(0.0, 0.16, cyc) * smoothstep(1.0, 0.76, cyc) * uSleepZ;
            vec2 zpos = vec2(
                min(0.93, uHeadBox.x + uHeadBox.z * 1.04 + 0.080 * cyc + 0.012 * sin(uTime * 1.6 + fz * 2.2)),
                min(0.92, uHeadBox.y + uHeadBox.w * 0.68 + 0.27 * cyc)
            );
            float zsz = (0.016 + 0.016 * cyc);
            vec2 zp = (uv - zpos) * vec2(uAspect, 1.0);
            float zAng = -0.10 + 0.08 * sin(uTime * 1.4 + fz * 1.7);
            float zca = cos(zAng), zsa = sin(zAng);
            zp = vec2(zp.x * zca - zp.y * zsa, zp.x * zsa + zp.y * zca);
            if (abs(zp.x) < zsz * 4.8 && abs(zp.y) < zsz * 4.8) {
                float dz = sdLetterZ(zp, zsz);
                float outline = smoothstep(zsz * 0.54, zsz * 0.34, dz);
                float stroke = smoothstep(zsz * 0.40, zsz * 0.14, dz);
                float zglow  = exp(-max(dz, 0.0) / max(0.002, zsz * 0.72)) * 0.92;
                // Soft luminous lavender -> pale sakura pink gradient with pure white core!
                vec3 zcol = mix(vec3(0.86, 0.68, 1.00), vec3(1.00, 0.72, 0.94), cyc);
                col = mix(col, vec3(0.08, 0.03, 0.24), outline * fade * 0.36);
                col = mix(col, vec3(1.00, 0.98, 1.00), stroke * fade * 0.98) + zcol * zglow * fade;
            }
        }
        // Soft, slowly fading dreamy sleep particles gently rising near the character
        for (int sp_i = 0; sp_i < 4; sp_i++) {
            float fs = float(sp_i);
            float cyc = fract(uTime * 0.15 + fs * 0.25);
            float fade = smoothstep(0.0, 0.25, cyc) * smoothstep(1.0, 0.70, cyc) * uSleepZ;
            float side = (sp_i % 2 == 0) ? -1.0 : 1.0;
            vec2 spos = vec2(
                clamp(uHeadBox.x + side * uHeadBox.z * (1.06 + 0.10 * sin(uTime * 0.9 + fs * 2.1)), 0.06, 0.94),
                clamp(uHeadBox.y + uHeadBox.w * (0.05 + 0.88 * cyc), 0.18, 0.93)
            );
            float msz = 0.011 + 0.004 * sin(fs * 2.4);
            vec3 mcol = (sp_i % 2 == 0) ? vec3(0.56, 0.88, 1.00) : vec3(0.90, 0.72, 1.00);
            col += neonStar4(uv, spos, msz, fade * 0.75, mcol);
        }
    }

    // ── HAPPY / EXCITED SPARKLES & GLOWING PARTICLES (0 cost unless happy/excited!) ──
    if (uHappySparkles > 0.02) {
        const vec3 hs[6] = vec3[6](
            vec3(-1.12,  0.74, 0.018), vec3( 1.14,  0.72, 0.019),
            vec3(-1.18,  0.14, 0.015), vec3( 1.18,  0.18, 0.015),
            vec3(-1.08, -0.42, 0.014), vec3( 1.10, -0.38, 0.014)
        );
        for (int i = 0; i < 6; i++) {
            float fi = float(i);
            float drift = 0.020 * sin(uTime * (2.4 + fi * 0.3) + fi * 1.5);
            vec2 sp = vec2(
                clamp(uHeadBox.x + uHeadBox.z * hs[i].x, 0.05, 0.95),
                clamp(uHeadBox.y + uHeadBox.w * hs[i].y + drift, 0.12, 0.93)
            );
            float tw = (0.55 + 0.45 * sin(uTime * (4.2 + fi * 0.7) + fi * 2.0)) * uHappySparkles;
            vec3 scol = (i % 2 == 0) ? vec3(1.00, 0.86, 0.26) : vec3(1.00, 0.56, 0.92);
            col += neonStar4(uv, sp, hs[i].z, tw * 1.15, scol);
        }
    }

    // ── SHY / LOVE EXTRA FLOATING TINY PINK HEARTS (0 cost unless shy/blushing/love!) ──
    if (uShyHearts > 0.02) {
        for (int i = 0; i < 4; i++) {
            float fi = float(i);
            float cyc = fract(uTime * 0.34 + fi * 0.25);
            float side = (i % 2 == 0) ? -1.0 : 1.0;
            vec2 hp0 = vec2(
                clamp(uHeadBox.x + side * uHeadBox.z * (1.06 + 0.12 * sin(fi * 2.3 + uTime)), 0.06, 0.94),
                clamp(uHeadBox.y + uHeadBox.w * (-0.15 + 0.95 * cyc), 0.15, 0.92)
            );
            float hz = (0.020 + 0.008 * sin(fi * 1.7)) * (1.0 + 0.055 * sin(uTime * 2.8 + fi * 1.9));
            vec2 hp = (uv - hp0) * vec2(uAspect, 1.0) / hz;
            hp.y += 0.45;
            if (abs(hp.x) < 3.2 && abs(hp.y) < 3.2) {
                float fade = smoothstep(0.0, 0.18, cyc) * smoothstep(1.0, 0.72, cyc) * uShyHearts;
                float pulseH = 0.92 + 0.18 * sin(uTime * 2.4 + fi * 2.1);
                col = blendGlowingHeart(col, hp, vec3(1.00, 0.40, 0.84), vec3(1.00, 0.24, 0.76), pulseH, fade);
            }
        }
    }

    // ── SURPRISED GLOWING EXCLAMATION MARKS "!!" (0 cost unless surprised/shocked!) ──
    if (uExclamMark > 0.02) {
        float pop = 1.0 + 0.08 * sin(uTime * 11.0);
        for (int ei = 0; ei < 2; ei++) {
            float fe = float(ei);
            vec2 epos = vec2(
                min(0.93, uHeadBox.x + uHeadBox.z * (1.08 + fe * 0.11)),
                min(0.88, uHeadBox.y + uHeadBox.w * (0.74 - fe * 0.06))
            );
            vec2 ep = (uv - epos) * vec2(uAspect, 1.0);
            float ang = -0.18 - 0.10 * fe;
            float ca = cos(ang), sa = sin(ang);
            ep = vec2(ep.x * ca - ep.y * sa, ep.x * sa + ep.y * ca);
            float esz = 0.044 * pop;
            if (abs(ep.x) < esz * 1.6 && abs(ep.y) < esz * 2.2) {
                float bar = sdSeg2D(ep, vec2(0.0, esz * 0.65), vec2(0.0, -esz * 0.12)) - esz * 0.14;
                float dotB = length(ep - vec2(0.0, -esz * 0.50)) - esz * 0.14;
                float de = min(bar, dotB);
                float fill = smoothstep(0.004, -0.002, de);
                float glow = exp(-max(de, 0.0) / 0.014) * 0.85;
                vec3 ecol = (ei == 0) ? vec3(1.00, 0.30, 0.85) : vec3(0.28, 0.90, 1.00);
                col = mix(col, vec3(1.0, 0.95, 1.0), fill * uExclamMark * 0.95) + ecol * glow * uExclamMark * 0.85;
            }
        }
    }

    // ── THINKING / CURIOUS GLOWING QUESTION MARK "?" (0 cost unless thinking/curious!) ──
    if (uQuestMark > 0.02) {
        float bobQ = 0.012 * sin(uTime * 3.0);
        vec2 qpos = vec2(
            min(0.92, uHeadBox.x + uHeadBox.z * 1.12),
            min(0.88, uHeadBox.y + uHeadBox.w * 0.72 + bobQ)
        );
        vec2 qp = (uv - qpos) * vec2(uAspect, 1.0);
        float qsz = 0.046;
        if (abs(qp.x) < qsz * 1.8 && abs(qp.y) < qsz * 2.0) {
            float dq = sdQuestionMark(qp, qsz);
            float fill = smoothstep(0.004, -0.002, dq);
            float glow = exp(-max(dq, 0.0) / 0.015) * 0.85;
            col = mix(col, vec3(0.88, 0.98, 1.00), fill * uQuestMark * 0.95) + vec3(0.22, 0.84, 1.00) * glow * uQuestMark * 0.85;
        }
    }

    // ── POUTING / FRUSTRATED SUBTLE STEAM PUFF DASHES (0 cost unless pouting/frustrated!) ──
    if (uFrustPuff > 0.02) {
        float pf = fract(uTime * 0.85);
        float fade = smoothstep(0.0, 0.25, pf) * smoothstep(1.0, 0.65, pf) * uFrustPuff;
        for (int s = 0; s < 2; s++) {
            float side = (s == 0) ? -1.0 : 1.0;
            vec2 p0 = vec2(
                clamp(uHeadBox.x + side * uHeadBox.z * (1.07 + 0.08 * pf), 0.05, 0.95),
                clamp(uHeadBox.y + uHeadBox.w * (0.28 + 0.16 * pf), 0.15, 0.90)
            );
            vec2 pp = (uv - p0) * vec2(uAspect, 1.0);
            if (abs(pp.x) < 0.06 && abs(pp.y) < 0.06) {
                float d1 = sdSeg2D(pp, vec2(0.0, 0.0), vec2(side * 0.026, 0.016)) - 0.0038;
                float d2 = sdSeg2D(pp, vec2(0.0, -0.016), vec2(side * 0.028, -0.006)) - 0.0036;
                float dp = min(d1, d2);
                float fill = smoothstep(0.003, -0.001, dp);
                float glow = exp(-max(dp, 0.0) / 0.010) * 0.72;
                col = mix(col, vec3(1.00, 0.84, 0.96), fill * fade * 0.90) + vec3(1.00, 0.44, 0.76) * glow * fade * 0.65;
            }
        }
    }

    // ── DISCO DANCE ANIMATED FLOATING MUSIC NOTES (0 cost unless Dancing!) ──
    if (uDisco > 0.02) {
        for (int ni = 0; ni < 4; ni++) {
            float fn = float(ni);
            float cyc = fract(uTime * 0.42 + fn * 0.25);
            float side = (ni % 2 == 0) ? -1.0 : 1.0;
            float sway = 0.024 * sin(uTime * 4.5 + fn * 1.9);
            vec2 npos = vec2(
                clamp(uHeadBox.x + side * uHeadBox.z * (1.08 + 0.14 * (fn * 0.22)) + sway, 0.05, 0.95),
                clamp(uHeadBox.y + uHeadBox.w * (-0.30 + 1.15 * cyc), 0.16, 0.92)
            );
            float nsz = (0.036 + 0.008 * uMusicBeat);
            vec2 np = (uv - npos) * vec2(uAspect, 1.0);
            if (abs(np.x) < nsz * 1.8 && abs(np.y) < nsz * 1.8) {
                float dn = sdMusicNote(np, nsz);
                float fill = smoothstep(0.004, -0.002, dn);
                float glow = exp(-max(dn, 0.0) / 0.014) * 0.90;
                float fade = smoothstep(0.0, 0.16, cyc) * smoothstep(1.0, 0.75, cyc) * uDisco;
                vec3 ncol = (ni % 3 == 0) ? vec3(0.24, 0.92, 1.00)
                          : (ni % 3 == 1) ? vec3(1.00, 0.32, 0.86)
                          : vec3(1.00, 0.86, 0.24);
                col = mix(col, vec3(1.0, 0.97, 1.0), fill * fade * 0.95) + ncol * glow * fade * 0.90;
            }
        }
    }

    // ── SUBTLE ANIME WORRIED CYAN SWEATDROP (cleanly outside right head edge; 0 cost unless worried/nervous!) ──
    if (uSweatDrop > 0.02) {
        float slip = 0.014 * fract(uTime * 0.55);
        vec2 spos = vec2(
            min(0.92, uHeadBox.x + uHeadBox.z * 1.14),
            min(0.86, uHeadBox.y + uHeadBox.w * 0.46 - slip)
        );
        float ssz = 0.032;
        vec2 sp = (uv - spos) * vec2(uAspect, 1.0) / ssz;
        if (abs(sp.x) < 2.4 && abs(sp.y) < 2.8) {
            float wTop = mix(1.0, 0.18, smoothstep(-0.2, 1.15, sp.y));
            float dDrop = length(vec2(sp.x / max(0.15, wTop), (sp.y + 0.15) * 0.76)) - 0.82;
            float fill = smoothstep(0.12, -0.08, dDrop);
            float rim  = exp(-abs(dDrop) * 5.0) * 0.70;
            float glint = exp(-dot(sp - vec2(-0.22, -0.10), sp - vec2(-0.22, -0.10)) * 18.0);
            vec3 dCol = mix(vec3(0.20, 0.78, 1.00), vec3(0.88, 0.99, 1.00), clamp(0.45 - sp.y * 0.35 + glint, 0.0, 1.0));
            col = mix(col, dCol, fill * uSweatDrop * 0.92) + vec3(0.45, 0.92, 1.00) * (rim + glint) * uSweatDrop * 0.62;
        }
    }

    FragColor = vec4(clamp(col, 0.0, 1.0), 1.0);
}
"""

_MESH_VERT = """#version 330 core
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
layout(location = 2) in vec2 aUV;

uniform mat4 uMVP;
uniform mat4 uModel;
uniform mat3 uNormalMat;

out vec3 vLocalPos;
out vec3 vWorldPos;
out vec3 vNormal;
out vec2 vUV;

void main() {
    vLocalPos = aPos;
    vec4 wp = uModel * vec4(aPos, 1.0);
    vWorldPos = wp.xyz;
    vNormal = normalize(uNormalMat * aNormal);
    vUV = aUV;
    gl_Position = uMVP * vec4(aPos, 1.0);
}
"""

_MESH_FRAG = """#version 330 core
in vec3 vLocalPos;
in vec3 vWorldPos;
in vec3 vNormal;
in vec2 vUV;

out vec4 FragColor;

uniform vec3 uCamPos;
uniform vec4 uBaseColor;
uniform vec3 uEmissionColor;
uniform float uEmissionStrength;
uniform float uRoughness;
uniform float uAlpha;
uniform int uUseTex;
// 0=standard(lashes/brows/lips/teeth), 1=glossy jewel lavender body + face-anchored clipped blush,
// 2=deep jewel anime iris (+crisp hearts/stars), 3=crystal cornea (+wetness), 4=emissive highlights/cheek marks,
// 5=mouth cavity & glowing neon-pink tongue, 6=anime eye sclera,
// 7=delicate translucent nose, 8=transparent 3D crystal-glass tear/meniscus,
// 9=3D forehead-anchored crisp vector anime anger symbol, 10=transparent crystal-glass sleeping nose bubble!
uniform int uMatMode;
uniform float uBlush;
uniform vec3 uBlushTint;
uniform float uSparkle;
uniform float uEyeGlow;
uniform vec3 uEyeGlowTint;
uniform float uEyeSide;
uniform vec2 uEyeOpenLR;
uniform float uEyeWet;
uniform float uEyeStar;
uniform float uEyeHeartGlow;
uniform float uBlushBand;
uniform float uCheekPuff;
uniform float uMouthGlow;
uniform float uCheekMarkVis;
uniform float uIsEyelid;
uniform float uTime;
uniform float uReflectPass;  // 0.0 = main pass, 1.0 = floor reflection pass
uniform float uFloorY;
uniform sampler2D uTex;

float sdMiniHeart(vec2 p) {
    p.x = abs(p.x);
    if (p.y + p.x > 1.0)
        return sqrt(dot(p - vec2(0.25, 0.75), p - vec2(0.25, 0.75))) - sqrt(2.0) / 4.0;
    return sqrt(min(
        dot(p - vec2(0.0, 1.0), p - vec2(0.0, 1.0)),
        dot(p - 0.5 * max(p.x + p.y, 0.0), p - 0.5 * max(p.x + p.y, 0.0))
    )) * sign(p.x - p.y);
}

// Crisp 5-point anime star SDF for Excited starry eyes (early-out 0 cost unless uEyeStar > 0!)
float sdStar5(vec2 p, float r, float rf) {
    const vec2 k1 = vec2(0.809016994375, -0.587785252292);
    const vec2 k2 = vec2(-k1.x, k1.y);
    p.x = abs(p.x);
    p -= 2.0 * max(dot(k1, p), 0.0) * k1;
    p -= 2.0 * max(dot(k2, p), 0.0) * k2;
    p.x = abs(p.x);
    p.y -= r;
    vec2 ba = rf * vec2(-k1.y, k1.x) - vec2(0.0, 1.0);
    float h = clamp(dot(p, ba) / dot(ba, ba), 0.0, r);
    return length(p - ba * h) * sign(p.y * ba.x - p.x * ba.y);
}

// Fast analytic 4-point white anime star sparkle inside glossy iris (zero texture lookup, crisp points!)
float irisStar4(vec2 p, float sz) {
    vec2 ap = abs(p) / max(0.002, sz);
    if (ap.x > 2.5 || ap.y > 2.5) return 0.0;
    float r2 = dot(ap, ap);
    float core = exp(-r2 * 6.0);
    float rx = exp(-ap.y * 9.5) * exp(-ap.x * 1.60);
    float ry = exp(-ap.x * 9.5) * exp(-ap.y * 1.60);
    return clamp(core * 1.25 + 0.88 * (rx + ry), 0.0, 1.45);
}

// Smooth gentle twinkle + occasional soft sparkle peak (C1 smooth, zero abrupt flicker!)
float smoothTwinkle(float t, float freq, float phase) {
    float w = 0.5 + 0.5 * sin(t * freq + phase);
    float sm = w * w * (3.0 - 2.0 * w);
    float pk = pow(0.5 + 0.5 * sin(t * (freq * 0.52) + phase * 1.85), 4.0);
    return 0.30 + 0.70 * sm + 0.45 * pk;
}

void main() {
    vec2 uv = vec2(vUV.x, 1.0 - vUV.y);
    vec3 N = normalize(vNormal);
    if (!gl_FrontFacing) N = -N;
    if (uIsEyelid > 0.5) {
        // Blend eyelid normal smoothly with flat front face normal so closed eyelids merge seamlessly with zero dome ring!
        N = normalize(mix(N, vec3(0.0, 0.0, 1.0), 0.82));
    }
    vec3 V = normalize(uCamPos - vWorldPos);
    float ndotv = max(dot(N, V), 0.0);
    float fresnel = pow(1.0 - ndotv, 2.35);

        // ── Vibrant Colorful Glass Floor Reflection (rich purple-pink mirror, never blown-out white!) ──
    if (uReflectPass > 0.5) {
        if (vWorldPos.y > uFloorY - 0.004) {
            discard;
        }
        vec3 reflCol = mix(uBaseColor.rgb, vec3(0.54, 0.44, 0.94), (uMatMode == 1) ? 0.90 : 0.45);
        if (uMatMode == 1) {
            float bx = (abs(vLocalPos.x) - 0.76) / 0.34;
            float by = (vLocalPos.y + 0.62) / 0.22;
            float blushG = exp(-(bx * bx + by * by)) * clamp(uBlush, 0.2, 1.6);
            reflCol = mix(reflCol, vec3(0.95, 0.38, 0.80), clamp(blushG * 0.65, 0.0, 0.72));
            float edgeGlow = exp(-abs(vWorldPos.y - uFloorY) * 8.5);
            reflCol += vec3(0.88, 0.66, 1.00) * edgeGlow * 0.22;
            reflCol += vec3(0.62, 0.42, 0.96) * pow(1.0 - ndotv, 2.8) * 0.12;
        } else if (uUseTex == 1) {
            reflCol = mix(texture(uTex, uv).rgb, vec3(0.90, 0.42, 0.92), 0.42);
        }
        float distBelow = clamp((uFloorY - vWorldPos.y) / 0.72, 0.0, 1.0);
        float edgeSoft = smoothstep(0.0, 0.44, ndotv);
        float fade = pow(1.0 - distBelow, 2.40) * 0.24 * edgeSoft;
        FragColor = vec4(clamp(reflCol, 0.0, 1.0), clamp(uAlpha * fade, 0.0, 1.0));
        return;
    }

    vec3 Lkey  = normalize(vec3(-0.42, 0.78, 0.86));
    vec3 Lfill = normalize(vec3(0.60, 0.25, 0.72));
    vec3 Lbot  = normalize(vec3(0.0, -0.88, 0.52));
    float diffK = clamp(dot(N, Lkey) * 0.5 + 0.5, 0.0, 1.0);
    float diffF = clamp(dot(N, Lfill) * 0.5 + 0.5, 0.0, 1.0);
    float diffB = max(dot(N, Lbot), 0.0);

    vec3 H1 = normalize(Lkey + V);
    vec3 H2 = normalize(normalize(vec3(-0.55, 0.78, 0.58)) + V);
    float shininess = mix(96.0, 14.0, clamp(uRoughness, 0.0, 1.0));
    float spec = pow(max(dot(N, H1), 0.0), shininess);

    vec3 col = uBaseColor.rgb;
    float alpha = uAlpha;

    if (uMatMode == 1) {
        // ── TARGET IMAGE 2 JEWEL-LIKE TRANSLUCENT GLASS-JELLY PERIWINKLE-LAVENDER BODY ──
        // Saturated luminous sky-periwinkle top -> velvety royal lavender center -> warm lilac-pink bottom!
        float hNorm = clamp((vLocalPos.y + 1.0) * 0.5, 0.0, 1.0);
        vec3 lavTop    = vec3(0.38, 0.64, 1.00);
        vec3 lavMid    = vec3(0.58, 0.59, 0.99);
        vec3 lavBot    = vec3(0.78, 0.58, 0.98);
        vec3 lavEdge   = vec3(0.46, 0.42, 0.95);

        vec3 baseBody = mix(lavBot, lavMid, smoothstep(0.06, 0.44, hNorm));
        baseBody = mix(baseBody, lavTop, smoothstep(0.52, 0.98, hNorm) * 0.88);
        baseBody = mix(lavEdge, baseBody, pow(ndotv, 0.36));

        // Brilliant electric sky-cyan crown skylight pouring down from the glowing top border!
        float topSpill = smoothstep(0.48, 0.99, vLocalPos.y) * smoothstep(-0.10, 0.68, vLocalPos.z);
        float topCenter = exp(-pow(vLocalPos.x * 0.92, 2.0));
        baseBody = mix(baseBody, vec3(0.24, 0.86, 1.00), topSpill * (0.34 + 0.30 * topCenter));

        // Warm dreamy pastel orchid-pink radiance rising subtly from the luminous bottom rim!
        float botSpill = smoothstep(-0.56, -0.99, vLocalPos.y) * smoothstep(-0.10, 0.65, vLocalPos.z);
        baseBody = mix(baseBody, vec3(0.92, 0.68, 1.00), botSpill * 0.26);

        // Luminous porcelain-jelly wrapped lighting (keeps rich color saturation & clean uniform skin around eye corners!)
        vec3 lit = baseBody * (0.68 + 0.26 * diffK + 0.14 * diffF);
        lit += vec3(0.95, 0.66, 1.00) * diffB * 0.22;

        // ── FACE-ANCHORED, STRICTLY CLIPPED SYMMETRICAL CHEEK BLUSH + PUFFY CHEEK CONTOUR (Local 3D Space!) ──
        // Anchors are fixed at (±0.720, -0.600) in local head coordinates across ALL emotions so blush follows
        // every tilt, bounce, float, and scale AND never spills past the rounded cube boundaries!
        if (vLocalPos.z > 0.44 && vLocalPos.y < -0.34) {
            float ax = abs(vLocalPos.x);
            float frontFace = smoothstep(0.46, 0.62, vLocalPos.z);

            // Face-local clipping mask: fades smoothly to 0 on the rounded bevel BEFORE the silhouette
            // (outer edge |x| = 1.34, bottom edge y = -1.00), so the blush keeps full strength on the cheek
            // apple yet can never spill outside the cube. Overflow is fixed by clipping, NOT by fading the blush!
            float frontClip = smoothstep(0.42, 0.56, vLocalPos.z);
            float xClip     = smoothstep(1.12, 0.94, ax);
            float yBotClip  = smoothstep(-0.86, -0.74, vLocalPos.y);
            float yTopClip  = smoothstep(-0.43, -0.51, vLocalPos.y);
            float cheekClip = frontClip * xClip * yBotClip * yTopClip;

            // Consistent base cheek anchor (±0.720, -0.600); only intensity, opacity, gentle scale & glow vary!
            float bLevel = clamp(uBlush, 0.0, 1.75);
            if (bLevel > 0.02 && cheekClip > 0.002) {
                float bScale = mix(0.96, 1.14, clamp((bLevel - 0.5) / 1.15, 0.0, 1.0));
                float cx = (ax - 0.720) / (0.264 * bScale);
                float cy = (vLocalPos.y + 0.600) / (0.138 * bScale);
                float r2 = cx * cx + cy * cy;
                // Rich, noticeably brighter Kawaii anime sakura-pink blush: silky feathered wash + luminous vivid pink core!
                float outerSoft = exp(-r2 * 0.96) * cheekClip;
                float innerCore = exp(-r2 * 2.15) * cheekClip;
                float hotCenter = exp(-r2 * 4.20) * cheekClip;
                float op = clamp(bLevel * 0.90, 0.0, 0.99);
                vec3 roseEdge = mix(vec3(1.00, 0.36, 0.74), uBlushTint, 0.66);
                vec3 roseCore = mix(uBlushTint * 1.12, vec3(1.00, 0.24, 0.66), 0.35);
                lit = mix(lit, roseEdge, clamp(outerSoft * op * 0.88, 0.0, 0.92));
                lit = mix(lit, roseCore, clamp(innerCore * op * 0.88, 0.0, 0.94));
                // Noticeably brighter pink illumination near cheek center (smooth radial Kawaii glow, strictly clipped!)
                lit += vec3(1.00, 0.34, 0.74) * (innerCore * 0.34 + hotCenter * 0.24 + outerSoft * 0.14) * clamp(bLevel, 0.0, 1.68);
                // Controlled soft pink glow halo (stronger for shy / compliment / blushing / cute / puffy, always clipped!)
                float glowBoost = 0.48 + 0.78 * smoothstep(0.85, 1.52, bLevel);
                float gx = (ax - 0.720) / 0.346;
                float gy = (vLocalPos.y + 0.600) / 0.186;
                float halo = exp(-(gx * gx + gy * gy)) * cheekClip;
                lit += vec3(1.00, 0.28, 0.68) * halo * glowBoost * clamp(bLevel, 0.0, 1.65) * 0.22;
            }

            // Luminous soft white-pink glow behind each of the 3 white cheek strokes per cheek (6 total)
            if (uCheekMarkVis > 0.02 && cheekClip > 0.002 && ax > 0.58 && ax < 0.87) {
                float my = (vLocalPos.y + 0.604) / 0.052;
                float m0 = (ax - 0.658) / 0.032;
                float m1 = (ax - 0.720) / 0.032;
                float m2 = (ax - 0.782) / 0.032;
                float mg = exp(-(m0 * m0 + my * my)) + exp(-(m1 * m1 + my * my)) + exp(-(m2 * m2 + my * my));
                lit += vec3(1.00, 0.93, 0.99) * mg * uCheekMarkVis * 0.28 * cheekClip;
            }

            // Strictly clipped rosy cheek-bridge warmth for Shy / Blushing / Embarrassed (softly avoids mouth!)
            if (uBlushBand > 0.02) {
                float bandClip = smoothstep(0.50, 0.62, vLocalPos.z)
                               * smoothstep(1.06, 0.86, ax)
                               * smoothstep(-0.78, -0.64, vLocalPos.y)
                               * smoothstep(-0.43, -0.51, vLocalPos.y);
                // Softly dip in very center below nose so it enhances both cheeks without forming a harsh bar over mouth
                float centerSoft = mix(0.32, 1.0, smoothstep(0.10, 0.42, ax));
                float bbx = vLocalPos.x / 0.82;
                float bby = (vLocalPos.y + 0.560) / 0.115;
                float bandMask = exp(-(bbx * bbx * 0.88 + bby * bby)) * bandClip * centerSoft * uBlushBand;
                vec3 rosyHot = vec3(1.00, 0.26, 0.60);
                lit = mix(lit, rosyHot, clamp(bandMask * 0.48, 0.0, 0.54));
                lit += vec3(1.00, 0.36, 0.70) * bandMask * 0.14;
            }

            // Adorable 3D puffy-cheek sculpted roundness (upper glossy highlight + soft lower contour shadow!)
            if (uCheekPuff > 0.03) {
                float puffClip = smoothstep(0.48, 0.62, vLocalPos.z)
                               * smoothstep(1.14, 0.92, ax)
                               * smoothstep(-0.84, -0.72, vLocalPos.y)
                               * smoothstep(-0.43, -0.52, vLocalPos.y);
                // Soft warm plump dome right on lower cheek apple (±0.75, -0.61)
                float px = (ax - 0.75) / 0.22;
                float py = (vLocalPos.y + 0.61) / 0.145;
                float puffBall = exp(-(px * px + py * py)) * puffClip * uCheekPuff;
                // Silky upper-dome pearl sheen emphasizing soft 3D mochi cheek roundness (never harsh white dot!)
                float pxH = (ax - 0.73) / 0.145;
                float pyH = (vLocalPos.y + 0.560) / 0.064;
                float puffGlint = exp(-(pxH * pxH + pyH * pyH)) * puffClip * uCheekPuff;
                // Soft curved under-cheek shading giving adorable puffed-cheek volume
                float pxS = (ax - 0.76) / 0.21;
                float pyS = (vLocalPos.y + 0.715) / 0.056;
                float puffUnder = exp(-(pxS * pxS + pyS * pyS)) * puffClip * uCheekPuff;
                lit = mix(lit, vec3(1.00, 0.34, 0.70), clamp(puffBall * 0.44, 0.0, 0.48));
                lit = mix(lit, vec3(0.58, 0.30, 0.76), clamp(puffUnder * 0.26, 0.0, 0.28));
                lit += vec3(1.00, 0.42, 0.76) * puffBall * 0.14;
                lit += vec3(1.00, 0.93, 1.00) * puffGlint * 0.18;
            }

            // Delicate glowing mini cheek heart tucked safely INSIDE cheekClip on upper-outer blush edge (high blush only!)
            if (bLevel > 0.78 && cheekClip > 0.05 && ax > 0.84 && ax < 0.99 && vLocalPos.y > -0.62 && vLocalPos.y < -0.50) {
                vec2 hp = vec2(ax - 0.905, vLocalPos.y + 0.562) / 0.028;
                hp.y += 0.42;
                float hsd = sdMiniHeart(hp);
                float hfill = smoothstep(0.08, -0.08, hsd);
                float hglow = exp(-max(hsd, 0.0) * 4.2) * 0.35;
                float hb = smoothstep(0.78, 1.15, bLevel) * cheekClip;
                lit += vec3(1.00, 0.88, 0.97) * (hfill * 0.72 + hglow) * hb;
            }

            // Signature TARGET IMAGE 2 subtle pink glow beneath smiling mouth (softened when pouting/angry/sleeping!)
            if (uMouthGlow > 0.02 && ax < 0.32 && vLocalPos.y < -0.54) {
                float mx = vLocalPos.x / 0.135;
                float my = (vLocalPos.y + 0.715) / 0.075;
                float mouthGlow = exp(-(mx * mx + my * my)) * frontFace * uMouthGlow;
                lit += vec3(1.00, 0.54, 0.96) * mouthGlow * 0.40;
                lit += vec3(1.00, 0.88, 1.00) * exp(-((vLocalPos.x / 0.070) * (vLocalPos.x / 0.070) + ((vLocalPos.y + 0.705) / 0.040) * ((vLocalPos.y + 0.705) / 0.040))) * frontFace * uMouthGlow * 0.26;
            }
        }

        // ── SIGNATURE TARGET IMAGE 2 GLOSSY GLASS-PILLOW HIGHLIGHT RIBBON (UPPER-LEFT & LEFT EDGE!) ──
        // Unmistakable bright crystal-glass highlight curving smoothly around top-left corner & down left side!
        if (vLocalPos.z > 0.12 && vLocalPos.y > -0.18) {
            if (vLocalPos.x < -0.58) {
                // 1) Plump pure-white glossy oval capsule sitting right inside the upper-left curved shoulder
                vec2 pCap = vec2(vLocalPos.x + 1.06, vLocalPos.y - 0.70);
                // Rotate 42 degrees to follow the rounded-square corner tangent!
                vec2 rCap = vec2(pCap.x * 0.74 - pCap.y * 0.67, pCap.x * 0.67 + pCap.y * 0.74);
                float capGlow = exp(-(pow(rCap.x / 0.068, 2.0) + pow(rCap.y / 0.21, 2.0))) * smoothstep(0.18, 0.50, vLocalPos.z);
                // 2) Sleek thin glossy glass specular line curving down the inner left bevel
                vec2 cRel = vec2(vLocalPos.x + 0.92, vLocalPos.y - 0.56);
                float cRad = length(cRel * vec2(0.95, 1.02));
                float arcLine = exp(-pow((cRad - 0.36) / 0.045, 2.0))
                              * smoothstep(-0.02, 0.18, -cRel.x) * smoothstep(-0.22, 0.18, cRel.y)
                              * smoothstep(0.14, 0.48, vLocalPos.z);
                float leftStrip = exp(-pow((vLocalPos.x + 1.245) / 0.036, 2.0))
                                * smoothstep(-0.10, 0.45, vLocalPos.y) * smoothstep(0.82, 0.45, vLocalPos.y)
                                * smoothstep(0.12, 0.45, vLocalPos.z);
                lit += vec3(0.96, 0.99, 1.00) * (capGlow * 0.54 + arcLine * 0.34 + leftStrip * 0.26);
            } else if (vLocalPos.x > 0.62 && vLocalPos.y > 0.25) {
                vec2 rCap = vec2(vLocalPos.x - 1.06, vLocalPos.y - 0.70);
                vec2 rr = vec2(rCap.x * 0.74 + rCap.y * 0.67, -rCap.x * 0.67 + rCap.y * 0.74);
                float rightGlow = exp(-(pow(rr.x / 0.070, 2.0) + pow(rr.y / 0.22, 2.0))) * smoothstep(0.18, 0.50, vLocalPos.z);
                lit += vec3(0.96, 0.98, 1.00) * rightGlow * 0.28;
            }
        }

        // ── SLEEK RAZOR-CRISP GLASS OUTLINE RIM (skipped on eyelids so closed eyes blend seamlessly into lavender skin!) ──
        if (uIsEyelid < 0.5) {
            vec3 topRimCol  = vec3(0.14, 0.92, 1.00);
            vec3 sideRimCol = vec3(0.96, 0.76, 1.00);
            vec3 botRimCol  = vec3(1.00, 0.66, 0.96);
            vec3 rimCol = mix(sideRimCol, topRimCol, smoothstep(0.26, 0.80, N.y));
            rimCol = mix(rimCol, botRimCol, smoothstep(-0.24, -0.80, N.y));
            float invV = 1.0 - ndotv;
            float invV2 = invV * invV;
            float invV4 = invV2 * invV2;
            lit += rimCol * (invV2 * invV) * 0.95;
            lit += vec3(1.00, 0.99, 1.00) * (invV4 * invV2) * 1.15;
        }

        col = lit;
    } else if (uMatMode == 2) {
        // ── TARGET IMAGE 2 DEEP JEWEL-TONED ANIME IRIS (Midnight Indigo -> Sapphire Blue -> Royal Violet -> Neon Magenta!) ──
        vec3 texCol = (uUseTex == 1) ? texture(uTex, uv).rgb : uBaseColor.rgb;
        float eyeV = clamp(vUV.y, 0.0, 1.0);
        vec2 cUV = vUV - vec2(0.5, 0.5);
        float rUV = length(cUV);

        // Deep saturated jewel base (eliminate pale washed-out cyan!)
        vec3 deepIndigo = vec3(0.025, 0.008, 0.130);
        vec3 royalBlue  = vec3(0.075, 0.140, 0.880);
        vec3 richViolet = vec3(0.420, 0.075, 0.920);
        vec3 neonPink   = vec3(0.960, 0.240, 0.940);

        // Blend real Blender painted texture with jewel-rich TARGET IMAGE 2 gradients
        vec3 iris = mix(texCol * vec3(0.92, 0.76, 1.12), deepIndigo, smoothstep(0.42, 0.88, eyeV) * 0.78);

        // Electric sapphire-blue & rich royal-violet radial iris depth around the dark pupil
        float glowLvl = clamp(uEyeGlow, 0.0, 1.65);
        float eyePulse = 0.94 + 0.06 * sin(uTime * 2.3 + uEyeSide * 0.85);
        float sideGlow = exp(-pow((rUV - 0.34) / 0.12, 2.0)) * (1.0 - smoothstep(0.46, 0.84, eyeV) * 0.78);
        iris = mix(iris, royalBlue, sideGlow * 0.56);
        iris += richViolet * exp(-pow((rUV - 0.29) / 0.11, 2.0)) * (1.0 - smoothstep(0.45, 0.80, eyeV)) * (0.42 + 0.18 * glowLvl);

        // Soft purple-pink inner-eye illumination originating INSIDE the iris (jewel depth, never flat wash!)
        float innerJewel = exp(-pow((rUV - 0.265) / 0.110, 2.0)) * smoothstep(0.76, 0.18, eyeV);
        float innerRim   = exp(-pow((rUV - 0.395) / 0.044, 2.0)) * smoothstep(0.58, 0.12, eyeV);
        vec3 innerCol    = mix(vec3(0.74, 0.28, 1.00), uEyeGlowTint, 0.62);
        iris += innerCol * innerJewel * 0.34 * glowLvl * eyePulse;
        iris += mix(vec3(0.96, 0.44, 1.00), uEyeGlowTint, 0.50) * innerRim * 0.24 * glowLvl * eyePulse;

        // Radiant glowing neon magenta-pink lower crescent (TARGET IMAGE 2!)
        float lowCresc = smoothstep(0.42, 0.08, eyeV) * smoothstep(0.49, 0.17, rUV);
        iris = mix(iris, neonPink, lowCresc * (0.50 + 0.14 * min(glowLvl, 1.25)));
        iris += mix(vec3(0.76, 0.16, 0.88), uEyeGlowTint, 0.45) * lowCresc * (0.34 + 0.34 * glowLvl) * eyePulse;

        // Pure glowing pastel-pink-white luminous crescent at very bottom center of iris (clear below black pupil!)
        float botSpot = exp(-(cUV.x * cUV.x / 0.030 + pow((eyeV - 0.135) / 0.082, 2.0)));
        iris += vec3(1.00, 0.80, 1.00) * botSpot * (0.58 + 0.40 * glowLvl) * eyePulse;

        // Deep velvety dark midnight-indigo pupil center (clean round circle clear of white catchlights!)
        float rPupil = length(vUV - vec2(0.50, 0.485));
        float pupil = smoothstep(0.225, 0.135, rPupil);
        iris = mix(iris, vec3(0.022, 0.006, 0.105), pupil * 0.94);

        // Crisp dark-violet outer limbal ring framing the iris cleanly
        float limbal = smoothstep(0.43, 0.50, rUV);
        iris = mix(iris, vec3(0.045, 0.012, 0.220), limbal * 0.82);

        // Soft glossy 3D upper-dome glass reflection arc inside the eye (layered depth without washing out!)
        vec2 arcP = vec2(cUV.x + 0.04, eyeV - 0.72);
        float upperArc = exp(-(arcP.x * arcP.x / 0.068 + arcP.y * arcP.y / 0.0045)) * smoothstep(0.46, 0.34, rUV);
        iris += vec3(0.86, 0.90, 1.00) * upperArc * (0.14 + 0.14 * glowLvl);

        // Glossy watery anime crying shimmer across the lower iris when uEyeWet > 0!
        if (uEyeWet > 0.01) {
            float wave = 0.5 + 0.5 * sin(uTime * 5.2 + vLocalPos.x * 26.0);
            float wetPool = smoothstep(0.54, 0.10, eyeV) * (0.55 + 0.45 * wave);
            iris += vec3(0.38, 0.82, 1.00) * wetPool * uEyeWet * 0.62;
            float shimmerDot = exp(-pow((eyeV - 0.20) / 0.055, 2.0)) * (0.6 + 0.4 * sin(uTime * 7.5 + cUV.x * 22.0));
            iris += vec3(0.94, 0.98, 1.00) * shimmerDot * uEyeWet * 0.80;
        }

        // Apply subtle expression sparkle & glossy glint BEFORE overlays so highlights never clip!
        iris *= (0.94 + 0.14 * clamp(uSparkle, 0.60, 1.65));
        iris += vec3(0.90, 0.95, 1.00) * pow(max(dot(N, H1), 0.0), 85.0) * (0.14 + 0.10 * glowLvl + 0.30 * uEyeWet);

        float irisMask = smoothstep(0.45, 0.36, rUV);
        float specialFx = max(uEyeStar, uEyeHeartGlow);

        // ── ANIMATED PER-EYE 4-POINT WHITE STAR SPARKLES & TINY GLOWING HIGHLIGHTS (Distinct Left vs Right!) ──
        // Preserved 100% identically across Neutral, Happy, Excited (Star), Love (Heart), etc. — zero fading of the surrounding iris!
        if (glowLvl > 0.04) {
            float isLeft = step(0.0, uEyeSide);
            // Distinct asymmetric anime sparkle coordinates for Left eye vs Right eye (clear of dark pupil & static catchlights!)
            vec2 sp1 = mix(vec2(0.27, 0.46), vec2(0.74, 0.44), isLeft);
            vec2 sp2 = mix(vec2(0.71, 0.31), vec2(0.28, 0.33), isLeft);
            vec2 sp3 = mix(vec2(0.42, 0.23), vec2(0.56, 0.74), isLeft);
            vec2 dt1 = mix(vec2(0.59, 0.21), vec2(0.40, 0.21), isLeft);
            vec2 dt2 = mix(vec2(0.24, 0.60), vec2(0.76, 0.59), isLeft);

            float tw1 = smoothTwinkle(uTime, 1.85, isLeft * 2.15 + 0.4);
            float tw2 = smoothTwinkle(uTime, 2.25, isLeft * 3.40 + 1.9);
            float tw3 = smoothTwinkle(uTime, 1.55, isLeft * 1.25 + 3.6);
            float twD = 0.62 + 0.38 * sin(uTime * 2.1 + isLeft * 1.8);

            float szScale = 0.86 + 0.22 * clamp(glowLvl, 0.0, 1.5);
            float s1 = irisStar4(vUV - sp1, 0.062 * szScale) * tw1;
            float s2 = irisStar4(vUV - sp2, 0.048 * szScale) * tw2;
            float s3 = irisStar4(vUV - sp3, 0.038 * szScale) * tw3;
            float dot1 = exp(-dot(vUV - dt1, vUV - dt1) * 1550.0) * twD;
            float dot2 = exp(-dot(vUV - dt2, vUV - dt2) * 1950.0) * tw2;

            // Gently attenuate in Sad (glowLvl < 0.6) while shining brightly in Happy/Excited/Surprised/Love!
            float sparkIntensity = clamp((glowLvl - 0.12) * 0.98, 0.0, 1.48) * irisMask;
            float haloSp = (exp(-dot(vUV - sp1, vUV - sp1) * 220.0) * tw1
                          + exp(-dot(vUV - sp2, vUV - sp2) * 300.0) * tw2) * 0.36 * sparkIntensity;
            iris += mix(vec3(0.88, 0.76, 1.00), uEyeGlowTint, 0.45) * haloSp;
            iris += vec3(1.00, 0.99, 1.00) * (s1 * 0.98 + s2 * 0.82 + s3 * 0.72 + dot1 * 0.85 + dot2 * 0.70) * sparkIntensity;
        }

        // Exact black-pupil local coords & strict pupil clip so Star & Heart sit CLEANLY INSIDE the black pupil center
        // while the surrounding vivid dark-purple / sapphire / magenta iris & white catchlights stay 100% untouched!
        vec2 pUV = vUV - vec2(0.50, 0.485);
        float pupilClip = smoothstep(0.190, 0.138, rPupil);

        // ── KAWAII GLOWING STAR STRICTLY INSIDE THE BLACK PUPIL CENTER (Excited) ──
        if (uEyeStar > 0.02 && rPupil < 0.20) {
            float microBreath = 0.015 * sin(uTime * 2.8 + uEyeSide * 0.7);
            float cs = cos(microBreath), sn = sin(microBreath);
            vec2 sp = vec2(pUV.x * cs - pUV.y * sn, pUV.x * sn + pUV.y * cs);
            float pulseS = 1.0 + 0.038 * sin(uTime * 4.5 + uEyeSide * 0.5);
            // Sleek, crisp Kawaii 5-point star neatly framed inside the black pupil circle (never spills onto purple iris!)
            float dStar = sdStar5(sp, 0.118 * pulseS, 0.445) - 0.011;

            float starFill  = smoothstep(0.008, -0.008, dStar) * pupilClip;
            float starInner = smoothstep(0.000, -0.044, dStar);
            float starHeart = exp(-dot(sp, sp) / 0.0014) * starFill;
            float starSpec  = exp(-dot(sp - vec2(-0.020, 0.026), sp - vec2(-0.020, 0.026)) / 0.0016) * starFill;

            vec3 sunEdge  = vec3(1.00, 0.84, 0.10);
            vec3 sunBody  = vec3(1.00, 0.96, 0.30);
            vec3 sunCore  = vec3(1.00, 1.00, 0.88);
            vec3 starCol  = mix(sunEdge, sunBody, smoothstep(0.0, 0.65, starInner));
            starCol       = mix(starCol, sunCore, starHeart * 0.70 + starSpec * 0.55);

            // Crisp radiant starlight glow strictly contained inside the black pupil (ZERO faded haze on purple iris!)
            float glowTight = exp(-max(dStar, 0.0) * 30.0) * 0.68 * pupilClip;
            iris += vec3(1.00, 0.94, 0.38) * glowTight * uEyeStar;
            iris = mix(iris, clamp(starCol, 0.0, 1.28), starFill * uEyeStar * 0.99);
        }

        // ── KAWAII GLOWING HEART STRICTLY INSIDE THE BLACK PUPIL CENTER (Love) ──
        if (uEyeHeartGlow > 0.02 && rPupil < 0.20) {
            float beatH = 1.0 + 0.045 * sin(uTime * 4.8);
            vec2 hp = (pUV - vec2(0.0, -0.010)) / (0.162 * beatH);
            hp.y += 0.48;
            float dHeart = sdMiniHeart(hp);
            float hFill = smoothstep(0.032, -0.024, dHeart) * pupilClip;
            float hCenter = smoothstep(-0.04, -0.28, dHeart);
            float hHaloTight = exp(-max(dHeart, 0.0) * 16.0) * 0.65 * pupilClip;
            // Vibrant pink-magenta outer curve -> luminous pastel-pink interior -> bright glowing center + 3D lobe glint!
            float hy = clamp(hp.y / 1.08, 0.0, 1.0);
            vec3 hGrad = mix(vec3(1.00, 0.14, 0.62), vec3(1.00, 0.58, 0.90), hy);
            hGrad = mix(hGrad, vec3(1.00, 0.94, 0.99), hCenter * 0.60);
            float hDot = exp(-dot(hp - vec2(-0.26, 0.74), hp - vec2(-0.26, 0.74)) * 26.0);
            hGrad = mix(hGrad, vec3(1.00, 0.99, 1.00), hDot * 0.88);
            iris += vec3(1.00, 0.28, 0.78) * hHaloTight * uEyeHeartGlow;
            iris = mix(iris, hGrad, hFill * uEyeHeartGlow * 0.99);
        }
        col = iris;
    } else if (uMatMode == 3) {
        // ── Crystal-Clear Glass Cornea (ZERO outer purple rim or grey haze on sclera; glossy watery sheen when crying!) ──
        float crispGlint = pow(max(dot(N, H2), 0.0), 210.0);
        float wetRim = 0.0;
        if (uEyeWet > 0.01) {
            float lowY = smoothstep(-0.30, -0.54, vLocalPos.y);
            float ripple = 0.65 + 0.35 * sin(uTime * 5.8 + vLocalPos.x * 24.0);
            wetRim = (lowY * 0.52 * ripple) * uEyeWet;
        }
        // Pure luminous white glint (never < 1.0 so it can never darken white sclera!) + crystal wet shimmer when crying!
        col = mix(vec3(0.86, 0.96, 1.00), vec3(1.00, 1.00, 1.00), clamp(crispGlint * 1.4, 0.0, 1.0));
        alpha = clamp(crispGlint * 0.45 + wetRim * 0.56, 0.0, 0.72);
        if (alpha < 0.025) discard;
    } else if (uMatMode == 4) {
        // ── Razor-Crisp Emissive White Catchlights, 4-Point Stars, Pink Heart & Cheek Ticks ──
        vec3 em = (length(uEmissionColor) > 0.01) ? uEmissionColor : uBaseColor.rgb;
        float wetBoost = 1.0 + 0.35 * uEyeWet;
        float glowMul = 1.0 + 0.16 * clamp(uEyeGlow, 0.0, 1.6);
        col = mix(uBaseColor.rgb, em, 0.82) * (1.16 + 0.28 * clamp(uSparkle, 0.65, 1.85)) * wetBoost * glowMul;
    } else if (uMatMode == 5) {
        // ── Deep Velvet Plum Mouth Cavity & Vibrant Glowing Orchid-Pink Tongue (TARGET IMAGE 2!) ──
        vec3 texCol = (uUseTex == 1) ? texture(uTex, uv).rgb : uBaseColor.rgb;
        if (uEmissionStrength > 0.1) {
            vec3 pinkTongue = mix(texCol, vec3(1.00, 0.38, 0.88), 0.45);
            col = pinkTongue * (1.02 + 0.35 * diffK) + vec3(1.00, 0.44, 0.92) * 0.52;
        } else {
            col = mix(texCol, vec3(0.18, 0.03, 0.34), 0.52) * (0.78 + 0.25 * diffK);
        }
    } else if (uMatMode == 6) {
        // ── Luminous Pearly-White Anime Eye Sclera (clean crisp white crescent under upper lash, zero corner discoloration!) ──
        float topAO = smoothstep(-0.22, -0.07, vLocalPos.y);
        vec3 pearl = vec3(1.00, 0.99, 1.00);
        vec3 lashTint = vec3(0.90, 0.86, 1.00);
        col = mix(pearl, lashTint, topAO * 0.20);
        if (uEyeWet > 0.01) {
            float lowWet = smoothstep(-0.34, -0.54, vLocalPos.y) * uEyeWet;
            col = mix(col, vec3(0.84, 0.96, 1.00), lowWet * 0.50);
        }
        col *= (0.96 + 0.08 * diffK);
    } else if (uMatMode == 7) {
        // ── Ultra-Delicate Barely-There Pastel Nose Dot (TARGET IMAGE 2!) ──
        col = vec3(0.62, 0.60, 0.92) * (0.76 + 0.24 * diffK);
    } else if (uMatMode == 8) {
        // ── TRUE TRANSPARENT 3D CRYSTAL-GLASS TEARS (Clear interior + sapphire-violet refraction rim + diamond facets!) ──
        // Back-face culled single glass shell: crystal-clear center lets actual pink blush & face show cleanly through,
        // framed by crisp translucent indigo-sapphire refraction depth, sparkling faceted crystal caustics (cyan/violet/pink),
        // a sleek curved upper-left glass highlight arc, and crisp pure-white diamond specular glints!
        vec3 H3 = normalize(normalize(vec3(0.46, -0.54, 0.70)) + V);
        float shimmer = 0.94 + 0.06 * sin(uTime * 4.8 + vWorldPos.y * 16.0 + vWorldPos.x * 12.0);
        // Compact razor-sharp pure-white glossy glass highlights + curved skylight reflection arc!
        float specMain = pow(max(dot(N, H2), 0.0), 175.0) * 1.95;
        float specSub  = pow(max(dot(N, H3), 0.0), 110.0) * 1.20;
        float arcRad   = length(N.xy - vec2(-0.16, 0.22));
        float specArc  = exp(-pow((arcRad - 0.44) / 0.075, 2.0))
                       * smoothstep(0.02, 0.38, -N.x) * smoothstep(0.04, 0.40, N.y) * smoothstep(0.22, 0.62, N.z);
        // Crisp glass silhouette rim: sapphire-indigo internal refraction contour + bright crystal-white outer edge!
        float rimBand  = exp(-pow((ndotv - 0.24) / 0.14, 2.0));
        float rimOuter = pow(1.0 - ndotv, 3.8);
        // Curved upper-internal glass lens refraction shadow (instant 3D depth over bright pink cheeks!)
        float upperRefr = smoothstep(0.00, 0.80, N.y) * smoothstep(0.18, 0.86, ndotv);
        // Sparkling faceted jewel-crystal caustics inside the lower curved bulb!
        float lowerBulb = smoothstep(0.06, -0.78, N.y) * smoothstep(0.12, 0.86, ndotv);
        float facetA = pow(0.5 + 0.5 * sin(N.x * 13.5 + N.y * 9.5 + 0.5), 3.2);
        float facetB = pow(0.5 + 0.5 * cos(N.x * 11.0 - N.y * 12.0 + 1.4), 3.2);
        float dispU = clamp(N.x * 0.60 + 0.50, 0.0, 1.0);
        vec3 prismCol = mix(vec3(0.24, 0.90, 1.00), vec3(1.00, 0.52, 0.98), dispU);
        prismCol = mix(prismCol, vec3(0.46, 0.54, 1.00), facetB * 0.55);

        vec3 glassDepth = vec3(0.14, 0.26, 0.78);
        vec3 rimEdgeCol = mix(vec3(0.24, 0.46, 0.96), vec3(0.96, 0.99, 1.00), smoothstep(0.32, 0.88, rimOuter + diffK * 0.45));
        vec3 causticCol = mix(prismCol, vec3(1.00, 0.99, 1.00), 0.38 + 0.56 * facetA);

        vec3 baseGlass = mix(vec3(0.56, 0.72, 1.00), glassDepth, clamp(upperRefr * 0.78 + rimBand * 0.68, 0.0, 0.94));
        col = baseGlass * (0.64 + 0.26 * diffK) * shimmer
            + causticCol * lowerBulb * (0.88 + 0.72 * facetA)
            + prismCol * rimBand * 0.36
            + rimEdgeCol * rimOuter * 1.25
            + vec3(1.00, 1.00, 1.00) * (specMain * 1.40 + specArc * 1.20 + specSub * 1.05);
        // Crystal-clear transparent interior (~0.10 alpha -> real pink cheek refracts through!) -> sparkling glass rim, facets & highlights!
        alpha = clamp(
            uAlpha * (0.10 + 0.68 * rimBand + 0.82 * rimOuter + 0.52 * lowerBulb * (0.55 + 0.75 * facetA) + 0.28 * upperRefr + 0.92 * specArc + 0.95 * specMain + 0.70 * specSub),
            0.0,
            0.96
        );
    } else if (uMatMode == 9) {
        // ── 3D Forehead-Anchored Vector-Style Anime Anger Vein Mark (Zero Box Clipping!) ──
        vec2 p = vUV * 2.0 - 1.0;
        vec2 q = abs(p);
        // 4 clean curved quarter-circle brackets centered at (±0.50, ±0.50), radius 0.32, curving toward origin
        vec2 c = vec2(0.50, 0.50);
        vec2 d = q - c;
        float dArc;
        if (d.x <= 0.0 && d.y <= 0.0) {
            dArc = abs(length(d) - 0.32);
        } else {
            // Exact distance to the two smoothly rounded bracket tips at (0.18, 0.50) and (0.50, 0.18)
            dArc = min(length(q - vec2(0.18, 0.50)), length(q - vec2(0.50, 0.18)));
        }
        float fillMask = smoothstep(0.088, 0.060, dArc);
        float outMask  = smoothstep(0.138, 0.104, dArc);
        float softHalo = exp(-max(dArc - 0.085, 0.0) * 14.0) * 0.42;
        vec3 fillCol = mix(vec3(1.00, 0.14, 0.32), vec3(1.00, 0.50, 0.68), smoothstep(0.075, 0.0, dArc));
        vec3 outCol  = vec3(0.76, 0.04, 0.24);
        vec3 markCol = mix(outCol, fillCol, fillMask);
        // Crisp white-pink outer rim sheen so the vector mark reads cleanly against lavender forehead!
        float rimRing = smoothstep(0.165, 0.130, dArc) * (1.0 - outMask);
        markCol = mix(vec3(1.00, 0.88, 0.94), markCol, clamp(outMask * 1.15, 0.0, 1.0));
        col = markCol + vec3(1.00, 0.24, 0.46) * softHalo;
        alpha = clamp((max(outMask * 0.98, rimRing * 0.72) + softHalo * 0.46) * uAlpha, 0.0, 1.0);
        if (alpha < 0.012) discard;
        FragColor = vec4(clamp(col, 0.0, 1.0), alpha);
        return;
    } else if (uMatMode == 10) {
        // ── TRUE TRANSPARENT CRYSTAL SOAP-BUBBLE (95% clear interior + thin iridescent rim + curved white highlight!) ──
        // Back-face culled single thin soap/glass film: lets the character's lavender face & nose show cleanly right through!
        vec3 H3 = normalize(normalize(vec3(0.50, -0.52, 0.68)) + V);
        float rimThin  = pow(1.0 - ndotv, 3.6);
        float rimSharp = pow(1.0 - ndotv, 6.5);
        float rimLine  = exp(-pow((ndotv - 0.22) / 0.11, 2.0));
        // Sleek curved glossy window specular arc on upper-left dome + tiny crisp lower-right sparkle dot!
        float bSpec1   = pow(max(dot(N, H2), 0.0), 165.0) * 1.85;
        float bSpec2   = pow(max(dot(N, H3), 0.0), 130.0) * 1.15;
        // Curved window-reflection crescent hugging upper-left curve (N.x ~ -0.45, N.y ~ +0.52)
        float arcRad   = length(N.xy - vec2(-0.18, 0.20));
        float arcBand  = exp(-pow((arcRad - 0.46) / 0.065, 2.0)) * smoothstep(0.05, 0.42, -N.x) * smoothstep(0.05, 0.42, N.y) * smoothstep(0.25, 0.65, N.z);
        // Thin-film soap-bubble iridescence (delicate pink, violet & crystal cyan — ZERO solid blue or opaque white!)
        float irid = 0.5 + 0.5 * sin(N.x * 5.2 - N.y * 4.4 + uTime * 1.6);
        vec3 soapIrid = mix(vec3(1.00, 0.44, 0.92), vec3(0.26, 0.88, 1.00), irid);
        soapIrid = mix(soapIrid, vec3(0.52, 0.46, 0.98), smoothstep(-0.3, 0.5, N.y) * 0.42);
        // Subtle cool periwinkle glass edge contour so the clear bubble outline pops cleanly against bright lavender skin
        vec3 glassEdge = mix(vec3(0.34, 0.40, 0.88), soapIrid, 0.58);

        col = glassEdge * (rimLine * 0.85 + rimThin * 0.72)
            + soapIrid * rimThin * 0.65
            + vec3(1.00, 0.99, 1.00) * (rimSharp * 1.15 + arcBand * 1.15 + bSpec1 * 1.35 + bSpec2 * 0.95);
        // Crystal-clear 96% transparent interior (0.04) -> thin crisp iridescent rim & glossy white highlights!
        alpha = clamp(
            uAlpha * (0.04 + 0.48 * rimLine + 0.72 * rimThin + 0.88 * arcBand + 0.94 * bSpec1 + 0.66 * bSpec2),
            0.0,
            0.94
        );
        if (alpha < 0.01) discard;
        col = col / (vec3(1.0) + col * 0.11);
        FragColor = vec4(clamp(col, 0.0, 1.0), alpha);
        return;
    } else {
        // ── Rich Velvety Midnight-Indigo Lashes, Eyebrows, Smooth Glossy Lips & Crisp Teeth ──
        if (uUseTex == 1) {
            col *= texture(uTex, uv).rgb;
        }
        if (uBaseColor.r < 0.2 && uBaseColor.g < 0.2) {
            col = vec3(0.055, 0.020, 0.190);
        }
        col = col * (0.56 + 0.40 * diffK + 0.12 * diffF);
        col += vec3(0.85, 0.88, 1.00) * spec * (1.0 - uRoughness) * 0.34;
        if (uEmissionStrength > 0.01) {
            vec3 em = (length(uEmissionColor) > 0.01) ? uEmissionColor : uBaseColor.rgb;
            col += em * uEmissionStrength * 0.50;
        }
    }

    // Gentle HDR-friendly soft tone-map preserving vivid neon saturation & creamy highlights!
    col = col / (vec3(1.0) + col * 0.11);
    FragColor = vec4(clamp(col, 0.0, 1.0), clamp(alpha, 0.0, 1.0));
}
"""


class _GLAPI:
    """Thin ctypes wrapper for OpenGL 3.3 Core entrypoints resolved from active QOpenGLContext."""

    def __init__(self, ctx: QOpenGLContext) -> None:
        self._dll = ctypes.windll.opengl32
        self._ctx = ctx

        def _proc(name: str, restype, argtypes):
            addr = ctx.getProcAddress(name.encode("ascii"))
            if addr is not None:
                val = int(addr)
                if val:
                    return ctypes.WINFUNCTYPE(restype, *argtypes)(val)
            fn = getattr(self._dll, name)
            fn.restype = restype
            fn.argtypes = argtypes
            return fn

        c_u32 = ctypes.c_uint
        c_i32 = ctypes.c_int
        c_f32 = ctypes.c_float
        c_u8 = ctypes.c_ubyte
        c_sz = ctypes.c_ssize_t
        c_vp = ctypes.c_void_p
        p_u32 = ctypes.POINTER(c_u32)

        self.glViewport = _proc("glViewport", None, [c_i32, c_i32, c_i32, c_i32])
        self.glClearColor = _proc("glClearColor", None, [c_f32, c_f32, c_f32, c_f32])
        self.glClear = _proc("glClear", None, [c_u32])
        self.glEnable = _proc("glEnable", None, [c_u32])
        self.glDisable = _proc("glDisable", None, [c_u32])
        self.glBlendFunc = _proc("glBlendFunc", None, [c_u32, c_u32])
        self.glBlendFuncSeparate = _proc("glBlendFuncSeparate", None, [c_u32, c_u32, c_u32, c_u32])
        self.glDepthMask = _proc("glDepthMask", None, [c_u8])
        self.glActiveTexture = _proc("glActiveTexture", None, [c_u32])
        self.glBindTexture = _proc("glBindTexture", None, [c_u32, c_u32])

        self.glGenVertexArrays = _proc("glGenVertexArrays", None, [c_i32, p_u32])
        self.glDeleteVertexArrays = _proc("glDeleteVertexArrays", None, [c_i32, p_u32])
        self.glBindVertexArray = _proc("glBindVertexArray", None, [c_u32])

        self.glGenBuffers = _proc("glGenBuffers", None, [c_i32, p_u32])
        self.glDeleteBuffers = _proc("glDeleteBuffers", None, [c_i32, p_u32])
        self.glBindBuffer = _proc("glBindBuffer", None, [c_u32, c_u32])
        self.glBufferData = _proc("glBufferData", None, [c_u32, c_sz, c_vp, c_u32])
        self.glBufferSubData = _proc("glBufferSubData", None, [c_u32, c_sz, c_sz, c_vp])

        self.glEnableVertexAttribArray = _proc("glEnableVertexAttribArray", None, [c_u32])
        self.glVertexAttribPointer = _proc("glVertexAttribPointer", None, [c_u32, c_i32, c_u32, c_u8, c_i32, c_vp])
        self.glDrawArrays = _proc("glDrawArrays", None, [c_u32, c_i32, c_i32])
        self.glDrawElements = _proc("glDrawElements", None, [c_u32, c_i32, c_u32, c_vp])


def _blender_to_gl(arr: np.ndarray) -> np.ndarray:
    """Convert Blender (X right, -Y front, +Z up) -> OpenGL (X right, +Y up, +Z front)."""
    out = np.empty_like(arr, dtype=np.float32)
    out[:, 0] = arr[:, 0]
    out[:, 1] = arr[:, 2]
    out[:, 2] = -arr[:, 1]
    return out


class _StaticProceduralMesh:
    """Compact static GPU mesh for procedural 3D anime teardrop & watery lower-eyelid meniscus."""

    def __init__(self, gl: _GLAPI, pos: np.ndarray, nrm: np.ndarray, uv: np.ndarray, idx: np.ndarray) -> None:
        pos = np.ascontiguousarray(pos, dtype=np.float32)
        nrm = np.ascontiguousarray(nrm, dtype=np.float32)
        uv = np.ascontiguousarray(uv, dtype=np.float32)
        idx = np.ascontiguousarray(idx, dtype=np.uint32)
        self.count = int(idx.size)

        vao = ctypes.c_uint(0)
        gl.glGenVertexArrays(1, ctypes.byref(vao))
        self.vao = int(vao.value)
        gl.glBindVertexArray(self.vao)

        vbos = (ctypes.c_uint * 3)()
        gl.glGenBuffers(3, vbos)
        self.vbo_pos, self.vbo_nrm, self.vbo_uv = int(vbos[0]), int(vbos[1]), int(vbos[2])

        gl.glBindBuffer(GL_ARRAY_BUFFER, self.vbo_pos)
        gl.glBufferData(GL_ARRAY_BUFFER, pos.nbytes, pos.ctypes.data, GL_STATIC_DRAW)
        gl.glEnableVertexAttribArray(0)
        gl.glVertexAttribPointer(0, 3, GL_FLOAT, GL_FALSE, 0, None)

        gl.glBindBuffer(GL_ARRAY_BUFFER, self.vbo_nrm)
        gl.glBufferData(GL_ARRAY_BUFFER, nrm.nbytes, nrm.ctypes.data, GL_STATIC_DRAW)
        gl.glEnableVertexAttribArray(1)
        gl.glVertexAttribPointer(1, 3, GL_FLOAT, GL_FALSE, 0, None)

        gl.glBindBuffer(GL_ARRAY_BUFFER, self.vbo_uv)
        gl.glBufferData(GL_ARRAY_BUFFER, uv.nbytes, uv.ctypes.data, GL_STATIC_DRAW)
        gl.glEnableVertexAttribArray(2)
        gl.glVertexAttribPointer(2, 2, GL_FLOAT, GL_FALSE, 0, None)

        ebo = ctypes.c_uint(0)
        gl.glGenBuffers(1, ctypes.byref(ebo))
        self.ebo = int(ebo.value)
        gl.glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, self.ebo)
        gl.glBufferData(GL_ELEMENT_ARRAY_BUFFER, idx.nbytes, idx.ctypes.data, GL_STATIC_DRAW)

        gl.glBindVertexArray(0)

    def draw(self, gl: _GLAPI) -> None:
        gl.glBindVertexArray(self.vao)
        gl.glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, self.ebo)
        gl.glDrawElements(GL_TRIANGLES, self.count, GL_UNSIGNED_INT, None)
        gl.glBindVertexArray(0)

    def cleanup(self, gl: _GLAPI) -> None:
        arr = (ctypes.c_uint * 3)(self.vbo_pos, self.vbo_nrm, self.vbo_uv)
        gl.glDeleteBuffers(3, arr)
        e = ctypes.c_uint(self.ebo)
        gl.glDeleteBuffers(1, ctypes.byref(e))
        v = ctypes.c_uint(self.vao)
        gl.glDeleteVertexArrays(1, ctypes.byref(v))


def _build_teardrop_mesh(gl: _GLAPI, stacks: int = 14, slices: int = 20) -> _StaticProceduralMesh:
    """Build a curvaceous, jewel-like 3D crystal teardrop mesh (tapered upper neck -> plump glassy lower bulb)."""
    verts: list[list[float]] = []
    norms: list[list[float]] = []
    uvs: list[list[float]] = []
    for i in range(stacks + 1):
        v = i / float(stacks)
        th = v * math.pi
        # Authentic anime crystal teardrop silhouette: gracefully pinched top stem + lush curved lower belly!
        s_half = math.sin(th * 0.5)
        r = math.sin(th) * (0.28 + 0.72 * (s_half ** 1.35)) * 0.82
        y = math.cos(th) * 1.22 - 0.14
        # Analytic smooth derivative for crisp glass refraction normals
        dr_dth = (math.cos(th) * (0.28 + 0.72 * (s_half ** 1.35))
                  + math.sin(th) * (0.72 * 1.35 * (max(1e-4, s_half) ** 0.35) * 0.5 * math.cos(th * 0.5))) * 0.82
        dy_dth = -math.sin(th) * 1.22
        nr = -dy_dth
        ny = dr_dth
        for j in range(slices + 1):
            u = j / float(slices)
            phi = u * 2.0 * math.pi
            cx, cz = math.cos(phi), math.sin(phi)
            verts.append([r * cx, y, r * cz * 0.82])
            nx, nz = nr * cx, nr * cz
            ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            norms.append([nx / ln, ny / ln, nz / ln])
            uvs.append([u, v])

    indices: list[int] = []
    stride = slices + 1
    for i in range(stacks):
        for j in range(slices):
            a = i * stride + j
            b = a + stride
            # Outward CCW winding so GL_CULL_FACE renders ONLY the clean front crystal glass surface!
            indices.extend([a, a + 1, b, a + 1, b + 1, b])

    return _StaticProceduralMesh(
        gl,
        np.asarray(verts, dtype=np.float32),
        np.asarray(norms, dtype=np.float32),
        np.asarray(uvs, dtype=np.float32),
        np.asarray(indices, dtype=np.uint32),
    )


def _build_sleep_bubble_mesh(gl: _GLAPI, stacks: int = 14, slices: int = 20) -> _StaticProceduralMesh:
    """Build a smooth 3D crystal soap-bubble sphere anchored at its contact neck (0,0,0) so it inflates cleanly from the nose."""
    verts: list[list[float]] = []
    norms: list[list[float]] = []
    uvs: list[list[float]] = []
    # Offset sphere center gently outward-right-up (+0.65, +0.34, +0.62) so it clears the cute sleeping mouth!
    ox, oy, oz = 0.65, 0.34, 0.62
    for i in range(stacks + 1):
        v = i / float(stacks)
        th = v * math.pi
        st, ct = math.sin(th), math.cos(th)
        for j in range(slices + 1):
            u = j / float(slices)
            phi = u * 2.0 * math.pi
            cp, sp = math.cos(phi), math.sin(phi)
            nx, ny, nz = st * cp, ct, st * sp
            verts.append([ox + nx, oy + ny, oz + nz * 0.92])
            norms.append([nx, ny, nz])
            uvs.append([u, v])

    indices: list[int] = []
    stride = slices + 1
    for i in range(stacks):
        for j in range(slices):
            a = i * stride + j
            b = a + stride
            # Outward CCW winding so GL_CULL_FACE renders ONLY the single transparent front soap-bubble film!
            indices.extend([a, a + 1, b, a + 1, b + 1, b])

    return _StaticProceduralMesh(
        gl,
        np.asarray(verts, dtype=np.float32),
        np.asarray(norms, dtype=np.float32),
        np.asarray(uvs, dtype=np.float32),
        np.asarray(indices, dtype=np.uint32),
    )


def _build_smile_cap_mesh(gl: _GLAPI, stacks: int = 8, slices: int = 12) -> _StaticProceduralMesh:
    """Build a tiny smooth glossy 3D rounded cap to finish the upper smile corners smoothly (no sharp wedge tips!)."""
    verts: list[list[float]] = []
    norms: list[list[float]] = []
    uvs: list[list[float]] = []
    for i in range(stacks + 1):
        v = i / float(stacks)
        th = v * math.pi
        st, ct = math.sin(th), math.cos(th)
        for j in range(slices + 1):
            u = j / float(slices)
            phi = u * 2.0 * math.pi
            cp, sp = math.cos(phi), math.sin(phi)
            nx, ny, nz = st * cp, ct, st * sp
            verts.append([nx, ny, nz * 0.72])
            norms.append([nx, ny, nz])
            uvs.append([u, v])
    indices: list[int] = []
    stride = slices + 1
    for i in range(stacks):
        for j in range(slices):
            a = i * stride + j
            b = a + stride
            indices.extend([a, b, a + 1, a + 1, b, b + 1])
    return _StaticProceduralMesh(
        gl,
        np.asarray(verts, dtype=np.float32),
        np.asarray(norms, dtype=np.float32),
        np.asarray(uvs, dtype=np.float32),
        np.asarray(indices, dtype=np.uint32),
    )


def _build_forehead_quad_mesh(gl: _GLAPI) -> _StaticProceduralMesh:
    """Build a reusable 2-triangle quad in local 3D space for crisp forehead-anchored anime FX (zero leaks)."""
    pos = np.array([
        [-1.0, -1.0, 0.0],
        [ 1.0, -1.0, 0.0],
        [ 1.0,  1.0, 0.0],
        [-1.0,  1.0, 0.0],
    ], dtype=np.float32)
    nrm = np.array([
        [0.0, 0.0, 1.0],
        [0.0, 0.0, 1.0],
        [0.0, 0.0, 1.0],
        [0.0, 0.0, 1.0],
    ], dtype=np.float32)
    uv = np.array([
        [0.0, 0.0],
        [1.0, 0.0],
        [1.0, 1.0],
        [0.0, 1.0],
    ], dtype=np.float32)
    idx = np.array([0, 1, 2, 0, 2, 3], dtype=np.uint32)
    return _StaticProceduralMesh(gl, pos, nrm, uv, idx)


def _build_cheek_surface_grid(head_part: Optional[MeshPart]) -> tuple[np.ndarray, float, float, float, float]:
    """Precompute an exact 24x24 front-cheek Z heightmap directly from Head_Mesh 3D vertices
    so anime teardrops physically hug the actual rounded-cube cheek curvature with zero floating."""
    x_min, x_max = 0.15, 1.25
    y_min, y_max = -0.99, -0.25
    nx, ny = 24, 24
    xs = np.linspace(x_min, x_max, nx, dtype=np.float32)
    ys = np.linspace(y_min, y_max, ny, dtype=np.float32)

    # Analytical fallback baseline matching Head_Mesh
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    xn = np.clip(gx / 1.34, 0.0, 0.985)
    yn = np.clip(np.abs(gy) / 1.00, 0.0, 0.985)
    grid = (0.702 * np.power(np.maximum(0.002, 1.0 - np.power(xn, 3.6) - np.power(yn, 3.6)), 1.0 / 3.6)).astype(np.float32)

    if head_part is not None and len(head_part.base_positions) > 0:
        pts = _blender_to_gl(head_part.base_positions)
        front = pts[pts[:, 2] > 0.10]
        if len(front) > 20:
            fx = np.abs(front[:, 0])
            fy = front[:, 1]
            fz = front[:, 2]
            for i in range(nx):
                dx = fx - xs[i]
                for j in range(ny):
                    dy = fy - ys[j]
                    d2 = dx * dx + dy * dy
                    near = d2 < (0.095 * 0.095)
                    if np.any(near):
                        w = 1.0 / (d2[near] + 1e-4)
                        grid[i, j] = float(np.sum(fz[near] * w) / np.sum(w))
    return grid, x_min, x_max, y_min, y_max


def _build_tear_meniscus_mesh(
    gl: _GLAPI,
    side_sign: float,
    segs: int = 22,
    rings: int = 8,
    surface_z_fn=None,
) -> _StaticProceduralMesh:
    """Build a glistening curved watery tear-pool tube hugging the compact lower eyelid rim."""
    cx = side_sign * (0.668 - _EYE_SHIFT_IN)
    cy = -0.354 + _EYE_SHIFT_Y
    rad_x = 0.236 * _EYE_SCALE
    rad_y = 0.232 * _EYE_SCALE
    verts: list[list[float]] = []
    norms: list[list[float]] = []
    uvs: list[list[float]] = []

    for i in range(segs + 1):
        u = i / float(segs)
        ang = math.radians(-162.0 + u * 144.0)
        # Swell slightly fuller toward the outer eye corner (like anime crystal tear pools brimming at lower corners!)
        outer_u = u if side_sign > 0.0 else (1.0 - u)
        env = (math.sin(u * math.pi) ** 0.68) * (0.78 + 0.58 * (outer_u ** 1.25))
        tube_r = 0.028 * env
        px0 = cx + math.cos(ang) * rad_x
        py0 = cy + math.sin(ang) * rad_y - 0.004 * env
        if surface_z_fn is not None:
            pz0 = float(surface_z_fn(abs(px0), py0)) + 0.052
        else:
            pz0 = 0.735 - 0.036 * (abs(math.cos(ang)) ** 1.6)
        rx = math.cos(ang)
        ry = math.sin(ang)

        for j in range(rings + 1):
            v = j / float(rings)
            phi = v * 2.0 * math.pi
            cp, sp = math.cos(phi), math.sin(phi)
            nx = rx * cp
            ny = ry * cp
            nz = sp
            verts.append([px0 + nx * tube_r, py0 + ny * tube_r, pz0 + nz * tube_r * 0.75])
            ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            norms.append([nx / ln, ny / ln, nz / ln])
            uvs.append([u, v])

    indices: list[int] = []
    stride = rings + 1
    for i in range(segs):
        for j in range(rings):
            a = i * stride + j
            b = a + stride
            indices.extend([a, b, a + 1, a + 1, b, b + 1])

    return _StaticProceduralMesh(
        gl,
        np.asarray(verts, dtype=np.float32),
        np.asarray(norms, dtype=np.float32),
        np.asarray(uvs, dtype=np.float32),
        np.asarray(indices, dtype=np.uint32),
    )


class _GPUMesh:
    """One Blender mesh part uploaded to GPU with TARGET IMAGE 2 proportional tuning & real-time morphing."""

    _EYE_GROUP = (
        "Eye_Sclera_L", "Eye_Sclera_R",
        "Eye_Iris_L", "Eye_Iris_R",
        "Eye_Cornea_L", "Eye_Cornea_R",
        "Eye_Highlights_L", "Eye_Highlights_R",
        "Eye_Heart_L", "Eye_Heart_R",
        "Eyelid_Upper_L", "Eyelid_Upper_R",
        "Eyelid_Lower_L", "Eyelid_Lower_R",
    )

    def __init__(self, gl: _GLAPI, part: MeshPart, surface_z_fn=None) -> None:
        self.name = part.name
        self.part = part
        self.base_pos = _blender_to_gl(part.base_positions)
        self.base_nrm = _blender_to_gl(part.normals)
        self.uvs = np.ascontiguousarray(part.uvs, dtype=np.float32)
        self.orig_vert_map = part.orig_vert_map

        # Pre-convert shape key deltas into OpenGL space & expanded vertex arrays
        self.deltas_gl: dict[str, np.ndarray] = {}
        for kn, d in part.shape_deltas.items():
            self.deltas_gl[kn] = np.ascontiguousarray(_blender_to_gl(d)[self.orig_vert_map], dtype=np.float32)

        self.side_sign = 1.0 if self.name.endswith("_L") else (-1.0 if self.name.endswith("_R") else 0.0)
        raw_eye_c = np.array([self.side_sign * 0.668, -0.352, 0.728], dtype=np.float32)
        new_eye_c = np.array(
            [self.side_sign * (0.668 - _EYE_SHIFT_IN), -0.352 + _EYE_SHIFT_Y, 0.728],
            dtype=np.float32,
        )
        self.eye_center_gl = new_eye_c

        # ── TARGET IMAGE 2 PROPORTIONAL POLISH (preserves 100% of real Blender geometry & shape keys!) ──
        if self.name in self._EYE_GROUP:
            # Uniformly scale entire eye assembly & its shape-key deltas to match TARGET IMAGE 2's adorable
            # compact anime eye proportions, opening lush glowing pink blush cheek space right below the eyes!
            rel = self.base_pos - raw_eye_c
            rel[:, 0] *= _EYE_SCALE
            rel[:, 1] *= _EYE_SCALE
            rel[:, 2] *= 0.96
            self.base_pos = (new_eye_c + rel).astype(np.float32)
            for kn in self.deltas_gl:
                self.deltas_gl[kn][:, 0] *= _EYE_SCALE
                self.deltas_gl[kn][:, 1] *= _EYE_SCALE
                self.deltas_gl[kn][:, 2] *= 0.96

            # Attach black upper eyelash arch 100% FLUSH to the curved white sclera crescent (ZERO lavender skin gap!)
            if self.name in ("Eye_Sclera_L", "Eye_Sclera_R"):
                r_s = self.base_pos - new_eye_c
                r_s[:, 0] *= 1.045
                r_s[:, 1] *= 1.040
                r_s[:, 0] += self.side_sign * 0.002
                r_s[:, 2] += 0.001
                self.base_pos = (new_eye_c + r_s).astype(np.float32)
            elif self.name in ("Eyelid_Upper_L", "Eyelid_Upper_R"):
                r_u = self.base_pos - new_eye_c
                r_u[:, 0] *= 0.962
                r_u[:, 1] *= 0.968
                r_u[:, 1] -= 0.008
                r_u[:, 2] += 0.015
                self.base_pos = (new_eye_c + r_u).astype(np.float32)
                for kn in self.deltas_gl:
                    self.deltas_gl[kn][:, 0] *= 0.975
                    self.deltas_gl[kn][:, 1] *= 1.000
                    # Ensure closing eyelids always sit cleanly in front of iris & highlights (zero poke-through!)
                    if kn in ("Eye_Blink_Both", "Eye_Blink_Left", "Eye_Blink_Right", "Eye_Happy_Closed", "Eye_Half_Closed", "Eye_Squint", "Eye_Angry", "Eye_Sad"):
                        self.deltas_gl[kn][:, 2] += 0.018
            elif self.name in ("Eyelid_Lower_L", "Eyelid_Lower_R"):
                r_l = self.base_pos - new_eye_c
                r_l[:, 2] += 0.014
                self.base_pos = (new_eye_c + r_l).astype(np.float32)
                for kn in self.deltas_gl:
                    if kn in ("Eye_Blink_Both", "Eye_Blink_Left", "Eye_Blink_Right", "Eye_Happy_Closed", "Eye_Squint", "Eye_Angry", "Eye_Sad"):
                        self.deltas_gl[kn][:, 2] += 0.022
            elif self.name in ("Eye_Iris_L", "Eye_Iris_R"):
                r_i = self.base_pos - new_eye_c
                r_i[:, 0] *= 0.975
                r_i[:, 1] *= 0.985
                r_i[:, 0] -= self.side_sign * 0.010
                r_i[:, 1] -= 0.006
                r_i[:, 2] += 0.004
                self.base_pos = (new_eye_c + r_i).astype(np.float32)
            elif self.name in ("Eye_Highlights_L", "Eye_Highlights_R"):
                r_h = self.base_pos - new_eye_c
                r_h[:, 0] *= 0.968
                r_h[:, 1] *= 0.978
                r_h[:, 0] -= self.side_sign * 0.010
                r_h[:, 1] -= 0.006
                r_h[:, 2] += 0.006

                # Place white catchlight circles cleanly INSIDE the upper-left iris & angled sideways along the curve (IMAGE 2!)
                n_v = len(r_h)
                adj: list[list[int]] = [[] for _ in range(n_v)]
                for _mn, _ix in part.submeshes:
                    _tris = np.asarray(_ix, dtype=np.int32).reshape(-1, 3)
                    for _a, _b, _c in _tris:
                        a, b, c = int(_a), int(_b), int(_c)
                        adj[a].extend((b, c))
                        adj[b].extend((a, c))
                        adj[c].extend((a, b))
                seen = np.zeros(n_v, dtype=bool)
                for _i in range(n_v):
                    if seen[_i]:
                        continue
                    stack = [_i]
                    seen[_i] = True
                    comp: list[int] = []
                    while stack:
                        u = stack.pop()
                        comp.append(u)
                        for v in adj[u]:
                            if not seen[v]:
                                seen[v] = True
                                stack.append(v)
                    idx_arr = np.asarray(comp, dtype=np.int32)
                    pts = r_h[idx_arr]
                    cx_c = float(pts[:, 0].mean() + self.side_sign * 0.010)
                    cy_c = float(pts[:, 1].mean() + 0.003)
                    # 1) Big upper-left white catchlight oval: true slanted oval (+36 deg tangent to 10:30 curve!), clear of black pupil!
                    if cx_c < 0.0 and cy_c > 0.055:
                        c0 = pts.mean(axis=0)
                        loc = pts - c0
                        loc[:, 0] *= 1.12
                        loc[:, 1] *= 0.86
                        ca, sa = math.cos(math.radians(36.0)), math.sin(math.radians(36.0))
                        lx = loc[:, 0] * ca - loc[:, 1] * sa
                        ly = loc[:, 0] * sa + loc[:, 1] * ca
                        loc[:, 0], loc[:, 1] = lx, ly
                        r_h[idx_arr] = c0 + loc
                        r_h[idx_arr, 0] -= 0.014
                        r_h[idx_arr, 1] += 0.028
                        r_h[idx_arr, 2] -= 0.003
                    # 2) Small upper-right white dot: compact & tucked cleanly on the upper-right outer side!
                    elif cx_c > 0.045 and cy_c > 0.045:
                        c0 = pts.mean(axis=0)
                        r_h[idx_arr] = c0 + (pts - c0) * 0.60
                        r_h[idx_arr, 0] += 0.018
                        r_h[idx_arr, 1] += 0.014
                    # 3) Bottom-center glowing white pearl: sit cleanly at the lower iris rim below the black pupil
                    elif abs(cx_c) < 0.04 and cy_c < -0.09:
                        c0 = pts.mean(axis=0)
                        loc = pts - c0
                        loc[:, 0] *= 0.90
                        loc[:, 1] *= 1.22
                        r_h[idx_arr] = c0 + loc
                        r_h[idx_arr, 1] -= 0.013

                self.base_pos = (new_eye_c + r_h).astype(np.float32)

        elif self.name in ("Mouth_Lips", "Mouth_Cavity", "Mouth_Tongue", "Mouth_Teeth"):
            # Cute compact kawaii U-cup smile proportions matching IMAGE 2 (preserves all 13 mouth shape keys & lip-sync!)
            self.base_pos[:, 0] *= 0.90
            for kn in self.deltas_gl:
                self.deltas_gl[kn][:, 0] *= 0.90

            if self.name == "Mouth_Lips":
                # Smoothly soften the upper lip curve & remove sharp drooping wedge points (finished with rounded 3D smile caps!)
                ax_b = np.abs(self.base_pos[:, 0])
                max_x = max(0.10, float(ax_b.max()))
                t_c = np.clip((ax_b - max_x * 0.56) / (max_x * 0.44), 0.0, 1.0)
                smooth_c = t_c * t_c * (3.0 - 2.0 * t_c)
                tip_t = np.clip((t_c - 0.52) / 0.48, 0.0, 1.0)
                self.base_pos[:, 0] -= np.sign(self.base_pos[:, 0]) * (tip_t ** 1.7) * 0.009
                self.base_pos[:, 1] += (smooth_c ** 2.2) * 0.005

                upper_mask = np.clip((self.base_pos[:, 1] + 0.568) / 0.018, 0.0, 1.0)
                center_dip = np.exp(-((self.base_pos[:, 0] / 0.062) ** 2)) * upper_mask
                for sk in ("Mouth_Big_Smile", "Mouth_Smile", "Mouth_Laugh", "Mouth_Grin"):
                    if sk in self.deltas_gl:
                        d_sk = self.deltas_gl[sk]
                        # Smooth gentle smiling arch (ZERO spiky devil-horn lift; smooth rounded corner caps finish ends!)
                        d_sk[:, 1] += (smooth_c ** 2.0) * 0.008
                        d_sk[:, 0] -= np.sign(self.base_pos[:, 0]) * (tip_t ** 1.6) * 0.014
                        d_sk[:, 1] -= center_dip * 0.004
            elif self.name == "Mouth_Cavity":
                ax_b = np.abs(self.base_pos[:, 0])
                max_x = max(0.10, float(ax_b.max()))
                t_c = np.clip((ax_b - max_x * 0.56) / (max_x * 0.44), 0.0, 1.0)
                smooth_c = t_c * t_c * (3.0 - 2.0 * t_c)
                for sk in ("Mouth_Big_Smile", "Mouth_Smile", "Mouth_Laugh", "Mouth_Grin"):
                    if sk in self.deltas_gl:
                        self.deltas_gl[sk][:, 1] += (smooth_c ** 2.0) * 0.005
                        self.deltas_gl[sk][:, 0] *= 0.90

        elif self.name in ("Eyebrow_L", "Eyebrow_R"):
            # Sleek, delicate, compact arched brows sitting neatly right above the compact eyes (TARGET IMAGE 2!)
            brow_c = np.array([self.side_sign * 0.672, 0.090, 0.695], dtype=np.float32)
            new_bc = np.array([self.side_sign * (0.672 - _EYE_SHIFT_IN), 0.090 + _BROW_SHIFT_Y, 0.702], dtype=np.float32)
            rb = self.base_pos - brow_c
            rb[:, 0] *= _BROW_SCALE
            rb[:, 1] *= 0.88
            self.base_pos = (new_bc + rb).astype(np.float32)
            for kn in self.deltas_gl:
                self.deltas_gl[kn][:, 0] *= _BROW_SCALE
                self.deltas_gl[kn][:, 1] *= 0.88

        elif self.name == "Head_Mesh":
            # Craft a strictly symmetrical, boundary-safe 3D Kawaii mochi cheek puff on Cheek_Puff_Both/Left/Right!
            # Plumps both lower cheek apples forward (+Z) and softly rounds them outward within the cube's 1.34 bounds
            # without stretching the cube, distorting eye shapes, or crossing boundaries!
            vx = self.base_pos[:, 0]
            vy = self.base_pos[:, 1]
            vz = self.base_pos[:, 2]
            ax = np.abs(vx)
            sgn_x = np.sign(vx)

            def _ss(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
                t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
                return t * t * (3.0 - 2.0 * t)

            # Soft rounded 3D apple dome centered on cheek anchor (±0.75, -0.61), zero on eyes/mouth/top/edges!
            front_w = _ss(0.18, 0.56, vz)
            y_w = _ss(-0.91, -0.74, vy) * _ss(-0.42, -0.53, vy)
            x_in_w = _ss(0.32, 0.50, ax)
            x_out_w = _ss(1.31, 1.02, ax)
            dome = np.exp(-(((ax - 0.75) / 0.25) ** 2 + ((vy + 0.61) / 0.17) ** 2)) * front_w * y_w * x_in_w
            # Gentle rounded lower-cheek side curve capped strictly inside the 1.34 cube silhouette!
            side_round = np.exp(-(((ax - 1.04) / 0.22) ** 2 + ((vy + 0.63) / 0.19) ** 2)) * _ss(0.08, 0.42, vz) * y_w * x_out_w
            for kn in ("Cheek_Puff_Both", "Cheek_Puff_Left", "Cheek_Puff_Right"):
                if kn in self.deltas_gl:
                    if kn == "Cheek_Puff_Left":
                        smask = (vx > 0.0).astype(np.float32)
                    elif kn == "Cheek_Puff_Right":
                        smask = (vx < 0.0).astype(np.float32)
                    else:
                        smask = np.ones_like(vx, dtype=np.float32)
                    d_new = np.zeros_like(self.deltas_gl[kn], dtype=np.float32)
                    # Controlled lateral rounding (max +0.068 -> never exceeds 1.34 cube edge!)
                    d_new[:, 0] = sgn_x * (0.044 * dome + 0.056 * side_round) * smask
                    # Soft downward plump pouch curvature
                    d_new[:, 1] = (-0.026 * dome - 0.012 * side_round) * smask
                    # Rich forward 3D mochi dome volume on both cheek apples
                    d_new[:, 2] = (0.165 * dome + 0.036 * side_round) * smask
                    self.deltas_gl[kn] = np.ascontiguousarray(d_new, dtype=np.float32)

        elif self.name in ("Cheek_Marks_L", "Cheek_Marks_R"):
            # Anchor ALL SIX crisp white diagonal blush strokes (3 Left + 3 Right) centered squarely INSIDE
            # the fixed cheek blush anchors (±0.720, -0.600), and snap every vertex onto Head_Mesh's exact
            # front cheek curvature (+0.024 lift) so ZERO stroke is clipped by depth or floats awkwardly!
            c0 = self.base_pos.mean(axis=0)
            rel_cm = (self.base_pos - c0) * np.array([0.90, 0.94, 0.40], dtype=np.float32)
            target_cm = np.array([self.side_sign * _BLUSH_ANCHOR_X, _BLUSH_ANCHOR_Y - 0.004, float(c0[2])], dtype=np.float32)
            pos_cm = (target_cm + rel_cm).astype(np.float32)
            if surface_z_fn is not None:
                for vi in range(len(pos_cm)):
                    sx_v = abs(float(pos_cm[vi, 0]))
                    sy_v = float(pos_cm[vi, 1])
                    pos_cm[vi, 2] = float(surface_z_fn(sx_v, sy_v)) + 0.024 + float(rel_cm[vi, 2])
            else:
                pos_cm[:, 2] += 0.034
            self.base_pos = pos_cm
            # Zero out Blender's side-drift Cheek_Marks morphs; exact puff dome tracking is applied cleanly in _draw_pass!
            for kn in self.deltas_gl:
                self.deltas_gl[kn][:] = 0.0

        elif self.name in ("Tear_L", "Tear_R"):
            # Align Blender's outer corner crystal tears neatly to the compact eye corner!
            self.base_pos[:, 0] -= self.side_sign * 0.055
            self.base_pos[:, 1] += 0.032
            self.base_pos[:, 2] += 0.030

        self.dynamic = bool(self.deltas_gl)
        self._work_pos = self.base_pos.copy()
        self._last_weights: dict[str, float] = {}

        self.is_eye_movable = self.name in (
            "Eye_Iris_L", "Eye_Iris_R", "Eye_Highlights_L", "Eye_Highlights_R",
            "Eye_Heart_L", "Eye_Heart_R",
        )
        self.is_iris_scalable = self.name in (
            "Eye_Iris_L", "Eye_Iris_R", "Eye_Highlights_L", "Eye_Highlights_R",
        )
        self.eye_pivot = np.array(
            [float(new_eye_c[0]), float(new_eye_c[1]), 0.48],
            dtype=np.float32,
        )

        # Create VAO + VBOs
        vao = ctypes.c_uint(0)
        gl.glGenVertexArrays(1, ctypes.byref(vao))
        self.vao = int(vao.value)
        gl.glBindVertexArray(self.vao)

        vbos = (ctypes.c_uint * 3)()
        gl.glGenBuffers(3, vbos)
        self.vbo_pos, self.vbo_nrm, self.vbo_uv = int(vbos[0]), int(vbos[1]), int(vbos[2])

        usage = GL_DYNAMIC_DRAW if self.dynamic else GL_STATIC_DRAW
        gl.glBindBuffer(GL_ARRAY_BUFFER, self.vbo_pos)
        gl.glBufferData(GL_ARRAY_BUFFER, self.base_pos.nbytes, self.base_pos.ctypes.data, usage)
        gl.glEnableVertexAttribArray(0)
        gl.glVertexAttribPointer(0, 3, GL_FLOAT, GL_FALSE, 0, None)

        gl.glBindBuffer(GL_ARRAY_BUFFER, self.vbo_nrm)
        gl.glBufferData(GL_ARRAY_BUFFER, self.base_nrm.nbytes, self.base_nrm.ctypes.data, GL_STATIC_DRAW)
        gl.glEnableVertexAttribArray(1)
        gl.glVertexAttribPointer(1, 3, GL_FLOAT, GL_FALSE, 0, None)

        gl.glBindBuffer(GL_ARRAY_BUFFER, self.vbo_uv)
        gl.glBufferData(GL_ARRAY_BUFFER, self.uvs.nbytes, self.uvs.ctypes.data, GL_STATIC_DRAW)
        gl.glEnableVertexAttribArray(2)
        gl.glVertexAttribPointer(2, 2, GL_FLOAT, GL_FALSE, 0, None)

        self.submeshes: list[tuple[str, int, int]] = []
        for mname, idxs in part.submeshes:
            arr = np.ascontiguousarray(idxs, dtype=np.uint32)
            ebo = ctypes.c_uint(0)
            gl.glGenBuffers(1, ctypes.byref(ebo))
            gl.glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, int(ebo.value))
            gl.glBufferData(GL_ELEMENT_ARRAY_BUFFER, arr.nbytes, arr.ctypes.data, GL_STATIC_DRAW)
            self.submeshes.append((mname, int(ebo.value), int(arr.size)))

        gl.glBindVertexArray(0)

    def update_morph(self, gl: _GLAPI, weights: dict[str, float]) -> None:
        if not self.dynamic:
            return
        changed = False
        for kn in self.deltas_gl:
            w = float(weights.get(kn, 0.0))
            if abs(w - self._last_weights.get(kn, -1.0)) > 0.002:
                changed = True
                break
        if not changed:
            return

        np.copyto(self._work_pos, self.base_pos)
        for kn, delta in self.deltas_gl.items():
            w = float(weights.get(kn, 0.0))
            self._last_weights[kn] = w
            if abs(w) > 1e-4:
                self._work_pos += delta * w

        gl.glBindBuffer(GL_ARRAY_BUFFER, self.vbo_pos)
        gl.glBufferSubData(GL_ARRAY_BUFFER, 0, self._work_pos.nbytes, self._work_pos.ctypes.data)

    def cleanup(self, gl: _GLAPI) -> None:
        arr = (ctypes.c_uint * 3)(self.vbo_pos, self.vbo_nrm, self.vbo_uv)
        gl.glDeleteBuffers(3, arr)
        for _, ebo, _ in self.submeshes:
            e = ctypes.c_uint(ebo)
            gl.glDeleteBuffers(1, ctypes.byref(e))
        v = ctypes.c_uint(self.vao)
        gl.glDeleteVertexArrays(1, ctypes.byref(v))


class KawaiiGLRenderer:
    """Real-time OpenGL 3.3 Core renderer for the user's Blender Kawaii 3D companion."""

    def __init__(self, blend_path: Optional[Path] = None) -> None:
        self._scene: BlendScene = load_kawaii_scene(blend_path=blend_path)
        self._cheek_grid, self._cg_x0, self._cg_x1, self._cg_y0, self._cg_y1 = _build_cheek_surface_grid(
            self._scene.parts.get("Head_Mesh")
        )
        self._ctx: Optional[QOpenGLContext] = None
        self._surf: Optional[QOffscreenSurface] = None
        self._fbo: Optional[QOpenGLFramebufferObject] = None
        self._fbo_size: tuple[int, int] = (0, 0)
        self._gl: Optional[_GLAPI] = None
        self._bg_prog: Optional[QOpenGLShaderProgram] = None
        self._bg_tex: Optional[QOpenGLTexture] = None
        self._mesh_prog: Optional[QOpenGLShaderProgram] = None
        self._bg_vao: int = 0
        self._bg_vbo: int = 0
        self._gpu_meshes: list[_GPUMesh] = []
        self._drop_mesh: Optional[_StaticProceduralMesh] = None
        self._meniscus_l: Optional[_StaticProceduralMesh] = None
        self._meniscus_r: Optional[_StaticProceduralMesh] = None
        self._smile_cap_mesh: Optional[_StaticProceduralMesh] = None
        self._forehead_fx_mesh: Optional[_StaticProceduralMesh] = None
        self._bubble_mesh: Optional[_StaticProceduralMesh] = None
        self._mouth_lips_gm: Optional[_GPUMesh] = None
        self._mouth_l_idx: int = 0
        self._mouth_r_idx: int = 0
        self._textures: dict[str, QOpenGLTexture] = {}
        self._initialized: bool = False
        self._external_ctx: bool = False
        self._init_error: str = ""
        self._bg_u: dict[str, int] = {}
        self._m_u: dict[str, int] = {}

    @property
    def scene(self) -> BlendScene:
        return self._scene

    def sample_cheek_z(self, abs_x: float, y: float) -> float:
        """O(1) bilinear lookup of the actual Head_Mesh front cheek surface Z coordinate."""
        g = self._cheek_grid
        nx, ny = g.shape
        ux = max(0.0, min(1.0, (abs(float(abs_x)) - self._cg_x0) / max(1e-5, self._cg_x1 - self._cg_x0))) * (nx - 1)
        uy = max(0.0, min(1.0, (float(y) - self._cg_y0) / max(1e-5, self._cg_y1 - self._cg_y0))) * (ny - 1)
        i0 = min(nx - 2, int(ux))
        j0 = min(ny - 2, int(uy))
        fx = ux - i0
        fy = uy - j0
        z00 = float(g[i0, j0])
        z10 = float(g[i0 + 1, j0])
        z01 = float(g[i0, j0 + 1])
        z11 = float(g[i0 + 1, j0 + 1])
        return (z00 * (1.0 - fx) + z10 * fx) * (1.0 - fy) + (z01 * (1.0 - fx) + z11 * fx) * fy

    def _init_gpu_resources(self, ctx: QOpenGLContext) -> None:
        """Compile shaders, cache uniform locations, upload textures, all 26 Blender meshes & tear meshes."""
        gl = _GLAPI(ctx)
        self._gl = gl

        bg_prog = QOpenGLShaderProgram()
        if not bg_prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, _BG_VERT):
            raise RuntimeError(f"BG vert: {bg_prog.log()}")
        if not bg_prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, _BG_FRAG):
            raise RuntimeError(f"BG frag: {bg_prog.log()}")
        if not bg_prog.link():
            raise RuntimeError(f"BG link: {bg_prog.log()}")
        self._bg_prog = bg_prog
        self._bg_u = {
            k: bg_prog.uniformLocation(k)
            for k in (
                "uTime", "uAspect", "uAmp", "uSparkle", "uMoodTint",
                "uMoodStrength", "uHeadBox", "uFloorUV", "uBlush",
                "uSleepZ", "uAngerMark", "uSweatDrop", "uHoverRing",
                "uHappySparkles", "uShyHearts", "uExclamMark", "uQuestMark",
                "uFrustPuff", "uRelaxGlow", "uDisco", "uMusicBeat", "uBgTex",
            )
        }

        bg_img = _generate_galaxy_backdrop_image(512, 384)
        bg_tex = QOpenGLTexture(bg_img)
        bg_tex.setMinificationFilter(QOpenGLTexture.Filter.Linear)
        bg_tex.setMagnificationFilter(QOpenGLTexture.Filter.Linear)
        bg_tex.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
        self._bg_tex = bg_tex

        m_prog = QOpenGLShaderProgram()
        if not m_prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, _MESH_VERT):
            raise RuntimeError(f"Mesh vert: {m_prog.log()}")
        if not m_prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, _MESH_FRAG):
            raise RuntimeError(f"Mesh frag: {m_prog.log()}")
        if not m_prog.link():
            raise RuntimeError(f"Mesh link: {m_prog.log()}")
        self._mesh_prog = m_prog
        self._m_u = {
            k: m_prog.uniformLocation(k)
            for k in (
                "uMVP", "uModel", "uNormalMat", "uCamPos", "uBaseColor",
                "uEmissionColor", "uEmissionStrength", "uRoughness", "uAlpha",
                "uUseTex", "uMatMode", "uBlush", "uBlushTint", "uSparkle",
                "uEyeGlow", "uEyeGlowTint", "uEyeSide", "uEyeOpenLR",
                "uEyeWet", "uEyeStar", "uEyeHeartGlow", "uBlushBand", "uCheekPuff", "uMouthGlow", "uCheekMarkVis", "uIsEyelid",
                "uTime", "uReflectPass", "uFloorY", "uTex",
            )
        }

        quad = np.array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1], dtype=np.float32)
        vao = ctypes.c_uint(0)
        gl.glGenVertexArrays(1, ctypes.byref(vao))
        self._bg_vao = int(vao.value)
        gl.glBindVertexArray(self._bg_vao)
        vbo = ctypes.c_uint(0)
        gl.glGenBuffers(1, ctypes.byref(vbo))
        self._bg_vbo = int(vbo.value)
        gl.glBindBuffer(GL_ARRAY_BUFFER, self._bg_vbo)
        gl.glBufferData(GL_ARRAY_BUFFER, quad.nbytes, quad.ctypes.data, GL_STATIC_DRAW)
        gl.glEnableVertexAttribArray(0)
        gl.glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, None)
        gl.glBindVertexArray(0)

        for tname, tpath in self._scene.textures.items():
            if tpath.is_file():
                img = QImage(str(tpath))
                if not img.isNull():
                    tex = QOpenGLTexture(img.convertToFormat(QImage.Format.Format_RGBA8888))
                    tex.setMinificationFilter(QOpenGLTexture.Filter.LinearMipMapLinear)
                    tex.setMagnificationFilter(QOpenGLTexture.Filter.Linear)
                    tex.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
                    self._textures[tname] = tex

        def _sort_key(item: tuple[str, MeshPart]):
            nm = item[0]
            if "Cornea" in nm:
                return (4, nm)
            if "Tear" in nm:
                return (3, nm)
            if "Cheek_Marks" in nm:
                # Render all 6 white cheek strokes AFTER Head_Mesh, Eyes & Mouth so they ALWAYS blend cleanly over pink cheeks!
                return (2, nm)
            if "Highlight" in nm or "Heart" in nm:
                return (1, nm)
            return (0, nm)

        for _nm, part in sorted(self._scene.parts.items(), key=_sort_key):
            gm = _GPUMesh(gl, part, surface_z_fn=self.sample_cheek_z)
            self._gpu_meshes.append(gm)
            if gm.name == "Mouth_Lips":
                self._mouth_lips_gm = gm
                self._mouth_l_idx = int(np.argmin(gm.base_pos[:, 0]))
                self._mouth_r_idx = int(np.argmax(gm.base_pos[:, 0]))

        self._drop_mesh = _build_teardrop_mesh(gl, stacks=14, slices=20)
        self._meniscus_l = _build_tear_meniscus_mesh(gl, side_sign=+1.0, segs=26, rings=10, surface_z_fn=self.sample_cheek_z)
        self._meniscus_r = _build_tear_meniscus_mesh(gl, side_sign=-1.0, segs=26, rings=10, surface_z_fn=self.sample_cheek_z)
        self._smile_cap_mesh = _build_smile_cap_mesh(gl, stacks=8, slices=12)
        self._forehead_fx_mesh = _build_forehead_quad_mesh(gl)
        self._bubble_mesh = _build_sleep_bubble_mesh(gl, stacks=14, slices=20)

    def init_in_current_context(self, ctx: QOpenGLContext) -> bool:
        """Bind directly to a live QOpenGLWidget context (zero glReadPixels -> 60 FPS!)."""
        if self._initialized and self._external_ctx and self._ctx is ctx:
            return True
        if self._initialized:
            self.cleanup()
        try:
            self._ctx = ctx
            self._surf = None
            self._external_ctx = True
            self._init_gpu_resources(ctx)
            self._initialized = True
            self._init_error = ""
            return True
        except Exception as e:
            self._init_error = str(e)
            print(f"[KawaiiGL] Direct context init failed: {e}")
            return False

    def _ensure_init(self) -> bool:
        if self._initialized and not self._external_ctx:
            return True
        if self._init_error:
            return False
        try:
            fmt = QSurfaceFormat()
            fmt.setVersion(3, 3)
            fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
            fmt.setSamples(2)
            fmt.setDepthBufferSize(24)

            ctx = QOpenGLContext()
            ctx.setFormat(fmt)
            if not ctx.create():
                self._init_error = "QOpenGLContext.create() failed"
                return False

            surf = QOffscreenSurface()
            surf.setFormat(ctx.format())
            surf.create()
            if not ctx.makeCurrent(surf):
                self._init_error = "QOpenGLContext.makeCurrent() failed"
                return False

            self._ctx = ctx
            self._surf = surf
            self._external_ctx = False
            self._init_gpu_resources(ctx)
            ctx.doneCurrent()
            self._initialized = True
            return True
        except Exception as e:
            self._init_error = str(e)
            print(f"[KawaiiGL] Init failed: {e}")
            return False

    def _ensure_fbo(self, w: int, h: int) -> bool:
        if self._fbo is not None and self._fbo_size == (w, h):
            return True
        if self._fbo is not None:
            del self._fbo
            self._fbo = None
        fmt = QOpenGLFramebufferObjectFormat()
        fmt.setAttachment(QOpenGLFramebufferObject.Attachment.CombinedDepthStencil)
        fmt.setSamples(2)
        self._fbo = QOpenGLFramebufferObject(w, h, fmt)
        self._fbo_size = (w, h)
        return self._fbo.isValid()

    def _mat_mode(self, mat_name: str) -> int:
        if mat_name in ("Mat_Head_White", "Mat_Eyelid_White"):
            return 1
        if mat_name == "Mat_Eye_Iris":
            return 2
        if mat_name == "Mat_Eye_Cornea":
            return 3
        if mat_name in ("Mat_Eye_Highlight_White", "Mat_Eye_Highlight_Heart", "Mat_InLove_Heart", "Mat_Cheek_Marks"):
            return 4
        if mat_name in ("Mat_Mouth_Tongue", "Mat_Mouth_Cavity"):
            return 5
        if mat_name == "Mat_Eye_Sclera":
            return 6
        if mat_name == "Mat_Nose_Soft":
            return 7
        if mat_name == "Mat_Tear_Crystal":
            return 8
        return 0

    def _draw_scene(
        self,
        w: int,
        h: int,
        weights: dict[str, float],
        *,
        t: float = 0.0,
        yaw: float = 0.0,
        pitch: float = 0.0,
        roll: float = 0.0,
        bob_y: float = 0.0,
        breath_scale: float = 1.0,
        scale_x: Optional[float] = None,
        scale_y: Optional[float] = None,
        scale_z: Optional[float] = None,
        offset_x: float = 0.0,
        offset_y: Optional[float] = None,
        offset_z: float = 0.0,
        gaze_x: float = 0.0,
        gaze_y: float = 0.0,
        sparkle: float = 1.0,
        eye_glow: float = 0.92,
        eye_glow_tint: tuple[float, float, float] = (0.78, 0.44, 1.00),
        amp: float = 0.0,
        blush_intensity: Optional[float] = None,
        blush_tint: tuple[float, float, float] = (1.0, 0.28, 0.68),
        eye_wetness: float = 0.0,
        iris_scale: float = 1.0,
        sleep_z: float = 0.0,
        eye_star: float = 0.0,
        eye_heart_glow: float = 0.0,
        blush_band: float = 0.0,
        anger_mark: float = 0.0,
        sweat_drop: float = 0.0,
        hover_ring: float = 0.0,
        happy_sparkles: float = 0.0,
        shy_hearts: float = 0.0,
        exclam_mark: float = 0.0,
        quest_mark: float = 0.0,
        frust_puff: float = 0.0,
        relax_glow: float = 0.0,
        disco_fx: float = 0.0,
        music_beat: float = 0.0,
        mood_tint: tuple[float, float, float] = (0.48, 0.34, 1.00),
        mood_strength: float = 0.0,
        tear_drops: Optional[Sequence[Any]] = None,
        sleep_bubble: Optional[tuple[float, float, float, float, float]] = None,
        transparent_bg: bool = False,
    ) -> None:
        """Execute HDR galaxy+bloom backdrop, colorful floor reflection, 3D character, and anime tears."""
        assert self._gl and self._bg_prog and self._mesh_prog
        gl = self._gl
        bu = self._bg_u
        mu = self._m_u
        aspect = float(w) / max(1.0, float(h))

        # Compute Camera & Character Transform FIRST so HDR outer bloom halo tracks head silhouette exact!
        proj = QMatrix4x4()
        proj.perspective(28.5, aspect, 0.2, 40.0)

        if transparent_bg:
            cam_pos = QVector3D(0.0, -0.02, 5.75)
            view = QMatrix4x4()
            view.lookAt(cam_pos, QVector3D(0.0, -0.02, 0.0), QVector3D(0.0, 1.0, 0.0))
        elif aspect >= 1.42:
            # Fullscreen widescreen framing matching IMAGE 2: exact unmodified character & starry
            # background positioned cleanly above the bottom audio visualizer & glass chat input bar,
            # with generous starry side margins at both 16:9 and compact 960x620 window sizes.
            cam_dist = 6.28 if aspect >= 1.68 else min(7.10, 6.28 * (1.68 / max(1.42, aspect)))
            cam_pos = QVector3D(0.0, -0.22, cam_dist)
            view = QMatrix4x4()
            view.lookAt(cam_pos, QVector3D(0.0, -0.27, 0.0), QVector3D(0.0, 1.0, 0.0))
        else:
            cam_dist = 5.45 if aspect >= 1.32 else (5.45 * (1.32 / max(0.75, aspect)))
            cam_pos = QVector3D(0.0, 0.04, cam_dist)
            view = QMatrix4x4()
            view.lookAt(cam_pos, QVector3D(0.0, -0.03, 0.0), QVector3D(0.0, 1.0, 0.0))
        vp_mat = proj * view

        floor_y = -0.995
        sx = float(breath_scale if scale_x is None else scale_x)
        sy = float(breath_scale if scale_y is None else scale_y)
        sz = float(breath_scale if scale_z is None else scale_z)
        lift_y = max(0.0, float(bob_y if offset_y is None else offset_y)) - 0.005

        base_model = QMatrix4x4()
        base_model.translate(float(offset_x), lift_y, float(offset_z))
        # Bottom-anchored squash-and-stretch so vertical compression stays planted cleanly on the floor!
        if abs(sx - sy) > 1e-4 or abs(sy - sz) > 1e-4:
            base_model.translate(0.0, floor_y, 0.0)
            base_model.scale(sx, sy, sz)
            base_model.translate(0.0, -floor_y, 0.0)
            base_model.rotate(math.degrees(yaw), 0.0, 1.0, 0.0)
            base_model.rotate(math.degrees(pitch), 1.0, 0.0, 0.0)
            base_model.rotate(math.degrees(roll), 0.0, 0.0, 1.0)
        else:
            base_model.rotate(math.degrees(yaw), 0.0, 1.0, 0.0)
            base_model.rotate(math.degrees(pitch), 1.0, 0.0, 0.0)
            base_model.rotate(math.degrees(roll), 0.0, 0.0, 1.0)
            base_model.scale(sx, sy, sz)

        # Project Head_Mesh center & outer bounds into UV space (0..1) for exact HDR outer neon halo!
        mvp_head = vp_mat * base_model
        p_c = mvp_head.map(QVector3D(0.0, 0.0, 0.0))
        p_r = mvp_head.map(QVector3D(1.33, 0.0, 0.0))
        p_t = mvp_head.map(QVector3D(0.0, 0.99, 0.0))
        hb_cx = p_c.x() * 0.5 + 0.5
        hb_cy = p_c.y() * 0.5 + 0.5
        hb_hw = max(0.10, abs(p_r.x() - p_c.x()) * 0.5)
        hb_hh = max(0.10, abs(p_t.y() - p_c.y()) * 0.5)
        p_b0 = vp_mat.map(QVector3D(0.0, -0.99, 0.0))
        p_b1 = vp_mat.map(QVector3D(0.0, -0.96, 0.45))
        floor_uv_y = max(0.08, min(0.38, min(p_b0.y(), p_b1.y()) * 0.5 + 0.5 + 0.004))

        blush_w = float(blush_intensity) if blush_intensity is not None else float(weights.get("Cheek_Blush", 0.92))

        gl.glViewport(0, 0, w, h)
        if transparent_bg:
            gl.glClearColor(0.0, 0.0, 0.0, 0.0)
        else:
            gl.glClearColor(0.014, 0.008, 0.075, 1.0)
        gl.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)

        # 1. Pre-baked Galaxy Backdrop + Silhouette-Synced HDR Outer Bloom + Soft Glass Floor Reflection + Stars & Hearts
        if not transparent_bg:
            gl.glDisable(GL_MULTISAMPLE)
            gl.glDisable(GL_DEPTH_TEST)
            gl.glDisable(GL_BLEND)
            gl.glActiveTexture(GL_TEXTURE0)
            if self._bg_tex is not None:
                self._bg_tex.bind()
            self._bg_prog.bind()
            self._bg_prog.setUniformValue(bu["uTime"], float(t))
            self._bg_prog.setUniformValue(bu["uAspect"], aspect)
            self._bg_prog.setUniformValue(bu["uAmp"], float(amp))
            self._bg_prog.setUniformValue(bu["uSparkle"], float(sparkle))
            self._bg_prog.setUniformValue(bu["uMoodTint"], QVector3D(float(mood_tint[0]), float(mood_tint[1]), float(mood_tint[2])))
            self._bg_prog.setUniformValue(bu["uMoodStrength"], float(mood_strength))
            self._bg_prog.setUniformValue(bu["uHeadBox"], hb_cx, hb_cy, hb_hw, hb_hh)
            self._bg_prog.setUniformValue(bu["uFloorUV"], float(floor_uv_y))
            self._bg_prog.setUniformValue(bu["uBlush"], float(blush_w))
            self._bg_prog.setUniformValue(bu["uSleepZ"], float(max(0.0, min(1.0, sleep_z))))
            self._bg_prog.setUniformValue(bu["uAngerMark"], float(max(0.0, min(1.0, anger_mark))))
            self._bg_prog.setUniformValue(bu["uSweatDrop"], float(max(0.0, min(1.0, sweat_drop))))
            self._bg_prog.setUniformValue(bu["uHoverRing"], float(max(0.0, min(1.0, hover_ring))))
            self._bg_prog.setUniformValue(bu["uHappySparkles"], float(max(0.0, min(1.0, happy_sparkles))))
            self._bg_prog.setUniformValue(bu["uShyHearts"], float(max(0.0, min(1.0, shy_hearts))))
            self._bg_prog.setUniformValue(bu["uExclamMark"], float(max(0.0, min(1.0, exclam_mark))))
            self._bg_prog.setUniformValue(bu["uQuestMark"], float(max(0.0, min(1.0, quest_mark))))
            self._bg_prog.setUniformValue(bu["uFrustPuff"], float(max(0.0, min(1.0, frust_puff))))
            self._bg_prog.setUniformValue(bu["uRelaxGlow"], float(max(0.0, min(1.0, relax_glow))))
            self._bg_prog.setUniformValue(bu["uDisco"], float(max(0.0, min(1.0, disco_fx))))
            self._bg_prog.setUniformValue(bu["uMusicBeat"], float(max(0.0, min(1.0, music_beat))))
            self._bg_prog.setUniformValue(bu["uBgTex"], 0)
            gl.glBindVertexArray(self._bg_vao)
            gl.glDrawArrays(GL_TRIANGLES, 0, 6)
            gl.glBindVertexArray(0)
            self._bg_prog.release()

        # 2. Update Real-Time Blender Shape-Key Vertex Morphing (dirty-checked per mesh)
        for gm in self._gpu_meshes:
            gm.update_morph(gl, weights)

        tears_w = float(weights.get("Eye_Tears", 0.0))
        heart_w = float(weights.get("Eye_Heart", 0.0))
        cheek_puff_w = max(
            float(weights.get("Cheek_Puff_Both", 0.0)),
            float(weights.get("Cheek_Puff_Left", 0.0)),
            float(weights.get("Cheek_Puff_Right", 0.0)),
        )
        wet_w = max(0.0, min(1.0, float(eye_wetness)))
        iscale = max(0.80, min(1.12, float(iris_scale)))

        # Modulate lower-lip glow cleanly so smiling has its signature pink sheen while angry/pouting/sleeping stay crisp!
        _smile_m = max(
            float(weights.get("Mouth_Big_Smile", 0.0)),
            float(weights.get("Mouth_Smile", 0.0)),
            float(weights.get("Mouth_Laugh", 0.0)),
            float(weights.get("Mouth_Grin", 0.0)),
        )
        _closed_m = max(
            float(weights.get("Mouth_Pout", 0.0)),
            float(weights.get("Mouth_Frown", 0.0)),
            float(weights.get("Mouth_Sad", 0.0)),
            float(weights.get("Mouth_Angry", 0.0)),
        )
        mouth_glow_w = max(0.0, min(1.0, _smile_m * 1.15 - _closed_m * 0.90))

        # Clear, bright, luminous visibility for all 6 white cheek strokes (3 Left + 3 Right) over richer pink blush!
        cheek_mark_vis = max(0.0, min(1.00, (blush_w - 0.10) * 1.24))

        self._mesh_prog.bind()
        self._mesh_prog.setUniformValue(mu["uCamPos"], cam_pos)
        self._mesh_prog.setUniformValue(mu["uBlush"], blush_w)
        self._mesh_prog.setUniformValue(mu["uBlushTint"], QVector3D(float(blush_tint[0]), float(blush_tint[1]), float(blush_tint[2])))
        self._mesh_prog.setUniformValue(mu["uSparkle"], float(sparkle))
        self._mesh_prog.setUniformValue(mu["uEyeGlow"], float(max(0.0, min(1.65, eye_glow))))
        self._mesh_prog.setUniformValue(mu["uEyeGlowTint"], QVector3D(float(eye_glow_tint[0]), float(eye_glow_tint[1]), float(eye_glow_tint[2])))
        self._mesh_prog.setUniformValue(mu["uEyeSide"], 0.0)
        self._mesh_prog.setUniformValue(mu["uEyeWet"], wet_w)
        self._mesh_prog.setUniformValue(mu["uEyeStar"], float(max(0.0, min(1.0, eye_star))))
        self._mesh_prog.setUniformValue(mu["uEyeHeartGlow"], float(max(0.0, min(1.0, eye_heart_glow))))
        self._mesh_prog.setUniformValue(mu["uBlushBand"], float(max(0.0, min(1.0, blush_band))))
        self._mesh_prog.setUniformValue(mu["uCheekPuff"], float(max(0.0, min(1.0, cheek_puff_w))))
        self._mesh_prog.setUniformValue(mu["uMouthGlow"], float(mouth_glow_w))
        self._mesh_prog.setUniformValue(mu["uCheekMarkVis"], float(cheek_mark_vis))
        self._mesh_prog.setUniformValue(mu["uIsEyelid"], 0.0)
        self._mesh_prog.setUniformValue(mu["uTime"], float(t))
        self._mesh_prog.setUniformValue(mu["uFloorY"], float(floor_y))
        self._mesh_prog.setUniformValue(mu["uTex"], 0)

        gl.glEnable(GL_MULTISAMPLE)
        gl.glEnable(GL_DEPTH_TEST)
        gl.glEnable(GL_BLEND)
        if transparent_bg:
            gl.glBlendFuncSeparate(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA, GL_ONE, GL_ONE_MINUS_SRC_ALPHA)
        else:
            gl.glBlendFuncSeparate(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA, 0, GL_ONE)
        gl.glDisable(GL_CULL_FACE)

        u_mvp = mu["uMVP"]
        u_mod = mu["uModel"]
        u_nrm = mu["uNormalMat"]
        u_bc = mu["uBaseColor"]
        u_ec = mu["uEmissionColor"]
        u_es = mu["uEmissionStrength"]
        u_rg = mu["uRoughness"]
        u_al = mu["uAlpha"]
        u_mm = mu["uMatMode"]
        u_ut = mu["uUseTex"]
        u_rf = mu["uReflectPass"]
        u_el = mu["uIsEyelid"]
        u_eside = mu["uEyeSide"]
        has_gaze = (abs(gaze_x) > 1e-4 or abs(gaze_y) > 1e-4)
        has_iscale = abs(iscale - 1.0) > 1e-3

        gx_deg = max(-5.5, min(5.5, float(gaze_x) * 8.0))
        gy_deg = max(-4.4, min(4.4, float(gaze_y) * 6.8))
        # Per-side eye closure tracking so highlights & iris NEVER poke through closed eyelids during blinking/sleeping/laughing!
        close_both = max(
            float(weights.get("Eye_Blink_Both", 0.0)),
            float(weights.get("Eye_Happy_Closed", 0.0)),
        )
        close_l = max(close_both, float(weights.get("Eye_Blink_Left", 0.0)))
        close_r = max(close_both, float(weights.get("Eye_Blink_Right", 0.0)))
        # Also soften subtle outer-eye rim aura when upper eyelids droop (Sad/Crying/Sleepy/Angry) so no ring floats above lids!
        droop_w = max(
            float(weights.get("Eye_Sad", 0.0)) * 0.62,
            float(weights.get("Eye_Half_Closed", 0.0)) * 0.68,
            float(weights.get("Eye_Squint", 0.0)) * 0.55,
            float(weights.get("Eye_Angry", 0.0)) * 0.45,
        )
        open_l = max(0.0, min(1.0, (1.0 - close_l * 1.45) * (1.0 - droop_w)))
        open_r = max(0.0, min(1.0, (1.0 - close_r * 1.45) * (1.0 - droop_w)))
        self._mesh_prog.setUniformValue(mu["uEyeOpenLR"], float(open_l), float(open_r))

        def _draw_pass(model_mat: QMatrix4x4, is_refl: bool) -> None:
            self._mesh_prog.setUniformValue(u_rf, 1.0 if is_refl else 0.0)
            shared_mvp = vp_mat * model_mat
            shared_nrm = model_mat.normalMatrix()
            for gm in self._gpu_meshes:
                if "Tear" in gm.name:
                    # Replaced by genuine transparent 3D crystal-glass lower-eyelid pools & curved crystal droplets (Pass C)!
                    continue
                if "Eye_Heart" in gm.name and (heart_w < 0.02 or eye_heart_glow > 0.35):
                    continue
                if is_refl and gm.name not in ("Head_Mesh", "Mouth_Tongue"):
                    continue
                side_close = close_l if gm.side_sign > 0.5 else (close_r if gm.side_sign < -0.5 else close_both)
                if side_close >= 0.86 and (
                    "Eye_Iris" in gm.name or "Eye_Sclera" in gm.name or "Eye_Cornea" in gm.name or "Eye_Highlights" in gm.name
                ):
                    continue

                if gm.is_eye_movable and (has_gaze or (gm.is_iris_scalable and has_iscale)):
                    m_mat = QMatrix4x4(model_mat)
                    px, py, pz = float(gm.eye_pivot[0]), float(gm.eye_pivot[1]), float(gm.eye_pivot[2])
                    m_mat.translate(px, py, pz)
                    if has_gaze:
                        m_mat.rotate(gx_deg, 0.0, 1.0, 0.0)
                        m_mat.rotate(-gy_deg, 1.0, 0.0, 0.0)
                    if gm.is_iris_scalable and has_iscale:
                        cx_e, cy_e, cz_e = float(gm.eye_center_gl[0]) - px, float(gm.eye_center_gl[1]) - py, float(gm.eye_center_gl[2]) - pz
                        m_mat.translate(cx_e, cy_e, cz_e)
                        m_mat.scale(iscale, iscale, 1.0)
                        m_mat.translate(-cx_e, -cy_e, -cz_e)
                    m_mat.translate(-px, -py, -pz)
                    self._mesh_prog.setUniformValue(u_mvp, vp_mat * m_mat)
                    self._mesh_prog.setUniformValue(u_mod, m_mat)
                    self._mesh_prog.setUniformValue(u_nrm, m_mat.normalMatrix())
                elif "Cheek_Marks" in gm.name and cheek_puff_w > 0.02:
                    # Track Head_Mesh's exact 3D cheek puff dome at (±0.720, -0.604) so all 6 white strokes stay crisp on top!
                    m_mat = QMatrix4x4(model_mat)
                    m_mat.translate(gm.side_sign * 0.042 * cheek_puff_w, -0.025 * cheek_puff_w, 0.168 * cheek_puff_w)
                    self._mesh_prog.setUniformValue(u_mvp, vp_mat * m_mat)
                    self._mesh_prog.setUniformValue(u_mod, m_mat)
                    self._mesh_prog.setUniformValue(u_nrm, m_mat.normalMatrix())
                else:
                    self._mesh_prog.setUniformValue(u_mvp, shared_mvp)
                    self._mesh_prog.setUniformValue(u_mod, model_mat)
                    self._mesh_prog.setUniformValue(u_nrm, shared_nrm)

                gl.glBindVertexArray(gm.vao)
                self._mesh_prog.setUniformValue(u_eside, float(gm.side_sign))
                for mname, ebo, count in gm.submeshes:
                    spec = self._scene.materials.get(mname)
                    mode = self._mat_mode(mname)
                    if spec is not None:
                        bc = spec.base_color
                        ec = spec.emission_color
                        es = spec.emission_strength
                        rough = spec.roughness
                        alpha = spec.alpha
                        tname = spec.texture_name
                    else:
                        bc, ec, es, rough, alpha, tname = (0.9, 0.9, 0.95, 1.0), (0.0, 0.0, 0.0), 0.0, 0.35, 1.0, ""

                    if "Cheek_Marks" in gm.name:
                        alpha *= cheek_mark_vis
                        if alpha < 0.02:
                            continue
                        bc = (1.0, 0.99, 1.0, 1.0)
                        ec = (1.18, 1.14, 1.20)

                    if "Eye_Highlights" in gm.name:
                        _lid_cover = max(side_close, float(weights.get("Eye_Squint", 0.0)) * 0.72)
                        if _lid_cover > 0.24:
                            alpha *= max(0.0, 1.0 - (_lid_cover - 0.24) / 0.32)
                            if alpha < 0.02:
                                continue
                        # Gently soften static eye sparkles in low-glow sad/drowsy states (stays 100% crisp & vivid in neutral/happy/excited/love/crying!)
                        if eye_glow < 0.72:
                            alpha *= max(0.45, 0.52 + 0.66 * eye_glow)

                    if mode == 8:
                        # Keep Blender's static corner Tear_L/R mesh ultra-subtle crystal glaze so 3D crystal pools & droplets lead!
                        alpha = max(0.18, min(0.42, tears_w * 0.42))

                    self._mesh_prog.setUniformValue(u_el, 1.0 if mname == "Mat_Eyelid_White" else 0.0)
                    self._mesh_prog.setUniformValue(u_bc, bc[0], bc[1], bc[2], bc[3])
                    self._mesh_prog.setUniformValue(u_ec, QVector3D(ec[0], ec[1], ec[2]))
                    self._mesh_prog.setUniformValue(u_es, float(es))
                    self._mesh_prog.setUniformValue(u_rg, float(rough))
                    self._mesh_prog.setUniformValue(u_al, float(alpha))
                    self._mesh_prog.setUniformValue(u_mm, int(mode))

                    tex = self._textures.get(tname) if tname else None
                    if tex is not None:
                        gl.glActiveTexture(GL_TEXTURE0)
                        tex.bind()
                        self._mesh_prog.setUniformValue(u_ut, 1)
                    else:
                        self._mesh_prog.setUniformValue(u_ut, 0)

                    no_depth_write = (mode in (3, 8)) or ("Cheek_Marks" in gm.name) or is_refl
                    if no_depth_write:
                        gl.glDepthMask(GL_FALSE)
                    gl.glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, ebo)
                    gl.glDrawElements(GL_TRIANGLES, count, GL_UNSIGNED_INT, None)
                    if no_depth_write:
                        gl.glDepthMask(GL_TRUE)
                gl.glBindVertexArray(0)

        # Pass B: Real-time 3D character (all 26 Blender meshes; soft glassy floor reflection already rendered cleanly in _BG_FRAG!)
        _draw_pass(base_model, is_refl=False)

        # Pass B2: Cute smooth rounded 3D smile-dimple corner caps matching IMAGE 2's finished rounded smile ends (`╰◡╯`)!
        smile_w = max(
            float(weights.get("Mouth_Big_Smile", 0.0)),
            float(weights.get("Mouth_Smile", 0.0)),
            float(weights.get("Mouth_Laugh", 0.0)),
        )
        non_smile = max(
            float(weights.get("Mouth_Frown", 0.0)),
            float(weights.get("Mouth_Crying", 0.0)),
            float(weights.get("Mouth_Sad", 0.0)),
            float(weights.get("Mouth_Angry", 0.0)),
            float(weights.get("Mouth_Pout", 0.0)),
            float(weights.get("Mouth_Open", 0.0)),
            float(weights.get("Mouth_O", 0.0)),
        )
        cap_amt = max(0.0, min(1.0, (smile_w - 0.12) * 1.4)) * max(0.0, 1.0 - non_smile * 1.8)
        if cap_amt > 0.05 and self._smile_cap_mesh is not None and self._mouth_lips_gm is not None:
            self._mesh_prog.setUniformValue(u_rf, 0.0)
            self._mesh_prog.setUniformValue(u_mm, 0)
            self._mesh_prog.setUniformValue(u_ut, 0)
            self._mesh_prog.setUniformValue(u_bc, 0.08, 0.02, 0.22, 1.0)
            self._mesh_prog.setUniformValue(u_ec, QVector3D(0.0, 0.0, 0.0))
            self._mesh_prog.setUniformValue(u_es, 0.0)
            self._mesh_prog.setUniformValue(u_rg, 0.22)
            self._mesh_prog.setUniformValue(u_al, 1.0)
            p_l = self._mouth_lips_gm._work_pos[self._mouth_l_idx]
            p_r = self._mouth_lips_gm._work_pos[self._mouth_r_idx]
            rad_c = 0.0145 * (0.78 + 0.22 * cap_amt)
            for sgn, pt in ((-1.0, p_l), (1.0, p_r)):
                cm = QMatrix4x4(base_model)
                cm.translate(float(pt[0]) + sgn * 0.0015, float(pt[1]) + 0.0030, float(pt[2]) + 0.0015)
                cm.rotate(-sgn * 26.0, 0.0, 0.0, 1.0)
                cm.scale(rad_c * 0.88, rad_c * 1.12, rad_c * 0.82)
                self._mesh_prog.setUniformValue(u_mvp, vp_mat * cm)
                self._mesh_prog.setUniformValue(u_mod, cm)
                self._mesh_prog.setUniformValue(u_nrm, cm.normalMatrix())
                self._smile_cap_mesh.draw(gl)

        # Pass C: Real-Time 3D Anime Crying Tears (watery lower-eyelid meniscus + falling teardrops!)
        eyes_closed = max(
            float(weights.get("Eye_Blink_Both", 0.0)),
            float(weights.get("Eye_Happy_Closed", 0.0)),
        )
        draw_meniscus = (wet_w > 0.08 and eyes_closed < 0.72)
        has_drops = bool(tear_drops)
        if draw_meniscus or has_drops:
            self._mesh_prog.setUniformValue(u_rf, 0.0)
            self._mesh_prog.setUniformValue(u_mm, 8)
            self._mesh_prog.setUniformValue(u_ut, 0)
            self._mesh_prog.setUniformValue(u_bc, 0.56, 0.88, 1.0, 1.0)
            self._mesh_prog.setUniformValue(u_ec, QVector3D(0.86, 0.96, 1.0))
            self._mesh_prog.setUniformValue(u_es, 0.55)
            self._mesh_prog.setUniformValue(u_rg, 0.04)
            gl.glDepthMask(GL_FALSE)
            gl.glEnable(GL_CULL_FACE)

            if draw_meniscus and self._meniscus_l is not None and self._meniscus_r is not None:
                men_alpha = max(0.0, min(0.92, wet_w * (1.0 - eyes_closed * 0.85)))
                self._mesh_prog.setUniformValue(u_al, float(men_alpha))
                self._mesh_prog.setUniformValue(u_mvp, vp_mat * base_model)
                self._mesh_prog.setUniformValue(u_mod, base_model)
                self._mesh_prog.setUniformValue(u_nrm, base_model.normalMatrix())
                self._meniscus_l.draw(gl)
                self._meniscus_r.draw(gl)

            if has_drops and self._drop_mesh is not None:
                # Depth-sort transparent crystal droplets back-to-front by local Z for clean alpha blending!
                sorted_drops = sorted(tear_drops, key=lambda d: float(d.z))
                for dr in sorted_drops:
                    da = float(dr.alpha)
                    if da < 0.02:
                        continue
                    dm = QMatrix4x4(base_model)
                    dm.translate(float(dr.x), float(dr.y), float(dr.z))
                    # Align detached/sliding crystal drops organically with their motion trajectory!
                    vx_d = float(getattr(dr, "vx", 0.0))
                    vy_d = float(getattr(dr, "vy", 0.0))
                    tilt_deg = float(getattr(dr, "tilt_deg", 0.0))
                    if abs(tilt_deg) < 0.1 and (abs(vx_d) > 0.004 or abs(vy_d) > 0.04):
                        tilt_deg = max(-34.0, min(34.0, math.degrees(math.atan2(vx_d, max(0.08, -vy_d)))))
                    if abs(tilt_deg) > 0.2:
                        dm.rotate(tilt_deg, 0.0, 0.0, 1.0)
                    sx = float(dr.size)
                    sy = float(dr.size) * float(dr.stretch_y)
                    sz = float(dr.size) * 0.90
                    dm.scale(sx, sy, sz)
                    self._mesh_prog.setUniformValue(u_al, da)
                    self._mesh_prog.setUniformValue(u_mvp, vp_mat * dm)
                    self._mesh_prog.setUniformValue(u_mod, dm)
                    self._mesh_prog.setUniformValue(u_nrm, dm.normalMatrix())
                    self._drop_mesh.draw(gl)

            gl.glDisable(GL_CULL_FACE)
            gl.glDepthMask(GL_TRUE)

        # Pass D: 3D Forehead-Anchored Clean Vector Anime Anger Mark (parented to base_model -> follows head tilt/bounce!)
        anger_w = max(0.0, min(1.0, float(anger_mark)))
        if anger_w > 0.02 and self._forehead_fx_mesh is not None:
            # Elastic pop-in scale curve + gentle rhythmic pulse while angry + smooth shrink on exit
            pop_scale = (0.35 + 0.65 * (anger_w ** 0.62) + 0.10 * math.sin(anger_w * math.pi)) * (1.0 + 0.065 * math.sin(t * 7.8))
            ax0, ay0, az0 = _FOREHEAD_ANGER_ANCHOR
            am = QMatrix4x4(base_model)
            am.translate(ax0, ay0, az0)
            am.rotate(12.0, 0.0, 1.0, 0.0)
            am.rotate(-10.0, 1.0, 0.0, 0.0)
            am.rotate(-14.0, 0.0, 0.0, 1.0)
            am.scale(0.195 * pop_scale, 0.195 * pop_scale, 1.0)
            self._mesh_prog.setUniformValue(u_rf, 0.0)
            self._mesh_prog.setUniformValue(u_mm, 9)
            self._mesh_prog.setUniformValue(u_ut, 0)
            self._mesh_prog.setUniformValue(u_el, 0.0)
            self._mesh_prog.setUniformValue(u_al, float(anger_w))
            self._mesh_prog.setUniformValue(u_mvp, vp_mat * am)
            self._mesh_prog.setUniformValue(u_mod, am)
            self._mesh_prog.setUniformValue(u_nrm, am.normalMatrix())
            gl.glDepthMask(GL_FALSE)
            self._forehead_fx_mesh.draw(gl)
            gl.glDepthMask(GL_TRUE)

        # Pass E: 3D Transparent Crystal-Glass Sleeping Nose Bubble (parented to base_model -> moves with sleep breathing!)
        if sleep_bubble is not None and self._bubble_mesh is not None:
            b_scale, b_alpha, b_wobble, b_lift, b_pop = sleep_bubble
            if float(b_alpha) > 0.015 and float(b_scale) > 0.008:
                nx0, ny0, nz0 = _NOSE_BUBBLE_ANCHOR
                self._mesh_prog.setUniformValue(u_rf, 0.0)
                self._mesh_prog.setUniformValue(u_mm, 10)
                self._mesh_prog.setUniformValue(u_ut, 0)
                self._mesh_prog.setUniformValue(u_el, 0.0)
                self._mesh_prog.setUniformValue(u_bc, 0.96, 0.94, 1.0, 1.0)
                self._mesh_prog.setUniformValue(u_ec, QVector3D(0.95, 0.88, 1.0))
                self._mesh_prog.setUniformValue(u_es, 0.35)
                self._mesh_prog.setUniformValue(u_rg, 0.02)
                gl.glDepthMask(GL_FALSE)
                gl.glEnable(GL_CULL_FACE)

                if float(b_pop) < 0.85:
                    bm = QMatrix4x4(base_model)
                    bm.translate(nx0 + 0.040 * float(b_lift), ny0 + 0.055 * float(b_lift), nz0 + 0.030 * float(b_lift))
                    # Gentle organic soap-bubble deformation (subtle squash/stretch wobble before popping!)
                    rad_b = float(b_scale) * 0.82
                    wob = float(b_wobble)
                    bm.scale(rad_b * (1.0 + wob), rad_b * (1.0 - wob * 0.82), rad_b * (1.0 + wob * 0.35))
                    self._mesh_prog.setUniformValue(u_al, float(b_alpha))
                    self._mesh_prog.setUniformValue(u_mvp, vp_mat * bm)
                    self._mesh_prog.setUniformValue(u_mod, bm)
                    self._mesh_prog.setUniformValue(u_nrm, bm.normalMatrix())
                    self._bubble_mesh.draw(gl)

                # Soft delicate crystal sparkle droplets scattering briefly during bubble pop!
                if float(b_pop) > 0.04:
                    p_u = float(b_pop)
                    pop_a = max(0.0, (1.0 - p_u) * 0.85)
                    if pop_a > 0.02:
                        rad_p = float(b_scale) * 0.82
                        cx_p = nx0 + 0.040 * float(b_lift) + 0.65 * rad_p
                        cy_p = ny0 + 0.055 * float(b_lift) + 0.34 * rad_p
                        cz_p = nz0 + 0.030 * float(b_lift) + 0.62 * rad_p
                        for idx_p, (dx_p, dy_p, dz_p) in enumerate((
                            ( 0.85,  0.55, 0.20),
                            (-0.55,  0.80, 0.15),
                            ( 0.72, -0.52, 0.22),
                            (-0.45, -0.60, 0.18),
                        )):
                            pm = QMatrix4x4(base_model)
                            spread = (0.07 + 0.13 * p_u)
                            pm.translate(cx_p + dx_p * spread, cy_p + dy_p * spread, cz_p + dz_p * spread)
                            ps = 0.020 * (1.0 - 0.55 * p_u) * (0.85 + 0.25 * (idx_p % 2))
                            pm.scale(ps, ps, ps)
                            self._mesh_prog.setUniformValue(u_al, pop_a)
                            self._mesh_prog.setUniformValue(u_mvp, vp_mat * pm)
                            self._mesh_prog.setUniformValue(u_mod, pm)
                            self._mesh_prog.setUniformValue(u_nrm, pm.normalMatrix())
                            self._bubble_mesh.draw(gl)

                gl.glDisable(GL_CULL_FACE)
                gl.glDepthMask(GL_TRUE)

        self._mesh_prog.release()
        gl.glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, 0)
        gl.glBindBuffer(GL_ARRAY_BUFFER, 0)
        gl.glBindVertexArray(0)
        gl.glActiveTexture(GL_TEXTURE0)
        gl.glBindTexture(GL_TEXTURE_2D, 0)
        gl.glDisable(GL_DEPTH_TEST)
        gl.glDisable(GL_MULTISAMPLE)
        gl.glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)

    def render_current_fbo(
        self,
        width: int,
        height: int,
        weights: dict[str, float],
        **kwargs,
    ) -> bool:
        """Render directly into the active QOpenGLWidget framebuffer (zero CPU readback!)."""
        ctx = QOpenGLContext.currentContext()
        if ctx is None:
            return False
        if not self.init_in_current_context(ctx):
            return False
        w = max(32, int(width))
        h = max(32, int(height))
        self._draw_scene(w, h, weights, **kwargs)
        return True

    def render_frame(
        self,
        width: int,
        height: int,
        weights: dict[str, float],
        *,
        t: float = 0.0,
        yaw: float = 0.0,
        pitch: float = 0.0,
        roll: float = 0.0,
        bob_y: float = 0.0,
        breath_scale: float = 1.0,
        scale_x: Optional[float] = None,
        scale_y: Optional[float] = None,
        scale_z: Optional[float] = None,
        offset_x: float = 0.0,
        offset_y: Optional[float] = None,
        offset_z: float = 0.0,
        gaze_x: float = 0.0,
        gaze_y: float = 0.0,
        sparkle: float = 1.0,
        eye_glow: float = 0.92,
        eye_glow_tint: tuple[float, float, float] = (0.78, 0.44, 1.00),
        amp: float = 0.0,
        blush_intensity: Optional[float] = None,
        blush_tint: tuple[float, float, float] = (1.0, 0.28, 0.68),
        eye_wetness: float = 0.0,
        iris_scale: float = 1.0,
        sleep_z: float = 0.0,
        eye_star: float = 0.0,
        eye_heart_glow: float = 0.0,
        blush_band: float = 0.0,
        anger_mark: float = 0.0,
        sweat_drop: float = 0.0,
        hover_ring: float = 0.0,
        happy_sparkles: float = 0.0,
        shy_hearts: float = 0.0,
        exclam_mark: float = 0.0,
        quest_mark: float = 0.0,
        frust_puff: float = 0.0,
        relax_glow: float = 0.0,
        disco_fx: float = 0.0,
        music_beat: float = 0.0,
        mood_tint: tuple[float, float, float] = (0.48, 0.34, 1.00),
        mood_strength: float = 0.0,
        tear_drops: Optional[Sequence[Any]] = None,
        sleep_bubble: Optional[tuple[float, float, float, float, float]] = None,
        transparent_bg: bool = False,
    ) -> Optional[QImage]:
        """Offscreen FBO renderer returning a QImage (fast 2x MSAA, up to 1024x768 for diagnostics)."""
        if not self._ensure_init():
            return None
        assert self._ctx and self._surf and self._gl and self._bg_prog and self._mesh_prog

        w = max(128, min(1024, int(width)))
        h = max(128, min(768, int(height)))

        if not self._ctx.makeCurrent(self._surf):
            return None
        try:
            if not self._ensure_fbo(w, h):
                return None
            assert self._fbo is not None
            self._fbo.bind()
            self._draw_scene(
                w, h, weights,
                t=t, yaw=yaw, pitch=pitch, roll=roll,
                bob_y=bob_y, breath_scale=breath_scale,
                scale_x=scale_x, scale_y=scale_y, scale_z=scale_z,
                offset_x=offset_x, offset_y=offset_y, offset_z=offset_z,
                gaze_x=gaze_x, gaze_y=gaze_y,
                sparkle=sparkle, eye_glow=eye_glow, eye_glow_tint=eye_glow_tint, amp=amp,
                blush_intensity=blush_intensity,
                blush_tint=blush_tint,
                eye_wetness=eye_wetness,
                iris_scale=iris_scale,
                sleep_z=sleep_z,
                eye_star=eye_star,
                eye_heart_glow=eye_heart_glow,
                blush_band=blush_band,
                anger_mark=anger_mark,
                sweat_drop=sweat_drop,
                hover_ring=hover_ring,
                happy_sparkles=happy_sparkles,
                shy_hearts=shy_hearts,
                exclam_mark=exclam_mark,
                quest_mark=quest_mark,
                frust_puff=frust_puff,
                relax_glow=relax_glow,
                disco_fx=disco_fx,
                music_beat=music_beat,
                mood_tint=mood_tint,
                mood_strength=mood_strength,
                tear_drops=tear_drops,
                sleep_bubble=sleep_bubble,
                transparent_bg=transparent_bg,
            )
            self._fbo.release()
            return self._fbo.toImage()
        finally:
            self._ctx.doneCurrent()

    def render_character_icon(self, size: int = 160) -> Optional[QImage]:
        """Render the EXACT original central 3D Kawaii character onto a transparent RGBA QImage."""
        dim = max(128, min(384, int(size)))
        weights = {"Mouth_Big_Smile": 0.78, "Cheek_Blush": 0.96, "Brow_Raise_Both": 0.14}
        img = self.render_frame(
            dim, dim, weights,
            t=0.4, sparkle=1.28, eye_glow=1.02, blush_intensity=1.05,
            transparent_bg=True,
        )
        if img is None or img.isNull():
            return None
        rgba = img.convertToFormat(QImage.Format.Format_RGBA8888)
        w, h = rgba.width(), rgba.height()
        ptr = rgba.bits()
        ptr.setsize(h * rgba.bytesPerLine())
        arr = np.frombuffer(ptr, dtype=np.uint8).reshape((h, rgba.bytesPerLine() // 4, 4))[:, :w, :]
        ys, xs = np.where(arr[:, :, 3] > 10)
        if xs.size == 0 or ys.size == 0:
            return rgba
        x0, x1 = int(xs.min()), int(xs.max())
        y0, y1 = int(ys.min()), int(ys.max())
        side = int(max(x1 - x0 + 1, y1 - y0 + 1) * 1.08)
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        sx0, sy0 = max(0, cx - side // 2), max(0, cy - side // 2)
        sx1, sy1 = min(w, sx0 + side), min(h, sy0 + side)
        cropped = rgba.copy(sx0, sy0, max(1, sx1 - sx0), max(1, sy1 - sy0))
        return cropped.scaled(dim, dim, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)

    def cleanup(self) -> None:
        """Release all GPU buffers, textures, shaders, FBO, and GL context cleanly."""
        if not self._initialized or not self._ctx:
            return
        try:
            made = False
            if self._external_ctx:
                made = (QOpenGLContext.currentContext() is self._ctx)
            elif self._surf is not None:
                made = self._ctx.makeCurrent(self._surf)
            if made:
                if self._gl:
                    for gm in self._gpu_meshes:
                        gm.cleanup(self._gl)
                    self._gpu_meshes.clear()
                    for pm in (self._drop_mesh, self._meniscus_l, self._meniscus_r, self._smile_cap_mesh, self._forehead_fx_mesh, self._bubble_mesh):
                        if pm is not None:
                            pm.cleanup(self._gl)
                    self._drop_mesh = None
                    self._meniscus_l = None
                    self._meniscus_r = None
                    self._smile_cap_mesh = None
                    self._forehead_fx_mesh = None
                    self._bubble_mesh = None
                    self._mouth_lips_gm = None
                    if self._bg_vbo:
                        b = ctypes.c_uint(self._bg_vbo)
                        self._gl.glDeleteBuffers(1, ctypes.byref(b))
                        self._bg_vbo = 0
                    if self._bg_vao:
                        v = ctypes.c_uint(self._bg_vao)
                        self._gl.glDeleteVertexArrays(1, ctypes.byref(v))
                        self._bg_vao = 0
                for tex in self._textures.values():
                    try:
                        tex.destroy()
                    except Exception:
                        pass
                self._textures.clear()
                if self._bg_tex is not None:
                    try:
                        self._bg_tex.destroy()
                    except Exception:
                        pass
                    self._bg_tex = None
                self._fbo = None
                self._bg_prog = None
                self._mesh_prog = None
                if not self._external_ctx:
                    self._ctx.doneCurrent()
        except Exception:
            pass
        self._initialized = False
        self._external_ctx = False


def ensure_ultron_profile_icon(size: int = 160, force: bool = False) -> Optional[Path]:
    """Return cached PNG path of the EXACT original central 3D Kawaii character (transparent bg)."""
    cache_dir = Path(__file__).resolve().parent.parent / "assets" / "kawaii" / "cache"
    out_path = cache_dir / "ultron_profile_icon.png"
    if out_path.exists() and not force and out_path.stat().st_size > 1024:
        return out_path
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        renderer = KawaiiGLRenderer()
        try:
            img = renderer.render_character_icon(size=size)
            if img is not None and not img.isNull() and img.save(str(out_path), "PNG"):
                return out_path
        finally:
            renderer.cleanup()
    except Exception as e:
        print(f"[KawaiiGL] Profile icon cache note: {e}")
    return out_path if out_path.exists() else None

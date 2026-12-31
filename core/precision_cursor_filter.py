# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/precision_cursor_filter.py — Adaptive Precision Cursor Stabilization & Configurable Dwell Engine.

Shared signal-processing foundation for ULTRON's three independent camera-tracking modes:
  1. Hand Tracking Mode  (0.50s configurable dwell, palm-size-normalized index anchor)
  2. Face Tracking Mode  (0.60s configurable dwell + optional deliberate jawOpen click)
  3. Eye Tracking Mode   (0.75s configurable dwell, blink-gated iris gaze stabilization)

Eliminates small-target cursor tremor (e.g. Windows Minimize / Maximize / Restore / Close)
WITHOUT hardcoding coordinates and WITHOUT adding sluggish lag on fast motions by combining:
  - Landmark confidence gating & graceful dropout recovery (no jump to origin/center)
  - Single-frame outlier / spike rejection with max-step clamping
  - 3-sample micro-median pre-filter during slow aiming
  - Properly tuned One Euro Filter (Casiez et al., 2012)
  - Scale-normalized velocity estimation (hand palm size / inter-ocular distance)
  - Automatic slow-speed vernier precision damping for small UI controls
  - DPI-aware hysteretic dead-zone with final-dwell click-lock stabilization
  - Single-fire configurable dwell controller with release/re-arm threshold & cooldown
"""
from __future__ import annotations

import collections
import ctypes
import math
import platform
import time
from dataclasses import dataclass
from typing import Any, Optional


def get_display_metrics() -> dict[str, Any]:
    """Query live physical screen dimensions and DPI scale dynamically (Windows DPI-aware)."""
    w, h, dpi = 1920, 1080, 96
    left, top = 0, 0
    if platform.system() == "Windows":
        try:
            u32 = ctypes.windll.user32
            try:
                u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            except Exception:
                try:
                    ctypes.windll.shcore.SetProcessDpiAwareness(2)
                except Exception:
                    pass
            w = int(u32.GetSystemMetrics(0)) or 1920
            h = int(u32.GetSystemMetrics(1)) or 1080
            try:
                dpi = int(u32.GetDpiForSystem()) or 96
            except Exception:
                dpi = 96
        except Exception:
            pass
    scale = max(1.0, round(dpi / 96.0, 2))
    return {
        "left": left,
        "top": top,
        "width": max(320, w),
        "height": max(240, h),
        "dpi": dpi,
        "scale": scale,
    }


class OneEuroFilter1D:
    """Adaptive low-pass One Euro Filter (Casiez et al., CHI 2012).

    Low `min_cutoff` removes micro-tremor at rest/slow aim; moderate `beta`
    ramps cutoff smoothly during fast intentional moves so latency stays low.
    """

    def __init__(
        self,
        min_cutoff: float = 0.45,
        beta: float = 1.2,
        d_cutoff: float = 1.0,
    ) -> None:
        self.min_cutoff = max(0.05, float(min_cutoff))
        self.beta = max(0.0, float(beta))
        self.d_cutoff = max(0.1, float(d_cutoff))
        self._x_prev: Optional[float] = None
        self._dx_prev: float = 0.0
        self._t_prev: Optional[float] = None

    def configure(self, min_cutoff: float, beta: float, d_cutoff: float = 1.0) -> None:
        self.min_cutoff = max(0.05, float(min_cutoff))
        self.beta = max(0.0, float(beta))
        self.d_cutoff = max(0.1, float(d_cutoff))

    def reset(self) -> None:
        self._x_prev = None
        self._dx_prev = 0.0
        self._t_prev = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * max(1e-4, cutoff))
        return 1.0 / (1.0 + tau / max(1e-4, dt))

    def filter(self, x: float, t: Optional[float] = None) -> float:
        now = time.monotonic() if t is None else float(t)
        xf = float(x)
        if self._x_prev is None or self._t_prev is None:
            self._x_prev = xf
            self._dx_prev = 0.0
            self._t_prev = now
            return xf

        dt = max(1e-3, min(0.25, now - self._t_prev))
        self._t_prev = now

        dx = (xf - self._x_prev) / dt
        a_d = self._alpha(self.d_cutoff, dt)
        dx_hat = a_d * dx + (1.0 - a_d) * self._dx_prev
        self._dx_prev = dx_hat

        cutoff = self.min_cutoff + self.beta * abs(dx_hat)
        a = self._alpha(cutoff, dt)
        x_hat = a * xf + (1.0 - a) * self._x_prev
        self._x_prev = x_hat
        return x_hat


@dataclass
class PrecisionFilterProfile:
    """Mode-specific precision tuning parameters."""
    min_cutoff: float = 0.45
    beta: float = 1.2
    d_cutoff: float = 1.0
    smoothing_strength: float = 0.42
    deadzone_enter_px: float = 2.5
    deadzone_exit_px: float = 6.0
    outlier_jump_norm: float = 0.085
    max_jump_norm: float = 0.30
    precision_vel_norm: float = 0.14      # below this norm/s speed, engage smooth vernier damping
    precision_min_gain: float = 0.40      # minimum incremental gain during very slow micro-aim
    max_step_px: float = 90.0             # tight anti-teleport per-frame ceiling
    min_confidence: float = 0.45
    still_frames_to_lock: int = 3


class AdaptivePrecisionCursorEngine:
    """Multi-stage cursor stabilizer with automatic slow-speed small-button precision damping.

    Input: normalized screen coordinates `(u, v)` in `[0.0, 1.0]`.
    Output: rock-solid physical screen pixel coordinates `(sx, sy)` + live telemetry.
    """

    def __init__(self, profile: Optional[PrecisionFilterProfile] = None) -> None:
        self.profile = profile or PrecisionFilterProfile()
        self._fx = OneEuroFilter1D(self.profile.min_cutoff, self.profile.beta, self.profile.d_cutoff)
        self._fy = OneEuroFilter1D(self.profile.min_cutoff, self.profile.beta, self.profile.d_cutoff)
        self._median_u: collections.deque[float] = collections.deque(maxlen=3)
        self._median_v: collections.deque[float] = collections.deque(maxlen=3)
        self._prev_raw: Optional[tuple[float, float]] = None
        self._pending_outlier: Optional[tuple[float, float]] = None
        self._ema_xy: Optional[tuple[float, float]] = None
        self._out_px_f: Optional[tuple[float, float]] = None
        self._lock_px: Optional[tuple[int, int]] = None
        self._last_cand_px: Optional[tuple[int, int]] = None
        self._last_t: Optional[float] = None
        self._locked: bool = False
        self._still_frames: int = 0
        self._resume_ramp: int = 0

    def configure(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            if hasattr(self.profile, k) and v is not None:
                setattr(self.profile, k, float(v) if not isinstance(getattr(self.profile, k), int) else int(v))
        self._fx.configure(self.profile.min_cutoff, self.profile.beta, self.profile.d_cutoff)
        self._fy.configure(self.profile.min_cutoff, self.profile.beta, self.profile.d_cutoff)

    def reset(self, preserve_output: bool = True) -> None:
        """Reset filter history on tracking loss.

        When `preserve_output=True`, keeps the last physical screen coordinate so
        re-acquiring the hand/face/eyes never teleports to `(0, 0)` or center.
        """
        self._fx.reset()
        self._fy.reset()
        self._median_u.clear()
        self._median_v.clear()
        self._prev_raw = None
        self._pending_outlier = None
        self._ema_xy = None
        self._last_t = None
        self._locked = False
        self._still_frames = 0
        if not preserve_output:
            self._out_px_f = None
            self._lock_px = None
            self._last_cand_px = None
            self._resume_ramp = 0
        elif self._out_px_f is not None:
            # Soft re-entry blend prevents sudden jump when hand/face/eyes re-appear
            self._resume_ramp = 6

    @staticmethod
    def _median3(buf: collections.deque[float]) -> float:
        n = len(buf)
        if n == 1:
            return buf[0]
        if n == 2:
            return 0.5 * (buf[0] + buf[1])
        a, b, c = buf[0], buf[1], buf[2]
        if a > b:
            a, b = b, a
        if b > c:
            b, c = c, b
        if a > b:
            a, b = b, a
        return b

    def update(
        self,
        raw_u: float,
        raw_v: float,
        screen_w: int,
        screen_h: int,
        *,
        now: Optional[float] = None,
        confidence: float = 1.0,
        scale_factor: float = 1.0,
        dpi_scale: float = 1.0,
        dwell_lock: bool = False,
        screen_left: int = 0,
        screen_top: int = 0,
    ) -> dict[str, Any]:
        """Stabilize normalized `[0, 1]` coords into physical desktop pixels."""
        t = time.monotonic() if now is None else float(now)
        p = self.profile

        # Stage 0: Confidence gate — hold current position cleanly on low-confidence frame
        if confidence < p.min_confidence:
            cur_xy = self._lock_px or (
                screen_left + screen_w // 2,
                screen_top + screen_h // 2,
            )
            cur_uv = self._ema_xy or (0.5, 0.5)
            return {
                "screen_xy": cur_xy,
                "filtered_norm_xy": cur_uv,
                "velocity": 0.0,
                "velocity_px_s": 0.0,
                "deadzone_status": "LOW_CONF",
                "locked": True,
                "precision_active": False,
                "outlier_rejected": False,
            }

        u = max(0.0, min(1.0, float(raw_u)))
        v = max(0.0, min(1.0, float(raw_v)))
        dt = 0.033 if self._last_t is None else max(1e-3, min(0.25, t - self._last_t))
        self._last_t = t

        # Clamp scale factor (e.g. palm_size/ref or inter_ocular/ref)
        sf = max(0.55, min(1.85, float(scale_factor)))
        dpi_s = max(1.0, min(2.5, float(dpi_scale)))

        # Stage 1: Single-frame outlier / spike guard
        outlier_rejected = False
        if self._prev_raw is not None:
            jump = math.hypot(u - self._prev_raw[0], v - self._prev_raw[1])
            if jump > p.outlier_jump_norm:
                if self._pending_outlier is None:
                    self._pending_outlier = (u, v)
                    u, v = self._prev_raw
                    outlier_rejected = True
                else:
                    # Two consecutive displaced frames confirm real fast movement
                    self._pending_outlier = None
                    if jump > p.max_jump_norm and jump > 1e-6:
                        sc = p.max_jump_norm / jump
                        u = max(0.0, min(1.0, self._prev_raw[0] + (u - self._prev_raw[0]) * sc))
                        v = max(0.0, min(1.0, self._prev_raw[1] + (v - self._prev_raw[1]) * sc))
            else:
                self._pending_outlier = None
        self._prev_raw = (u, v)

        # Stage 2: 3-frame micro-median ONLY when nearly stationary (zero phase lag during motion!)
        self._median_u.append(u)
        self._median_v.append(v)
        raw_speed = 0.0 if self._ema_xy is None else math.hypot(u - self._ema_xy[0], v - self._ema_xy[1]) / dt
        if raw_speed < 0.045:
            mu = self._median3(self._median_u)
            mv = self._median3(self._median_v)
        else:
            mu, mv = u, v

        # Stage 3: Tuned One Euro Filter
        oe_u = self._fx.filter(mu, t)
        oe_v = self._fy.filter(mv, t)

        # Stage 4: Velocity-adaptive exponential smoothing (scale-normalized)
        smooth_str = max(0.0, min(0.95, p.smoothing_strength))
        if self._ema_xy is None:
            vel = 0.0
            self._ema_xy = (oe_u, oe_v)
        else:
            vel = (math.hypot(oe_u - self._ema_xy[0], oe_v - self._ema_xy[1]) / dt) / sf
            if smooth_str <= 0.01:
                self._ema_xy = (oe_u, oe_v)
            else:
                alpha_min = max(0.16, 1.0 - smooth_str * 0.80)
                ramp = min(1.0, vel / max(0.12, p.precision_vel_norm * 2.4))
                # Smoothstep ramp keeps slow aim ultra-steady while opening up fast on sweeps
                ramp_s = ramp * ramp * (3.0 - 2.0 * ramp)
                alpha = min(1.0, alpha_min + (1.0 - alpha_min) * ramp_s)
                self._ema_xy = (
                    alpha * oe_u + (1.0 - alpha) * self._ema_xy[0],
                    alpha * oe_v + (1.0 - alpha) * self._ema_xy[1],
                )

        filt_u = max(0.0, min(1.0, self._ema_xy[0]))
        filt_v = max(0.0, min(1.0, self._ema_xy[1]))

        target_px_x = screen_left + filt_u * max(1, screen_w - 1)
        target_px_y = screen_top + filt_v * max(1, screen_h - 1)

        # Stage 5: Automatic slow-speed vernier precision damping + anti-teleport clamp
        precision_active = False
        if self._out_px_f is None:
            self._out_px_f = (target_px_x, target_px_y)
            vel_px_s = 0.0
        else:
            dx_px = target_px_x - self._out_px_f[0]
            dy_px = target_px_y - self._out_px_f[1]
            step_mag = math.hypot(dx_px, dy_px)
            vel_px_s = step_mag / dt

            # Anti-teleport ceiling for single-frame jumps (plus soft re-entry blend after tracking loss)
            max_step = max(30.0, p.max_step_px * (0.85 + 0.15 * dpi_s))
            if self._resume_ramp > 0:
                blend = 0.22 + 0.13 * (6 - self._resume_ramp)
                dx_px *= min(1.0, blend)
                dy_px *= min(1.0, blend)
                step_mag = math.hypot(dx_px, dy_px)
                max_step = min(max_step, 42.0)
                self._resume_ramp -= 1
            if step_mag > max_step and step_mag > 1e-6:
                sc = max_step / step_mag
                dx_px *= sc
                dy_px *= sc
                step_mag = max_step

            # Automatic Small-Button Precision Mode: when moving slowly, smoothly apply
            # vernier damping so fine aiming onto Minimize/Maximize/Close never overshoots.
            if vel < p.precision_vel_norm:
                precision_active = True
                ratio = max(0.0, min(1.0, vel / max(1e-4, p.precision_vel_norm)))
                smooth_r = ratio * ratio * (3.0 - 2.0 * ratio)
                gain = p.precision_min_gain + (1.0 - p.precision_min_gain) * smooth_r
                if dwell_lock:
                    gain *= 0.45
                dx_px *= gain
                dy_px *= gain

            self._out_px_f = (
                max(screen_left, min(screen_left + screen_w - 1, self._out_px_f[0] + dx_px)),
                max(screen_top, min(screen_top + screen_h - 1, self._out_px_f[1] + dy_px)),
            )

        cand_sx = int(round(self._out_px_f[0]))
        cand_sy = int(round(self._out_px_f[1]))

        # Stage 6: DPI-aware Hysteretic Dead-Zone + Final-Dwell Stability Lock
        enter_px = max(1.0, p.deadzone_enter_px * (0.85 + 0.15 * dpi_s))
        exit_px = max(enter_px + 1.5, p.deadzone_exit_px * (0.85 + 0.15 * dpi_s))
        if dwell_lock:
            exit_px *= 1.35

        if self._lock_px is None:
            self._lock_px = (cand_sx, cand_sy)
            self._last_cand_px = (cand_sx, cand_sy)
            self._locked = False
            self._still_frames = 0
            dz_status = "PRECISION" if precision_active else "ACTIVE"
        elif self._locked:
            dist_lock = math.hypot(cand_sx - self._lock_px[0], cand_sy - self._lock_px[1])
            if dist_lock > exit_px or vel > (p.precision_vel_norm * 0.90):
                self._locked = False
                self._still_frames = 0
                self._lock_px = (cand_sx, cand_sy)
                dz_status = "PRECISION" if precision_active else "ACTIVE"
            else:
                dz_status = "OUTLIER" if outlier_rejected else ("DWELL_LOCK" if dwell_lock else "LOCKED")
        else:
            step_px = (
                math.hypot(cand_sx - self._last_cand_px[0], cand_sy - self._last_cand_px[1])
                if self._last_cand_px is not None
                else 999.0
            )
            if step_px <= enter_px and vel < (p.precision_vel_norm * 0.55):
                self._still_frames += 1
            else:
                self._still_frames = 0

            if self._still_frames >= max(1, p.still_frames_to_lock):
                self._locked = True
                dz_status = "LOCKED"
            else:
                self._lock_px = (cand_sx, cand_sy)
                dz_status = "OUTLIER" if outlier_rejected else ("PRECISION" if precision_active else "ACTIVE")

        self._last_cand_px = (cand_sx, cand_sy)
        out_sx, out_sy = self._lock_px
        return {
            "screen_xy": (out_sx, out_sy),
            "filtered_norm_xy": (filt_u, filt_v),
            "velocity": vel,
            "velocity_px_s": vel_px_s,
            "deadzone_status": dz_status,
            "locked": self._locked,
            "precision_active": precision_active,
            "outlier_rejected": outlier_rejected,
        }


class PrecisionDwellController:
    """Reliable configurable dwell-click controller shared across Hand, Face, and Eye modes.

    Guarantees:
      - Configurable activation duration (e.g., 0.50s Hand, 0.60s Face, 0.75s Eye)
      - Strictly ONE click per intentional hold
      - Release / move-away re-arm threshold (`rearm_px`) + temporal cooldown (`cooldown_s`)
      - Automatic suppression during rapid cursor motion, tracking loss, blinks, or pause
      - Exposes `dwell_lock=True` once progress >= 0.55 so micro-tremor never slips off a small target
    """

    def __init__(
        self,
        *,
        dwell_time_s: float = 0.50,
        settle_s: float = 0.06,
        radius_px: float = 24.0,
        rearm_px: float = 38.0,
        cooldown_s: float = 0.45,
        max_vel_norm: float = 0.95,
    ) -> None:
        self.dwell_time_s = max(0.25, float(dwell_time_s))
        self.settle_s = max(0.0, min(self.dwell_time_s * 0.35, float(settle_s)))
        self.radius_px = max(6.0, float(radius_px))
        self.rearm_px = max(self.radius_px + 8.0, float(rearm_px))
        self.cooldown_s = max(0.15, float(cooldown_s))
        self.max_vel_norm = max(0.2, float(max_vel_norm))

        self.anchor_xy: Optional[tuple[int, int]] = None
        self.stable_since: Optional[float] = None
        self.rearm_needed: bool = False
        self.clicked_xy: Optional[tuple[int, int]] = None
        self.last_click_time: float = 0.0
        self.clicked_flash_until: float = 0.0
        self.last_click_activation_ms: float = 0.0

    def configure(
        self,
        *,
        dwell_time_s: Optional[float] = None,
        settle_s: Optional[float] = None,
        radius_px: Optional[float] = None,
        rearm_px: Optional[float] = None,
        cooldown_s: Optional[float] = None,
        max_vel_norm: Optional[float] = None,
    ) -> None:
        if dwell_time_s is not None:
            self.dwell_time_s = max(0.25, min(5.0, float(dwell_time_s)))
        if settle_s is not None:
            self.settle_s = max(0.0, min(self.dwell_time_s * 0.35, float(settle_s)))
        else:
            self.settle_s = min(self.settle_s, self.dwell_time_s * 0.30)
        if radius_px is not None:
            self.radius_px = max(6.0, min(120.0, float(radius_px)))
        if rearm_px is not None:
            self.rearm_px = max(self.radius_px + 6.0, min(200.0, float(rearm_px)))
        if cooldown_s is not None:
            self.cooldown_s = max(0.15, min(3.0, float(cooldown_s)))
        if max_vel_norm is not None:
            self.max_vel_norm = max(0.2, float(max_vel_norm))

    def reset_countdown(self, *, clear_rearm: bool = False) -> None:
        self.anchor_xy = None
        self.stable_since = None
        if clear_rearm:
            self.rearm_needed = False
            self.clicked_xy = None
            self.clicked_flash_until = 0.0

    def update(
        self,
        sx: int,
        sy: int,
        cursor_vel: float,
        *,
        now: Optional[float] = None,
        suppressed: bool = False,
    ) -> dict[str, Any]:
        t = time.monotonic() if now is None else float(now)

        if suppressed or cursor_vel > self.max_vel_norm:
            self.reset_countdown()
            return {
                "progress": 0.0,
                "remaining_s": self.dwell_time_s,
                "stability_status": "SUPPRESSED" if suppressed else "MOVING_FAST",
                "dwell_status": "IDLE",
                "click_status": "SUPPRESSED",
                "should_click": False,
                "dwell_lock": False,
                "visible": False,
            }

        # Enforce move-away re-arm + cooldown so one fixation never double-clicks
        if self.rearm_needed and self.clicked_xy is not None:
            moved_away = math.hypot(sx - self.clicked_xy[0], sy - self.clicked_xy[1]) >= self.rearm_px
            if moved_away and (t - self.last_click_time) >= self.cooldown_s:
                self.rearm_needed = False
                self.clicked_xy = None
            elif t < self.clicked_flash_until:
                return {
                    "progress": 1.0,
                    "remaining_s": 0.0,
                    "stability_status": "REARM_WAIT",
                    "dwell_status": "CLICKED",
                    "click_status": "CLICKED!",
                    "should_click": False,
                    "dwell_lock": False,
                    "visible": True,
                }
            else:
                return {
                    "progress": 0.0,
                    "remaining_s": 0.0,
                    "stability_status": "REARM_WAIT",
                    "dwell_status": "REARM_WAIT",
                    "click_status": "MOVE_TO_REARM",
                    "should_click": False,
                    "dwell_lock": False,
                    "visible": False,
                }

        if t < self.clicked_flash_until:
            return {
                "progress": 1.0,
                "remaining_s": 0.0,
                "stability_status": "STABLE",
                "dwell_status": "CLICKED",
                "click_status": "CLICKED!",
                "should_click": False,
                "dwell_lock": False,
                "visible": True,
            }

        if self.anchor_xy is None or self.stable_since is None:
            self.anchor_xy = (sx, sy)
            self.stable_since = t
            return {
                "progress": 0.0,
                "remaining_s": self.dwell_time_s,
                "stability_status": "MOVING",
                "dwell_status": "MOVING",
                "click_status": "READY",
                "should_click": False,
                "dwell_lock": False,
                "visible": False,
            }

        dist = math.hypot(sx - self.anchor_xy[0], sy - self.anchor_xy[1])
        if dist > self.radius_px:
            self.anchor_xy = (sx, sy)
            self.stable_since = t
            return {
                "progress": 0.0,
                "remaining_s": self.dwell_time_s,
                "stability_status": "MOVING",
                "dwell_status": "MOVING",
                "click_status": "READY",
                "should_click": False,
                "dwell_lock": False,
                "visible": False,
            }

        held = t - self.stable_since
        if held < self.settle_s:
            return {
                "progress": 0.0,
                "remaining_s": self.dwell_time_s,
                "stability_status": "SETTLING",
                "dwell_status": "SETTLING",
                "click_status": "READY",
                "should_click": False,
                "dwell_lock": False,
                "visible": False,
            }

        eff_dur = max(0.10, self.dwell_time_s - self.settle_s)
        progress = max(0.0, min(1.0, (held - self.settle_s) / eff_dur))
        remaining = max(0.0, self.dwell_time_s - held)

        if held >= self.dwell_time_s and (t - self.last_click_time) >= self.cooldown_s:
            self.last_click_time = t
            self.last_click_activation_ms = round(held * 1000.0, 1)
            self.clicked_flash_until = t + 0.42
            self.rearm_needed = True
            self.clicked_xy = (sx, sy)
            self.anchor_xy = None
            self.stable_since = None
            return {
                "progress": 1.0,
                "remaining_s": 0.0,
                "stability_status": "STABLE",
                "dwell_status": "CLICKED",
                "click_status": "CLICK_EXECUTED",
                "should_click": True,
                "dwell_lock": False,
                "visible": True,
                "activation_ms": self.last_click_activation_ms,
            }

        return {
            "progress": progress,
            "remaining_s": remaining,
            "stability_status": "STABLE",
            "dwell_status": "DWELLING",
            "click_status": "ARMED",
            "should_click": False,
            "dwell_lock": progress >= 0.55,
            "visible": True,
        }

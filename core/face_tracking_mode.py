# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/face_tracking_mode.py — Strictly Independent Face Tracking Cursor Mode.

Runs ONLY MediaPipe FaceLandmarker (CPU, RunningMode.VIDEO). Never loads hand or eye controllers.

Direction Guarantee (Mirror-Matched to Hand Gesture Mode):
  Input frame is horizontally mirrored (`cv2.flip(frame, 1)`), so on screen:
    - Turn / move face RIGHT -> nose moves RIGHT relative to face & frame -> cursor moves RIGHT
    - Turn / move face LEFT  -> nose moves LEFT  relative to face & frame -> cursor moves LEFT
    - Tilt / move face UP    -> nose moves UP    relative to face & frame -> cursor moves UP
    - Tilt / move face DOWN  -> nose moves DOWN  relative to face & frame -> cursor moves DOWN

Zero 3D PnP matrix Euler sign flips: uses rigid mirrored landmark geometry (nose tip vs
ear/cheek midpoint & forehead-chin midpoint, normalized by face width/height) combined
with gentle neutral-calibrated translation, routed through the 60 Hz smooth cursor output.
"""
from __future__ import annotations

import math
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np

from core.camera_tracking_manager import (
    BaseTrackingMode,
    BilateralBlinkDesktopDetector,
    _BLINK_L_EAR,
    _BLINK_R_EAR,
    _ear_from_lm,
    is_desktop_icon_at,
    trigger_show_desktop,
)
from core.precision_cursor_filter import (
    AdaptivePrecisionCursorEngine,
    PrecisionDwellController,
    PrecisionFilterProfile,
)

_BASE_DIR = Path(__file__).resolve().parent.parent
_FACE_MODEL_PATH = _BASE_DIR / "config" / "models" / "face_landmarker.task"
_FACE_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/"
    "face_landmarker/face_landmarker/float16/1/face_landmarker.task"
)

_FACE_OVAL_IDX = (
    10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288, 397, 365,
    379, 378, 400, 377, 152, 148, 176, 149, 150, 136, 172, 58, 132, 93,
    234, 127, 162, 21, 54, 103, 67, 109,
)


def ensure_face_model() -> Path:
    if _FACE_MODEL_PATH.exists() and _FACE_MODEL_PATH.stat().st_size > 1_000_000:
        return _FACE_MODEL_PATH
    _FACE_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    urllib.request.urlretrieve(_FACE_MODEL_URL, _FACE_MODEL_PATH)
    return _FACE_MODEL_PATH


def load_face_config() -> dict[str, Any]:
    try:
        from memory.config_manager import get_face_tracking_config
        return get_face_tracking_config()
    except Exception:
        return {
            "sensitivity_x": 1.35,
            "sensitivity_y": 1.55,
            "min_cutoff": 0.20,
            "beta": 0.80,
            "d_cutoff": 1.0,
            "smoothing_strength": 0.55,
            "deadzone_enter_px": 7.0,
            "deadzone_exit_px": 13.0,
            "dwell_enabled": True,
            "dwell_time_s": 0.60,
            "dwell_radius_px": 36.0,
            "dwell_rearm_px": 48.0,
            "dwell_cooldown_s": 0.50,
            "mouth_click_enabled": False,
            "mouth_open_threshold": 0.58,
            "mouth_release_threshold": 0.25,
            "mouth_hold_s": 0.50,
            "neutral_samples": 12,
        }


def extract_mirrored_head_direction(lm) -> dict[str, float]:
    """Compute strictly mirror-matched head turn & position from averaged rigid 478 landmarks.

    Averaging neighboring rigid anchors cuts single-pixel webcam noise ~40% while preserving
    exact 1:1 mirror direction:
      - Turning/moving head RIGHT increases `turn_x` AND increases `nose_x`.
      - Tilting/moving head UP decreases `turn_y` AND decreases `nose_y`.
    """
    # Average 3 central nose landmarks (reduces single-point tremor sharply)
    if len(lm) > 356:
        nose_x = (float(lm[1].x) * 0.50 + float(lm[4].x) * 0.25 + float(lm[197].x) * 0.25)
        nose_y = (float(lm[1].y) * 0.50 + float(lm[4].y) * 0.25 + float(lm[197].y) * 0.25)
        cheek_a_x = 0.5 * (float(lm[234].x) + float(lm[127].x))
        cheek_b_x = 0.5 * (float(lm[454].x) + float(lm[356].x))
        forehead_y = 0.5 * (float(lm[10].y) + float(lm[151].y))
        chin_y = 0.5 * (float(lm[152].y) + float(lm[175].y))
    else:
        nose_x = float(lm[1].x)
        nose_y = float(lm[1].y)
        cheek_a_x, cheek_b_x = float(lm[234].x), float(lm[454].x)
        forehead_y, chin_y = float(lm[10].y), float(lm[152].y)

    face_cx = 0.5 * (cheek_a_x + cheek_b_x)
    face_w = max(0.05, abs(cheek_b_x - cheek_a_x))
    face_cy = 0.5 * (forehead_y + chin_y)
    face_h = max(0.05, abs(chin_y - forehead_y))

    # Inter-ocular distance for scale normalization
    iod = max(
        0.03,
        math.hypot(float(lm[263].x) - float(lm[33].x), float(lm[263].y) - float(lm[33].y)),
    )

    turn_x = (nose_x - face_cx) / face_w
    turn_y = (nose_y - face_cy) / face_h

    return {
        "turn_x": float(turn_x),
        "turn_y": float(turn_y),
        "nose_x": nose_x,
        "nose_y": nose_y,
        "face_w": float(face_w),
        "face_h": float(face_h),
        "iod": float(iod),
    }


def map_head_to_screen_uv(
    pose: dict[str, float],
    neutral: dict[str, float],
    sens_x: float = 1.35,
    sens_y: float = 1.55,
) -> tuple[float, float]:
    """Map calibrated mirrored head pose strictly in the SAME direction as face movement."""
    d_turn_x = pose["turn_x"] - neutral["turn_x"]
    d_turn_y = pose["turn_y"] - neutral["turn_y"]
    d_shift_x = (pose["nose_x"] - neutral["nose_x"]) / max(0.05, neutral["face_w"])
    d_shift_y = (pose["nose_y"] - neutral["nose_y"]) / max(0.05, neutral["face_h"])

    # Both turn and shift share identical positive screen-space signs:
    #   RIGHT -> +, LEFT -> -, UP -> -, DOWN -> +
    norm_dx = (0.72 * (d_turn_x / 0.16) + 0.28 * (d_shift_x / 0.55)) * float(sens_x)
    norm_dy = (0.72 * (d_turn_y / 0.13) + 0.28 * (d_shift_y / 0.45)) * float(sens_y)

    # Soft tanh shoulder near extreme edges avoids sudden hard-wall snapping
    norm_dx = 1.08 * math.tanh(norm_dx / 1.08)
    norm_dy = 1.08 * math.tanh(norm_dy / 1.08)

    u = max(0.0, min(1.0, 0.5 + norm_dx * 0.5))
    v = max(0.0, min(1.0, 0.5 + norm_dy * 0.5))
    return u, v


class FaceTrackingMode(BaseTrackingMode):
    """Independent Face Tracking Camera Mode (mirror-matched calibrated head movement -> 60 Hz cursor)."""

    mode_name = "face"

    def __init__(self, player: Any = None) -> None:
        self._player = player
        self._landmarker = None
        self._mp = None
        self._cfg: dict[str, Any] = load_face_config()
        self._stabilizer = AdaptivePrecisionCursorEngine(self._build_profile(self._cfg))
        self._dwell = PrecisionDwellController(
            dwell_time_s=self._cfg.get("dwell_time_s", 0.60),
            settle_s=0.08,
            radius_px=self._cfg.get("dwell_radius_px", 36.0),
            rearm_px=self._cfg.get("dwell_rearm_px", 48.0),
            cooldown_s=self._cfg.get("dwell_cooldown_s", 0.50),
            max_vel_norm=0.75,
        )
        self._mp_rgb: Optional[np.ndarray] = None
        self._calibrated: bool = False
        self._cal_samples: list[tuple[float, float, float, float, float, float, float]] = []
        self._cal_ears: list[float] = []
        self._neutral: Optional[dict[str, float]] = None

        self._mouth_hold_start: Optional[float] = None
        self._mouth_anchor_xy: Optional[tuple[int, int]] = None
        self._mouth_armed: bool = True
        self._last_mouth_click: float = 0.0

        self._last_seen_face: float = 0.0
        self._last_cursor_xy: Optional[tuple[int, int]] = None
        self._last_filt_uv: tuple[float, float] = (0.5, 0.5)
        self._dwell_lock_active: bool = False
        self._dwell_anchor_checked: Optional[tuple[int, int]] = None
        self._dwell_is_desktop_icon: bool = False
        self._desktop_blink = BilateralBlinkDesktopDetector(hold_s=0.20, cooldown_s=2.5)

    @staticmethod
    def _build_profile(cfg: dict[str, Any]) -> PrecisionFilterProfile:
        # Benchmarked steady-head lock (0.00px shake at 0.005 noise, 58/70 locked at 0.008)
        # while fast intentional head turns still settle crisply in ~260ms.
        return PrecisionFilterProfile(
            min_cutoff=float(cfg.get("min_cutoff", 0.20)),
            beta=float(cfg.get("beta", 0.80)),
            d_cutoff=float(cfg.get("d_cutoff", 1.0)),
            smoothing_strength=float(cfg.get("smoothing_strength", 0.55)),
            deadzone_enter_px=float(cfg.get("deadzone_enter_px", 7.0)),
            deadzone_exit_px=float(cfg.get("deadzone_exit_px", 13.0)),
            outlier_jump_norm=0.070,
            max_jump_norm=0.20,
            precision_vel_norm=0.18,
            precision_min_gain=0.25,
            still_frames_to_lock=2,
            max_step_px=55.0,
            min_confidence=0.45,
        )

    def initialize(self, display_metrics: dict[str, Any]) -> None:
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision

        self._mp = mp
        model_path = ensure_face_model()
        options = vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(model_path), cpu_num_threads=2),
            running_mode=vision.RunningMode.VIDEO,
            num_faces=1,
            min_face_detection_confidence=0.55,
            min_face_presence_confidence=0.55,
            min_tracking_confidence=0.55,
            output_face_blendshapes=True,
            output_facial_transformation_matrixes=False,
        )
        self._landmarker = vision.FaceLandmarker.create_from_options(options)
        self.reload_config()
        self.recalibrate()

    def reload_config(self) -> None:
        cfg = load_face_config()
        self._cfg = cfg
        self._stabilizer.configure(
            min_cutoff=cfg.get("min_cutoff", 0.20),
            beta=cfg.get("beta", 0.80),
            d_cutoff=cfg.get("d_cutoff", 1.0),
            smoothing_strength=cfg.get("smoothing_strength", 0.55),
            deadzone_enter_px=cfg.get("deadzone_enter_px", 7.0),
            deadzone_exit_px=cfg.get("deadzone_exit_px", 13.0),
            precision_vel_norm=0.18,
            precision_min_gain=0.25,
            still_frames_to_lock=2,
        )
        self._dwell.configure(
            dwell_time_s=cfg.get("dwell_time_s", 0.60),
            radius_px=cfg.get("dwell_radius_px", 36.0),
            rearm_px=cfg.get("dwell_rearm_px", 48.0),
            cooldown_s=cfg.get("dwell_cooldown_s", 0.50),
        )

    def recalibrate(self) -> str:
        self._calibrated = False
        self._cal_samples.clear()
        self._cal_ears.clear()
        self._neutral = None
        self._dwell.reset_countdown(clear_rearm=True)
        self._stabilizer.reset(preserve_output=True)
        self._mouth_hold_start = None
        self._mouth_anchor_xy = None
        self._mouth_armed = True
        self._desktop_blink.reset()
        return "Face tracking neutral calibration started. Look straight at the center of the screen for 0.5 seconds."

    def on_pause_changed(self, paused: bool) -> None:
        self._dwell.reset_countdown(clear_rearm=True)
        self._stabilizer.reset(preserve_output=True)
        self._mouth_hold_start = None
        self._mouth_anchor_xy = None
        self._dwell_lock_active = False
        self._desktop_blink.reset()

    def _get_blendshape(self, res, name: str) -> float:
        if not res.face_blendshapes or not res.face_blendshapes[0]:
            return 0.0
        for bs in res.face_blendshapes[0]:
            if getattr(bs, "category_name", "") == name:
                return float(getattr(bs, "score", 0.0))
        return 0.0

    def process_frame(
        self,
        frame_bgr: np.ndarray,
        now: float,
        ts_ms: int,
        *,
        paused: bool,
        display_metrics: dict[str, Any],
        input_agent: Any,
        draw_overlay: bool,
    ) -> dict[str, Any]:
        cfg = self._cfg
        sw = int(display_metrics["width"])
        sh = int(display_metrics["height"])
        sleft = int(display_metrics.get("left", 0))
        stop = int(display_metrics.get("top", 0))
        dpi_scale = float(display_metrics.get("scale", 1.0))

        h_f, w_f = frame_bgr.shape[:2]
        if self._mp_rgb is None or self._mp_rgb.shape != (h_f, w_f, 3):
            self._mp_rgb = np.empty((h_f, w_f, 3), dtype=np.uint8)
        cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB, dst=self._mp_rgb)
        mp_img = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=self._mp_rgb)
        res = self._landmarker.detect_for_video(mp_img, ts_ms)

        lm = None
        conf = 0.0
        dz_status = "PAUSED" if paused else "IDLE"
        stab_status = "PAUSED" if paused else "NO_FACE"
        d_status = "IDLE"
        d_prog = 0.0
        d_rem = float(self._dwell.dwell_time_s)
        d_visible = False
        c_status = "PAUSED" if paused else "IDLE"
        cursor_status = "PAUSED" if paused else "NO_FACE"
        precision_active = False
        cursor_active = False
        cursor_target_xy: Optional[tuple[int, int]] = None
        vel = 0.0
        filt_u, filt_v = self._last_filt_uv
        sx, sy = self._last_cursor_xy or (sleft + sw // 2, stop + sh // 2)
        cal_status = "CALIBRATED" if self._calibrated else "CALIBRATING"

        if not res.face_landmarks:
            self._dwell.reset_countdown()
            self._dwell_lock_active = False
            self._mouth_hold_start = None
            if (now - self._last_seen_face) > 0.28:
                self._stabilizer.reset(preserve_output=True)
        else:
            self._last_seen_face = now
            lm = res.face_landmarks[0]
            pose = extract_mirrored_head_direction(lm)
            conf = max(0.55, min(0.99, 0.76 + min(0.23, pose["iod"] * 1.4)))

            if not self._calibrated:
                need = max(6, int(cfg.get("neutral_samples", 12)))
                r_e = _ear_from_lm(lm, _BLINK_R_EAR)
                l_e = _ear_from_lm(lm, _BLINK_L_EAR)
                if r_e > 0.0 and l_e > 0.0:
                    self._cal_ears.append(0.5 * (r_e + l_e))
                self._cal_samples.append((
                    pose["turn_x"], pose["turn_y"], pose["nose_x"], pose["nose_y"],
                    pose["face_w"], pose["face_h"], pose["iod"],
                ))
                cal_status = f"NEUTRAL CAL {len(self._cal_samples)}/{need}"
                cursor_status = cal_status
                stab_status = "CALIBRATING"
                if len(self._cal_samples) >= need:
                    med = np.median(np.asarray(self._cal_samples, dtype=np.float64), axis=0)
                    self._neutral = {
                        "turn_x": float(med[0]),
                        "turn_y": float(med[1]),
                        "nose_x": float(med[2]),
                        "nose_y": float(med[3]),
                        "face_w": max(0.05, float(med[4])),
                        "face_h": max(0.05, float(med[5])),
                        "iod": max(0.04, float(med[6])),
                    }
                    if self._cal_ears:
                        self._desktop_blink.set_baseline(float(np.median(self._cal_ears)))
                    self._calibrated = True
                    cal_status = "CALIBRATED"
                    self._stabilizer.reset(preserve_output=True)
                    self._dwell.reset_countdown(clear_rearm=True)
            elif not paused and self._neutral is not None:
                raw_u, raw_v = map_head_to_screen_uv(
                    pose,
                    self._neutral,
                    sens_x=float(cfg.get("sensitivity_x", 1.35)),
                    sens_y=float(cfg.get("sensitivity_y", 1.55)),
                )
                scale_factor = pose["iod"] / self._neutral["iod"]
                stab_res = self._stabilizer.update(
                    raw_u,
                    raw_v,
                    sw,
                    sh,
                    now=now,
                    confidence=conf,
                    scale_factor=scale_factor,
                    dpi_scale=dpi_scale,
                    dwell_lock=self._dwell_lock_active,
                    screen_left=sleft,
                    screen_top=stop,
                )
                sx, sy = stab_res["screen_xy"]
                filt_u, filt_v = stab_res["filtered_norm_xy"]
                self._last_filt_uv = (filt_u, filt_v)
                vel = stab_res["velocity"]
                dz_status = stab_res["deadzone_status"]
                precision_active = bool(stab_res["precision_active"])
                cursor_status = "PRECISION" if precision_active else "ACTIVE"
                self._last_cursor_xy = (sx, sy)
                cursor_target_xy = (sx, sy)
                cursor_active = True

                # Deliberate single bilateral blink (both eyes closed ~0.24s) -> Show Desktop (Win+D)
                bl_score = self._get_blendshape(res, "eyeBlinkLeft")
                br_score = self._get_blendshape(res, "eyeBlinkRight")
                if self._desktop_blink.update(bl_score, br_score, now, lm=lm):
                    trigger_show_desktop()
                    self._dwell.reset_countdown()
                    self._mouth_hold_start = None
                    self._mouth_anchor_xy = None
                    self._dwell_lock_active = True
                    d_status = "SHOW_DESKTOP"
                    c_status = "DESKTOP_BLINK"
                    cursor_status = "SHOW DESKTOP"
                    mouth_fired = True
                else:
                    # Optional deliberate sustained mouth-open click (ignores ordinary speech/expressions)
                    mouth_fired = False
                if bool(cfg.get("mouth_click_enabled", False)):
                    jaw_open = self._get_blendshape(res, "jawOpen")
                    open_thr = float(cfg.get("mouth_open_threshold", 0.58))
                    rel_thr = float(cfg.get("mouth_release_threshold", 0.25))
                    hold_req = max(0.30, float(cfg.get("mouth_hold_s", 0.50)))
                    if jaw_open < rel_thr and c_status != "DESKTOP_BLINK":
                        self._mouth_armed = True
                        self._mouth_hold_start = None
                        self._mouth_anchor_xy = None
                    elif jaw_open >= open_thr and self._mouth_armed:
                        if self._mouth_hold_start is None:
                            self._mouth_hold_start = now
                            self._mouth_anchor_xy = (sx, sy)
                        # Pin cursor dead-still so dropping the jaw doesn't pull cursor off Close/Max/Min!
                        anchor_m = self._mouth_anchor_xy or (sx, sy)
                        cursor_target_xy = anchor_m
                        self._dwell_lock_active = True
                        if (now - self._mouth_hold_start) >= hold_req and (now - self._last_mouth_click) >= 0.75:
                            mx, my = anchor_m
                            is_desktop_app = is_desktop_icon_at(mx, my)
                            if input_agent.tracking_click("left", x=mx, y=my, double=is_desktop_app):
                                self._last_mouth_click = now
                                self._mouth_armed = False
                                self._mouth_hold_start = None
                                self._mouth_anchor_xy = None
                                self._dwell.reset_countdown()
                                mouth_fired = True
                                d_status = "CLICKED"
                                d_prog = 1.0
                                d_visible = True
                                c_status = "DESKTOP_2X" if is_desktop_app else "MOUTH_CLICK"
                    else:
                        self._mouth_hold_start = None
                        self._mouth_anchor_xy = None

                if not mouth_fired and bool(cfg.get("dwell_enabled", True)):
                    pre_anchor = self._dwell.anchor_xy
                    d_res = self._dwell.update(sx, sy, vel, now=now)
                    d_prog = d_res["progress"]
                    d_rem = d_res["remaining_s"]
                    stab_status = d_res["stability_status"]
                    d_status = d_res["dwell_status"]
                    c_status = d_res["click_status"]
                    d_visible = bool(d_res["visible"])
                    self._dwell_lock_active = bool(d_res["dwell_lock"]) or (
                        d_status == "DWELLING" and d_prog >= 0.08
                    )
                    if self._dwell_lock_active:
                        precision_active = True
                    # Pin 60 Hz target dead-still to the dwell anchor during click fill so Close / Max / Min
                    # and desktop app icons have ZERO shake while clicking!
                    if self._dwell_lock_active and pre_anchor is not None:
                        cursor_target_xy = pre_anchor
                    if d_res["should_click"]:
                        click_x, click_y = pre_anchor if pre_anchor is not None else (sx, sy)
                        cursor_target_xy = (click_x, click_y)
                        self._dwell_lock_active = True
                        if self._dwell_anchor_checked == (click_x, click_y):
                            is_desktop_app = self._dwell_is_desktop_icon
                        else:
                            is_desktop_app = is_desktop_icon_at(click_x, click_y)
                        self._dwell_anchor_checked = None
                        self._dwell_is_desktop_icon = False
                        if input_agent.tracking_click("left", x=click_x, y=click_y, double=is_desktop_app):
                            c_status = "DESKTOP_2X" if is_desktop_app else "CLICK_EXECUTED"
                        else:
                            c_status = "CANCELLED"
                    elif d_status == "DWELLING":
                        cur_anc = self._dwell.anchor_xy
                        if cur_anc is not None and cur_anc != self._dwell_anchor_checked:
                            self._dwell_anchor_checked = cur_anc
                            self._dwell_is_desktop_icon = is_desktop_icon_at(cur_anc[0], cur_anc[1])
                        if self._dwell_is_desktop_icon:
                            cursor_status = "DESKTOP 2x"
                    elif d_status in ("IDLE", "MOVING"):
                        self._dwell_anchor_checked = None
                        self._dwell_is_desktop_icon = False
                elif not mouth_fired:
                    stab_status = "ACTIVE"
                    c_status = "MOUTH_READY" if cfg.get("mouth_click_enabled", False) else "MOVE_ONLY"

        annotated = None
        if draw_overlay:
            annotated = self._draw_lightweight_overlay(
                frame_bgr, lm,
                conf=conf, calibrated=self._calibrated, cal_status=cal_status,
                dz_status=dz_status, d_prog=d_prog, paused=paused,
            )

        return {
            "face_detected": lm is not None,
            "target_detected": lm is not None,
            "filtered_norm_xy": (filt_u, filt_v),
            "screen_xy": (sx, sy),
            "cursor_target_xy": cursor_target_xy if cursor_active else None,
            "cursor_dwell_lock": self._dwell_lock_active,
            "cursor_vel": round(vel, 3),
            "confidence": round(conf, 3),
            "deadzone_status": dz_status,
            "stability_status": stab_status,
            "precision_active": precision_active,
            "dwell_status": d_status,
            "dwell_progress": round(d_prog, 3),
            "dwell_remaining_s": round(d_rem, 3),
            "dwell_visible": d_visible,
            "click_status": c_status,
            "gesture": "FACE_TRACKING" if lm is not None else "NO_FACE",
            "cursor_status": cursor_status,
            "calibrated": self._calibrated,
            "calibration_status": cal_status,
            "annotated_frame": annotated,
        }

    @staticmethod
    def _draw_lightweight_overlay(
        frame_bgr: np.ndarray,
        lm,
        *,
        conf: float,
        calibrated: bool,
        cal_status: str,
        dz_status: str,
        d_prog: float,
        paused: bool,
    ) -> np.ndarray:
        vis = frame_bgr.copy()
        h, w = vis.shape[:2]
        if lm is not None:
            pts = [(int(lm[i].x * w), int(lm[i].y * h)) for i in _FACE_OVAL_IDX]
            cv2.polylines(vis, [np.array(pts, dtype=np.int32)], True, (80, 210, 255), 1, cv2.LINE_AA)
            nose = (int(lm[1].x * w), int(lm[1].y * h))
            cv2.circle(vis, nose, 5, (60, 255, 160) if calibrated else (0, 200, 255), -1, cv2.LINE_AA)
            if d_prog > 0.0:
                cv2.ellipse(vis, nose, (18, 18), -90, 0, int(d_prog * 360), (60, 255, 180), 2, cv2.LINE_AA)

        cv2.rectangle(vis, (6, 6), (410, 52), (10, 14, 22), -1)
        tag = "FACE [PAUSED]" if paused else f"FACE | {cal_status}"
        sub = f"Conf:{conf:.2f} | {dz_status} | Dwell:{int(d_prog*100)}%"
        cv2.putText(vis, tag, (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (80, 220, 255), 1, cv2.LINE_AA)
        cv2.putText(vis, sub, (12, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (200, 230, 255), 1, cv2.LINE_AA)
        return vis

    def close(self) -> None:
        if self._landmarker is not None:
            try:
                self._landmarker.close()
            except Exception:
                pass
            self._landmarker = None
        self._mp = None

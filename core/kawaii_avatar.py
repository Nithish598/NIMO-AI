"""
core/kawaii_avatar.py — Drop-In 3D Kawaii Companion Avatar for ULTRON's HudCanvas.

Combines:
  - core/kawaii_gl_renderer.py (real-time GPU OpenGL 3.3 Core rendering of the
    user's Blender `.blend` 26-mesh character + 36 shape keys + 4 painted PNGs +
    3D anime crying tears + shader-driven blushing + IMAGE 1 visual fidelity)
  - core/kawaii_expressions.py (24 full-face layered expressions, crying tear physics,
    natural blinking, 3D eye gaze, expressive idle/emotion motion, Tamil+English
    Gemini Live emotional lip-sync, and context-safe conversational emotion reactions)

Exposes the exact interface HudCanvas expects (`SPAN`, `step`, `paint`, `paint_stage`,
`render_direct_gl`, `glance`, `set_cursor`, `set_emotion`, `clear_emotion`,
`interrupt_speech`, `react_to_text`, `get_expression_state`, `cleanup`).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QColor, QImage, QPainter, QPainterPath

from core.kawaii_expressions import KawaiiExpressionController
from core.kawaii_gl_renderer import KawaiiGLRenderer


class KawaiiAvatar:
    """Real-time GPU 3D Kawaii AI Companion driven by Blender shape keys & Gemini Live audio."""

    SPAN: float = 1.35
    FULL_STAGE: bool = True  # Signals HudCanvas to paint full galaxy stage cleanly without robot rings

    def __init__(self, blend_path: Optional[str | Path] = None) -> None:
        bp = Path(blend_path) if blend_path else None
        self.ctrl = KawaiiExpressionController()
        self.renderer = KawaiiGLRenderer(blend_path=bp)
        # Bind real Head_Mesh curved cheek depth sampler so 3D tears hug the face geometry flush!
        self.ctrl.set_cheek_surface_sampler(self.renderer.sample_cheek_z)
        self._last_img: Optional[QImage] = None
        self._last_render_t: float = -1.0
        self._last_render_size: tuple[int, int] = (0, 0)
        self._amp: float = 0.0
        self._speaking: bool = False
        self._muted: bool = False
        self._state: str = "IDLE"
        self._tgt_shutter: float = 1.0  # Compatibility attr checked by TaskAnimator

    def set_cursor(self, nx: float, ny: float, active: bool = True) -> None:
        self.ctrl.set_cursor(nx, ny, active=active)

    def glance(self, dx: float, dy: float, duration: float = 0.8, hold: Optional[float] = None) -> None:
        self.ctrl.glance(dx, dy, duration=duration, hold=hold)

    def set_emotion(self, emotion: str, hold: float = 4.8, trigger_blink: bool = False) -> bool:
        return self.ctrl.set_emotion(emotion, hold=hold, trigger_blink=trigger_blink)

    def clear_emotion(self) -> None:
        self.ctrl.clear_emotion()

    def trigger_body_animation(
        self,
        action: str,
        duration: Optional[float] = None,
        emotion: Optional[str] = None,
        repetitions: int = 1,
        speed: float = 1.0,
        clear_previous: bool = False,
    ) -> bool:
        return self.ctrl.trigger_body_animation(
            action,
            duration=duration,
            emotion=emotion,
            repetitions=repetitions,
            speed=speed,
            priority=2,
            clear_previous=clear_previous,
        )

    def stop_animation(self) -> None:
        self.ctrl.stop_animation()

    def handle_user_command(self, text: str) -> Optional[dict[str, Any]]:
        return self.ctrl.handle_user_command(text)

    def interrupt_speech(self) -> None:
        self._speaking = False
        self._amp = 0.0
        self.ctrl.interrupt_speech()

    def react_to_text(self, text: str, role: str = "user") -> Optional[str]:
        return self.ctrl.react_to_text(text, role=role)

    def enter_companion_sleep(self) -> bool:
        return self.ctrl.enter_companion_sleep()

    def wake_companion(self, quick: bool = True) -> bool:
        return self.ctrl.wake_companion(quick=quick)

    def is_companion_asleep(self) -> bool:
        return bool(self.ctrl.is_companion_asleep)

    def get_emotion_plan(self) -> dict[str, Any]:
        return self.ctrl.get_emotion_plan()

    def get_expression_state(self) -> dict[str, Any]:
        return self.ctrl.get_state_snapshot()

    def step(
        self,
        dt: float,
        amp: float,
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
        **_kwargs,
    ) -> None:
        self._amp = float(amp or 0.0)
        self._speaking = bool(speaking)
        self._muted = bool(muted)
        self._state = (state or "IDLE").upper()
        self.ctrl.step(
            dt=dt,
            amp=self._amp,
            speaking=self._speaking,
            muted=self._muted,
            state=self._state,
            v_open=v_open,
            v_wide=v_wide,
            v_level=v_level,
            v_seq=v_seq,
            cursor_x=cursor_x,
            cursor_y=cursor_y,
            cursor_active=cursor_active,
            music_beat=music_beat,
        )

    def _render_kwargs(self) -> dict[str, Any]:
        c = self.ctrl
        return {
            "t": c.t,
            "yaw": c.yaw,
            "pitch": c.pitch,
            "roll": c.roll,
            "bob_y": c.bob_y,
            "breath_scale": c.breath_scale,
            "scale_x": c.scale_x,
            "scale_y": c.scale_y,
            "scale_z": c.scale_z,
            "offset_x": c.offset_x,
            "offset_y": c.offset_y,
            "offset_z": c.offset_z,
            "gaze_x": c.gaze_x,
            "gaze_y": c.gaze_y,
            "sparkle": c.sparkle,
            "eye_glow": c.eye_glow,
            "eye_glow_tint": c.eye_glow_tint,
            "amp": self._amp,
            "blush_intensity": c.blush_intensity,
            "blush_tint": c.blush_tint,
            "eye_wetness": c.eye_wetness,
            "iris_scale": c.iris_scale,
            "sleep_z": c.sleep_z,
            "eye_star": c.eye_star,
            "eye_heart_glow": c.eye_heart_glow,
            "blush_band": c.blush_band,
            "anger_mark": c.anger_mark,
            "sweat_drop": c.sweat_drop,
            "hover_ring": c.hover_ring,
            "happy_sparkles": c.happy_sparkles,
            "shy_hearts": c.shy_hearts,
            "exclam_mark": c.exclam_mark,
            "quest_mark": c.quest_mark,
            "frust_puff": c.frust_puff,
            "relax_glow": c.relax_glow,
            "disco_fx": c.disco_fx,
            "music_beat": c.music_beat,
            "mood_tint": c.mood_tint,
            "mood_strength": c.mood_strength,
            "tear_drops": c.tear_drops,
            "sleep_bubble": c.sleep_bubble,
        }

    def render_direct_gl(self, width: int, height: int) -> bool:
        """Render directly into the active QOpenGLWidget framebuffer (zero CPU readback -> 60 FPS!)."""
        return self.renderer.render_current_fbo(
            width,
            height,
            self.ctrl.weights,
            **self._render_kwargs(),
        )

    def paint_stage(self, p: QPainter, rect: QRectF) -> None:
        """Render the live 3D Blender companion + galaxy background directly across the center stage."""
        w = int(rect.width())
        h = int(rect.height())
        if w < 32 or h < 32:
            return
        min_dt = 0.015
        need_render = (
            self._last_img is None
            or self._last_render_size != (w, h)
            or (self.ctrl.t - self._last_render_t) >= min_dt
        )
        if need_render:
            img = self.renderer.render_frame(
                w,
                h,
                self.ctrl.weights,
                **self._render_kwargs(),
            )
            if img is not None and not img.isNull():
                self._last_img = img
                self._last_render_t = self.ctrl.t
                self._last_render_size = (w, h)
        if self._last_img is not None:
            p.save()
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            clip = QPainterPath()
            clip.addRoundedRect(rect, 10.0, 10.0)
            p.setClipPath(clip)
            p.drawImage(rect, self._last_img)
            p.restore()

    def paint(
        self,
        p: QPainter,
        cx: float,
        cy: float,
        r: float,
        primary: QColor,
        accent: QColor,
        bg: Optional[QColor] = None,
    ) -> None:
        """Fallback legacy signature matching UltronAvatar.paint()."""
        rect = QRectF(cx - r * 1.45, cy - r * 1.05, r * 2.9, r * 2.1)
        self.paint_stage(p, rect)

    def cleanup(self) -> None:
        self.renderer.cleanup()

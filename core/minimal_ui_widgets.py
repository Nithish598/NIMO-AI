# NIMO — Your Intelligent AI Companion
# Author: Nithish (https://github.com/Nithish598/NIMO-AI)
# Copyright (c) 2026 Nithish. Original NIMO module.
"""
core/minimal_ui_widgets.py — Minimalist Glassmorphism UI Components for NIMO.

Designed strictly from the two-image visual reference:
  - IMAGE 1: Original 3D Kawaii cube character & fullscreen starry galaxy background (100% untouched).
  - IMAGE 2: Minimalist ChatGPT-inspired glassmorphism interface layered transparently on top:
      * Minimal top-right Settings gear trigger (Settings drawer CLOSED by default)
      * Right-side collapsible Activity Log panel with real persisted conversation history
      * Right-side slide-out Settings panel with ONLY 4 collapsible sections:
          Voice Synthesis | Appearance | Memory | Activity Log
      * Bottom floating rounded glassmorphism Chat Input Bar (+ attach, "Message...", mic, wave/interrupt, send)
"""
from __future__ import annotations

import math
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import (
    QEasingCurve,
    QLineF,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


# ── Glassmorphism Theme Palettes (Dark = exact IMAGE 2; Light = frosted luminous glass) ──

GLASS_THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg_top": "#FA0A0F28",       # matches pre-QOpenGLWindow dark navy composite (#0D1330 over #050817)
        "bg_mid": "#FA0E1231",
        "bg_bot": "#FC120E34",
        "bar_top": "#F60B102C",
        "bar_bot": "#FA110D32",
        "border_l": "#38BDF8",       # neon cyan-blue
        "border_m": "#8B5CF6",       # electric violet
        "border_r": "#E879F9",       # neon orchid-pink
        "divider": "#26FFFFFF",
        "sheen": "#34FFFFFF",
        "text": "#F8FAFC",
        "text_sub": "#CBD5E1",
        "text_dim": "#94A3B8",
        "placeholder": "#8EA0C2",
        "user_name": "#E879F9",
        "ai_name": "#38BDF8",
        "card_hover": "#1FFFFFFF",
        "input_bg": "#48141B44",
        "input_border": "#486478B8",
        "scroll_bg": "#180C1230",
        "accent_cyan": "#38BDF8",
        "accent_pink": "#EC4899",
        "accent_violet": "#8B5CF6",
        "is_light": "0",
    },
    "light": {
        "bg_top": "#F6F4F7FF",       # crisp frosted pearl-white (blocks background hearts behind text)
        "bg_mid": "#F4EEF2FF",
        "bg_bot": "#F6F2EBFF",
        "bar_top": "#F4F6F8FF",
        "bar_bot": "#F6F1ECFF",
        "border_l": "#0284C7",
        "border_m": "#7C3AED",
        "border_r": "#DB2777",
        "divider": "#28334155",
        "sheen": "#88FFFFFF",
        "text": "#0F172A",
        "text_sub": "#334155",
        "text_dim": "#64748B",
        "placeholder": "#64748B",
        "user_name": "#A21CAF",
        "ai_name": "#0284C7",
        "card_hover": "#1A6366F1",
        "input_bg": "#90FFFFFF",
        "input_border": "#688B5CF6",
        "scroll_bg": "#180F172A",
        "accent_cyan": "#0284C7",
        "accent_pink": "#DB2777",
        "accent_violet": "#7C3AED",
        "is_light": "1",
    },
}


def _ui_font(size: int = 10, bold: bool = False) -> QFont:
    f = QFont("Segoe UI", size, QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def _parse_argb(hex_s: str) -> QColor:
    """Parse #AARRGGBB or #RRGGBB into QColor reliably across PyQt6 versions."""
    s = hex_s.lstrip("#")
    if len(s) == 8:
        a = int(s[0:2], 16)
        r = int(s[2:4], 16)
        g = int(s[4:6], 16)
        b = int(s[6:8], 16)
        return QColor(r, g, b, a)
    return QColor(hex_s)


def paint_glass_surface(
    p: QPainter,
    rect: QRectF,
    radius: float,
    theme_name: str = "dark",
    *,
    is_pill: bool = False,
    glow_boost: float = 0.0,
    left_c: Optional[str] = None,
    mid_c: Optional[str] = None,
    right_c: Optional[str] = None,
) -> None:
    """Paint IMAGE 2's refined translucent glassmorphism surface with subtle RGB neon border."""
    th = GLASS_THEMES.get(theme_name, GLASS_THEMES["dark"])
    c_l = left_c or th["border_l"]
    c_m = mid_c or th["border_m"]
    c_r = right_c or th["border_r"]
    is_light = th["is_light"] == "1"

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    inner = rect.adjusted(3.5, 3.5, -3.5, -3.5)
    rad = min(radius, inner.height() * 0.5)

    # 1. Soft multi-pass ambient outer neon glow (restrained & elegant like IMAGE 2)
    p.setBrush(Qt.BrushStyle.NoBrush)
    for pad, lw, alpha in ((2.0, 5.5, int(24 + 18 * glow_boost)), (1.0, 3.0, int(52 + 24 * glow_boost))):
        g_out = QLinearGradient(inner.left(), inner.top(), inner.right(), inner.bottom())
        qc1 = QColor(c_l); qc1.setAlpha(alpha)
        qc2 = QColor(c_m); qc2.setAlpha(alpha)
        qc3 = QColor(c_r); qc3.setAlpha(alpha)
        g_out.setColorAt(0.0, qc1)
        g_out.setColorAt(0.5, qc2)
        g_out.setColorAt(1.0, qc3)
        p.setPen(QPen(QBrush(g_out), lw))
        p.drawRoundedRect(inner.adjusted(-pad * 0.3, -pad * 0.3, pad * 0.3, pad * 0.3), rad, rad)

    # 2. Translucent frosted glass body fill
    clip = QPainterPath()
    clip.addRoundedRect(inner, rad, rad)
    p.setClipPath(clip)

    bg_g = QLinearGradient(inner.left(), inner.top(), inner.right(), inner.bottom())
    bg_g.setColorAt(0.0, _parse_argb(th["bar_top"] if is_pill else th["bg_top"]))
    bg_g.setColorAt(0.52, _parse_argb(th["bg_mid"]))
    bg_g.setColorAt(1.0, _parse_argb(th["bar_bot"] if is_pill else th["bg_bot"]))
    p.fillPath(clip, QBrush(bg_g))

    # Subtle ambient internal glow reflections (blue left, pink center-bottom, violet right — IMAGE 2 signature!)
    if not is_light:
        if is_pill:
            # Left cyan-blue glow around (+) button
            gl = QRadialGradient(inner.left() + 36, inner.center().y(), inner.height() * 1.45)
            gl.setColorAt(0.0, QColor(34, 211, 238, 62))
            gl.setColorAt(0.55, QColor(59, 130, 246, 22))
            gl.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.fillPath(clip, QBrush(gl))
            # Center-bottom soft magenta floor reflection bleed
            gc = QRadialGradient(inner.center().x(), inner.bottom() - 4, inner.width() * 0.16)
            gc.setColorAt(0.0, QColor(236, 72, 153, 52))
            gc.setColorAt(0.6, QColor(139, 92, 246, 20))
            gc.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.fillPath(clip, QBrush(gc))
            # Right purple-magenta glow around Send button
            gr = QRadialGradient(inner.right() - 34, inner.center().y(), inner.height() * 1.5)
            gr.setColorAt(0.0, QColor(217, 70, 239, 72))
            gr.setColorAt(0.55, QColor(124, 58, 237, 24))
            gr.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.fillPath(clip, QBrush(gr))
        else:
            # Subtle top-edge cyan/pink frosted specular wash on floating glass cards
            gt = QLinearGradient(inner.left(), inner.top(), inner.left(), inner.top() + 56)
            gt.setColorAt(0.0, QColor(255, 255, 255, 18))
            gt.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillPath(clip, QBrush(gt))
    else:
        gt = QLinearGradient(inner.left(), inner.top(), inner.left(), inner.top() + 48)
        gt.setColorAt(0.0, QColor(255, 255, 255, 95))
        gt.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillPath(clip, QBrush(gt))

    # Fine top glass sheen highlight
    p.setClipping(False)
    sheen_g = QLinearGradient(inner.left() + rad, inner.top(), inner.right() - rad, inner.top())
    sh_c = _parse_argb(th["sheen"])
    sheen_g.setColorAt(0.0, QColor(255, 255, 255, 0))
    sheen_g.setColorAt(0.35, sh_c)
    sheen_g.setColorAt(0.65, sh_c)
    sheen_g.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.setPen(QPen(QBrush(sheen_g), 1.0))
    p.drawLine(QPointF(inner.left() + rad, inner.top() + 1.0), QPointF(inner.right() - rad, inner.top() + 1.0))

    # 3. Crisp luminous gradient border
    b_g = QLinearGradient(inner.left(), inner.top(), inner.right(), inner.bottom())
    b_g.setColorAt(0.0, QColor(c_l))
    b_g.setColorAt(0.5, QColor(c_m))
    b_g.setColorAt(1.0, QColor(c_r))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QBrush(b_g), 1.45 if is_pill else 1.25))
    p.drawRoundedRect(inner, rad, rad)
    p.restore()


# ── Custom Vector Glass Icon Buttons ──────────────────────────────────────────

class _GlassIconButton(QPushButton):
    """Crisp vector-painted button with smooth hover/press lighting and zero emoji clipping."""

    def __init__(self, kind: str, size: int = 38, theme: str = "dark", parent=None):
        super().__init__(parent)
        self._kind = kind
        self._theme = theme
        self._hovered = False
        self._pressed = False
        self._active = False
        self._muted = False
        self._flash = False
        self._phase = 0.0
        self._amp = 0.0
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFlat(True)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self.update()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self.update()

    def flash_interrupt(self) -> None:
        self._flash = True
        self.update()
        QTimer.singleShot(240, self._clear_flash)

    def _clear_flash(self) -> None:
        self._flash = False
        self.update()

    def set_wave_state(self, phase: float, amp: float) -> None:
        self._phase = phase
        self._amp = amp
        if self._kind == "wave":
            self.update()

    def enterEvent(self, e):
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        self._pressed = True
        self.update()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        cx, cy = w * 0.5, h * 0.5
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        is_light = th["is_light"] == "1"
        sc = 0.94 if self._pressed else (1.03 if self._hovered else 1.0)
        p.translate(cx, cy)
        p.scale(sc, sc)
        p.translate(-cx, -cy)

        if self._kind == "settings":
            # Sleek top-right circular glass settings gear button
            r = min(w, h) * 0.45
            bg_c = QColor(255, 255, 255, 210 if self._hovered else 185) if is_light else QColor(14, 18, 48, 205 if self._hovered else 165)
            if self._active or self._hovered:
                for lw, al in ((4.5, 42), (2.2, 110)):
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor(56, 189, 248, al), lw))
                    p.drawEllipse(QPointF(cx, cy), r, r)
            p.setBrush(QBrush(bg_c))
            bd_g = QLinearGradient(cx - r, cy - r, cx + r, cy + r)
            bd_g.setColorAt(0.0, QColor(th["border_l"]))
            bd_g.setColorAt(1.0, QColor(th["border_r"]))
            p.setPen(QPen(QBrush(bd_g), 1.4 if (self._hovered or self._active) else 1.15))
            p.drawEllipse(QPointF(cx, cy), r, r)
            self._draw_gear(p, cx, cy, r * 0.50, QColor("#0F172A" if is_light else "#F8FAFC"))

        elif self._kind == "plus":
            # IMAGE 2 far-left circular glowing blue-violet (+) button
            r = min(w, h) * 0.46
            g = QRadialGradient(cx, cy, r * 1.15)
            if is_light:
                g.setColorAt(0.0, QColor(56, 189, 248, 85 if self._hovered else 55))
                g.setColorAt(1.0, QColor(99, 102, 241, 45))
            else:
                g.setColorAt(0.0, QColor(56, 189, 248, 105 if self._hovered else 72))
                g.setColorAt(0.7, QColor(59, 130, 246, 55 if self._hovered else 36))
                g.setColorAt(1.0, QColor(30, 41, 88, 95))
            p.setBrush(QBrush(g))
            p.setPen(QPen(QColor(125, 211, 252, 190 if self._hovered else 125), 1.25))
            p.drawEllipse(QPointF(cx, cy), r, r)
            arm = r * 0.42
            p.setPen(QPen(QColor("#0F172A" if is_light else "#FFFFFF"), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QLineF(cx - arm, cy, cx + arm, cy))
            p.drawLine(QLineF(cx, cy - arm, cx, cy + arm))

        elif self._kind == "mic":
            if self._hovered:
                p.setBrush(QBrush(QColor(56, 189, 248, 36)))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QPointF(cx, cy), min(w, h) * 0.44, min(w, h) * 0.44)
            col = QColor("#FB7185") if self._muted else QColor("#0F172A" if is_light else "#F8FAFC")
            if self._hovered and not self._muted:
                col = QColor("#38BDF8")
            # Mic capsule
            p.setBrush(QBrush(col))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(cx - 3.6, cy - 8.5, 7.2, 11.2), 3.6, 3.6)
            # Mic U-arc & stem
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(col, 1.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(cx - 6.8, cy - 4.2, 13.6, 10.6), 180 * 16, 180 * 16)
            p.drawLine(QLineF(cx, cy + 6.4, cx, cy + 9.4))
            p.drawLine(QLineF(cx - 3.8, cy + 9.4, cx + 3.8, cy + 9.4))
            if self._muted:
                p.setPen(QPen(QColor("#FB7185"), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QLineF(cx - 8.5, cy - 8.5, cx + 8.5, cy + 8.5))

        elif self._kind == "wave":
            # IMAGE 2 vibrant pink-violet 5-bar waveform Interrupt button beside mic
            if self._flash:
                p.setBrush(QBrush(QColor(56, 189, 248, 72)))
                p.setPen(QPen(QColor(56, 189, 248, 210), 1.5))
                p.drawEllipse(QPointF(cx, cy), min(w, h) * 0.45, min(w, h) * 0.45)
            elif self._active:
                # Active subtle neon pulse ring while NIMO is speaking (ready to interrupt!)
                pulse = 0.65 + 0.35 * math.sin(self._phase * 0.25)
                p.setBrush(QBrush(QColor(236, 72, 153, int(36 + 26 * pulse))))
                p.setPen(QPen(QColor(232, 121, 249, int(135 + 75 * pulse)), 1.35))
                p.drawEllipse(QPointF(cx, cy), min(w, h) * 0.44, min(w, h) * 0.44)
            elif self._hovered:
                p.setBrush(QBrush(QColor(232, 121, 249, 44)))
                p.setPen(QPen(QColor(232, 121, 249, 130), 1.1))
                p.drawEllipse(QPointF(cx, cy), min(w, h) * 0.44, min(w, h) * 0.44)
            heights = [5.0, 10.5, 16.0, 11.0, 5.5]
            colors = (
                ["#38BDF8", "#67E8F9", "#FFFFFF", "#67E8F9", "#38BDF8"]
                if self._flash
                else ["#A78BFA", "#C084FC", "#F472B6", "#E879F9", "#A78BFA"]
            )
            x0 = cx - 9.0
            amp_boost = max(self._amp, 0.55 if self._active else 0.0)
            for idx, (bh, hx) in enumerate(zip(heights, colors)):
                anim = 1.0 + (0.38 * amp_boost + 0.14) * math.sin(self._phase * 0.25 + idx * 1.1)
                hh = max(3.5, min(18.0, bh * anim))
                c = QColor(hx)
                p.setPen(QPen(c, 2.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QLineF(x0 + idx * 4.5, cy - hh * 0.5, x0 + idx * 4.5, cy + hh * 0.5))

        elif self._kind == "send":
            # IMAGE 2 glowing purple-to-magenta circular Send button with crisp white paper-plane
            r = min(w, h) * 0.44
            for lw, al in ((6.0, 48 if self._hovered else 32), (3.0, 95 if self._hovered else 64)):
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(217, 70, 239, al), lw))
                p.drawEllipse(QPointF(cx, cy), r, r)
            sg = QLinearGradient(cx - r, cy - r, cx + r, cy + r)
            sg.setColorAt(0.0, QColor("#7C3AED"))
            sg.setColorAt(0.55, QColor("#C026D3"))
            sg.setColorAt(1.0, QColor("#EC4899"))
            p.setBrush(QBrush(sg))
            p.setPen(QPen(QColor(255, 255, 255, 160 if self._hovered else 95), 1.15))
            p.drawEllipse(QPointF(cx, cy), r, r)
            # Crisp paper-plane polygon
            plane = QPolygonF([
                QPointF(cx - 7.5, cy + 0.2),
                QPointF(cx + 7.5, cy - 6.6),
                QPointF(cx + 2.8, cy + 7.6),
                QPointF(cx - 0.5, cy + 2.1),
            ])
            p.setBrush(QBrush(QColor("#FFFFFF")))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawPolygon(plane)
            p.setPen(QPen(QColor("#C026D3"), 1.15))
            p.drawLine(QLineF(cx - 0.5, cy + 2.1, cx + 6.5, cy - 5.6))

        elif self._kind in ("minimize", "close"):
            if self._hovered:
                p.setBrush(QBrush(QColor(255, 255, 255, 28) if not is_light else QColor(15, 23, 42, 22)))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(QRectF(2, 2, w - 4, h - 4), 7, 7)
            col = QColor(th["text"] if self._hovered else th["text_sub"])
            p.setPen(QPen(col, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            if self._kind == "minimize":
                p.drawLine(QLineF(cx - 6.0, cy, cx + 6.0, cy))
            else:
                p.drawLine(QLineF(cx - 5.2, cy - 5.2, cx + 5.2, cy + 5.2))
                p.drawLine(QLineF(cx + 5.2, cy - 5.2, cx - 5.2, cy + 5.2))

        p.end()

    @staticmethod
    def _draw_gear(p: QPainter, cx: float, cy: float, r: float, col: QColor) -> None:
        p.save()
        p.setPen(QPen(col, max(2.1, r * 0.28), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        # 8 crisp gear teeth matching IMAGE 2
        for i in range(8):
            ang = math.radians(i * 45.0)
            ca, sa = math.cos(ang), math.sin(ang)
            p.drawLine(QLineF(cx + ca * r * 0.66, cy + sa * r * 0.66, cx + ca * r * 1.06, cy + sa * r * 1.06))
        # Hollow stroked gear ring (100% transparent center — crisp on BOTH Dark and Light glass!)
        p.setPen(QPen(col, max(2.25, r * 0.34)))
        p.drawEllipse(QPointF(cx, cy), r * 0.56, r * 0.56)
        p.restore()


# ── Custom Neon Radio Row (exact IMAGE 2 glowing purple/white circle style!) ──

class _NeonRadioButton(QPushButton):
    def __init__(self, label: str, checked: bool = False, theme: str = "dark", parent=None):
        super().__init__(parent)
        self._label = label
        self._theme = theme
        self._hovered = False
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedHeight(30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFlat(True)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def enterEvent(self, e):
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        h = float(self.height())
        w = float(self.width())
        cy = h * 0.5
        rx = 12.0
        rad = 8.0

        if self._hovered:
            p.setBrush(QBrush(_parse_argb(th["card_hover"])))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(0, 1, w, h - 2), 8, 8)

        if self.isChecked():
            # Soft neon purple glow ring + bright violet fill + crisp white center dot (IMAGE 2!)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(139, 92, 246, 95), 3.6))
            p.drawEllipse(QPointF(rx, cy), rad + 0.5, rad + 0.5)
            rg = QRadialGradient(rx - 2, cy - 2, rad * 1.4)
            rg.setColorAt(0.0, QColor("#A855F7"))
            rg.setColorAt(1.0, QColor("#6366F1"))
            p.setBrush(QBrush(rg))
            p.setPen(QPen(QColor("#C4B5FD"), 1.2))
            p.drawEllipse(QPointF(rx, cy), rad, rad)
            p.setBrush(QBrush(QColor("#FFFFFF")))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(rx, cy), 3.3, 3.3)
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(th["text_dim"]), 1.4))
            p.drawEllipse(QPointF(rx, cy), rad, rad)

        p.setPen(QPen(QColor(th["text"] if self.isChecked() else th["text_sub"]), 1))
        p.setFont(_ui_font(10, bold=self.isChecked()))
        p.drawText(QRectF(rx + 18, 0, w - rx - 22, h), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._label)
        p.end()


class _GlowingPillButton(QPushButton):
    """IMAGE 2 iconic glowing blue-to-cyan gradient pill button ('▶  Preview Voice')."""

    def __init__(self, text: str, c1: str = "#3B82F6", c2: str = "#06B6D4", height: int = 38, parent=None):
        super().__init__(text, parent)
        self._c1 = c1
        self._c2 = c2
        self._hovered = False
        self._pressed = False
        self.setFixedHeight(height)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFlat(True)

    def enterEvent(self, e):
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        self._pressed = True
        self.update()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(2.5, 2.5, self.width() - 5.0, self.height() - 5.0)
        rad = rect.height() * 0.5
        # Soft outer glow
        glow_a = 85 if self._hovered else 48
        p.setBrush(Qt.BrushStyle.NoBrush)
        g_out = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
        qc1 = QColor(self._c1); qc1.setAlpha(glow_a)
        qc2 = QColor(self._c2); qc2.setAlpha(glow_a)
        g_out.setColorAt(0.0, qc1)
        g_out.setColorAt(1.0, qc2)
        p.setPen(QPen(QBrush(g_out), 4.5))
        p.drawRoundedRect(rect, rad, rad)
        # Main gradient fill
        g = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
        c1 = QColor(self._c1).lighter(112 if self._hovered else 100)
        c2 = QColor(self._c2).lighter(112 if self._hovered else 100)
        if self._pressed:
            c1 = c1.darker(110)
            c2 = c2.darker(110)
        g.setColorAt(0.0, c1)
        g.setColorAt(1.0, c2)
        p.setBrush(QBrush(g))
        p.setPen(QPen(QColor(255, 255, 255, 130 if self._hovered else 75), 1.0))
        p.drawRoundedRect(rect, rad, rad)
        p.setPen(QPen(QColor("#FFFFFF"), 1))
        p.setFont(_ui_font(10, bold=True))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text())
        p.end()


# ── Custom Accordion Header for the 4 Settings Sections ───────────────────────

class _AccordionHeader(QPushButton):
    def __init__(self, title: str, icon_kind: str, accent_hex: str, theme: str = "dark", parent=None):
        super().__init__(parent)
        self._title = title
        self._icon_kind = icon_kind
        self._accent = accent_hex
        self._theme = theme
        self._expanded = False
        self._hovered = False
        self.setFixedHeight(40)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFlat(True)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.update()

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def enterEvent(self, e):
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        w, h = float(self.width()), float(self.height())
        cy = h * 0.5

        if self._hovered or self._expanded:
            p.setBrush(QBrush(_parse_argb(th["card_hover"])))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(0, 2, w, h - 4), 10, 10)

        # Left crisp vector section icon matching IMAGE 2
        ic = QColor(self._accent)
        ix = 16.0
        if self._icon_kind == "voice":
            hs = [4.0, 9.0, 13.5, 8.5, 4.5]
            for i, bh in enumerate(hs):
                p.setPen(QPen(ic, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QLineF(ix - 7 + i * 3.5, cy - bh * 0.5, ix - 7 + i * 3.5, cy + bh * 0.5))
        elif self._icon_kind == "appearance":
            p.setBrush(QBrush(ic))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(ix, cy), 7.5, 6.8)
            p.setBrush(QBrush(QColor("#0D1330" if th["is_light"] == "0" else "#F4F7FF")))
            for dx, dy in ((-3.0, -1.8), (0.5, -3.0), (3.3, -0.8), (1.8, 2.8)):
                p.drawEllipse(QPointF(ix + dx, cy + dy), 1.35, 1.35)
        elif self._icon_kind == "memory":
            p.setBrush(QBrush(QColor(ic.red(), ic.green(), ic.blue(), 75)))
            p.setPen(QPen(ic, 1.5))
            p.drawRoundedRect(QRectF(ix - 7.0, cy - 6.8, 6.4, 13.6), 3.2, 3.2)
            p.drawRoundedRect(QRectF(ix + 0.6, cy - 6.8, 6.4, 13.6), 3.2, 3.2)
        elif self._icon_kind == "history":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(ic, 1.75))
            p.drawEllipse(QPointF(ix, cy), 7.2, 7.2)
            p.drawLine(QLineF(ix, cy, ix, cy - 4.0))
            p.drawLine(QLineF(ix, cy, ix + 3.4, cy + 1.8))
        elif self._icon_kind == "gmail":
            p.setBrush(QBrush(QColor(ic.red(), ic.green(), ic.blue(), 45)))
            p.setPen(QPen(ic, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawRoundedRect(QRectF(ix - 7.8, cy - 5.4, 15.6, 10.8), 2.4, 2.4)
            p.drawLine(QLineF(ix - 7.2, cy - 4.6, ix, cy + 0.8))
            p.drawLine(QLineF(ix + 7.2, cy - 4.6, ix, cy + 0.8))
        elif self._icon_kind == "about":
            p.setBrush(QBrush(QColor(ic.red(), ic.green(), ic.blue(), 40)))
            p.setPen(QPen(ic, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawEllipse(QPointF(ix, cy), 7.2, 7.2)
            p.drawPoint(QPointF(ix, cy - 3.2))
            p.drawLine(QLineF(ix, cy - 0.5, ix, cy + 3.6))
        elif self._icon_kind == "perf":
            bars = [4.5, 9.5, 13.0, 7.5]
            for i, bh in enumerate(bars):
                p.setPen(QPen(ic, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                bx = ix - 5.5 + i * 3.7
                p.drawLine(QLineF(bx, cy + 6.5 - bh, bx, cy + 6.5))
        elif self._icon_kind == "key":
            p.setBrush(QBrush(QColor(ic.red(), ic.green(), ic.blue(), 38)))
            p.setPen(QPen(ic, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawEllipse(QPointF(ix - 3.2, cy), 3.6, 3.6)
            p.drawLine(QLineF(ix + 0.4, cy, ix + 7.2, cy))
            p.drawLine(QLineF(ix + 4.4, cy, ix + 4.4, cy + 3.0))
            p.drawLine(QLineF(ix + 7.0, cy, ix + 7.0, cy + 2.4))
        elif self._icon_kind == "diag":
            p.setBrush(QBrush(QColor(ic.red(), ic.green(), ic.blue(), 38)))
            p.setPen(QPen(ic, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawRoundedRect(QRectF(ix - 6.8, cy - 6.4, 13.6, 12.8), 2.5, 2.5)
            p.drawLine(QLineF(ix - 3.8, cy - 2.2, ix + 3.8, cy - 2.2))
            p.drawLine(QLineF(ix - 3.8, cy + 1.2, ix + 2.6, cy + 1.2))
            p.drawLine(QLineF(ix - 3.8, cy + 4.2, ix + 1.0, cy + 4.2))

        # Section title
        p.setPen(QPen(QColor(th["text"]), 1))
        p.setFont(_ui_font(10, bold=True))
        p.drawText(QRectF(36, 0, w - 62, h), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._title)

        # Right chevron (^ when open, v when collapsed)
        cx_arr = w - 16.0
        p.setPen(QPen(QColor(th["text_sub"]), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        if self._expanded:
            p.drawLine(QLineF(cx_arr - 4.5, cy + 2.0, cx_arr, cy - 2.5))
            p.drawLine(QLineF(cx_arr, cy - 2.5, cx_arr + 4.5, cy + 2.0))
        else:
            p.drawLine(QLineF(cx_arr - 4.5, cy - 2.0, cx_arr, cy + 2.5))
            p.drawLine(QLineF(cx_arr, cy + 2.5, cx_arr + 4.5, cy - 2.0))
        p.end()


# ── Activity Log Profile Icon (Phase 1.1 STRICT: You = plain 'YOU' text ONLY; NIMO = exact original central Kawaii character!) ──

_NIMO_ICON_PIXMAP_CACHE: Optional[QPixmap] = None


def _get_nimo_character_pixmap() -> Optional[QPixmap]:
    """Load and cache the EXACT original central 3D Kawaii character asset PNG (zero redrawing)."""
    global _NIMO_ICON_PIXMAP_CACHE
    if _NIMO_ICON_PIXMAP_CACHE is not None and not _NIMO_ICON_PIXMAP_CACHE.isNull():
        return _NIMO_ICON_PIXMAP_CACHE
    try:
        from core.kawaii_gl_renderer import ensure_nimo_profile_icon
        icon_path = ensure_nimo_profile_icon(size=160)
        if icon_path is not None and icon_path.exists():
            pm = QPixmap(str(icon_path))
            if not pm.isNull():
                _NIMO_ICON_PIXMAP_CACHE = pm
                return pm
    except Exception as e:
        print(f"[ActivityLog] Character icon load warning: {e}")
    return None


class _MsgAvatarBadge(QWidget):
    """Activity Log profile icon for NIMO & attachments ONLY (You rows display plain text 'YOU' with NO icon!)."""

    def __init__(self, role: str, theme: str = "dark", parent=None):
        super().__init__(parent)
        self._role = role
        self._theme = theme
        self.setFixedSize(28, 28)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])

        if self._role == "user":
            # Safety guard: User rows never render an image/avatar/icon; plain text 'YOU' only.
            p.setPen(QPen(QColor(th["user_name"]), 1))
            p.setFont(_ui_font(8, bold=True))
            p.drawText(QRectF(0.0, 0.0, 28.0, 28.0), Qt.AlignmentFlag.AlignCenter, "YOU")
        elif self._role == "file":
            r = QRectF(1.5, 1.5, 25.0, 25.0)
            g = QLinearGradient(r.left(), r.top(), r.right(), r.bottom())
            g.setColorAt(0.0, QColor("#0EA5E9"))
            g.setColorAt(1.0, QColor("#6366F1"))
            p.setBrush(QBrush(g))
            p.setPen(QPen(QColor(186, 230, 253, 150), 1.0))
            p.drawRoundedRect(r, 7.5, 7.5)
            p.setPen(QPen(QColor("#FFFFFF"), 1.6))
            p.drawRoundedRect(QRectF(9.0, 7.5, 10.0, 13.0), 2.0, 2.0)
        else:
            # STRICT PHASE 1.1: Exact original central pink Kawaii character image (NO Star icon!)
            pm = _get_nimo_character_pixmap()
            if pm is not None and not pm.isNull():
                scaled = pm.scaled(
                    26, 26,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                ox = (28.0 - scaled.width()) * 0.5
                oy = (28.0 - scaled.height()) * 0.5
                p.drawPixmap(QPointF(ox, oy), scaled)
            else:
                p.setPen(QPen(QColor(th["ai_name"]), 1))
                p.setFont(_ui_font(9, bold=True))
                p.drawText(QRectF(0.0, 0.0, 28.0, 28.0), Qt.AlignmentFlag.AlignCenter, "AI")
        p.end()


# ── Bottom Glassmorphism Chat Input Bar (Section 4 — IMAGE 2 Match!) ──────────

class GlassChatInputBar(QWidget):
    """Floating ChatGPT-inspired glassmorphism pill input bar with +, Message..., mic, wave, send."""

    send_requested = pyqtSignal(str)
    file_selected = pyqtSignal(str)
    file_cleared = pyqtSignal()
    mic_toggled = pyqtSignal()
    interrupt_requested = pyqtSignal()

    def __init__(self, theme: str = "dark", parent=None):
        super().__init__(parent)
        self._theme = theme
        self._focused = False
        self._hovered = False
        self._current_file: Optional[str] = None
        self.setAcceptDrops(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedHeight(96)  # 30px optional attachment chip row + 66px glass input bar

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        # Floating removable attachment chip (hidden until a file is attached!)
        chip_row = QHBoxLayout()
        chip_row.setContentsMargins(18, 0, 18, 0)
        self._chip_frame = QFrame()
        self._chip_frame.setVisible(False)
        self._chip_frame.setFixedHeight(26)
        chip_l = QHBoxLayout(self._chip_frame)
        chip_l.setContentsMargins(10, 2, 6, 2)
        chip_l.setSpacing(6)
        self._chip_lbl = QLabel("")
        self._chip_lbl.setFont(_ui_font(8, bold=True))
        chip_l.addWidget(self._chip_lbl)
        self._chip_x = QPushButton("✕")
        self._chip_x.setFixedSize(18, 18)
        self._chip_x.setCursor(Qt.CursorShape.PointingHandCursor)
        self._chip_x.clicked.connect(self.clear_attachment)
        chip_l.addWidget(self._chip_x)
        chip_row.addWidget(self._chip_frame)
        chip_row.addStretch()
        root.addLayout(chip_row)

        # Main glass pill container
        self._pill = QWidget(self)
        self._pill.setFixedHeight(64)
        self._pill.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        bar = QHBoxLayout(self._pill)
        bar.setContentsMargins(12, 8, 11, 8)
        bar.setSpacing(10)

        # 1. Left (+) Attachment Button
        self.attach_btn = _GlassIconButton("plus", size=40, theme=theme, parent=self._pill)
        self.attach_btn.setToolTip("Attach file (PDF, image, document, code, audio, video)")
        self.attach_btn.clicked.connect(self._browse_file)
        bar.addWidget(self.attach_btn)

        self._sep1 = self._make_vsep()
        bar.addWidget(self._sep1)

        # 2. Message Input Field ("Type your message..." — exact IMAGE 2 text)
        self.input_edit = QLineEdit(self._pill)
        self.input_edit.setPlaceholderText("Type your message...")
        self.input_edit.setFont(_ui_font(11))
        self.input_edit.setFrame(False)
        self.input_edit.returnPressed.connect(self._emit_send)
        self.input_edit.installEventFilter(self)
        bar.addWidget(self.input_edit, stretch=1)

        self._sep2 = self._make_vsep()
        bar.addWidget(self._sep2)

        # 3. Microphone Toggle Button
        self.mic_btn = _GlassIconButton("mic", size=38, theme=theme, parent=self._pill)
        self.mic_btn.setToolTip("Toggle microphone [F4]")
        self.mic_btn.clicked.connect(self.mic_toggled.emit)
        bar.addWidget(self.mic_btn)

        self._sep3 = self._make_vsep()
        bar.addWidget(self._sep3)

        # 4. Interrupt NIMO & Continue Talking Button (IMAGE 2 5-bar waveform right of mic!)
        self.wave_btn = _GlassIconButton("wave", size=38, theme=theme, parent=self._pill)
        self.wave_btn.setToolTip("Interrupt NIMO & continue talking [Esc]")
        self.wave_btn.clicked.connect(self.interrupt_requested.emit)
        bar.addWidget(self.wave_btn)

        # 5. Far-right Glowing Circular Send Button
        self.send_btn = _GlassIconButton("send", size=44, theme=theme, parent=self._pill)
        self.send_btn.setToolTip("Send message [Enter]")
        self.send_btn.clicked.connect(self._emit_send)
        bar.addWidget(self.send_btn)

        root.addWidget(self._pill)
        self._apply_theme_styles()

    def _make_vsep(self) -> QFrame:
        s = QFrame(self._pill)
        s.setFixedSize(1, 26)
        return s

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        for b in (self.attach_btn, self.mic_btn, self.wave_btn, self.send_btn):
            b.set_theme(theme)
        self._apply_theme_styles()
        self.update()

    def _apply_theme_styles(self) -> None:
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        self.input_edit.setStyleSheet(f"""
            QLineEdit {{
                background: transparent;
                color: {th['text']};
                border: none;
                padding: 4px 6px;
                selection-background-color: #7C3AED;
                selection-color: #FFFFFF;
            }}
        """)
        pal = self.input_edit.palette()
        pal.setColor(pal.ColorRole.PlaceholderText, QColor(th["placeholder"]))
        self.input_edit.setPalette(pal)

        sep_css = f"background: {'rgba(15,23,42,0.16)' if th['is_light']=='1' else 'rgba(255,255,255,0.16)'}; border: none;"
        for s in (self._sep1, self._sep2, self._sep3):
            s.setStyleSheet(sep_css)

        self._chip_frame.setStyleSheet(f"""
            QFrame {{
                background: {'rgba(244,247,255,225)' if th['is_light']=='1' else 'rgba(16,22,56,215)'};
                border: 1px solid {th['border_l']};
                border-radius: 13px;
            }}
        """)
        self._chip_lbl.setStyleSheet(f"color: {th['text']}; background: transparent; border: none;")
        self._chip_x.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {th['text_dim']}; border: none; font-weight: bold; }}
            QPushButton:hover {{ color: #FB7185; }}
        """)

    def set_muted_state(self, muted: bool) -> None:
        self.mic_btn.set_muted(muted)

    def set_speaking_state(self, speaking: bool) -> None:
        self.wave_btn.set_active(bool(speaking))

    def flash_interrupt(self) -> None:
        self.wave_btn.flash_interrupt()

    def set_wave_state(self, phase: float, amp: float) -> None:
        self.wave_btn.set_wave_state(phase, amp)

    def set_attachment(self, path: str, display_text: str) -> None:
        self._current_file = path
        self._chip_lbl.setText(display_text)
        self._chip_frame.setVisible(True)

    def clear_attachment(self) -> None:
        self._current_file = None
        self._chip_frame.setVisible(False)
        self._chip_lbl.setText("")
        self.file_cleared.emit()

    def _emit_send(self) -> None:
        txt = self.input_edit.text().strip()
        if not txt:
            return
        self.input_edit.clear()
        self.send_requested.emit(txt)

    def _browse_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Attach a file for NIMO",
            str(Path.home()),
            "All Files (*.*);;"
            "Images (*.jpg *.jpeg *.png *.gif *.webp *.bmp *.svg);;"
            "Documents (*.pdf *.docx *.txt *.md *.pptx);;"
            "Data (*.csv *.xlsx *.json *.xml);;"
            "Code (*.py *.js *.ts *.html *.css *.java *.cpp *.go);;"
            "Audio (*.mp3 *.wav *.ogg *.m4a *.aac *.flac);;"
            "Video (*.mp4 *.avi *.mov *.mkv *.wmv *.webm);;"
            "Archives (*.zip *.rar *.tar *.gz *.7z)",
        )
        if path and Path(path).is_file():
            self.file_selected.emit(path)

    def dragEnterEvent(self, e: QDragEnterEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._hovered = True
            self.update()

    def dragLeaveEvent(self, e):
        self._hovered = False
        self.update()

    def dropEvent(self, e: QDropEvent):
        self._hovered = False
        self.update()
        urls = e.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if path and Path(path).is_file():
                self.file_selected.emit(path)

    def eventFilter(self, obj, ev):
        if obj is self.input_edit:
            if ev.type() == ev.Type.FocusIn:
                self._focused = True
                self.update()
            elif ev.type() == ev.Type.FocusOut:
                self._focused = False
                self.update()
        return super().eventFilter(obj, ev)

    def enterEvent(self, e):
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        pr = QRectF(self._pill.geometry())
        boost = 0.85 if self._focused else (0.45 if self._hovered else 0.0)
        paint_glass_surface(p, pr, radius=30.0, theme_name=self._theme, is_pill=True, glow_boost=boost)
        p.end()


# ── Top-Left Settings & Top-Right Activity Log Matching Collapsed Pills ──────

class SettingsCollapsedTab(QPushButton):
    """Compact glass pill on the top-left with gear icon + 'Settings' text,
    styled & aligned identically to ActivityLogCollapsedTab and IMAGE 2's header."""

    def __init__(self, theme: str = "dark", parent=None):
        super().__init__(parent)
        self._theme = theme
        self._hovered = False
        self._active = False
        self._font = _ui_font(11, bold=True)
        txt_w = QFontMetrics(self._font).horizontalAdvance("Settings")
        self.setFixedSize(max(132, txt_w + 62), 42)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setToolTip("Open Settings")
        self.setFlat(True)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self.update()

    def enterEvent(self, e):
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        rect = QRectF(0, 0, self.width(), self.height())
        paint_glass_surface(
            p,
            rect,
            radius=18.0,
            theme_name=self._theme,
            glow_boost=0.6 if (self._hovered or self._active) else 0.16,
        )
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # Crisp gear icon matching IMAGE 2's Settings header
        _GlassIconButton._draw_gear(p, 24.0, self.height() * 0.5, 7.6, QColor(th["text"]))
        # Title matching IMAGE 2 typography identically to Activity Log
        p.setPen(QPen(QColor(th["text"]), 1))
        p.setFont(self._font)
        p.drawText(
            QRectF(42, 0, self.width() - 52, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            "Settings",
        )
        p.end()


class ActivityLogCollapsedTab(QPushButton):
    """Compact translucent right-edge pill visible when the Activity Log is minimized,
    styled & aligned identically to SettingsCollapsedTab and IMAGE 2's header."""

    def __init__(self, theme: str = "dark", parent=None):
        super().__init__(parent)
        self._theme = theme
        self._hovered = False
        self._font = _ui_font(11, bold=True)
        txt_w = QFontMetrics(self._font).horizontalAdvance("Activity Log")
        self.setFixedSize(max(158, txt_w + 62), 42)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setToolTip("Expand Activity Log")
        self.setFlat(True)

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.update()

    def enterEvent(self, e):
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        rect = QRectF(0, 0, self.width(), self.height())
        paint_glass_surface(p, rect, radius=18.0, theme_name=self._theme, glow_boost=0.6 if self._hovered else 0.16)
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # Magenta clock icon matching IMAGE 2's Activity Log header
        ic = QColor("#D946EF" if th["is_light"] == "1" else "#E879F9")
        ix, iy = 24.0, self.height() * 0.5
        p.setBrush(QBrush(QColor(ic.red(), ic.green(), ic.blue(), 42)))
        p.setPen(QPen(ic, 1.75))
        p.drawEllipse(QPointF(ix, iy), 7.6, 7.6)
        p.drawLine(QLineF(ix, iy, ix, iy - 4.0))
        p.drawLine(QLineF(ix, iy, ix + 3.4, iy + 1.8))
        # Title matching IMAGE 2 typography identically to Settings
        p.setPen(QPen(QColor(th["text"]), 1))
        p.setFont(self._font)
        p.drawText(
            QRectF(42, 0, self.width() - 52, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            "Activity Log",
        )
        p.end()


class _MessageRowWidget(QWidget):
    """Single real conversation turn inside Activity Log.
    - User ('user')       : ONLY plain text 'YOU' (NO icon, NO image, NO avatar, NO logo) + message beside it.
    - NIMO ('assistant'): Original central pink Kawaii character image + 'NIMO' + message.
    """

    def __init__(self, role: str, sender: str, text: str, timestamp: str, theme: str = "dark", parent=None):
        super().__init__(parent)
        self._role = role
        self._theme = theme
        self._badge: Optional[_MsgAvatarBadge] = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 6, 4, 6)
        lay.setSpacing(10)
        lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        if role == "status":
            lay.setContentsMargins(6, 3, 6, 3)
            lay.setSpacing(6)
            self._name_lbl = QLabel("•")
            self._name_lbl.setFont(_ui_font(9, bold=True))
            self._name_lbl.setFixedWidth(12)
            self._name_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignTop)
            lay.addWidget(self._name_lbl, 0, Qt.AlignmentFlag.AlignTop)

            self._body_lbl = QLabel(text)
            self._body_lbl.setFont(_ui_font(8))
            self._body_lbl.setWordWrap(True)
            self._body_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self._body_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(self._body_lbl, stretch=1)

            self._ts_lbl = QLabel(timestamp)
            self._ts_lbl.setFont(_ui_font(7))
            self._ts_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            self._ts_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            lay.addWidget(self._ts_lbl, 0, Qt.AlignmentFlag.AlignTop)
        elif role == "user":
            # STRICT PHASE 1.1: Plain text 'YOU' ONLY — zero icon, image, avatar, logo, or box!
            self._name_lbl = QLabel("YOU")
            self._name_lbl.setFont(_ui_font(9, bold=True))
            self._name_lbl.setFixedWidth(32)
            self._name_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            self._name_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            lay.addWidget(self._name_lbl, 0, Qt.AlignmentFlag.AlignTop)

            content = QVBoxLayout()
            content.setContentsMargins(0, 0, 0, 0)
            content.setSpacing(2)

            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 0, 0)
            top_row.setSpacing(6)
            self._body_lbl = QLabel(text)
            self._body_lbl.setFont(_ui_font(9))
            self._body_lbl.setWordWrap(True)
            self._body_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self._body_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            top_row.addWidget(self._body_lbl, stretch=1)

            self._ts_lbl = QLabel(timestamp)
            self._ts_lbl.setFont(_ui_font(8))
            self._ts_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            self._ts_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            top_row.addWidget(self._ts_lbl, 0, Qt.AlignmentFlag.AlignTop)

            content.addLayout(top_row)
            lay.addLayout(content, stretch=1)
        else:
            # NIMO = exact original pink Kawaii character image (no Star icon!)
            self._badge = _MsgAvatarBadge(role, theme=theme, parent=self)
            lay.addWidget(self._badge, 0, Qt.AlignmentFlag.AlignTop)

            content = QVBoxLayout()
            content.setContentsMargins(0, 0, 0, 0)
            content.setSpacing(2)

            hdr = QHBoxLayout()
            hdr.setContentsMargins(0, 0, 0, 0)
            hdr.setSpacing(6)
            self._name_lbl = QLabel(sender)
            self._name_lbl.setFont(_ui_font(9, bold=True))
            self._name_lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            hdr.addWidget(self._name_lbl)
            hdr.addStretch()
            self._ts_lbl = QLabel(timestamp)
            self._ts_lbl.setFont(_ui_font(8))
            self._ts_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            hdr.addWidget(self._ts_lbl)
            content.addLayout(hdr)

            self._body_lbl = QLabel(text)
            self._body_lbl.setFont(_ui_font(9))
            self._body_lbl.setWordWrap(True)
            self._body_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self._body_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            content.addWidget(self._body_lbl)

            lay.addLayout(content, stretch=1)

        self.set_theme(theme)

    def set_text(self, text: str) -> bool:
        prev = self._body_lbl.text()
        if prev == text:
            return False
        prev_min = self._body_lbl.minimumHeight()
        if len(text) < len(prev):
            self._body_lbl.setMinimumHeight(0)
            prev_min = 0
        self._body_lbl.setText(text)
        w = self._body_lbl.width()
        height_changed = False
        if w > 40 and self._body_lbl.hasHeightForWidth():
            needed_h = self._body_lbl.heightForWidth(w)
            if needed_h > 0 and needed_h != prev_min:
                self._body_lbl.setMinimumHeight(needed_h)
                self._body_lbl.updateGeometry()
                self.updateGeometry()
                height_changed = True
        self._body_lbl.update()
        return height_changed

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        w = self._body_lbl.width()
        if w > 40 and self._body_lbl.hasHeightForWidth():
            needed_h = self._body_lbl.heightForWidth(w)
            self._body_lbl.setMinimumHeight(max(0, needed_h))

    def get_text(self) -> str:
        return self._body_lbl.text()

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        if self._badge is not None:
            self._badge.set_theme(theme)
        th = GLASS_THEMES.get(theme, GLASS_THEMES["dark"])
        if self._role == "status":
            self._name_lbl.setStyleSheet(f"color: {th['accent_cyan']}; background: transparent;")
            self._ts_lbl.setStyleSheet(f"color: {th['text_dim']}; background: transparent;")
            self._body_lbl.setStyleSheet(f"color: {th['text_sub']}; background: transparent;")
            return
        name_c = th["user_name"] if self._role == "user" else (th["accent_cyan"] if self._role == "assistant" else th["accent_violet"])
        self._name_lbl.setStyleSheet(f"color: {name_c}; background: transparent;")
        self._ts_lbl.setStyleSheet(f"color: {th['text_dim']}; background: transparent;")
        self._body_lbl.setStyleSheet(f"color: {th['text']}; background: transparent;")


class GlassActivityLogPanel(QWidget):
    """Right-side glassmorphism Activity Log panel connected to persistent conversation history."""

    minimize_requested = pyqtSignal()
    history_changed = pyqtSignal(int)
    _log_sig = pyqtSignal(str)
    _live_sig = pyqtSignal(str, str, bool)

    def __init__(self, assistant_name: str = "NIMO", theme: str = "dark", parent=None):
        super().__init__(parent)
        self._assistant_name = (assistant_name or "NIMO").strip()
        self._ai_name_lc = self._assistant_name.lower()
        self._theme = theme
        self._rows: list[_MessageRowWidget] = []
        self._live_rows: dict[str, _MessageRowWidget] = {}
        self._max_rows = 160
        self._user_scrolled_up = False
        self._auto_scrolling = False
        self._last_scroll_max = 0
        self._unread_new = 0
        self._last_status_text = ""
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 14, 14)
        root.setSpacing(8)

        # Header row: Clock icon + "Activity Log" + minimize (—) button (aligned 1:1 with Settings!)
        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 0, 2)
        hdr.setSpacing(10)

        self._hdr_icon = QWidget(self)
        self._hdr_icon.setFixedSize(22, 22)
        self._hdr_icon.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._hdr_icon.setAutoFillBackground(False)
        self._hdr_icon.paintEvent = self._paint_clock_icon
        hdr.addWidget(self._hdr_icon)

        self._title_lbl = QLabel("Activity Log")
        self._title_lbl.setFont(_ui_font(11, bold=True))
        hdr.addWidget(self._title_lbl)
        hdr.addStretch()

        self.min_btn = _GlassIconButton("minimize", size=28, theme=theme, parent=self)
        self.min_btn.setToolTip("Minimize Activity Log")
        self.min_btn.clicked.connect(self.minimize_requested.emit)
        hdr.addWidget(self.min_btn)
        root.addLayout(hdr)

        self._sep = QFrame()
        self._sep.setFixedHeight(1)
        root.addWidget(self._sep)

        # Scrollable real conversation messages area
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._scroll.viewport().setAutoFillBackground(False)
        self._scroll.viewport().setStyleSheet("background: transparent;")

        self._list_host = QWidget()
        self._list_host.setAutoFillBackground(False)
        self._list_host.setStyleSheet("background: transparent;")
        self._list_lay = QVBoxLayout(self._list_host)
        self._list_lay.setContentsMargins(2, 4, 4, 4)
        self._list_lay.setSpacing(4)

        self._empty_lbl = QLabel("Conversation history will appear here.")
        self._empty_lbl.setFont(_ui_font(9))
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_lbl.setWordWrap(True)
        self._list_lay.addWidget(self._empty_lbl)
        self._list_lay.addStretch()

        self._scroll.setWidget(self._list_host)
        root.addWidget(self._scroll, stretch=1)

        self._jump_latest_btn = QPushButton("↓ Latest messages", self)
        self._jump_latest_btn.setFixedHeight(26)
        self._jump_latest_btn.setFont(_ui_font(8, bold=True))
        self._jump_latest_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._jump_latest_btn.setVisible(False)
        self._jump_latest_btn.clicked.connect(self._jump_to_latest)
        root.addWidget(self._jump_latest_btn)

        sb = self._scroll.verticalScrollBar()
        if sb is not None:
            sb.valueChanged.connect(self._on_scroll_changed)
            sb.rangeChanged.connect(self._on_scroll_range_changed)

        self._log_sig.connect(self._on_log_text)
        self._live_sig.connect(self._on_live_message)
        self._apply_theme_styles()
        self.reload_persisted_history()

    def _paint_clock_icon(self, _):
        p = QPainter(self._hdr_icon)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        ic = QColor("#D946EF" if th["is_light"] == "1" else "#E879F9")
        cx, cy = 11.0, 11.0
        p.setBrush(QBrush(QColor(ic.red(), ic.green(), ic.blue(), 42)))
        p.setPen(QPen(ic, 1.75))
        p.drawEllipse(QPointF(cx, cy), 8.2, 8.2)
        p.drawLine(QLineF(cx, cy, cx, cy - 4.4))
        p.drawLine(QLineF(cx, cy, cx + 3.6, cy + 2.0))
        p.end()

    def set_assistant_name(self, name: str) -> None:
        self._assistant_name = (name or "NIMO").strip()
        self._ai_name_lc = self._assistant_name.lower()

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.min_btn.set_theme(theme)
        for row in self._rows:
            row.set_theme(theme)
        self._apply_theme_styles()
        self.update()

    def _apply_theme_styles(self) -> None:
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        self._title_lbl.setStyleSheet(f"color: {th['text']}; background: transparent;")
        self._empty_lbl.setStyleSheet(f"color: {th['text_dim']}; background: transparent; padding: 24px 10px;")
        sep_col = "rgba(15,23,42,0.12)" if th["is_light"] == "1" else "rgba(255,255,255,0.12)"
        self._sep.setStyleSheet(f"background: {sep_col}; border: none;")
        self._scroll.setStyleSheet(f"""
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{
                background: transparent; width: 4px; border: none;
            }}
            QScrollBar::handle:vertical {{
                background: qlineargradient(y1:0, y2:1, stop:0 {th['border_l']}, stop:1 {th['border_r']});
                border-radius: 2px; min-height: 24px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        """)
        if hasattr(self, "_jump_latest_btn"):
            bg_j = "rgba(124,58,237,0.88)" if th["is_light"] == "1" else "rgba(99,102,241,0.85)"
            self._jump_latest_btn.setStyleSheet(f"""
                QPushButton {{
                    background: {bg_j};
                    color: #FFFFFF;
                    border: 1px solid {th['border_l']};
                    border-radius: 13px;
                    padding: 2px 12px;
                }}
                QPushButton:hover {{ background: #7C3AED; }}
            """)

    @staticmethod
    def _is_raw_internal_log(text: str) -> bool:
        """Hide raw TASK/MCP/JSON/error telemetry from Activity Log while keeping all conversations."""
        s = (text or "").strip()
        if not s:
            return True
        sl = s.lower()
        if (
            sl.startswith("task [")
            or sl.startswith("sys:")
            or sl.startswith("mcp_srv_")
            or sl.startswith("traceback (most recent call last)")
            or sl.startswith("error:")
            or sl.startswith("exception:")
            or "[verification_status:" in sl
            or ("[mcp]" in sl)
            or ("(task-" in sl and ("/act_" in sl or "): {" in sl or "]" in sl))
            or (s.startswith("{") and any(k in sl for k in ('"ok":', '"server_id":', '"error":', '"candidate":')))
        ):
            return True
        return False

    def reload_persisted_history(self) -> None:
        """Load actual persisted messages from memory/conversation_history.json."""
        self._clear_ui_rows()
        try:
            from memory.conversation_history import load_history
            items = load_history(limit=self._max_rows)
            for item in items:
                txt = str(item.get("text", ""))
                if self._is_raw_internal_log(txt):
                    continue
                self._insert_row(
                    role=str(item.get("role", "user")),
                    sender=str(item.get("sender", "You")),
                    text=txt,
                    timestamp=str(item.get("timestamp", "")),
                )
        except Exception as e:
            print(f"[ActivityLog] History load warning: {e}")
        self._scroll_to_bottom()
        self.history_changed.emit(len(self._rows))

    def clear_all_history(self) -> None:
        try:
            from memory.conversation_history import clear_history
            clear_history()
        except Exception:
            pass
        self._clear_ui_rows()
        self.history_changed.emit(0)

    def _clear_ui_rows(self) -> None:
        self._live_rows.clear()
        for r in self._rows:
            r.hide()
            self._list_lay.removeWidget(r)
            r.deleteLater()
        self._rows.clear()
        self._empty_lbl.setVisible(True)
        self._unread_new = 0
        self._user_scrolled_up = False
        if hasattr(self, "_jump_latest_btn"):
            self._jump_latest_btn.setVisible(False)

    def _on_scroll_changed(self, value: int) -> None:
        if self._auto_scrolling:
            return
        sb = self._scroll.verticalScrollBar()
        if sb is None:
            return
        cur_max = sb.maximum()
        # Only treat as user scrolling up if the range itself didn't just expand under us!
        if cur_max > self._last_scroll_max and not self._user_scrolled_up:
            self._last_scroll_max = cur_max
            return
        self._last_scroll_max = cur_max
        at_bottom = (cur_max - value) <= 24
        self._user_scrolled_up = not at_bottom
        if at_bottom:
            self._unread_new = 0
            self._jump_latest_btn.setVisible(False)

    def _on_scroll_range_changed(self, _min_val: int, max_val: int) -> None:
        self._last_scroll_max = max_val
        if self._user_scrolled_up:
            return
        sb = self._scroll.verticalScrollBar()
        if sb is None:
            return
        self._auto_scrolling = True
        try:
            sb.setValue(max_val)
        finally:
            self._auto_scrolling = False

    def _jump_to_latest(self) -> None:
        self._user_scrolled_up = False
        self._unread_new = 0
        self._jump_latest_btn.setVisible(False)
        self._scroll_to_bottom(force=True)

    def update_live_message(self, role: str, text: str, final: bool = False) -> None:
        """Thread-safe real-time progressive Activity Log streaming for 'user' or 'assistant'."""
        self._live_sig.emit(str(role or "assistant"), str(text or ""), bool(final))

    def _on_live_message(self, role: str, text: str, final: bool) -> None:
        clean = (text or "").strip()
        r = "user" if role == "user" else "assistant"
        sender = "YOU" if r == "user" else self._assistant_name
        if clean and r == "assistant" and self._is_raw_internal_log(clean):
            return

        if not clean:
            if final and r in self._live_rows:
                row = self._live_rows.pop(r)
                if not row.get_text().strip():
                    row.hide()
                    self._list_lay.removeWidget(row)
                    if row in self._rows:
                        self._rows.remove(row)
                    row.deleteLater()
            return

        dt = datetime.now()
        hr = dt.hour % 12 or 12
        ts_str = f"{hr}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"

        live_row = self._live_rows.get(r)
        needs_layout = False
        if live_row is not None and live_row in self._rows:
            needs_layout = bool(live_row.set_text(clean))
        else:
            live_row = self._insert_row(r, sender, clean, ts_str)
            self._live_rows[r] = live_row
            needs_layout = True
        if needs_layout:
            self._list_lay.activate()
        self._scroll.viewport().update()

        if final:
            self._live_rows.pop(r, None)
            try:
                from memory.conversation_history import append_message
                append_message(r, sender, clean)
            except Exception:
                pass
            self.history_changed.emit(len(self._rows))

        if self._user_scrolled_up:
            if final:
                self._unread_new += 1
                self._jump_latest_btn.setText(f"↓ {self._unread_new} new message{'s' if self._unread_new != 1 else ''}")
                self._jump_latest_btn.setVisible(True)
        elif needs_layout or final:
            self._scroll_to_bottom()

    def append_log(self, text: str) -> None:
        self._log_sig.emit(str(text))

    def _on_log_text(self, raw_text: str) -> None:
        s = (raw_text or "").strip()
        if not s:
            return
        sl = s.lower()
        ai_pfx = f"{self._ai_name_lc}:"

        role: Optional[str] = None
        sender = "YOU"
        body = s

        if sl.startswith("status:"):
            body = s.split(":", 1)[1].strip()
            if not body or body == self._last_status_text:
                return
            self._last_status_text = body
            try:
                from core.subprocess_utils import record_diagnostic
                record_diagnostic("status", body, level="INFO")
            except Exception:
                pass
            dt = datetime.now()
            hr = dt.hour % 12 or 12
            ts_str = f"{hr}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"
            self._insert_row("status", "STATUS", body, ts_str)
            if self._user_scrolled_up:
                self._unread_new += 1
                self._jump_latest_btn.setText(f"↓ {self._unread_new} new message{'s' if self._unread_new != 1 else ''}")
                self._jump_latest_btn.setVisible(True)
            else:
                self._scroll_to_bottom()
            self.history_changed.emit(len(self._rows))
            return
        elif sl.startswith("err:"):
            try:
                from core.subprocess_utils import record_diagnostic
                record_diagnostic("error", s.split(":", 1)[1].strip(), level="ERROR")
            except Exception:
                pass
            return
        elif sl.startswith("sys:"):
            try:
                from core.subprocess_utils import record_diagnostic
                record_diagnostic("system", s.split(":", 1)[1].strip(), level="INFO")
            except Exception:
                pass
            return
        elif sl.startswith("🎤 you:"):
            role, sender, body = "user", "YOU", s.split(":", 1)[1].strip()
        elif sl.startswith("you:"):
            role, sender, body = "user", "YOU", s.split(":", 1)[1].strip()
        elif sl.startswith(ai_pfx):
            role, sender, body = "assistant", self._assistant_name, s.split(":", 1)[1].strip()
        elif sl.startswith("nimo:") or sl.startswith("jarvis:"):
            role, sender, body = "assistant", self._assistant_name, s.split(":", 1)[1].strip()
        elif sl.startswith("file:"):
            role, sender, body = "file", "Attachment", s.split(":", 1)[1].strip()
        else:
            # Show ONLY user, AI conversation messages, and curated STATUS events!
            return

        if not body or self._is_raw_internal_log(body):
            return

        if role in self._live_rows and self._live_rows[role] in self._rows:
            self._on_live_message(role, body, final=True)
            return

        ts_str = ""
        try:
            from memory.conversation_history import append_message
            entry = append_message(role, sender, body)
            if entry is None:
                return
            ts_str = entry.get("timestamp", "")
        except Exception:
            dt = datetime.now()
            hr = dt.hour % 12 or 12
            ts_str = f"{hr}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"

        self._insert_row(role, sender, body, ts_str)
        if self._user_scrolled_up:
            self._unread_new += 1
            self._jump_latest_btn.setText(f"↓ {self._unread_new} new message{'s' if self._unread_new != 1 else ''}")
            self._jump_latest_btn.setVisible(True)
        else:
            self._scroll_to_bottom()
        self.history_changed.emit(len(self._rows))

    def _insert_row(self, role: str, sender: str, text: str, timestamp: str) -> _MessageRowWidget:
        self._empty_lbl.setVisible(False)
        row = _MessageRowWidget(role, sender, text, timestamp, theme=self._theme, parent=self._list_host)
        idx = max(0, self._list_lay.count() - 1)
        self._list_lay.insertWidget(idx, row)
        self._rows.append(row)
        while len(self._rows) > self._max_rows:
            old = self._rows.pop(0)
            for k, v in list(self._live_rows.items()):
                if v is old:
                    self._live_rows.pop(k, None)
            old.hide()
            self._list_lay.removeWidget(old)
            old.deleteLater()
        return row

    def _scroll_to_bottom(self, force: bool = False) -> None:
        if self._user_scrolled_up and not force:
            return

        def _do():
            sb = self._scroll.verticalScrollBar()
            if sb is not None and (force or not self._user_scrolled_up):
                self._auto_scrolling = True
                try:
                    self._last_scroll_max = sb.maximum()
                    sb.setValue(sb.maximum())
                finally:
                    self._auto_scrolling = False

        _do()
        QTimer.singleShot(15, _do)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        paint_glass_surface(p, QRectF(0, 0, self.width(), self.height()), radius=18.0, theme_name=self._theme)
        p.end()


# ── Left-Side Slide-Out Settings Panel (Exact IMAGE 2 — ONLY 3 Sections!) ────

class GlassSettingsDrawer(QWidget):
    """Minimalist left-side slide-out Settings panel containing ONLY IMAGE 2's 3 sections:
    A. Voice Synthesis  |  B. Appearance  |  C. Memory
    Starts CLOSED; opens smoothly from top-left '⚙ Settings' pill button.
    All 3 sections start collapsed showing clean headers and expand on click.
    """

    close_requested = pyqtSignal()
    theme_changed = pyqtSignal(str)
    voice_changed = pyqtSignal(str)
    gmail_log_event = pyqtSignal(str)
    _voice_status_sig = pyqtSignal(str, bool)
    _gmail_state_sig = pyqtSignal(dict)
    _api_state_sig = pyqtSignal(dict)
    _diag_sig = pyqtSignal(dict)

    def _safe_emit_attr(self, sig_attr: str, *args) -> None:
        try:
            sig = getattr(self, sig_attr, None)
            if sig is not None:
                sig.emit(*args)
        except RuntimeError:
            pass

    def __init__(self, theme: str = "dark", parent=None):
        super().__init__(parent)
        self._theme = theme
        self._sections: dict[str, tuple[_AccordionHeader, QWidget]] = {}
        self._memory_rows_box: Optional[QVBoxLayout] = None
        self._memory_list_container: Optional[QWidget] = None
        self._gmail_busy: bool = False
        self._api_busy: bool = False
        try:
            from memory.config_manager import is_existing_configured_user
            self._conn_state: str = "ONLINE" if is_existing_configured_user() else "OFFLINE"
        except Exception:
            self._conn_state = "OFFLINE"
        self.on_activate_nimo = None
        self.on_deactivate_nimo = None
        self._voice_status_sig.connect(self._set_voice_status)
        self._gmail_state_sig.connect(self._apply_gmail_ui_state)
        self._api_state_sig.connect(self._apply_api_action_result)
        self._diag_sig.connect(self._on_diag_entry)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 14, 14)
        root.setSpacing(8)

        # Header: gear icon + "Settings" + X close button (aligned 1:1 with Activity Log!)
        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 0, 2)
        hdr.setSpacing(10)
        self._gear_ico = QWidget(self)
        self._gear_ico.setFixedSize(22, 22)
        self._gear_ico.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._gear_ico.setAutoFillBackground(False)
        self._gear_ico.paintEvent = self._paint_header_gear
        hdr.addWidget(self._gear_ico)

        self._title_lbl = QLabel("Settings")
        self._title_lbl.setFont(_ui_font(11, bold=True))
        hdr.addWidget(self._title_lbl)
        hdr.addStretch()

        self.close_btn = _GlassIconButton("close", size=28, theme=theme, parent=self)
        self.close_btn.setToolTip("Close Settings")
        self.close_btn.clicked.connect(self.close_requested.emit)
        hdr.addWidget(self.close_btn)
        root.addLayout(hdr)

        self._hdr_sep = QFrame()
        self._hdr_sep.setFixedHeight(1)
        root.addWidget(self._hdr_sep)

        # Scrollable body hosting IMAGE 2's 3 clean collapsible accordion sections
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._scroll.viewport().setAutoFillBackground(False)
        self._scroll.viewport().setStyleSheet("background: transparent;")

        body_host = QWidget()
        body_host.setAutoFillBackground(False)
        body_host.setStyleSheet("background: transparent;")
        self._body = QVBoxLayout(body_host)
        self._body.setContentsMargins(0, 2, 2, 4)
        self._body.setSpacing(6)

        self._build_voice_section()
        self._build_appearance_section()
        self._build_memory_section()
        self._build_gmail_section()
        self._build_performance_section()
        self._build_gemini_api_section()
        self._build_diagnostics_section()
        self._build_about_section()
        self._body.addStretch()

        self._scroll.setWidget(body_host)
        root.addWidget(self._scroll, stretch=1)

        # All 3 sections start collapsed so main options show cleanly first!
        self._collapse_all()
        self._apply_theme_styles()

    def _paint_header_gear(self, _):
        p = QPainter(self._gear_ico)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        _GlassIconButton._draw_gear(p, 11.0, 11.0, 8.2, QColor(th["text"]))
        p.end()

    def _add_accordion(self, key: str, title: str, icon_kind: str, accent: str, content: QWidget) -> None:
        hdr = _AccordionHeader(title, icon_kind, accent, theme=self._theme, parent=self)
        hdr.clicked.connect(lambda _=False, k=key: self.toggle_section(k))
        self._body.addWidget(hdr)
        content.setVisible(False)
        self._body.addWidget(content)
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setObjectName("sec_sep")
        self._body.addWidget(sep)
        self._sections[key] = (hdr, content)

    def toggle_section(self, key: str) -> None:
        if key not in self._sections:
            return
        hdr, content = self._sections[key]
        want_open = not content.isVisible()
        # Keep interface clean: expand clicked section (refresh live data on open)
        content.setVisible(want_open)
        hdr.set_expanded(want_open)
        if want_open and key == "memory":
            self.refresh_memory_entries()
        elif want_open and key == "gmail":
            self.refresh_gmail_status_async()
        elif want_open and key == "performance":
            self.refresh_performance_stats()
        elif want_open and key == "gemini_api":
            self.refresh_api_status()
        elif want_open and key == "diagnostics":
            self.refresh_diagnostics_view()

    def _collapse_all(self) -> None:
        for hdr, content in self._sections.values():
            content.setVisible(False)
            hdr.set_expanded(False)

    # ── A. Voice Synthesis (All 30 Verified Gemini Live Voices + Separate Preview & Apply!) ──
    def _build_voice_section(self) -> None:
        from memory.config_manager import get_gemini_live_voices_by_gender, get_voice, get_voice_gender

        box = QWidget()
        box.setAutoFillBackground(False)
        box.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 4, 6, 10)
        lay.setSpacing(8)

        cur_voice = get_voice()
        cur_female = (get_voice_gender(cur_voice) == "female")
        n_male = len(get_gemini_live_voices_by_gender("male"))
        n_female = len(get_gemini_live_voices_by_gender("female"))

        self._rb_male = _NeonRadioButton(f"Male Voice ({n_male})", checked=not cur_female, theme=self._theme)
        self._rb_female = _NeonRadioButton(f"Female Voice ({n_female})", checked=cur_female, theme=self._theme)
        self._rb_male.clicked.connect(lambda: self._on_gender_selected("male"))
        self._rb_female.clicked.connect(lambda: self._on_gender_selected("female"))
        lay.addWidget(self._rb_male)
        lay.addWidget(self._rb_female)

        class _ChevronComboBox(QComboBox):
            """QComboBox with a crisp vector downward chevron matching IMAGE 2."""
            def paintEvent(self_cb, ev):
                super().paintEvent(ev)
                cp = QPainter(self_cb)
                if not cp.isActive():
                    return
                cp.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                cx_c = self_cb.width() - 16.0
                cy_c = self_cb.height() * 0.5
                col_c = QColor("#334155" if self._theme == "light" else "#CBD5E1")
                cp.setPen(QPen(col_c, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                cp.drawLine(QLineF(cx_c - 4.2, cy_c - 2.0, cx_c, cy_c + 2.4))
                cp.drawLine(QLineF(cx_c, cy_c + 2.4, cx_c + 4.2, cy_c - 2.0))
                cp.end()

        self._voice_combo = _ChevronComboBox()
        self._voice_combo.setFixedHeight(36)
        self._voice_combo.setFont(_ui_font(9))
        self._voice_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        self._populate_voices("female" if cur_female else "male", select_voice=cur_voice)
        self._voice_combo.currentIndexChanged.connect(self._on_voice_combo_changed)
        lay.addWidget(self._voice_combo)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 2, 0, 0)
        btn_row.setSpacing(8)
        self._preview_btn = _GlowingPillButton("▶  Preview", c1="#2563EB", c2="#06B6D4", height=36)
        self._preview_btn.setToolTip("Play sample in selected voice without changing active voice")
        self._preview_btn.clicked.connect(self._preview_selected_voice)
        btn_row.addWidget(self._preview_btn, stretch=1)

        self._apply_btn = _GlowingPillButton("✓  Apply", c1="#7C3AED", c2="#EC4899", height=36)
        self._apply_btn.setToolTip("Activate and save selected Gemini Live voice")
        self._apply_btn.clicked.connect(self._apply_selected_voice)
        btn_row.addWidget(self._apply_btn, stretch=1)
        lay.addLayout(btn_row)

        self._voice_status_lbl = QLabel(f"Active voice: {cur_voice}")
        self._voice_status_lbl.setFont(_ui_font(8))
        self._voice_status_lbl.setWordWrap(True)
        lay.addWidget(self._voice_status_lbl)

        self._add_accordion("voice", "Voice Synthesis", "voice", "#E879F9", box)

    def _populate_voices(self, gender: str, select_voice: Optional[str] = None) -> None:
        from memory.config_manager import get_gemini_live_voices_by_gender, get_voice

        self._voice_combo.blockSignals(True)
        self._voice_combo.clear()
        for v_key, meta in get_gemini_live_voices_by_gender(gender):
            self._voice_combo.addItem(str(meta.get("label", v_key)), v_key)

        target = select_voice or get_voice()
        idx = self._voice_combo.findData(target)
        if idx >= 0:
            self._voice_combo.setCurrentIndex(idx)
        elif self._voice_combo.count() > 0:
            self._voice_combo.setCurrentIndex(0)
        self._voice_combo.blockSignals(False)

    def _on_gender_selected(self, gender: str) -> None:
        self._rb_male.setChecked(gender == "male")
        self._rb_female.setChecked(gender == "female")
        self._populate_voices(gender)
        self._update_pending_voice_hint()

    def _on_voice_combo_changed(self, _idx: int) -> None:
        self._update_pending_voice_hint()

    def _update_pending_voice_hint(self) -> None:
        try:
            from memory.config_manager import get_voice
            active = get_voice()
            sel = str(self._voice_combo.currentData() or active)
            if sel == active:
                self._set_voice_status(f"Active voice: {active}", True)
            else:
                self._set_voice_status(f"Selected: {sel} (Active: {active}) — click Preview or Apply", True)
        except Exception:
            pass

    def _set_voice_status(self, message: str, ok: bool = True) -> None:
        if not hasattr(self, "_voice_status_lbl"):
            return
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        col = th["accent_cyan"] if ok else "#FB7185"
        if message.startswith("Active voice:") or message.startswith("Selected:"):
            col = th["text_dim"]
        self._voice_status_lbl.setText(message)
        self._voice_status_lbl.setStyleSheet(f"color: {col}; background: transparent;")

    def _preview_selected_voice(self) -> None:
        v_key = str(self._voice_combo.currentData() or "")
        if not v_key:
            return
        try:
            from core.voice_manager import get_voice_manager
            from memory.config_manager import get_response_language
            lang = get_response_language()
            preview_text = (
                f"வணக்கம் பாஸ்! இது {v_key} குரல் மாதிரி."
                if lang == "ta"
                else f"Hello! This is a Gemini Live preview of the {v_key} voice."
            )
            self._set_voice_status(f"Previewing {v_key}… (active voice unchanged)", True)
            get_voice_manager().speak_gemini_live_preview(
                v_key,
                preview_text,
                on_status=lambda msg, ok: self._voice_status_sig.emit(msg, ok),
            )
        except Exception as e:
            self._set_voice_status(f"Preview failed: {e}", False)

    def _apply_selected_voice(self) -> None:
        v_key = str(self._voice_combo.currentData() or "")
        if not v_key:
            return
        try:
            from core.voice_manager import get_voice_manager
            from memory.config_manager import save_tts_backend, save_voice
            get_voice_manager().stop_preview()
            save_voice(v_key)
            save_tts_backend("gemini_live")
            self._set_voice_status(f"Applied: {v_key} ✓ — activating Gemini Live…", True)
            self.voice_changed.emit(v_key)
        except Exception as e:
            self._set_voice_status(f"Apply failed: {e}", False)

    # ── B. Appearance ────────────────────────────────────────────────────────
    def _build_appearance_section(self) -> None:
        box = QWidget()
        box.setAutoFillBackground(False)
        box.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 4, 6, 10)
        lay.setSpacing(6)

        self._rb_dark = _NeonRadioButton("Dark Theme", checked=(self._theme == "dark"), theme=self._theme)
        self._rb_light = _NeonRadioButton("Light Theme", checked=(self._theme == "light"), theme=self._theme)
        self._rb_dark.clicked.connect(lambda: self._select_theme("dark"))
        self._rb_light.clicked.connect(lambda: self._select_theme("light"))
        lay.addWidget(self._rb_dark)
        lay.addWidget(self._rb_light)

        self._add_accordion("appearance", "Appearance", "appearance", "#EC4899", box)

    def _select_theme(self, theme: str) -> None:
        t = "light" if theme == "light" else "dark"
        self._rb_dark.setChecked(t == "dark")
        self._rb_light.setChecked(t == "light")
        try:
            from memory.config_manager import save_ui_theme
            save_ui_theme(t)
        except Exception:
            pass
        self.set_theme(t)
        self.theme_changed.emit(t)

    # ── C. Memory ────────────────────────────────────────────────────────────
    def _build_memory_section(self) -> None:
        from memory.config_manager import get_memory_enabled

        box = QWidget()
        box.setAutoFillBackground(False)
        box.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 4, 6, 10)
        lay.setSpacing(8)

        self._mem_toggle = _NeonRadioButton("Enable Memory", checked=get_memory_enabled(), theme=self._theme)
        self._mem_toggle.clicked.connect(self._on_memory_toggled)
        lay.addWidget(self._mem_toggle)

        self._mem_manage_btn = QPushButton("Memory Settings   ›")
        self._mem_manage_btn.setFixedHeight(34)
        self._mem_manage_btn.setFont(_ui_font(9, bold=True))
        self._mem_manage_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mem_manage_btn.clicked.connect(self._toggle_memory_list)
        lay.addWidget(self._mem_manage_btn)

        # Collapsible list of real saved memory entries from memory/long_term.json
        self._memory_list_container = QWidget()
        self._memory_list_container.setVisible(False)
        self._memory_list_container.setAutoFillBackground(False)
        self._memory_list_container.setStyleSheet("background: transparent;")
        ml_root = QVBoxLayout(self._memory_list_container)
        ml_root.setContentsMargins(0, 2, 0, 2)
        ml_root.setSpacing(6)

        self._mem_summary_lbl = QLabel("")
        self._mem_summary_lbl.setFont(_ui_font(8))
        self._mem_summary_lbl.setWordWrap(True)
        ml_root.addWidget(self._mem_summary_lbl)

        self._mem_storage_lbl = QLabel("Storage: measuring…")
        self._mem_storage_lbl.setFont(_ui_font(8))
        self._mem_storage_lbl.setWordWrap(True)
        ml_root.addWidget(self._mem_storage_lbl)

        self._mem_budget_combo = QComboBox()
        self._mem_budget_combo.setFixedHeight(28)
        self._mem_budget_combo.setFont(_ui_font(8))
        self._mem_budget_combo.addItem("Storage Limit: 10 GB", 10.0)
        self._mem_budget_combo.addItem("Storage Limit: 20 GB (Default)", 20.0)
        self._mem_budget_combo.addItem("Storage Limit: 50 GB", 50.0)
        try:
            from memory.config_manager import get_storage_budget_gb
            cur_gb = float(get_storage_budget_gb())
            b_idx = 0 if cur_gb < 15.0 else (2 if cur_gb > 35.0 else 1)
            self._mem_budget_combo.setCurrentIndex(b_idx)
        except Exception:
            self._mem_budget_combo.setCurrentIndex(1)
        self._mem_budget_combo.currentIndexChanged.connect(self._on_memory_budget_changed)
        ml_root.addWidget(self._mem_budget_combo)

        self._mem_search_edit = QLineEdit()
        self._mem_search_edit.setPlaceholderText("Search local memory (FTS5)…")
        self._mem_search_edit.setFixedHeight(28)
        self._mem_search_edit.setFont(_ui_font(8))
        self._mem_search_edit.textChanged.connect(lambda _t: self.refresh_memory_entries())
        ml_root.addWidget(self._mem_search_edit)

        self._mem_scroll = QScrollArea()
        self._mem_scroll.setWidgetResizable(True)
        self._mem_scroll.setFixedHeight(140)
        self._mem_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._mem_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._mem_scroll.viewport().setAutoFillBackground(False)
        self._mem_scroll.viewport().setStyleSheet("background: transparent;")
        mem_inner = QWidget()
        mem_inner.setAutoFillBackground(False)
        mem_inner.setStyleSheet("background: transparent;")
        self._memory_rows_box = QVBoxLayout(mem_inner)
        self._memory_rows_box.setContentsMargins(2, 2, 2, 2)
        self._memory_rows_box.setSpacing(4)
        self._mem_scroll.setWidget(mem_inner)
        ml_root.addWidget(self._mem_scroll)

        self._mem_clear_btn = QPushButton("Clear Saved Context")
        self._mem_clear_btn.setFixedHeight(30)
        self._mem_clear_btn.setFont(_ui_font(8, bold=True))
        self._mem_clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mem_clear_btn.clicked.connect(self._clear_all_memory)
        ml_root.addWidget(self._mem_clear_btn)

        bk_row = QHBoxLayout()
        bk_row.setSpacing(6)
        self._mem_backup_btn = QPushButton("Backup")
        self._mem_backup_btn.setFixedHeight(28)
        self._mem_backup_btn.setFont(_ui_font(8, bold=True))
        self._mem_backup_btn.clicked.connect(self._backup_local_memory)
        bk_row.addWidget(self._mem_backup_btn, stretch=1)

        self._mem_restore_btn = QPushButton("Restore")
        self._mem_restore_btn.setFixedHeight(28)
        self._mem_restore_btn.setFont(_ui_font(8, bold=True))
        self._mem_restore_btn.clicked.connect(self._restore_local_memory)
        bk_row.addWidget(self._mem_restore_btn, stretch=1)
        ml_root.addLayout(bk_row)

        cl_row = QHBoxLayout()
        cl_row.setSpacing(6)
        self._mem_cat_combo = QComboBox()
        self._mem_cat_combo.setFixedHeight(28)
        self._mem_cat_combo.setFont(_ui_font(8))
        for label, key in (
            ("Search History", "search_history"),
            ("Research Memory", "research"),
            ("Conversation", "conversation"),
            ("Backups", "backups"),
            ("Temp Files", "temp_files"),
            ("Personal Memory", "personal"),
        ):
            self._mem_cat_combo.addItem(label, key)
        cl_row.addWidget(self._mem_cat_combo, stretch=1)

        self._mem_reset_cat_btn = QPushButton("Reset Cat.")
        self._mem_reset_cat_btn.setFixedHeight(28)
        self._mem_reset_cat_btn.setFont(_ui_font(8, bold=True))
        self._mem_reset_cat_btn.clicked.connect(self._reset_selected_memory_category)
        cl_row.addWidget(self._mem_reset_cat_btn)
        ml_root.addLayout(cl_row)

        lay.addWidget(self._memory_list_container)
        self._add_accordion("memory", "Memory", "memory", "#D946EF", box)

    def _on_memory_toggled(self) -> None:
        on = self._mem_toggle.isChecked()
        try:
            from memory.config_manager import save_memory_enabled
            save_memory_enabled(on)
        except Exception:
            pass

    def _on_memory_budget_changed(self, _idx: int) -> None:
        try:
            from memory.config_manager import save_storage_budget_gb
            gb = float(self._mem_budget_combo.currentData() or 20.0)
            save_storage_budget_gb(gb)
            self.refresh_memory_entries()
        except Exception:
            pass

    def _toggle_memory_list(self) -> None:
        if self._memory_list_container is None:
            return
        show = not self._memory_list_container.isVisible()
        self._memory_list_container.setVisible(show)
        self._mem_manage_btn.setText("Memory Settings   ⌄" if show else "Memory Settings   ›")
        if show:
            self.refresh_memory_entries()

    def refresh_memory_entries(self) -> None:
        if self._memory_rows_box is None:
            return
        while self._memory_rows_box.count():
            it = self._memory_rows_box.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        try:
            from memory.storage_manager import get_storage_manager
            rep = get_storage_manager().get_usage_report()
            if hasattr(self, "_mem_storage_lbl"):
                self._mem_storage_lbl.setText(
                    f"Storage: {rep['total_human']} / {rep['budget_human']} ({rep['usage_percent']:.1f}%) • {rep['alert_level']}"
                )
        except Exception:
            pass
        try:
            from memory.nimo_memory_db import get_nimo_memory_db
            q = self._mem_search_edit.text().strip() if hasattr(self, "_mem_search_edit") else ""
            db_rows = get_nimo_memory_db().search(q, limit=40) if q else []
            if q:
                rows = [{"category": r["category"], "key": r["key"], "value": r["value"]} for r in db_rows]
            else:
                from memory.memory_manager import all_entries_for_ui
                rows = all_entries_for_ui()
        except Exception:
            rows = []
        self._mem_summary_lbl.setText(f"{len(rows)} saved memory fact{'s' if len(rows) != 1 else ''}")
        if not rows:
            empty = QLabel("No saved context yet.")
            empty.setFont(_ui_font(8))
            empty.setStyleSheet(f"color: {th['text_dim']}; background: transparent;")
            self._memory_rows_box.addWidget(empty)
        else:
            for r in rows[:40]:
                row_w = QWidget()
                row_w.setAutoFillBackground(False)
                row_w.setStyleSheet("background: transparent;")
                rl = QHBoxLayout(row_w)
                rl.setContentsMargins(4, 2, 2, 2)
                rl.setSpacing(6)
                lbl = QLabel(f"<b>{r['key'].replace('_', ' ')}</b>: {r['value']}")
                lbl.setFont(_ui_font(8))
                lbl.setWordWrap(True)
                lbl.setStyleSheet(f"color: {th['text_sub']}; background: transparent;")
                rl.addWidget(lbl, stretch=1)
                rm = QPushButton("✕")
                rm.setFixedSize(20, 20)
                rm.setCursor(Qt.CursorShape.PointingHandCursor)
                rm.setStyleSheet(f"""
                    QPushButton {{ background: transparent; color: {th['text_dim']}; border: none; font-weight: bold; }}
                    QPushButton:hover {{ color: #FB7185; }}
                """)
                rm.clicked.connect(lambda _=False, c=r["category"], k=r["key"]: self._forget_memory_item(c, k))
                rl.addWidget(rm)
                self._memory_rows_box.addWidget(row_w)
        self._memory_rows_box.addStretch()

    def _forget_memory_item(self, category: str, key: str) -> None:
        try:
            from memory.memory_manager import forget
            forget(key, category)
        except Exception:
            pass
        QTimer.singleShot(0, self.refresh_memory_entries)

    def _clear_all_memory(self) -> None:
        try:
            from memory.memory_manager import clear_all_memory
            clear_all_memory()
        except Exception:
            pass
        QTimer.singleShot(0, self.refresh_memory_entries)

    # ── D. Gmail Integration (Optional Multi-Account Google OAuth 2.0 PKCE) ──
    def _build_gmail_section(self) -> None:
        box = QWidget()
        box.setAutoFillBackground(False)
        box.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 4, 6, 10)
        lay.setSpacing(6)

        self._gmail_status_lbl = QLabel("Gmail Integration — Status: Not Connected")
        self._gmail_status_lbl.setFont(_ui_font(8, bold=True))
        self._gmail_status_lbl.setWordWrap(True)
        lay.addWidget(self._gmail_status_lbl)

        self._gmail_account_lbl = QLabel("Active Account: Not signed in")
        self._gmail_account_lbl.setFont(_ui_font(8))
        self._gmail_account_lbl.setWordWrap(True)
        lay.addWidget(self._gmail_account_lbl)

        self._gmail_scope_lbl = QLabel("Permissions: None")
        self._gmail_scope_lbl.setFont(_ui_font(8))
        self._gmail_scope_lbl.setWordWrap(True)
        lay.addWidget(self._gmail_scope_lbl)

        self._gmail_acct_combo = QComboBox()
        self._gmail_acct_combo.setFixedHeight(28)
        self._gmail_acct_combo.setFont(_ui_font(8))
        self._gmail_acct_combo.setToolTip("Manage & switch connected Gmail accounts")
        self._gmail_acct_combo.currentIndexChanged.connect(self._on_gmail_account_selected)
        self._gmail_acct_combo.setVisible(False)
        lay.addWidget(self._gmail_acct_combo)

        self._gmail_accts_list_lbl = QLabel("")
        self._gmail_accts_list_lbl.setFont(_ui_font(7))
        self._gmail_accts_list_lbl.setWordWrap(True)
        self._gmail_accts_list_lbl.setVisible(False)
        lay.addWidget(self._gmail_accts_list_lbl)

        row_primary = QHBoxLayout()
        row_primary.setContentsMargins(0, 2, 0, 0)
        row_primary.setSpacing(6)
        self._gmail_connect_btn = _GlowingPillButton("Sign in with Google", c1="#2563EB", c2="#06B6D4", height=32)
        self._gmail_connect_btn.setToolTip("Sign in with Google OAuth 2.0 (opens Google account picker)")
        self._gmail_connect_btn.clicked.connect(lambda: self._start_gmail_oauth("readonly", add_account=False))
        row_primary.addWidget(self._gmail_connect_btn, stretch=1)

        self._gmail_add_btn = QPushButton("Add Another Account")
        self._gmail_add_btn.setFixedHeight(30)
        self._gmail_add_btn.setFont(_ui_font(8, bold=True))
        self._gmail_add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._gmail_add_btn.setToolTip("Connect an additional Google account cleanly")
        self._gmail_add_btn.clicked.connect(lambda: self._start_gmail_oauth("readonly", add_account=True))
        self._gmail_add_btn.setVisible(False)
        row_primary.addWidget(self._gmail_add_btn, stretch=1)
        lay.addLayout(row_primary)

        row_manage = QHBoxLayout()
        row_manage.setContentsMargins(0, 0, 0, 0)
        row_manage.setSpacing(6)
        self._gmail_manage_btn = QPushButton("Manage Accounts")
        self._gmail_manage_btn.setFixedHeight(28)
        self._gmail_manage_btn.setFont(_ui_font(8, bold=True))
        self._gmail_manage_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._gmail_manage_btn.clicked.connect(self.refresh_gmail_status_async)
        self._gmail_reconnect_btn = QPushButton("Reconnect")
        self._gmail_reconnect_btn.setFixedHeight(28)
        self._gmail_reconnect_btn.setFont(_ui_font(8, bold=True))
        self._gmail_reconnect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._gmail_reconnect_btn.clicked.connect(self._reconnect_gmail_async)
        self._gmail_test_btn = QPushButton("Test Gmail Connection")
        self._gmail_test_btn.setFixedHeight(28)
        self._gmail_test_btn.setFont(_ui_font(8, bold=True))
        self._gmail_test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._gmail_test_btn.clicked.connect(self._test_gmail_async)
        row_manage.addWidget(self._gmail_manage_btn, stretch=1)
        row_manage.addWidget(self._gmail_reconnect_btn, stretch=1)
        lay.addLayout(row_manage)

        row_actions = QHBoxLayout()
        row_actions.setContentsMargins(0, 0, 0, 0)
        row_actions.setSpacing(6)
        row_actions.addWidget(self._gmail_test_btn, stretch=1)
        self._gmail_disconnect_btn = QPushButton("Disconnect Account")
        self._gmail_disconnect_btn.setFixedHeight(28)
        self._gmail_disconnect_btn.setFont(_ui_font(8, bold=True))
        self._gmail_disconnect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._gmail_disconnect_btn.setToolTip("Revoke and remove credentials for the selected Gmail account")
        self._gmail_disconnect_btn.clicked.connect(self._disconnect_gmail_async)
        self._gmail_disconnect_btn.setVisible(False)
        row_actions.addWidget(self._gmail_disconnect_btn, stretch=1)
        lay.addLayout(row_actions)

        self._gmail_upgrade_btn = QPushButton("Enable Draft & Send (Approve)")
        self._gmail_upgrade_btn.setFixedHeight(28)
        self._gmail_upgrade_btn.setFont(_ui_font(8, bold=True))
        self._gmail_upgrade_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._gmail_upgrade_btn.setToolTip("Open Google consent to approve optional Gmail Compose permission")
        self._gmail_upgrade_btn.clicked.connect(lambda: self._start_gmail_oauth("compose", add_account=False))
        self._gmail_upgrade_btn.setVisible(False)
        lay.addWidget(self._gmail_upgrade_btn)

        self._add_accordion("gmail", "Gmail", "gmail", "#38BDF8", box)
        # Non-blocking silent check at startup — NEVER logs errors when optional/unconfigured
        QTimer.singleShot(350, self.refresh_gmail_status_async)

    def _set_gmail_buttons_enabled(self, enabled: bool) -> None:
        for attr in (
            "_gmail_connect_btn",
            "_gmail_add_btn",
            "_gmail_manage_btn",
            "_gmail_reconnect_btn",
            "_gmail_test_btn",
            "_gmail_disconnect_btn",
            "_gmail_upgrade_btn",
        ):
            w = getattr(self, attr, None)
            if w is not None:
                w.setEnabled(enabled)

    def _selected_gmail_account(self) -> str:
        if hasattr(self, "_gmail_acct_combo") and self._gmail_acct_combo.count() > 0:
            data = self._gmail_acct_combo.currentData()
            if data:
                return str(data).strip()
        return ""

    def _on_gmail_account_selected(self, _idx: int) -> None:
        if self._gmail_busy:
            return
        email = self._selected_gmail_account()
        if not email:
            return

        def _worker():
            try:
                from core.gmail_agent import gmail_set_active_account
                res = gmail_set_active_account(email)
            except Exception as exc:
                res = {"ok": False, "connected": False, "auth_state": "error", "error": str(exc)}
            res["_ui_event"] = "switch_account"
            self._safe_emit_attr("_gmail_state_sig", res)

        self._gmail_busy = True
        self._set_gmail_buttons_enabled(False)
        threading.Thread(target=_worker, daemon=True, name="gmail-switch-ui").start()

    def refresh_gmail_status_async(self) -> None:
        if self._gmail_busy:
            return

        def _worker():
            try:
                from core.gmail_agent import gmail_status
                st = gmail_status(authorize=False)
            except Exception as exc:
                st = {"ok": False, "connected": False, "auth_state": "error", "error": str(exc)}
            self._safe_emit_attr("_gmail_state_sig", st)

        threading.Thread(target=_worker, daemon=True, name="gmail-status-ui").start()

    def _start_gmail_oauth(self, scope_tier: str = "readonly", *, add_account: bool = False) -> None:
        if self._gmail_busy:
            return
        self._gmail_busy = True
        self._set_gmail_buttons_enabled(False)
        label = (
            "additional Google account sign-in" if add_account
            else ("Draft & Send permission" if scope_tier == "compose" else "Google sign-in")
        )
        self._gmail_status_lbl.setText(f"Status: Opening {label} in browser…")
        target_hint = "" if add_account else self._selected_gmail_account()

        def _worker():
            try:
                from core.gmail_agent import gmail_connect
                res = gmail_connect(scope_tier=scope_tier, account_hint=target_hint, add_account=add_account)
            except Exception as exc:
                res = {"ok": False, "connected": False, "auth_state": "oauth_flow_failed", "error": str(exc)}
            res["_ui_event"] = "add_account" if add_account else ("connect_compose" if scope_tier == "compose" else "connect")
            self._safe_emit_attr("_gmail_state_sig", res)

        threading.Thread(target=_worker, daemon=True, name="gmail-oauth-ui").start()

    def _reconnect_gmail_async(self) -> None:
        if self._gmail_busy:
            return
        self._gmail_busy = True
        self._set_gmail_buttons_enabled(False)
        acct = self._selected_gmail_account()
        self._gmail_status_lbl.setText(f"Status: Reconnecting {acct or 'Gmail'}…")

        def _worker():
            try:
                from core.gmail_agent import gmail_reconnect
                res = gmail_reconnect(acct)
            except Exception as exc:
                res = {"ok": False, "connected": False, "auth_state": "oauth_flow_failed", "error": str(exc)}
            res["_ui_event"] = "reconnect"
            self._safe_emit_attr("_gmail_state_sig", res)

        threading.Thread(target=_worker, daemon=True, name="gmail-reconn-ui").start()

    def _test_gmail_async(self) -> None:
        if self._gmail_busy:
            return
        self._gmail_busy = True
        self._set_gmail_buttons_enabled(False)
        acct = self._selected_gmail_account()
        self._gmail_status_lbl.setText("Status: Testing Gmail connection…")

        def _worker():
            try:
                from core.gmail_agent import gmail_test_connection
                res = gmail_test_connection(acct)
            except Exception as exc:
                res = {"ok": False, "connected": False, "auth_state": "error", "error": str(exc)}
            res["_ui_event"] = "test"
            self._safe_emit_attr("_gmail_state_sig", res)

        threading.Thread(target=_worker, daemon=True, name="gmail-test-ui").start()

    def _disconnect_gmail_async(self) -> None:
        if self._gmail_busy:
            return
        self._gmail_busy = True
        self._set_gmail_buttons_enabled(False)
        acct = self._selected_gmail_account()
        self._gmail_status_lbl.setText(f"Status: Disconnecting {acct or 'Gmail'}…")

        def _worker():
            try:
                from core.gmail_agent import gmail_disconnect
                res = gmail_disconnect(email=acct, revoke=True)
            except Exception as exc:
                res = {"ok": False, "connected": False, "auth_state": "error", "error": str(exc)}
            res["_ui_event"] = "disconnect"
            self._safe_emit_attr("_gmail_state_sig", res)

        threading.Thread(target=_worker, daemon=True, name="gmail-disconnect-ui").start()

    def _apply_gmail_ui_state(self, st: dict) -> None:
        self._gmail_busy = False
        self._set_gmail_buttons_enabled(True)

        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        connected = bool(st.get("connected") and st.get("ok"))
        email_addr = str(st.get("email_address") or st.get("active_account") or "")
        tier = str(st.get("permission_tier") or "none")
        ev = str(st.get("_ui_event") or "")
        accounts = list(st.get("accounts") or [])

        if hasattr(self, "_gmail_acct_combo"):
            self._gmail_acct_combo.blockSignals(True)
            self._gmail_acct_combo.clear()
            sel_idx = 0
            lines: list[str] = []
            for idx_i, acct in enumerate(accounts, 1):
                em = str(acct.get("email") or "")
                is_act = bool(acct.get("active"))
                a_tier = str(acct.get("permission_tier") or "readonly")
                a_st = str(acct.get("auth_state") or "authenticated")
                badge = "Active" if is_act else a_st
                self._gmail_acct_combo.addItem(f"Account {idx_i}: {em} ({badge})", em)
                if is_act:
                    sel_idx = idx_i - 1
                lines.append(f"• {em} [{a_tier}]" + (" ★ Active" if is_act else f" ({a_st})"))
            has_accts = len(accounts) > 0
            self._gmail_acct_combo.setVisible(has_accts)
            if has_accts:
                self._gmail_acct_combo.setCurrentIndex(sel_idx)
            self._gmail_acct_combo.blockSignals(False)
            if hasattr(self, "_gmail_accts_list_lbl"):
                self._gmail_accts_list_lbl.setVisible(len(lines) > 1)
                self._gmail_accts_list_lbl.setText("\n".join(lines))

        if connected:
            msg_cnt = st.get("messages_total")
            suffix = f" ({msg_cnt} msgs)" if (ev == "test" and msg_cnt is not None) else ""
            self._gmail_status_lbl.setText(f"Gmail Integration — Status: Connected ✓{suffix}")
            self._gmail_status_lbl.setStyleSheet(f"color: {th['accent_cyan']}; background: transparent;")
            self._gmail_account_lbl.setText(f"Active Account: {email_addr or 'Authorized Gmail'}")
            tier_lbl = (
                "Read + Mailbox Modify" if tier == "modify"
                else ("Read + Draft & Send" if tier == "compose" else "Read-Only (Least Privilege)")
            )
            self._gmail_scope_lbl.setText(f"Permissions: {tier_lbl}")
            self._gmail_connect_btn.setVisible(False)
            self._gmail_add_btn.setVisible(True)
            self._gmail_reconnect_btn.setVisible(True)
            self._gmail_disconnect_btn.setVisible(True)
            self._gmail_upgrade_btn.setVisible(tier == "readonly")
            if ev in ("connect", "add_account"):
                self.gmail_log_event.emit(f"STATUS: Gmail account connected ({email_addr}).")
            elif ev == "reconnect":
                self.gmail_log_event.emit(f"STATUS: Gmail account reconnected ({email_addr}).")
            elif ev == "connect_compose":
                self.gmail_log_event.emit(f"STATUS: Gmail Draft & Send enabled for {email_addr}.")
            elif ev == "switch_account":
                self.gmail_log_event.emit(f"STATUS: Switched active Gmail account to {email_addr}.")
        else:
            auth_st = str(st.get("auth_state") or "not_connected")
            err = str(st.get("error") or "")
            is_user_action = ev in ("connect", "add_account", "connect_compose", "reconnect", "test", "switch_account")

            if not is_user_action and auth_st in (
                "not_connected", "disconnected", "authorization_required", "missing_oauth_credentials"
            ):
                self._gmail_status_lbl.setText("Gmail Integration — Status: Not Connected")
                self._gmail_status_lbl.setStyleSheet(f"color: {th['text_sub']}; background: transparent;")
            elif auth_st == "token_revoked_or_expired":
                self._gmail_status_lbl.setText("Status: Authentication Expired — Click Reconnect")
                self._gmail_status_lbl.setStyleSheet("color: #FB7185; background: transparent;")
                try:
                    from core.subprocess_utils import record_diagnostic
                    record_diagnostic("gmail", err or f"Token expired for {email_addr}", level="WARN")
                except Exception:
                    pass
                if email_addr:
                    self.gmail_log_event.emit(f"STATUS: Gmail authentication expired ({email_addr}).")
            elif is_user_action and err:
                short_err = (err[:105] + "…") if len(err) > 105 else err
                self._gmail_status_lbl.setText(f"Status: {short_err}")
                self._gmail_status_lbl.setStyleSheet("color: #FB7185; background: transparent;")
                try:
                    from core.subprocess_utils import record_diagnostic
                    record_diagnostic("gmail", err, level="ERROR")
                except Exception:
                    pass
            else:
                self._gmail_status_lbl.setText("Gmail Integration — Status: Not Connected")
                self._gmail_status_lbl.setStyleSheet(f"color: {th['text_sub']}; background: transparent;")

            self._gmail_account_lbl.setText(f"Active Account: {email_addr or 'Not signed in'}")
            self._gmail_scope_lbl.setText("Permissions: None")
            self._gmail_connect_btn.setVisible(not bool(accounts))
            self._gmail_add_btn.setVisible(bool(accounts))
            self._gmail_reconnect_btn.setVisible(bool(accounts))
            self._gmail_disconnect_btn.setVisible(bool(accounts))
            self._gmail_upgrade_btn.setVisible(False)
            if ev == "disconnect" and st.get("ok"):
                disc_em = str(st.get("disconnected_account") or email_addr or "Gmail")
                self.gmail_log_event.emit(f"STATUS: Gmail account disconnected ({disc_em}).")

    # ── E. Adaptive Hardware & FPS Performance Diagnostics ───────────────────
    def _build_performance_section(self) -> None:
        box = QWidget()
        box.setAutoFillBackground(False)
        box.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 4, 6, 10)
        lay.setSpacing(6)

        self._perf_hw_lbl = QLabel("Detecting hardware…")
        self._perf_hw_lbl.setFont(_ui_font(8))
        self._perf_hw_lbl.setWordWrap(True)
        lay.addWidget(self._perf_hw_lbl)

        self._perf_profile_combo = QComboBox()
        self._perf_profile_combo.setFixedHeight(30)
        self._perf_profile_combo.setFont(_ui_font(8))
        self._perf_profile_combo.addItem("Profile: Auto (Recommended)", "auto")
        self._perf_profile_combo.addItem("Profile: Low-End Mode (30 FPS)", "low_end")
        self._perf_profile_combo.addItem("Profile: Balanced Mode (45–60 FPS)", "balanced")
        self._perf_profile_combo.addItem("Profile: High-Performance (60 FPS)", "high_performance")
        self._perf_profile_combo.currentIndexChanged.connect(self._on_perf_profile_changed)
        lay.addWidget(self._perf_profile_combo)

        self._perf_diag_lbl = QLabel("FPS: measuring…")
        self._perf_diag_lbl.setFont(_ui_font(8))
        self._perf_diag_lbl.setWordWrap(True)
        lay.addWidget(self._perf_diag_lbl)

        self._perf_refresh_btn = QPushButton("Refresh Diagnostics")
        self._perf_refresh_btn.setFixedHeight(28)
        self._perf_refresh_btn.setFont(_ui_font(8, bold=True))
        self._perf_refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._perf_refresh_btn.clicked.connect(self.refresh_performance_stats)
        lay.addWidget(self._perf_refresh_btn)

        self._add_accordion("performance", "Performance & Hardware", "perf", "#10B981", box)
        self.refresh_performance_stats()

    def _on_perf_profile_changed(self, _idx: int) -> None:
        try:
            from memory.config_manager import save_performance_profile
            from core.performance_monitor import get_performance_monitor
            val = str(self._perf_profile_combo.currentData() or "auto")
            save_performance_profile(val)
            get_performance_monitor().refresh_profile()
            self.refresh_performance_stats()
        except Exception:
            pass

    def refresh_performance_stats(self) -> None:
        if not hasattr(self, "_perf_hw_lbl"):
            return
        try:
            from core.hardware_profiler import detect_hardware_capabilities
            from core.performance_monitor import get_performance_monitor
            from memory.config_manager import get_performance_profile
            hw = detect_hardware_capabilities()
            snap = get_performance_monitor().get_snapshot()
            self._perf_hw_lbl.setText(
                f"CPU: {hw.get('cpu_model')} ({hw.get('cpu_logical_cores')} threads)\n"
                f"RAM: {hw.get('ram_total_gb')} GB • GPU: {hw.get('gpu_name')}\n"
                f"Display: {hw.get('display_resolution')} @ {int(round(hw.get('display_dpi_scale', 1.0)*100))}%\n"
                f"Active: {snap.get('active_profile_label')} (Target {snap.get('target_fps')} FPS)"
            )
            self._perf_diag_lbl.setText(
                f"Render: {snap.get('render_fps')} FPS (Avg {snap.get('avg_fps')} • Min {snap.get('min_fps')})\n"
                f"Frame p95: {snap.get('p95_frame_ms')} ms • Dropped: {snap.get('dropped_frames')}\n"
                f"CPU: {snap.get('cpu_percent')}% • RAM: {snap.get('ram_percent')}% ({snap.get('ram_used_mb'):.0f} MB)"
                + (" • Adaptive throttle ON" if snap.get("adaptive_throttled") else "")
            )
            cur = get_performance_profile()
            self._perf_profile_combo.blockSignals(True)
            idx = self._perf_profile_combo.findData(cur)
            if idx >= 0:
                self._perf_profile_combo.setCurrentIndex(idx)
            self._perf_profile_combo.blockSignals(False)
        except Exception as exc:
            self._perf_diag_lbl.setText(f"Diagnostics unavailable: {exc}")

    # ── F. Gemini API Key Box & Explicit Activation ─────────────────────────
    def _build_gemini_api_section(self) -> None:
        box = QWidget()
        box.setAutoFillBackground(False)
        box.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 4, 6, 10)
        lay.setSpacing(6)

        self._api_status_badge = QLabel("Connection Status: Checking…")
        self._api_status_badge.setFont(_ui_font(8, bold=True))
        self._api_status_badge.setWordWrap(True)
        lay.addWidget(self._api_status_badge)

        self._api_mask_lbl = QLabel("Gemini API Key: checking…")
        self._api_mask_lbl.setFont(_ui_font(8))
        self._api_mask_lbl.setWordWrap(True)
        lay.addWidget(self._api_mask_lbl)

        inp_row = QHBoxLayout()
        inp_row.setSpacing(6)
        self._api_new_edit = QLineEdit()
        self._api_new_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._api_new_edit.setPlaceholderText("Enter Gemini API key…")
        self._api_new_edit.setFixedHeight(30)
        self._api_new_edit.setFont(_ui_font(8))
        inp_row.addWidget(self._api_new_edit, stretch=1)

        self._api_eye_btn = QPushButton("Show")
        self._api_eye_btn.setCheckable(True)
        self._api_eye_btn.setFixedSize(48, 30)
        self._api_eye_btn.setFont(_ui_font(8, bold=True))
        self._api_eye_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._api_eye_btn.toggled.connect(self._toggle_api_key_visibility)
        inp_row.addWidget(self._api_eye_btn)
        lay.addLayout(inp_row)

        self._api_activate_btn = _GlowingPillButton("ACTIVATE NIMO", c1="#7C3AED", c2="#06B6D4", height=34)
        self._api_activate_btn.setToolTip("Validate API key, initialize Gemini Live + supported voice, and switch NIMO ONLINE")
        self._api_activate_btn.clicked.connect(self._activate_nimo_ui)
        lay.addWidget(self._api_activate_btn)

        krow1 = QHBoxLayout()
        krow1.setSpacing(6)
        self._api_save_btn = QPushButton("Save Key")
        self._api_save_btn.setFixedHeight(28)
        self._api_save_btn.setFont(_ui_font(8, bold=True))
        self._api_save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._api_save_btn.clicked.connect(self._save_new_gemini_key)
        self._api_test_conn_btn = QPushButton("Test Connection")
        self._api_test_conn_btn.setFixedHeight(28)
        self._api_test_conn_btn.setFont(_ui_font(8, bold=True))
        self._api_test_conn_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._api_test_conn_btn.clicked.connect(self._test_gemini_conn_ui)
        krow1.addWidget(self._api_save_btn, stretch=1)
        krow1.addWidget(self._api_test_conn_btn, stretch=1)
        lay.addLayout(krow1)

        krow2 = QHBoxLayout()
        krow2.setSpacing(6)
        self._api_replace_btn = QPushButton("Replace API Key")
        self._api_replace_btn.setFixedHeight(28)
        self._api_replace_btn.setFont(_ui_font(8, bold=True))
        self._api_replace_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._api_replace_btn.clicked.connect(self._replace_gemini_key_ui)
        self._api_rm_btn = QPushButton("Remove API Key")
        self._api_rm_btn.setFixedHeight(28)
        self._api_rm_btn.setFont(_ui_font(8, bold=True))
        self._api_rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._api_rm_btn.clicked.connect(self._remove_gemini_key_ui)
        krow2.addWidget(self._api_replace_btn, stretch=1)
        krow2.addWidget(self._api_rm_btn, stretch=1)
        lay.addLayout(krow2)

        self._add_accordion("gemini_api", "Gemini API Key", "key", "#38BDF8", box)
        self.refresh_api_status()

    def update_connection_status(self, state: str, detail: str = "") -> None:
        self._conn_state = (state or "OFFLINE").upper()
        if not hasattr(self, "_api_status_badge"):
            return
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        st = self._conn_state
        if st in ("ONLINE", "LISTENING", "SPEAKING", "THINKING", "SLEEPING"):
            lbl = "Connection Status: Connected ✓" + (f" • {detail}" if detail else "")
            self._api_status_badge.setText(lbl)
            self._api_status_badge.setStyleSheet(f"color: {th['accent_cyan']}; background: transparent;")
        elif st == "CONNECTING":
            self._api_status_badge.setText(f"Connection Status: Connecting… {detail}".strip())
            self._api_status_badge.setStyleSheet("color: #FBBF24; background: transparent;")
        elif st == "DISCONNECTING":
            self._api_status_badge.setText("Connection Status: Disconnecting…")
            self._api_status_badge.setStyleSheet("color: #F59E0B; background: transparent;")
        elif st == "ERROR":
            msg = detail or "Activation failed. Stayed offline."
            self._api_status_badge.setText(f"Connection Status: Offline — {msg[:110]}")
            self._api_status_badge.setStyleSheet("color: #FB7185; background: transparent;")
        else:
            msg = "Connection Status: Offline" + (f" ({detail})" if detail else "")
            self._api_status_badge.setText(msg)
            self._api_status_badge.setStyleSheet(f"color: {th['text_sub']}; background: transparent;")

    def _set_api_buttons_enabled(self, enabled: bool) -> None:
        for attr in (
            "_api_activate_btn",
            "_api_save_btn",
            "_api_test_conn_btn",
            "_api_replace_btn",
            "_api_rm_btn",
            "_api_eye_btn",
        ):
            w = getattr(self, attr, None)
            if w is not None:
                w.setEnabled(enabled)

    def _toggle_api_key_visibility(self, shown: bool) -> None:
        if shown and hasattr(self, "_api_new_edit") and not self._api_new_edit.text().strip():
            try:
                from memory.config_manager import get_gemini_key
                k = get_gemini_key() or ""
                if k:
                    self._api_new_edit.setText(k)
            except Exception:
                pass
        self._api_new_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password
        )
        self._api_eye_btn.setText("Hide" if shown else "Show")

    def refresh_api_status(self, force_populate: bool = False) -> None:
        if not hasattr(self, "_api_mask_lbl"):
            return
        try:
            from core.secure_credentials import mask_secret
            from memory.config_manager import get_ai_model, get_gemini_key
            k = get_gemini_key() or ""
            self._api_mask_lbl.setText(f"Gemini Key: {mask_secret(k)} • Model: {get_ai_model()}")
            if hasattr(self, "_api_new_edit") and (force_populate or not self._api_new_edit.hasFocus()):
                self._api_new_edit.blockSignals(True)
                self._api_new_edit.setText(k)
                self._api_new_edit.setCursorPosition(0)
                self._api_new_edit.blockSignals(False)
            self.update_connection_status(self._conn_state)
        except Exception as exc:
            self._api_mask_lbl.setText(f"API status unavailable: {exc}")

    def _save_new_gemini_key(self) -> None:
        k = self._api_new_edit.text().strip()
        if not k:
            self.update_connection_status("ERROR", "Enter a Gemini API key first.")
            return
        try:
            from core.secure_credentials import validate_gemini_api_key_format
            ok_fmt, msg_fmt = validate_gemini_api_key_format(k)
            if not ok_fmt:
                self.update_connection_status("ERROR", msg_fmt)
                return
            from memory.config_manager import save_api_keys, is_existing_configured_user
            # Preserve existing activation for configured users; unactivated users still click ACTIVATE NIMO
            mark = None if is_existing_configured_user() else False
            save_api_keys(k, mark_activated=mark)
            self.refresh_api_status(force_populate=True)
            self._api_mask_lbl.setText(self._api_mask_lbl.text() + " (Saved ✓)")
        except Exception as exc:
            self._api_mask_lbl.setText(f"Save error: {exc}")

    def _replace_gemini_key_ui(self) -> None:
        if hasattr(self, "_api_new_edit"):
            self._api_new_edit.clear()
            self._api_new_edit.setFocus()
            self._api_mask_lbl.setText("Paste your new Gemini API key above, then click ACTIVATE NIMO.")

    def _remove_gemini_key_ui(self) -> None:
        if self._api_busy:
            return
        self._api_busy = True
        self._set_api_buttons_enabled(False)
        self.update_connection_status("DISCONNECTING")

        def _worker():
            try:
                if callable(self.on_deactivate_nimo):
                    res = self.on_deactivate_nimo(True) or {"ok": True, "state": "OFFLINE"}
                else:
                    from memory.config_manager import remove_gemini_key
                    remove_gemini_key()
                    res = {"ok": True, "state": "OFFLINE"}
            except Exception as exc:
                res = {"ok": False, "state": "OFFLINE", "error": str(exc)}
            res["_action"] = "remove"
            self._safe_emit_attr("_api_state_sig", res)

        threading.Thread(target=_worker, daemon=True, name="nimo-api-remove").start()

    def _activate_nimo_ui(self) -> None:
        if self._api_busy:
            return
        entered = self._api_new_edit.text().strip()
        if not entered:
            try:
                from memory.config_manager import get_gemini_key
                entered = str(get_gemini_key() or "").strip()
            except Exception:
                entered = ""
        if not entered:
            self.update_connection_status("ERROR", "Gemini API key is required before activation.")
            return

        self._api_busy = True
        self._set_api_buttons_enabled(False)
        self.update_connection_status("CONNECTING", "Verifying key & Gemini Live…")

        def _worker():
            try:
                if callable(self.on_activate_nimo):
                    res = self.on_activate_nimo(entered) or {"ok": False, "error": "Activation handler returned no result."}
                else:
                    from core.secure_credentials import test_gemini_api_connection
                    from memory.config_manager import save_api_keys
                    save_api_keys(entered)
                    res = test_gemini_api_connection(entered)
            except Exception as exc:
                res = {"ok": False, "state": "OFFLINE", "error": f"{type(exc).__name__}: {exc}"}
            res["_action"] = "activate"
            self._safe_emit_attr("_api_state_sig", res)

        threading.Thread(target=_worker, daemon=True, name="nimo-activate-ui").start()

    def _test_gemini_conn_ui(self) -> None:
        if self._api_busy:
            return
        self._api_busy = True
        self._set_api_buttons_enabled(False)
        self._api_mask_lbl.setText("Testing Gemini API connection…")
        entered = self._api_new_edit.text().strip()

        def _worker():
            from core.secure_credentials import test_gemini_api_connection
            from memory.config_manager import get_ai_model, get_gemini_key
            key = entered or (get_gemini_key() or "")
            res = test_gemini_api_connection(key, target_model=get_ai_model())
            res["_action"] = "test"
            self._safe_emit_attr("_api_state_sig", res)

        threading.Thread(target=_worker, daemon=True, name="nimo-api-test").start()

    def _apply_api_action_result(self, res: dict) -> None:
        self._api_busy = False
        self._set_api_buttons_enabled(True)
        act = str(res.get("_action") or "")
        ok = bool(res.get("ok"))
        if act == "test":
            msg = str(res.get("message") or res.get("error") or "")
            self._api_mask_lbl.setText(msg)
            return
        if act == "remove":
            if hasattr(self, "_api_eye_btn"):
                self._api_eye_btn.setChecked(False)
            if hasattr(self, "_api_new_edit"):
                self._api_new_edit.clear()
            self._conn_state = "OFFLINE"
            self.refresh_api_status(force_populate=True)
            self.update_connection_status("OFFLINE", "API key removed")
            return
        if act == "activate":
            self.refresh_api_status(force_populate=True)
            if ok:
                voice_lbl = str(res.get("voice") or "Leda")
                self._conn_state = "ONLINE"
                self.update_connection_status("ONLINE", f"Voice: {voice_lbl}")
            else:
                err = str(res.get("error") or "Activation failed.")
                self._conn_state = "OFFLINE"
                self.update_connection_status("ERROR", err)
                try:
                    from core.subprocess_utils import record_diagnostic
                    record_diagnostic("gemini", err, level="ERROR")
                except Exception:
                    pass

    def _backup_local_memory(self) -> None:
        try:
            from memory.nimo_memory_db import get_nimo_memory_db
            res = get_nimo_memory_db().backup_memory()
            if res.get("ok"):
                self._mem_summary_lbl.setText(f"Backup saved ({res.get('entry_count', 0)} entries).")
            else:
                self._mem_summary_lbl.setText(f"Backup failed: {res.get('error', '')}")
        except Exception as exc:
            self._mem_summary_lbl.setText(f"Backup error: {exc}")

    def _restore_local_memory(self) -> None:
        from PyQt6.QtWidgets import QFileDialog
        try:
            from memory.nimo_memory_db import get_nimo_memory_db
            from memory.storage_manager import get_storage_manager
            start_dir = str(get_storage_manager().category_path("backups"))
            path, _ = QFileDialog.getOpenFileName(self, "Restore NIMO Memory Backup", start_dir, "ZIP Archives (*.zip)")
            if not path:
                return
            res = get_nimo_memory_db().restore_memory(path, verify_checksum=True)
            if res.get("ok"):
                self._mem_summary_lbl.setText(f"Restored {res.get('restored_count', 0)} entries.")
                self.refresh_memory_entries()
            else:
                self._mem_summary_lbl.setText(f"Restore failed: {res.get('error', '')}")
        except Exception as exc:
            self._mem_summary_lbl.setText(f"Restore error: {exc}")

    def _reset_selected_memory_category(self) -> None:
        from PyQt6.QtWidgets import QMessageBox
        try:
            cat = str(self._mem_cat_combo.currentData() or "search_history")
            from memory.storage_manager import get_storage_manager
            from memory.nimo_memory_db import VALID_CATEGORIES, get_nimo_memory_db
            sm = get_storage_manager()
            est = sm.estimate_cleanup([cat])
            ans = QMessageBox.question(
                self,
                "Confirm Memory Cleanup",
                f"Reset '{cat}' memory and reclaim approx. {est['estimated_reclaim_human']}?",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            if cat in VALID_CATEGORIES:
                get_nimo_memory_db().reset_category(cat, confirmed=True)
            sm.cleanup_categories([cat], confirmed=True)
            self.refresh_memory_entries()
        except Exception as exc:
            self._mem_summary_lbl.setText(f"Cleanup error: {exc}")

    # ── G. Dedicated Technical Diagnostics & Logs ────────────────────────────
    def _build_diagnostics_section(self) -> None:
        from PyQt6.QtWidgets import QTextEdit
        box = QWidget()
        box.setAutoFillBackground(False)
        box.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 4, 6, 10)
        lay.setSpacing(6)

        self._diag_summary_lbl = QLabel("Technical errors and system diagnostics appear here (kept out of Activity Log).")
        self._diag_summary_lbl.setFont(_ui_font(7))
        self._diag_summary_lbl.setWordWrap(True)
        lay.addWidget(self._diag_summary_lbl)

        self._diag_log_view = QTextEdit()
        self._diag_log_view.setReadOnly(True)
        self._diag_log_view.setFixedHeight(110)
        self._diag_log_view.setFont(QFont("Consolas", 8))
        lay.addWidget(self._diag_log_view)

        drow = QHBoxLayout()
        drow.setSpacing(6)
        self._diag_refresh_btn = QPushButton("Refresh Logs")
        self._diag_refresh_btn.setFixedHeight(26)
        self._diag_refresh_btn.setFont(_ui_font(8, bold=True))
        self._diag_refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._diag_refresh_btn.clicked.connect(self.refresh_diagnostics_view)
        self._diag_clear_btn = QPushButton("Clear Logs")
        self._diag_clear_btn.setFixedHeight(26)
        self._diag_clear_btn.setFont(_ui_font(8, bold=True))
        self._diag_clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._diag_clear_btn.clicked.connect(self._clear_diagnostics_view)
        drow.addWidget(self._diag_refresh_btn, stretch=1)
        drow.addWidget(self._diag_clear_btn, stretch=1)
        lay.addLayout(drow)

        self._add_accordion("diagnostics", "Diagnostics & Logs", "diag", "#A855F7", box)
        try:
            from core.subprocess_utils import subscribe_diagnostics
            subscribe_diagnostics(lambda entry: self._safe_emit_attr("_diag_sig", dict(entry)))
        except Exception:
            pass
        self.refresh_diagnostics_view()

    def _on_diag_entry(self, _entry: dict) -> None:
        if hasattr(self, "_sections") and "diagnostics" in self._sections:
            _, cont = self._sections["diagnostics"]
            if cont.isVisible():
                self.refresh_diagnostics_view()

    def refresh_diagnostics_view(self) -> None:
        if not hasattr(self, "_diag_log_view"):
            return
        try:
            from core.subprocess_utils import get_diagnostics_history
            items = get_diagnostics_history(limit=50)
            lines = [f"[{e['ts']}] [{e['level']}] {e['category']}: {e['message']}" for e in items]
            self._diag_log_view.setPlainText("\n".join(lines) if lines else "No diagnostic events recorded yet.")
        except Exception as exc:
            self._diag_log_view.setPlainText(f"Diagnostics unavailable: {exc}")

    def _clear_diagnostics_view(self) -> None:
        try:
            from core.subprocess_utils import clear_diagnostics_history
            clear_diagnostics_history()
            self.refresh_diagnostics_view()
        except Exception:
            pass

    # ── H. About NIMO (Project & Developer Identity) ──────────────────────────
    def _build_about_section(self) -> None:
        box = QWidget()
        box.setAutoFillBackground(False)
        box.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 4, 6, 10)
        lay.setSpacing(4)

        self._about_title_lbl = QLabel("NIMO (நிமோ) — Your Intelligent AI Companion")
        self._about_title_lbl.setFont(_ui_font(9, bold=True))
        self._about_title_lbl.setWordWrap(True)
        lay.addWidget(self._about_title_lbl)

        self._about_details_lbl = QLabel(
            "Project: NIMO (நிமோ)\n"
            "Tagline: Your Intelligent AI Companion\n"
            "Version: 2.0.0\n"
            "Creator: Boss Nithish\n"
            "Education: Third-Year B.Sc. Computer Science Student\n"
            "GitHub: github.com/Nithish598/NIMO-AI"
        )
        self._about_details_lbl.setFont(_ui_font(8))
        self._about_details_lbl.setWordWrap(True)
        lay.addWidget(self._about_details_lbl)

        self._add_accordion("about", "About NIMO", "about", "#38BDF8", box)

    # ── Theming & Glass Painting ─────────────────────────────────────────────
    def set_theme(self, theme: str) -> None:
        self._theme = theme
        self.close_btn.set_theme(theme)
        for hdr, _ in self._sections.values():
            hdr.set_theme(theme)
        for rb in (self._rb_male, self._rb_female, self._rb_dark, self._rb_light, self._mem_toggle):
            rb.set_theme(theme)
        self._apply_theme_styles()
        self.update()

    def _apply_theme_styles(self) -> None:
        th = GLASS_THEMES.get(self._theme, GLASS_THEMES["dark"])
        is_light = th["is_light"] == "1"
        self._title_lbl.setStyleSheet(f"color: {th['text']}; background: transparent;")
        self._mem_summary_lbl.setStyleSheet(f"color: {th['text_dim']}; background: transparent;")
        if hasattr(self, "_voice_status_lbl"):
            self._voice_status_lbl.setStyleSheet(f"color: {th['text_dim']}; background: transparent;")
        if hasattr(self, "_gmail_account_lbl"):
            self._gmail_account_lbl.setStyleSheet(f"color: {th['text_sub']}; background: transparent;")
            self._gmail_scope_lbl.setStyleSheet(f"color: {th['text_dim']}; background: transparent;")
        if hasattr(self, "_mem_storage_lbl"):
            self._mem_storage_lbl.setStyleSheet(f"color: {th['text_sub']}; background: transparent;")
        if hasattr(self, "_perf_hw_lbl"):
            self._perf_hw_lbl.setStyleSheet(f"color: {th['text_sub']}; background: transparent;")
            self._perf_diag_lbl.setStyleSheet(f"color: {th['text_dim']}; background: transparent;")
        if hasattr(self, "_api_mask_lbl"):
            self._api_mask_lbl.setStyleSheet(f"color: {th['text_sub']}; background: transparent;")
        if hasattr(self, "_about_title_lbl"):
            self._about_title_lbl.setStyleSheet(f"color: {th['accent_cyan']}; background: transparent;")
            self._about_details_lbl.setStyleSheet(f"color: {th['text_sub']}; background: transparent;")

        sep_col = "rgba(15,23,42,0.12)" if is_light else "rgba(255,255,255,0.12)"
        self._hdr_sep.setStyleSheet(f"background: {sep_col}; border: none;")
        for sep in self.findChildren(QFrame, "sec_sep"):
            sep.setStyleSheet(f"background: {sep_col}; border: none;")

        combo_bg = "rgba(255,255,255,180)" if is_light else "rgba(20,26,64,185)"
        combo_bd = "rgba(124,58,237,0.42)" if is_light else "rgba(148,163,184,0.34)"
        pop_bg = "#F8FAFF" if is_light else "#12163A"
        _combo_style = f"""
            QComboBox {{
                background: {combo_bg};
                color: {th['text']};
                border: 1px solid {combo_bd};
                border-radius: 16px;
                padding: 4px 14px;
            }}
            QComboBox:hover {{ border-color: {th['border_l']}; }}
            QComboBox::drop-down {{ border: none; width: 24px; }}
            QComboBox QAbstractItemView {{
                background: {pop_bg};
                color: {th['text']};
                border: 1px solid {th['border_m']};
                selection-background-color: #7C3AED;
                selection-color: #FFFFFF;
                outline: 0;
            }}
        """
        self._voice_combo.setStyleSheet(_combo_style)
        for _cb_attr in ("_mem_budget_combo", "_mem_cat_combo", "_perf_profile_combo", "_gmail_acct_combo"):
            if hasattr(self, _cb_attr):
                getattr(self, _cb_attr).setStyleSheet(_combo_style)

        if hasattr(self, "_diag_summary_lbl"):
            self._diag_summary_lbl.setStyleSheet(f"color: {th['text_dim']}; background: transparent;")
        if hasattr(self, "_diag_log_view"):
            self._diag_log_view.setStyleSheet(
                f"QTextEdit {{ background: {combo_bg}; color: {th['text_sub']}; "
                f"border: 1px solid {combo_bd}; border-radius: 10px; padding: 6px; }}"
            )

        edit_css = f"""
            QLineEdit {{
                background: {combo_bg};
                color: {th['text']};
                border: 1px solid {combo_bd};
                border-radius: 12px;
                padding: 4px 10px;
            }}
            QLineEdit:focus {{ border-color: {th['border_l']}; }}
        """
        for _ed_attr in ("_mem_search_edit", "_api_new_edit"):
            if hasattr(self, _ed_attr):
                getattr(self, _ed_attr).setStyleSheet(edit_css)

        pill_btn_css = f"""
            QPushButton {{
                background: {combo_bg};
                color: {th['text']};
                border: 1px solid {combo_bd};
                border-radius: 14px;
                padding: 4px 12px;
                text-align: left;
            }}
            QPushButton:hover {{ border-color: {th['border_r']}; }}
        """
        self._mem_manage_btn.setStyleSheet(pill_btn_css)

        compact_btn_css = f"""
            QPushButton {{
                background: {combo_bg};
                color: {th['text']};
                border: 1px solid {combo_bd};
                border-radius: 12px;
                padding: 2px 8px;
                text-align: center;
            }}
            QPushButton:hover {{ border-color: {th['border_l']}; }}
        """
        for _btn_attr in (
            "_mem_backup_btn",
            "_mem_restore_btn",
            "_mem_reset_cat_btn",
            "_perf_refresh_btn",
            "_api_eye_btn",
            "_api_save_btn",
            "_api_test_conn_btn",
            "_api_replace_btn",
            "_gmail_add_btn",
            "_gmail_manage_btn",
            "_gmail_reconnect_btn",
            "_gmail_test_btn",
            "_diag_refresh_btn",
            "_diag_clear_btn",
        ):
            if hasattr(self, _btn_attr):
                getattr(self, _btn_attr).setStyleSheet(compact_btn_css)

        subtle_danger_css = f"""
            QPushButton {{
                background: transparent;
                color: {th['text_sub']};
                border: 1px solid {combo_bd};
                border-radius: 12px;
                padding: 2px 10px;
            }}
            QPushButton:hover {{ color: #FB7185; border-color: #FB7185; }}
        """
        self._mem_clear_btn.setStyleSheet(subtle_danger_css)
        if hasattr(self, "_api_rm_btn"):
            self._api_rm_btn.setStyleSheet(subtle_danger_css)
        if hasattr(self, "_gmail_disconnect_btn"):
            self._gmail_disconnect_btn.setStyleSheet(subtle_danger_css)
        if hasattr(self, "_gmail_upgrade_btn"):
            self._gmail_upgrade_btn.setStyleSheet(pill_btn_css)

        scroll_css = f"""
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{ background: transparent; width: 4px; border: none; }}
            QScrollBar::handle:vertical {{
                background: qlineargradient(y1:0, y2:1, stop:0 {th['border_l']}, stop:1 {th['border_r']});
                border-radius: 2px; min-height: 20px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        """
        self._scroll.setStyleSheet(scroll_css)
        self._mem_scroll.setStyleSheet(scroll_css)

    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        paint_glass_surface(p, QRectF(0, 0, self.width(), self.height()), radius=18.0, theme_name=self._theme, glow_boost=0.25)
        p.end()

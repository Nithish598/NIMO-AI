"""
core/unified_media_panel.py — ULTRON Unified Smart Media & Information Center.

Reuses the existing ULTRON center content panel (directly below the live animated
UltronAvatar) with a dynamic QStackedWidget switching smoothly between:
  0. Briefing / Review text (hosts existing QTextEdit untouched)
  1. Image Gallery (async thumbnails, graceful broken-URL placeholders)
  2. Image Preview Viewer (large view, Prev/Next, source attribution, Download)
  3. Info & News Cards (summary, verification badge, image strip, clickable sources)
  4. Video Search Results (thumbnails, duration, Play in ULTRON / Open in Chrome)
  5. Mini Music Player (artwork, QMediaPlayer playback, seek/volume, multi-song picker)
  6. Loading / Error / Empty state

Preserves ULTRON's high-intensity RGB palette and never opens disconnected windows.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import html as _html
import os
import subprocess
import threading
import webbrowser
from typing import Any, Callable, Optional

_THUMB_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="media-thumb")

from PyQt6.QtCore import Qt, QTimer, QUrl, pyqtSignal, QSize
from PyQt6.QtGui import QPixmap, QFont, QDesktopServices
from PyQt6.QtWidgets import (
    QApplication, QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QRadioButton, QScrollArea, QSizePolicy, QSlider, QStackedWidget,
    QVBoxLayout, QWidget,
)

try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    _HAVE_MEDIA = True
except Exception:
    _HAVE_MEDIA = False

from core.smart_media_engine import (
    download_image,
    fetch_thumbnail_bytes,
    resolve_audio_stream,
    resolve_video_streams,
)

_BG = "#050817"
_CARD = "#0a1026"
_CARD_ALT = "#0d1634"
_CYAN = "#00E5FF"
_BLUE = "#006BFF"
_PURPLE = "#8B00FF"
_MAGENTA = "#FF00D4"
_GREEN = "#00FF88"
_RED = "#FF1744"
_AMBER = "#FFB800"
_TEXT = "#F0F6FF"
_DIM = "#8CA4CC"

# Phase 11: Bright, crisp Google/ChatGPT-style palette scoped ONLY to search/info/video feed
_FEED_BG = "#F8FAFC"
_FEED_CARD = "#FFFFFF"
_FEED_CARD_ALT = "#F1F5F9"
_FEED_BORDER = "#E2E8F0"
_FEED_BORDER_HOVER = "#2563EB"
_FEED_HEADING = "#0F172A"
_FEED_BODY = "#334155"
_FEED_MUTED = "#64748B"
_FEED_LINK = "#2563EB"
_FEED_SUCCESS = "#15803D"
_FEED_SUCCESS_BG = "#DCFCE7"
_FEED_ACCENT_BG = "#EFF6FF"
_FEED_ACCENT_BORDER = "#BFDBFE"
_FEED_WARN = "#B45309"
_FEED_WARN_BG = "#FEF3C7"
_FEED_ERR = "#B91C1C"


def _open_url_in_chrome(url: str) -> None:
    """Open a verified http(s) URL in Google Chrome when installed, falling back to default browser."""
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return
    try:
        from core.app_registry import find_chrome_exe
        chrome_exe = find_chrome_exe()
        if chrome_exe and os.path.isfile(chrome_exe):
            subprocess.Popen([chrome_exe, u], close_fds=True)
            return
    except Exception:
        pass
    try:
        webbrowser.open(u)
    except Exception:
        try:
            QDesktopServices.openUrl(QUrl(u))
        except Exception:
            pass


def _light_pill_btn(
    label: str,
    bg: str = "#EFF6FF",
    fg: str = "#1D4ED8",
    border: str = "#BFDBFE",
    hover_bg: str = "#DBEAFE",
) -> QPushButton:
    b = QPushButton(label)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
    b.setFixedHeight(26)
    b.setStyleSheet(f"""
        QPushButton {{
            background: {bg};
            color: {fg};
            border: 1px solid {border};
            border-radius: 7px;
            padding: 0 11px;
        }}
        QPushButton:hover {{
            background: {hover_bg};
            border-color: {fg};
        }}
    """)
    return b


def _pill_btn(label: str, border: str = _CYAN, bg: str = "rgba(0,40,90,190)", fg: str = "#FFFFFF") -> QPushButton:
    b = QPushButton(label)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
    b.setFixedHeight(24)
    b.setStyleSheet(f"""
        QPushButton {{
            background: {bg};
            color: {fg};
            border: 1.2px solid {border};
            border-radius: 6px;
            padding: 0 9px;
        }}
        QPushButton:hover {{
            background: rgba(0, 229, 255, 55);
            border-color: #FFFFFF;
        }}
    """)
    return b


def _fmt_ms(ms: int) -> str:
    s = max(0, int(ms // 1000))
    m, r = divmod(s, 60)
    return f"{m}:{r:02d}"


class _ElidedLabel(QLabel):
    """Single-line label that cleanly elides to fit compact mode and expands in fullscreen."""

    def __init__(self, text: str = "", parent: Optional[QWidget] = None):
        super().__init__(text, parent)
        self._full_text = text or ""
        self.setToolTip(self._full_text)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setText(self, text: str) -> None:
        self._full_text = text or ""
        self.setToolTip(self._full_text)
        self._apply_elide()

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._apply_elide()

    def _apply_elide(self) -> None:
        w = max(40, self.width() - 2)
        super().setText(self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, w))


class UnifiedMediaPanel(QWidget):
    """Unified multimedia & information stack mounted inside the existing content panel."""

    _thumb_ready = pyqtSignal(str, bytes)          # (tag_id, image_bytes)
    _download_done = pyqtSignal(bool, str)         # (ok, path_or_err)
    _music_resolved = pyqtSignal(str, str, str, str)  # (audio_url, title, artist, err)
    _video_resolved = pyqtSignal(str, str, str, str)  # (vid_url, aud_url, title, err)

    def __init__(
        self,
        text_display: QWidget,
        on_play_video: Optional[Callable[[str, str, bool, str], None]] = None,
        on_before_music_play: Optional[Callable[[], None]] = None,
        on_title_update: Optional[Callable[[str], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        on_followup_query: Optional[Callable[[str], None]] = None,
        on_toggle_fullscreen: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._on_play_video = on_play_video
        self._on_before_music_play = on_before_music_play
        self._on_title_update = on_title_update
        self._on_log = on_log
        self._on_followup_query = on_followup_query
        self._on_toggle_fullscreen = on_toggle_fullscreen

        self._thumb_targets: dict[str, tuple[QLabel, int, int]] = {}
        self._images: list[dict[str, Any]] = []
        self._image_idx: int = 0
        self._info_payload: dict[str, Any] = {}
        self._videos: list[dict[str, Any]] = []
        self._video_idx: int = -1
        self._music_items: list[dict[str, Any]] = []
        self._music_idx: int = -1
        self._music_cards: list[tuple[QFrame, QLabel, QLabel, QLabel]] = []
        self._music_in_fullscreen: bool = False
        self._current_music_url: str = ""
        self._music_seq: int = 0
        self._music_gen: int = 0
        self._video_req_seq: int = 0

        self._thumb_ready.connect(self._apply_thumb)
        self._download_done.connect(self._on_download_finished)
        self._music_resolved.connect(self._start_music_playback)
        self._video_resolved.connect(self._on_video_stream_ready)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        # Compact mode switcher strip (visible whenever multimedia content is loaded)
        self._mode_bar = QWidget()
        self._mode_bar.setStyleSheet("background: transparent;")
        mb = QHBoxLayout(self._mode_bar)
        mb.setContentsMargins(2, 0, 2, 0)
        mb.setSpacing(6)
        self._badge = QLabel("BRIEFING")
        self._badge.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        self._badge.setStyleSheet(
            f"color: {_CYAN}; background: rgba(0,229,255,25); "
            f"border: 1px solid {_CYAN}; border-radius: 4px; padding: 1px 7px;"
        )
        mb.addWidget(self._badge)
        self._status_lbl = QLabel("")
        self._status_lbl.setFont(QFont("Segoe UI", 8))
        self._status_lbl.setStyleSheet(f"color: {_DIM}; background: transparent;")
        mb.addWidget(self._status_lbl, stretch=1)
        self._back_info_btn = _pill_btn("← INFO", _PURPLE)
        self._back_info_btn.clicked.connect(lambda: self._switch_page(3, "INFO & NEWS"))
        self._back_info_btn.hide()
        mb.addWidget(self._back_info_btn)
        self._mode_bar.hide()
        root.addWidget(self._mode_bar)

        self._stack = QStackedWidget()
        root.addWidget(self._stack, stretch=1)

        # Page 0: existing QTextEdit (100% preserved)
        self._stack.addWidget(text_display)
        # Page 1: Image Gallery
        self._stack.addWidget(self._build_gallery_page())
        # Page 2: Image Preview Viewer
        self._stack.addWidget(self._build_viewer_page())
        # Page 3: Info & News View
        self._stack.addWidget(self._build_info_page())
        # Page 4: Video Search Results
        self._stack.addWidget(self._build_video_page())
        # Page 5: Mini Music Player
        self._stack.addWidget(self._build_music_page())
        # Page 6: Loading / Error / Empty
        self._stack.addWidget(self._build_state_page())

        # Audio player for Mini Music Player (created lazily & disposed per song
        # to eliminate Qt 6.12 FFmpeg reuse crashes on back-to-back songs)
        self._music_audio = None
        self._music_player = None

    # ── Page Builders ─────────────────────────────────────────────────────────
    def _build_gallery_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"""
            QScrollArea {{ background: {_FEED_BG}; border: none; border-radius: 10px; }}
            QScrollBar:vertical {{ background: {_FEED_BG}; width: 7px; }}
            QScrollBar::handle:vertical {{ background: #CBD5E1; border-radius: 3px; }}
            QScrollBar::handle:vertical:hover {{ background: #94A3B8; }}
        """)
        host = QWidget()
        host.setStyleSheet(f"background: {_FEED_BG};")
        self._gallery_grid = QGridLayout(host)
        self._gallery_grid.setContentsMargins(10, 10, 10, 10)
        self._gallery_grid.setSpacing(10)
        scroll.setWidget(host)
        return scroll

    def _build_viewer_page(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet(f"background: {_BG};")
        v = QVBoxLayout(w)
        v.setContentsMargins(6, 4, 6, 4)
        v.setSpacing(5)

        self._viewer_img = QLabel("Loading image…")
        self._viewer_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._viewer_img.setMinimumHeight(130)
        self._viewer_img.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._viewer_img.setCursor(Qt.CursorShape.PointingHandCursor)
        self._viewer_img.setToolTip("Click or use Fullscreen to expand")
        self._viewer_img.mouseDoubleClickEvent = lambda _e: self._open_image_fullscreen()
        self._viewer_img.setStyleSheet(
            f"background: #030510; color: {_DIM}; border: 1.5px solid {_CYAN}; border-radius: 8px;"
        )
        v.addWidget(self._viewer_img, stretch=1)

        self._viewer_caption = QLabel("")
        self._viewer_caption.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        self._viewer_caption.setStyleSheet(f"color: {_TEXT}; background: transparent;")
        self._viewer_caption.setWordWrap(True)
        v.addWidget(self._viewer_caption)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        b_gal = _pill_btn("⊞ GALLERY", _PURPLE)
        b_gal.clicked.connect(lambda: self._switch_page(1, "IMAGES"))
        b_prev = _pill_btn("◀ PREV", _CYAN)
        b_prev.clicked.connect(lambda: self._step_image(-1))
        b_next = _pill_btn("NEXT ▶", _CYAN)
        b_next.clicked.connect(lambda: self._step_image(1))
        self._viewer_fs_btn = _pill_btn("⛶ FULLSCREEN", _MAGENTA, bg="rgba(70,10,85,220)")
        self._viewer_fs_btn.clicked.connect(self._open_image_fullscreen)
        self._viewer_src_btn = _pill_btn("🌐 SOURCE", _BLUE)
        self._viewer_src_btn.clicked.connect(self._open_current_image_source)
        self._viewer_dl_btn = _pill_btn("⬇ DOWNLOAD", _GREEN, bg="rgba(0,70,40,210)")
        self._viewer_dl_btn.clicked.connect(self._download_current_image)
        self._viewer_counter = QLabel("")
        self._viewer_counter.setFont(QFont("Segoe UI", 8))
        self._viewer_counter.setStyleSheet(f"color: {_DIM}; background: transparent;")

        for ctrl in (b_gal, b_prev, b_next):
            bar.addWidget(ctrl)
        bar.addStretch(1)
        bar.addWidget(self._viewer_counter)
        bar.addWidget(self._viewer_fs_btn)
        bar.addWidget(self._viewer_src_btn)
        bar.addWidget(self._viewer_dl_btn)
        v.addLayout(bar)
        self._fs_img_win = None
        return w

    def _build_info_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("""
            QScrollArea { background: #FFFFFF; border: 1px solid #E5E7EB; border-radius: 12px; }
            QScrollBar:vertical { background: #FFFFFF; width: 8px; margin: 4px 2px; }
            QScrollBar::handle:vertical { background: #D1D5DB; border-radius: 4px; min-height: 28px; }
            QScrollBar::handle:vertical:hover { background: #9CA3AF; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; border: none; }
        """)
        self._info_host = QWidget()
        self._info_host.setStyleSheet("background: #FFFFFF;")
        self._info_lay = QVBoxLayout(self._info_host)
        self._info_lay.setContentsMargins(24, 18, 24, 24)
        self._info_lay.setSpacing(14)
        scroll.setWidget(self._info_host)
        self._info_scroll = scroll
        return scroll

    def _build_video_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"""
            QScrollArea {{ background: {_FEED_BG}; border: 1px solid {_FEED_BORDER}; border-radius: 10px; }}
            QScrollBar:vertical {{ background: {_FEED_BG}; width: 7px; }}
            QScrollBar::handle:vertical {{ background: #CBD5E1; border-radius: 3px; }}
            QScrollBar::handle:vertical:hover {{ background: #94A3B8; }}
        """)
        self._video_host = QWidget()
        self._video_host.setStyleSheet(f"background: {_FEED_BG};")
        self._video_lay = QVBoxLayout(self._video_host)
        self._video_lay.setContentsMargins(12, 10, 12, 12)
        self._video_lay.setSpacing(9)
        scroll.setWidget(self._video_host)
        return scroll

    def _build_music_page(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet(f"background: {_BG};")
        v = QVBoxLayout(w)
        v.setContentsMargins(8, 6, 8, 6)
        v.setSpacing(6)

        # Now-playing card
        card = QFrame()
        card.setStyleSheet(f"""
            QFrame {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0b1438, stop:0.6 #1c083b, stop:1 #071936);
                border: 1.5px solid {_MAGENTA};
                border-radius: 10px;
            }}
        """)
        cl = QHBoxLayout(card)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.setSpacing(10)

        self._music_art = QLabel("♪")
        self._music_art.setFixedSize(76, 76)
        self._music_art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._music_art.setFont(QFont("Segoe UI", 24))
        self._music_art.setStyleSheet(
            f"background: #060a1e; color: {_CYAN}; border: 1.5px solid {_CYAN}; border-radius: 8px;"
        )
        cl.addWidget(self._music_art)

        meta = QVBoxLayout()
        meta.setSpacing(3)
        self._music_title = QLabel("Select a song to play")
        self._music_title.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        self._music_title.setStyleSheet(f"color: {_TEXT}; background: transparent; border: none;")
        self._music_title.setWordWrap(True)
        meta.addWidget(self._music_title)

        self._music_artist = QLabel("ULTRON Mini Music Player")
        self._music_artist.setFont(QFont("Segoe UI", 8))
        self._music_artist.setStyleSheet(f"color: {_CYAN}; background: transparent; border: none;")
        meta.addWidget(self._music_artist)

        # Progress slider + timestamps
        pr = QHBoxLayout()
        self._music_pos_lbl = QLabel("0:00")
        self._music_pos_lbl.setFont(QFont("Consolas", 8))
        self._music_pos_lbl.setStyleSheet(f"color: {_DIM}; background: transparent; border: none;")
        self._music_seek = QSlider(Qt.Orientation.Horizontal)
        self._music_seek.setRange(0, 1000)
        self._music_seek.sliderMoved.connect(self._seek_music)
        self._music_seek.setStyleSheet(f"""
            QSlider::groove:horizontal {{ height: 4px; background: #1e2a50; border-radius: 2px; }}
            QSlider::sub-page:horizontal {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {_CYAN}, stop:1 {_MAGENTA}); border-radius: 2px; }}
            QSlider::handle:horizontal {{ width: 10px; height: 10px; margin: -3px 0; background: #fff; border-radius: 5px; }}
        """)
        self._music_dur_lbl = QLabel("0:00")
        self._music_dur_lbl.setFont(QFont("Consolas", 8))
        self._music_dur_lbl.setStyleSheet(f"color: {_DIM}; background: transparent; border: none;")
        pr.addWidget(self._music_pos_lbl)
        pr.addWidget(self._music_seek, stretch=1)
        pr.addWidget(self._music_dur_lbl)
        meta.addLayout(pr)

        # Controls row
        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        self._music_play_btn = _pill_btn("▶ PLAY", _GREEN, bg="rgba(0,75,45,220)")
        self._music_play_btn.clicked.connect(self._toggle_music_play)
        self._music_stop_btn = _pill_btn("■ STOP", _RED, bg="rgba(90,15,28,200)")
        self._music_stop_btn.clicked.connect(self.stop_music)
        self._music_ext_btn = _pill_btn("🌐 CHROME", _BLUE)
        self._music_ext_btn.clicked.connect(self._open_music_external)
        self._music_fs_btn = _pill_btn("⛶ FULLSCREEN", _CYAN, bg="rgba(0,48,105,220)")
        self._music_fs_btn.setToolTip("Expand / exit fullscreen music player (ESC to exit)")
        self._music_fs_btn.clicked.connect(self._handle_music_fullscreen_click)
        vol_lbl = QLabel("🔊")
        vol_lbl.setStyleSheet("color: #fff; background: transparent; border: none;")
        self._music_vol = QSlider(Qt.Orientation.Horizontal)
        self._music_vol.setRange(0, 100)
        self._music_vol.setValue(75)
        self._music_vol.setFixedWidth(72)
        self._music_vol.valueChanged.connect(lambda val: self._music_audio and self._music_audio.setVolume(val / 100.0))
        ctrl.addWidget(self._music_play_btn)
        ctrl.addWidget(self._music_stop_btn)
        ctrl.addWidget(self._music_ext_btn)
        ctrl.addWidget(self._music_fs_btn)
        ctrl.addStretch(1)
        ctrl.addWidget(vol_lbl)
        ctrl.addWidget(self._music_vol)
        meta.addLayout(ctrl)

        cl.addLayout(meta, stretch=1)
        v.addWidget(card)

        # Dark glassmorphic recommendations header (harmonized with Now Playing card)
        rec_bar = QHBoxLayout()
        rec_bar.setContentsMargins(2, 2, 2, 0)
        rec_bar.setSpacing(8)
        rec_hdr = QLabel("UP NEXT & RECOMMENDED TRACKS")
        rec_hdr.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        rec_hdr.setStyleSheet(f"color: {_CYAN}; background: transparent; letter-spacing: 0.7px;")
        rec_bar.addWidget(rec_hdr)
        self._music_rec_count = QLabel("0 tracks")
        self._music_rec_count.setFont(QFont("Segoe UI", 7, QFont.Weight.DemiBold))
        self._music_rec_count.setStyleSheet(
            "color: #93C5FD; background: rgba(0,229,255,18); "
            "border: 1px solid rgba(0,229,255,55); border-radius: 8px; padding: 1px 8px;"
        )
        rec_bar.addWidget(self._music_rec_count)
        rec_bar.addStretch(1)
        v.addLayout(rec_bar)

        # Expandable dark glass recommendation cards (fills fullscreen smoothly — no 130px cap!)
        self._music_scroll = QScrollArea()
        self._music_scroll.setWidgetResizable(True)
        self._music_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._music_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._music_scroll.setMinimumHeight(110)
        self._music_scroll.setStyleSheet(f"""
            QScrollArea {{
                background: #060b1f;
                border: 1px solid #1e2a54;
                border-radius: 10px;
            }}
            QScrollBar:vertical {{
                background: #060b1f;
                width: 6px;
                margin: 4px 2px;
                border: none;
            }}
            QScrollBar::handle:vertical {{
                background: rgba(0, 229, 255, 95);
                border-radius: 3px;
                min-height: 24px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {_CYAN};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0; border: none;
            }}
        """)
        self._music_rec_host = QWidget()
        self._music_rec_host.setStyleSheet("background: #060b1f;")
        self._music_rec_lay = QVBoxLayout(self._music_rec_host)
        self._music_rec_lay.setContentsMargins(8, 8, 8, 8)
        self._music_rec_lay.setSpacing(6)
        self._music_scroll.setWidget(self._music_rec_host)
        v.addWidget(self._music_scroll, stretch=1)
        return w

    def _build_state_page(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet(f"background: {_FEED_BG}; border: 1px solid {_FEED_BORDER}; border-radius: 10px;")
        v = QVBoxLayout(w)
        v.setContentsMargins(20, 20, 20, 20)
        self._state_card = QFrame()
        self._state_card.setStyleSheet(f"""
            QFrame {{
                background: {_FEED_CARD};
                border: 1px solid {_FEED_BORDER};
                border-radius: 10px;
            }}
        """)
        scl = QVBoxLayout(self._state_card)
        scl.setContentsMargins(18, 18, 18, 18)
        self._state_msg = QLabel("Loading…")
        self._state_msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._state_msg.setWordWrap(True)
        self._state_msg.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
        self._state_msg.setStyleSheet(f"color: {_FEED_HEADING}; background: transparent; border: none;")
        scl.addWidget(self._state_msg)
        v.addStretch(1)
        v.addWidget(self._state_card)
        v.addStretch(1)
        return w

    # ── Helpers ───────────────────────────────────────────────────────────────
    def _switch_page(self, idx: int, badge_text: str, status: str = "") -> None:
        self._stack.setCurrentIndex(idx)
        self._badge.setText(badge_text)
        if status:
            self._status_lbl.setText(status)
        self._mode_bar.setVisible(idx != 0)
        self._back_info_btn.setVisible(idx == 2 and bool(self._info_payload.get("articles") or self._info_payload.get("summary")))

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

    def _fetch_thumb_async(self, tag: str, url: str, target_lbl: QLabel, w: int, h: int) -> None:
        self._thumb_targets[tag] = (target_lbl, w, h)
        def _worker():
            if tag not in self._thumb_targets:
                return
            data = fetch_thumbnail_bytes(url)
            if tag in self._thumb_targets:
                try:
                    self._thumb_ready.emit(tag, data)
                except RuntimeError:
                    pass
        try:
            _THUMB_POOL.submit(_worker)
        except RuntimeError:
            pass

    def _apply_thumb(self, tag: str, data: bytes) -> None:
        entry = self._thumb_targets.pop(tag, None)
        if not entry:
            return
        lbl, w, h = entry
        try:
            if not data:
                lbl.setText("Image\nunavailable")
                return
            pix = QPixmap()
            if pix.loadFromData(data):
                scaled = pix.scaled(
                    QSize(w, h),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding if w == h else Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                lbl.setPixmap(scaled)
                lbl.setText("")
            else:
                lbl.setText("Invalid\nimage")
        except RuntimeError:
            pass  # Widget destroyed before async fetch finished

    def _log(self, msg: str) -> None:
        if self._on_log:
            try:
                self._on_log(msg)
            except Exception:
                pass

    # ── Public Display Modes ──────────────────────────────────────────────────
    def show_text_mode(self, title: str = "BRIEFING") -> None:
        self._switch_page(0, title)

    def show_loading(self, message: str = "Searching…") -> None:
        self._state_msg.setStyleSheet(f"color: {_FEED_LINK}; background: transparent; border: none;")
        self._state_msg.setText(f"Searching…  {message}")
        self._switch_page(6, "LOADING", message)
        if self._on_title_update:
            self._on_title_update(message[:110])

    def show_error(self, message: str) -> None:
        self._state_msg.setStyleSheet(f"color: {_FEED_ERR}; background: transparent; border: none;")
        self._state_msg.setText(message)
        self._switch_page(6, "NOTICE", "")

    def show_images(self, query: str, items: list[dict[str, Any]], error: str = "") -> None:
        self._thumb_targets.clear()
        self._clear_layout(self._gallery_grid)
        self._images = list(items or [])
        if self._on_title_update:
            self._on_title_update(f"IMAGES — {query}")
        if not self._images:
            self.show_error(error or f"No real photographs found for '{query}'.")
            return

        cols = 4
        for idx, it in enumerate(self._images):
            r, c = divmod(idx, cols)
            card = QFrame()
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card.setStyleSheet(f"""
                QFrame {{
                    background: {_FEED_CARD};
                    border: 1px solid {_FEED_BORDER};
                    border-radius: 10px;
                }}
                QFrame:hover {{
                    border: 1.5px solid {_FEED_BORDER_HOVER};
                    background: {_FEED_ACCENT_BG};
                }}
            """)
            cl = QVBoxLayout(card)
            cl.setContentsMargins(6, 6, 6, 6)
            cl.setSpacing(4)

            img_lbl = QLabel("Loading…")
            img_lbl.setFixedSize(132, 92)
            img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            img_lbl.setStyleSheet(f"color: {_FEED_MUTED}; background: {_FEED_CARD_ALT}; border: 1px solid {_FEED_BORDER}; border-radius: 6px;")
            cl.addWidget(img_lbl, alignment=Qt.AlignmentFlag.AlignCenter)

            cap = QLabel(str(it.get("source_name") or "Web")[:24])
            cap.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            cap.setStyleSheet(f"color: {_FEED_BODY}; background: transparent; border: none;")
            cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cl.addWidget(cap)

            card.mousePressEvent = lambda _e, i=idx: self._open_image_viewer(i)
            self._gallery_grid.addWidget(card, r, c)
            self._fetch_thumb_async(f"gal_{idx}", it.get("thumb_url") or it.get("image_url", ""), img_lbl, 132, 92)

        self._switch_page(1, "IMAGES", f"{len(self._images)} photos for '{query}'")

    def _open_image_viewer(self, idx: int) -> None:
        if not self._images:
            return
        self._image_idx = max(0, min(len(self._images) - 1, idx))
        it = self._images[self._image_idx]
        self._viewer_img.clear()
        self._viewer_img.setText("Loading full image…")
        title = str(it.get("title") or "Image")
        src = str(it.get("source_name") or "")
        dims = f"  ({it.get('width')}×{it.get('height')})" if it.get("width") and it.get("height") else ""
        self._viewer_caption.setText(f"{title[:100]}  •  {src}{dims}")
        self._viewer_counter.setText(f"{self._image_idx + 1} / {len(self._images)}")
        self._viewer_dl_btn.setText("⬇ DOWNLOAD")
        self._switch_page(2, "PREVIEW", src)
        self._fetch_thumb_async(
            f"view_{self._image_idx}_{id(it)}",
            it.get("image_url") or it.get("thumb_url", ""),
            self._viewer_img,
            620,
            260,
        )

    def _step_image(self, delta: int) -> None:
        if self._images:
            self._open_image_viewer((self._image_idx + delta) % len(self._images))
            if self._fs_img_win is not None and self._fs_img_win.isVisible():
                self._refresh_fullscreen_image()

    def _open_image_fullscreen(self) -> None:
        """Open the current image in a sleek borderless fullscreen viewer (ESC / Arrows)."""
        if not self._images:
            return
        if self._fs_img_win is not None:
            self._fs_img_win.showFullScreen()
            self._refresh_fullscreen_image()
            return

        panel = self

        class _FSImageWindow(QWidget):
            def keyPressEvent(self, ev):
                if ev.key() in (Qt.Key.Key_Escape, Qt.Key.Key_F11):
                    self.close()
                elif ev.key() == Qt.Key.Key_Left:
                    panel._step_image(-1)
                elif ev.key() == Qt.Key.Key_Right:
                    panel._step_image(1)
                else:
                    super().keyPressEvent(ev)

            def resizeEvent(self, ev):
                super().resizeEvent(ev)
                panel._refresh_fullscreen_image()

        fs = _FSImageWindow()
        fs.setWindowTitle("ULTRON Image Viewer")
        fs.setStyleSheet("background: #020308;")
        lay = QVBoxLayout(fs)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)

        self._fs_img_lbl = QLabel("Loading full resolution…")
        self._fs_img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._fs_img_lbl.setStyleSheet("background: transparent; color: #8CA4CC;")
        lay.addWidget(self._fs_img_lbl, stretch=1)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(8)
        b_prev = _pill_btn("◀ PREV", _CYAN)
        b_prev.clicked.connect(lambda: self._step_image(-1))
        b_next = _pill_btn("NEXT ▶", _CYAN)
        b_next.clicked.connect(lambda: self._step_image(1))
        self._fs_img_cap = QLabel("")
        self._fs_img_cap.setStyleSheet(f"color: {_TEXT}; font-size: 11px; background: transparent;")
        b_dl = _pill_btn("⬇ DOWNLOAD", _GREEN, bg="rgba(0,70,40,220)")
        b_dl.clicked.connect(self._download_current_image)
        b_src = _pill_btn("🌐 SOURCE", _BLUE)
        b_src.clicked.connect(self._open_current_image_source)
        b_close = _pill_btn("✕ CLOSE [ESC]", _RED, bg="rgba(90,15,28,220)")
        b_close.clicked.connect(fs.close)
        ctrl.addWidget(b_prev)
        ctrl.addWidget(b_next)
        ctrl.addSpacing(8)
        ctrl.addWidget(self._fs_img_cap, stretch=1)
        ctrl.addWidget(b_src)
        ctrl.addWidget(b_dl)
        ctrl.addWidget(b_close)
        lay.addLayout(ctrl)

        self._fs_img_win = fs
        fs.showFullScreen()
        self._refresh_fullscreen_image()

    def _refresh_fullscreen_image(self) -> None:
        if self._fs_img_win is None or not self._images:
            return
        it = self._images[self._image_idx]
        w = max(400, self._fs_img_win.width() - 48)
        h = max(300, self._fs_img_win.height() - 96)
        self._fs_img_cap.setText(
            f"{self._image_idx + 1} / {len(self._images)}  •  {str(it.get('title') or '')[:90]}  •  {it.get('source_name','')}"
        )
        self._fs_img_lbl.clear()
        self._fs_img_lbl.setText("Loading full image…")
        self._fetch_thumb_async(
            f"fs_{self._image_idx}_{id(it)}",
            it.get("image_url") or it.get("thumb_url", ""),
            self._fs_img_lbl,
            w,
            h,
        )

    def _open_current_image_source(self) -> None:
        if not self._images:
            return
        src = str(self._images[self._image_idx].get("source_url") or self._images[self._image_idx].get("image_url") or "")
        if src.startswith("http"):
            _open_url_in_chrome(src)

    def _download_current_image(self) -> None:
        if not self._images:
            return
        it = self._images[self._image_idx]
        self._viewer_dl_btn.setText("Saving…")
        def _dl():
            ok, msg = download_image(it.get("image_url", ""), it.get("title") or "ultron_image")
            self._download_done.emit(ok, msg)
        threading.Thread(target=_dl, daemon=True).start()

    def _on_download_finished(self, ok: bool, msg: str) -> None:
        if ok:
            self._viewer_dl_btn.setText("✓ SAVED")
            self._status_lbl.setText(f"Saved: {msg}")
            self._log(f"SYS: Image downloaded → {msg}")
        else:
            self._viewer_dl_btn.setText("✕ FAILED")
            self._status_lbl.setText(msg[:70])
            self._log(f"ERR: {msg}")

    def _build_bright_video_card(
        self,
        idx: int,
        it: dict[str, Any],
        tag_prefix: str = "vid",
    ) -> QFrame:
        """Phase 11 & 12: Clean bright Google/ChatGPT-style video & music recommendation card."""
        card = QFrame()
        card.setStyleSheet(f"""
            QFrame {{
                background: {_FEED_CARD};
                border: 1px solid {_FEED_BORDER};
                border-radius: 10px;
            }}
            QFrame:hover {{
                border: 1.5px solid {_FEED_BORDER_HOVER};
                background: #FCFDFF;
            }}
        """)
        cl = QHBoxLayout(card)
        cl.setContentsMargins(10, 8, 12, 8)
        cl.setSpacing(12)

        tl = QLabel("▶")
        tl.setFixedSize(128, 74)
        tl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tl.setFont(QFont("Segoe UI", 16, QFont.Weight.Bold))
        tl.setStyleSheet(
            f"background: {_FEED_CARD_ALT}; color: {_FEED_LINK}; "
            f"border: 1px solid {_FEED_BORDER}; border-radius: 7px;"
        )
        cl.addWidget(tl, alignment=Qt.AlignmentFlag.AlignTop)
        if it.get("thumb_url"):
            self._fetch_thumb_async(f"{tag_prefix}_{idx}", it["thumb_url"], tl, 128, 74)

        meta = QVBoxLayout()
        meta.setSpacing(4)
        t = QLabel(str(it.get("title") or "Video"))
        t.setWordWrap(True)
        t.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        t.setStyleSheet(f"color: {_FEED_HEADING}; background: transparent; border: none;")
        meta.addWidget(t)

        sub_parts = [p for p in (it.get("source") or "YouTube", it.get("channel") or it.get("artist"), it.get("duration")) if p]
        s = QLabel("  •  ".join(str(p) for p in sub_parts))
        s.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
        s.setStyleSheet(f"color: {_FEED_MUTED}; background: transparent; border: none;")
        meta.addWidget(s)

        desc = str(it.get("description") or "").strip()
        if desc:
            dl = QLabel(desc[:145])
            dl.setWordWrap(True)
            dl.setFont(QFont("Segoe UI", 8))
            dl.setStyleSheet(f"color: {_FEED_BODY}; background: transparent; border: none;")
            meta.addWidget(dl)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        bp = _light_pill_btn(
            "▶ Play in ULTRON",
            bg=_FEED_SUCCESS_BG,
            fg=_FEED_SUCCESS,
            border="#86EFAC",
            hover_bg="#BBF7D0",
        )
        bp.clicked.connect(lambda _c=False, i=idx, v=it: self._play_video_at(i, v))
        bc = _light_pill_btn(
            "↗ Open in Chrome",
            bg=_FEED_ACCENT_BG,
            fg=_FEED_LINK,
            border=_FEED_ACCENT_BORDER,
            hover_bg="#DBEAFE",
        )
        bc.clicked.connect(lambda _c=False, u=it.get("url", ""): _open_url_in_chrome(u))
        btns.addWidget(bp)
        btns.addWidget(bc)
        btns.addStretch(1)
        meta.addLayout(btns)

        cl.addLayout(meta, stretch=1)
        return card

    # ── ChatGPT-Style Bright-White Search Results Helpers ─────────────────────
    @staticmethod
    def _chatgpt_source_chip(label: str, url: str) -> QPushButton:
        b = QPushButton(f"{label} ↗")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
        b.setFixedHeight(24)
        b.setStyleSheet("""
            QPushButton {
                background: #F3F4F6;
                color: #374151;
                border: 1px solid #E5E7EB;
                border-radius: 12px;
                padding: 0 10px;
            }
            QPushButton:hover {
                background: #E5E7EB;
                color: #111827;
                border-color: #D1D5DB;
            }
        """)
        b.clicked.connect(lambda _c=False, u=url: _open_url_in_chrome(u))
        return b

    @staticmethod
    def _chatgpt_divider() -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFixedHeight(1)
        line.setStyleSheet("background: #F1F5F9; border: none;")
        return line

    @staticmethod
    def _detect_code_example(query: str) -> Optional[tuple[str, str, str]]:
        """Provide a crisp illustrative starter snippet for programming language queries (ChatGPT style)."""
        ql = (query or "").lower()
        if not any(k in ql for k in ("what is ", "explain ", "about ", "learn ", "tutorial", "basics", "example")):
            return None
        if "python" in ql and "snake" not in ql:
            return ("Python", 'print("Hello Nithish!")\n\n# Simple list & loop\nfor topic in ["AI", "Web", "Automation"]:\n    print("Python powers:", topic)', "Hello Nithish!\nPython powers: AI\nPython powers: Web\nPython powers: Automation")
        if "javascript" in ql or "js " in ql:
            return ("JavaScript", 'const name = "Nithish";\nconsole.log(`Hello ${name}!`);', "Hello Nithish!")
        if "java" in ql and "javascript" not in ql:
            return ("Java", 'public class Main {\n    public static void main(String[] args) {\n        System.out.println("Hello Nithish!");\n    }\n}', "Hello Nithish!")
        if "html" in ql:
            return ("HTML", '<h1>Hello Nithish!</h1>\n<p>Welcome to web development.</p>', "Rendered Heading: Hello Nithish!")
        if "sql" in ql:
            return ("SQL", "SELECT name, price\nFROM products\nWHERE price <= 30000\nORDER BY price ASC;", "Returns matching products under ₹30,000.")
        return None

    def _build_chatgpt_gold_section(self, live_card: dict[str, Any]) -> QFrame:
        wrap = QFrame()
        wrap.setStyleSheet("""
            QFrame {
                background: #FFFFFF;
                border: 1px solid #E5E7EB;
                border-radius: 14px;
            }
        """)
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(16, 14, 16, 14)
        wl.setSpacing(10)

        top = QHBoxLayout()
        title_l = QLabel(f"🪙  Live Gold Rate — {live_card.get('city', 'India')}")
        title_l.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        title_l.setStyleSheet("color: #0D0D0D; background: transparent; border: none;")
        top.addWidget(title_l, stretch=1)

        upd = QLabel(f"{live_card.get('published_date', '')}  •  {live_card.get('unit', 'per 1 gram')}")
        upd.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
        upd.setStyleSheet("color: #15803D; background: #DCFCE7; border: none; border-radius: 9px; padding: 3px 10px;")
        top.addWidget(upd)
        wl.addLayout(top)

        r1 = (live_card.get("rates") or {}).get("1g") or {}
        r10 = (live_card.get("rates") or {}).get("10g") or {}
        cards_row = QHBoxLayout()
        cards_row.setSpacing(10)
        for karat, subtitle, badge_txt in (
            ("24K", "99.9% Pure Gold (1g)", "Purest"),
            ("22K", "91.6% Jewellery Gold (1g)", "Jewellery"),
            ("18K", "75% Gold (1g)", "18 Karat"),
        ):
            val = str(r1.get(karat) or "N/A")
            c = QFrame()
            c.setStyleSheet("QFrame { background: #F9FAFB; border: 1px solid #E5E7EB; border-radius: 12px; }")
            cl = QVBoxLayout(c)
            cl.setContentsMargins(14, 10, 14, 10)
            cl.setSpacing(4)

            bh = QHBoxLayout()
            kl = QLabel(f"{karat} Gold")
            kl.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
            kl.setStyleSheet("color: #111827; background: transparent; border: none;")
            bh.addWidget(kl)
            bh.addStretch(1)
            bp = QLabel(badge_txt)
            bp.setFont(QFont("Segoe UI", 7, QFont.Weight.DemiBold))
            bp.setStyleSheet("color: #15803D; background: #DCFCE7; border: none; border-radius: 7px; padding: 2px 7px;")
            bh.addWidget(bp)
            cl.addLayout(bh)

            vl = QLabel(val)
            vl.setFont(QFont("Segoe UI", 14, QFont.Weight.Bold))
            vl.setStyleSheet("color: #047857; background: transparent; border: none;")
            cl.addWidget(vl)

            sl_lbl = QLabel(subtitle + (f"  •  10g: {r10[karat]}" if r10.get(karat) else ""))
            sl_lbl.setWordWrap(True)
            sl_lbl.setFont(QFont("Segoe UI", 8))
            sl_lbl.setStyleSheet("color: #6B7280; background: transparent; border: none;")
            cl.addWidget(sl_lbl)
            cards_row.addWidget(c, stretch=1)
        wl.addLayout(cards_row)

        src_u = str(live_card.get("source_url") or "").strip()
        if src_u.startswith("http"):
            sr = QHBoxLayout()
            sl = QLabel("Source:")
            sl.setFont(QFont("Segoe UI", 8))
            sl.setStyleSheet("color: #6B7280; background: transparent; border: none;")
            sr.addWidget(sl)
            sr.addWidget(self._chatgpt_source_chip("GoodReturns India", src_u))
            sr.addStretch(1)
            wl.addLayout(sr)
        return wrap

    def _build_chatgpt_product_card(self, idx: int, prod: dict[str, Any]) -> QWidget:
        """ChatGPT-style clean horizontal product recommendation row (photo + badge + bold price + bullet specs + source chip)."""
        row = QWidget()
        row.setStyleSheet("background: #FFFFFF;")
        rl = QHBoxLayout(row)
        rl.setContentsMargins(2, 10, 2, 10)
        rl.setSpacing(16)

        # Left rounded white product photo frame
        img_frame = QFrame()
        img_frame.setFixedSize(112, 112)
        img_frame.setStyleSheet("QFrame { background: #F9FAFB; border: 1px solid #E5E7EB; border-radius: 14px; }")
        ifl = QVBoxLayout(img_frame)
        ifl.setContentsMargins(6, 6, 6, 6)
        img_lbl = QLabel("📱")
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_lbl.setFont(QFont("Segoe UI", 24))
        img_lbl.setStyleSheet("color: #9CA3AF; background: transparent; border: none;")
        ifl.addWidget(img_lbl)
        rl.addWidget(img_frame, alignment=Qt.AlignmentFlag.AlignTop)

        im_url = str(prod.get("image_url") or prod.get("thumbnail") or "").strip()
        if im_url.startswith("http"):
            self._fetch_thumb_async(f"prod_{idx}_{id(prod)}", im_url, img_lbl, 98, 98)

        # Right clean details column
        col = QVBoxLayout()
        col.setSpacing(4)

        badge_labels = ["Best overall balance", "Top performance value", "Strong camera & design", "Great battery & support"]
        if idx < len(badge_labels):
            b_lbl = QLabel(badge_labels[idx])
            b_lbl.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            b_lbl.setStyleSheet("color: #15803D; background: #DCFCE7; border: none; border-radius: 9px; padding: 2px 10px;")
            col.addWidget(b_lbl, alignment=Qt.AlignmentFlag.AlignLeft)

        name_lbl = QLabel(str(prod.get("title") or "Product"))
        name_lbl.setWordWrap(True)
        name_lbl.setFont(QFont("Segoe UI", 12, QFont.Weight.Bold))
        name_lbl.setStyleSheet("color: #0D0D0D; background: transparent; border: none;")
        col.addWidget(name_lbl)

        price_txt = str(prod.get("price") or "").strip()
        if price_txt:
            p_lbl = QLabel(price_txt)
            p_lbl.setFont(QFont("Segoe UI", 13, QFont.Weight.Bold))
            p_color = "#047857" if "₹" in price_txt else "#374151"
            p_lbl.setStyleSheet(f"color: {p_color}; background: transparent; border: none;")
            col.addWidget(p_lbl)

        # Bulleted specs (matching ChatGPT's crisp bullet points — up to 6 full specs!)
        specs_raw = str(prod.get("specs") or "").strip()
        if specs_raw:
            parts = [s.strip() for s in specs_raw.replace(" | ", " • ").split("•") if s.strip()]
            for sp in parts[:6]:
                bl = QLabel(f"  •  {sp[:140]}")
                bl.setWordWrap(True)
                bl.setFont(QFont("Segoe UI", 9))
                bl.setStyleSheet("color: #1F2937; background: transparent; border: none;")
                col.addWidget(bl)

        # Clean summary description beneath specs (when distinct from bullet specs)
        desc_txt = str(prod.get("description") or prod.get("snippet") or "").strip()
        if desc_txt and desc_txt != specs_raw:
            dl = QLabel(desc_txt[:240] + ("…" if len(desc_txt) > 240 else ""))
            dl.setWordWrap(True)
            dl.setFont(QFont("Segoe UI", 8))
            dl.setStyleSheet("color: #4B5563; background: transparent; border: none; padding-top: 2px;")
            col.addWidget(dl)

        url = str(prod.get("url") or "").strip()
        merch = str(prod.get("merchant") or prod.get("domain") or "Source").strip()
        if url.startswith("http"):
            srow = QHBoxLayout()
            srow.setSpacing(6)
            sl = QLabel("Source:")
            sl.setFont(QFont("Segoe UI", 8))
            sl.setStyleSheet("color: #6B7280; background: transparent; border: none;")
            srow.addWidget(sl)
            srow.addWidget(self._chatgpt_source_chip(merch, url))
            srow.addStretch(1)
            col.addLayout(srow)

        rl.addLayout(col, stretch=1)
        return row

    def _build_chatgpt_question_section(self, query: str, intent: str, has_products: bool, related_queries: list[str]) -> QFrame:
        """Interactive ChatGPT-style radio question card ('Let me narrow it down' / 'Explore follow-up questions')."""
        card = QFrame()
        card.setStyleSheet("""
            QFrame {
                background: #FFFFFF;
                border: 1px solid #E5E7EB;
                border-radius: 14px;
            }
            QRadioButton {
                color: #1F2937;
                font-family: "Segoe UI";
                font-size: 13px;
                spacing: 10px;
                background: transparent;
                padding: 3px 0;
            }
            QRadioButton::indicator {
                width: 14px;
                height: 14px;
                border-radius: 8px;
                border: 1.5px solid #D1D5DB;
                background: #FFFFFF;
            }
            QRadioButton::indicator:checked {
                width: 8px;
                height: 8px;
                border-radius: 9px;
                border: 5px solid #0D0D0D;
                background: #FFFFFF;
            }
            QRadioButton::indicator:hover {
                border-color: #6B7280;
            }
        """)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(18, 16, 18, 16)
        cl.setSpacing(10)

        ql = (query or "").lower()
        is_phone = has_products or any(k in ql for k in ("mobile", "phone", "smartphone", "under 30", "under ₹30"))
        is_gold = (intent == "LIVE_RATE" or "gold" in ql or "silver" in ql)

        groups: list[tuple[str, QButtonGroup]] = []

        if is_phone:
            hdr = QLabel("Let me narrow it down to one best match")
            hdr.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
            hdr.setStyleSheet("color: #0D0D0D; background: transparent; border: none;")
            cl.addWidget(hdr)

            q_defs = [
                ("1. What's your biggest priority?", ["Everything equally good", "Camera and selfies", "Gaming and performance", "Battery life", "Display and design"]),
                ("2. Storage preference?", ["128GB", "256GB", "512GB"]),
                ("3. Brand preference?", ["Any brand", "Samsung", "OnePlus", "iQOO", "Motorola", "Nothing", "Redmi / POCO", "Realme / Vivo"]),
            ]
            cta_text = "Find my best phone"
        elif is_gold:
            hdr = QLabel("Check another city or precious metal")
            hdr.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
            hdr.setStyleSheet("color: #0D0D0D; background: transparent; border: none;")
            cl.addWidget(hdr)

            q_defs = [
                ("1. Select city / market:", ["Chennai", "Mumbai", "Delhi", "Bangalore", "Hyderabad", "Coimbatore"]),
                ("2. What would you like to check?", ["Today's 24K & 22K gold rate", "Today's silver rate per gram", "Gold price trend this week"]),
            ]
            cta_text = "Check live rate"
        else:
            hdr = QLabel("Explore follow-up questions")
            hdr.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
            hdr.setStyleSheet("color: #0D0D0D; background: transparent; border: none;")
            cl.addWidget(hdr)

            opts = [r for r in (related_queries or [])[:4] if r]
            if len(opts) < 3:
                base = query.rstrip("?").strip()
                opts = [
                    f"{base} key features and real-world uses",
                    f"{base} step-by-step beginner guide & examples",
                    f"{base} latest 2026 updates and news",
                    f"{base} pros, cons, and best alternatives",
                ]
            q_defs = [("Choose a follow-up topic to explore deeper:", opts)]
            cta_text = "Explore selected topic"

        for q_idx, (q_title, opts) in enumerate(q_defs):
            if q_idx > 0:
                cl.addWidget(self._chatgpt_divider())
            qlbl = QLabel(q_title)
            qlbl.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
            qlbl.setStyleSheet("color: #111827; background: transparent; border: none; padding-top: 2px;")
            cl.addWidget(qlbl)

            bg = QButtonGroup(card)
            for o_idx, opt in enumerate(opts):
                rb = QRadioButton(opt.replace("&", "&&"))
                rb.setProperty("raw_opt", opt)
                if (q_idx == 1 and opt == "256GB") or (q_idx != 1 and o_idx == 0):
                    rb.setChecked(True)
                bg.addButton(rb)
                cl.addWidget(rb)
            groups.append((q_title, bg))

        cta = QPushButton(cta_text)
        cta.setCursor(Qt.CursorShape.PointingHandCursor)
        cta.setFixedHeight(38)
        cta.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        cta.setStyleSheet("""
            QPushButton {
                background: #0D0D0D;
                color: #FFFFFF;
                border: none;
                border-radius: 19px;
                padding: 0 20px;
                margin-top: 4px;
            }
            QPushButton:hover { background: #262626; }
            QPushButton:pressed { background: #404040; }
        """)

        def _on_submit():
            picks = [
                str(g.checkedButton().property("raw_opt") or g.checkedButton().text())
                for _, g in groups if g.checkedButton() is not None
            ]
            if not picks:
                return
            if is_phone:
                prio = picks[0] if len(picks) > 0 else ""
                stor = picks[1] if len(picks) > 1 else ""
                brand = picks[2] if len(picks) > 2 else ""
                b_part = "" if brand.lower() == "any brand" else f"{brand} "
                refined = f"Best {b_part}mobile under ₹30,000 India {stor} {prio}".strip()
            elif is_gold:
                city = picks[0] if len(picks) > 0 else "India"
                kind = picks[1] if len(picks) > 1 else "gold rate"
                refined = f"{kind} in {city}"
            else:
                refined = picks[0]
            if self._on_followup_query:
                self._on_followup_query(refined)

        cta.clicked.connect(_on_submit)
        cl.addWidget(cta)

        foot = QLabel("Select your preference and click above — ULTRON will refine the live search right here.")
        foot.setFont(QFont("Segoe UI", 8))
        foot.setStyleSheet("color: #6B7280; background: transparent; border: none;")
        cl.addWidget(foot)
        return card

    def show_info(self, title: str, payload: dict[str, Any]) -> None:
        """Render bright-white ChatGPT-style Search Results UI (images, descriptions,
        product/gold cards, code snippets, interactive question section, and clickable sources)."""
        self._thumb_targets.clear()
        self._clear_layout(self._info_lay)
        self._info_payload = dict(payload or {})
        if self._on_title_update:
            self._on_title_update(title[:110])

        query_txt = str(payload.get("query") or title or "").strip()
        summary = str(payload.get("summary") or "").strip()
        answer = str(payload.get("answer") or "").strip()
        explanation = str(payload.get("explanation") or "").strip()
        status = str(payload.get("status") or "LIVE_VERIFIED").upper()
        verif = str(payload.get("verification") or "").strip()
        checked_ist = str(payload.get("checked_at_ist") or "").strip()
        intent = str(payload.get("intent") or "").strip()
        live_card = payload.get("live_card") if isinstance(payload.get("live_card"), dict) else None
        products = list(payload.get("products") or [])
        related_queries = list(payload.get("related_queries") or [])
        articles = list(payload.get("articles") or [])
        images = list(payload.get("images") or [])
        videos = list(payload.get("videos") or [])
        self._images = images
        if videos:
            self._videos = videos
            self._video_idx = 0

        if not summary and not answer and not articles and not images and not videos and not products and not live_card:
            self.show_error(payload.get("error") or f"No verified information found for '{title}'.")
            return

        # ── 1. Top Bar: Clean Live Verification Pill (no repeated user question bubble!) ──
        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        is_ok = status in ("LIVE", "LIVE_VERIFIED", "CONFIRMED", "CURRENT")
        st_fg = "#15803D" if is_ok else "#B45309"
        st_bg = "#DCFCE7" if is_ok else "#FEF3C7"
        meta_txt = f"● {'Live Verified' if is_ok else status}"
        if checked_ist:
            meta_txt += f"  •  {checked_ist}"
        elif verif:
            meta_txt += f"  •  {verif[:55]}"
        st_lbl = QLabel(meta_txt)
        st_lbl.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
        st_lbl.setStyleSheet(f"color: {st_fg}; background: {st_bg}; border-radius: 10px; padding: 3px 10px;")
        top_row.addWidget(st_lbl, alignment=Qt.AlignmentFlag.AlignVCenter)
        top_row.addStretch(1)
        self._info_lay.addLayout(top_row)

        # ── 2. Editorial Lead Paragraph & Explanation (ChatGPT Clean Typography) ──
        lead_text = answer or summary
        if lead_text:
            lead_lbl = QLabel(lead_text)
            lead_lbl.setWordWrap(True)
            lead_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lead_lbl.setFont(QFont("Segoe UI", 11))
            lead_lbl.setStyleSheet("color: #0D0D0D; background: transparent; line-height: 1.55;")
            self._info_lay.addWidget(lead_lbl)

        if explanation and explanation != lead_text:
            exp_lbl = QLabel(explanation)
            exp_lbl.setWordWrap(True)
            exp_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            exp_lbl.setFont(QFont("Segoe UI", 10))
            exp_lbl.setStyleSheet("color: #374151; background: transparent; line-height: 1.55;")
            self._info_lay.addWidget(exp_lbl)

        # ── 3. Live Gold / Commodity Rate Showcase Card ───────────────────────
        if live_card and live_card.get("kind") == "gold_rate":
            self._info_lay.addWidget(self._build_chatgpt_gold_section(live_card))

        # ── 4. ChatGPT-Style Product Recommendation Cards (Best mobile under 30k, etc.) ──
        if products:
            p_hdr = QLabel("Top Recommendations")
            p_hdr.setFont(QFont("Segoe UI", 12, QFont.Weight.Bold))
            p_hdr.setStyleSheet("color: #0D0D0D; background: transparent; padding-top: 6px;")
            self._info_lay.addWidget(p_hdr)

            for p_idx, prod in enumerate(products[:6]):
                self._info_lay.addWidget(self._build_chatgpt_product_card(p_idx, prod))
                if p_idx < min(len(products), 6) - 1:
                    self._info_lay.addWidget(self._chatgpt_divider())

        # ── 5. Illustrative Code Block Card (for programming queries like "what is python?") ──
        code_info = self._detect_code_example(query_txt)
        if code_info is not None:
            lang_name, code_str, out_str = code_info
            c_hdr = QLabel(f"1. Quick {lang_name} Example")
            c_hdr.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
            c_hdr.setStyleSheet("color: #0D0D0D; background: transparent; padding-top: 4px;")
            self._info_lay.addWidget(c_hdr)

            code_card = QFrame()
            code_card.setStyleSheet("QFrame { background: #F3F4F6; border: 1px solid #E5E7EB; border-radius: 12px; }")
            ccl = QVBoxLayout(code_card)
            ccl.setContentsMargins(14, 10, 14, 12)
            ccl.setSpacing(6)

            ch = QHBoxLayout()
            cl_lbl = QLabel(f"</>  {lang_name}")
            cl_lbl.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            cl_lbl.setStyleSheet("color: #4B5563; background: transparent; border: none;")
            ch.addWidget(cl_lbl)
            ch.addStretch(1)
            cp_btn = QPushButton("Copy")
            cp_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            cp_btn.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            cp_btn.setFixedHeight(22)
            cp_btn.setStyleSheet("""
                QPushButton { background: #FFFFFF; color: #374151; border: 1px solid #D1D5DB; border-radius: 6px; padding: 0 10px; }
                QPushButton:hover { background: #EFF6FF; color: #1D4ED8; border-color: #93C5FD; }
            """)
            def _copy_code(_c=False, txt=code_str, b=cp_btn):
                cb = QApplication.clipboard()
                if cb is not None:
                    cb.setText(txt)
                b.setText("Copied ✓")
            cp_btn.clicked.connect(_copy_code)
            ch.addWidget(cp_btn)
            ccl.addLayout(ch)

            code_lbl = QLabel(code_str)
            code_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            code_lbl.setFont(QFont("Consolas", 9))
            code_lbl.setStyleSheet("color: #111827; background: transparent; border: none;")
            ccl.addWidget(code_lbl)

            out_lbl = QLabel(f"Output:\n{out_str}")
            out_lbl.setFont(QFont("Consolas", 8))
            out_lbl.setStyleSheet("color: #047857; background: #FFFFFF; border: 1px solid #E5E7EB; border-radius: 8px; padding: 6px 10px;")
            ccl.addWidget(out_lbl)
            self._info_lay.addWidget(code_card)

        # ── 6. Visual Highlights & Image Strip (clean rounded photos + descriptions!) ──
        if images and not products:
            img_hdr = QLabel("Visual Highlights")
            img_hdr.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
            img_hdr.setStyleSheet("color: #0D0D0D; background: transparent; padding-top: 4px;")
            self._info_lay.addWidget(img_hdr)

            strip = QHBoxLayout()
            strip.setSpacing(10)
            for idx, it in enumerate(images[:5]):
                icard = QFrame()
                icard.setCursor(Qt.CursorShape.PointingHandCursor)
                icard.setStyleSheet("""
                    QFrame { background: #F9FAFB; border: 1px solid #E5E7EB; border-radius: 12px; }
                    QFrame:hover { border-color: #2563EB; background: #EFF6FF; }
                """)
                icl = QVBoxLayout(icard)
                icl.setContentsMargins(6, 6, 6, 6)
                icl.setSpacing(4)
                il = QLabel("…")
                il.setFixedSize(124, 84)
                il.setAlignment(Qt.AlignmentFlag.AlignCenter)
                il.setStyleSheet("background: #FFFFFF; color: #9CA3AF; border: none; border-radius: 8px;")
                icl.addWidget(il, alignment=Qt.AlignmentFlag.AlignCenter)
                ic_cap = QLabel(str(it.get("title") or it.get("source_name") or "")[:24])
                ic_cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
                ic_cap.setFont(QFont("Segoe UI", 8))
                ic_cap.setStyleSheet("color: #4B5563; background: transparent; border: none;")
                icl.addWidget(ic_cap)
                icard.mousePressEvent = lambda _e, i=idx: self._open_image_viewer(i)
                strip.addWidget(icard)
                self._fetch_thumb_async(f"info_img_{idx}", it.get("thumb_url") or it.get("image_url", ""), il, 124, 84)
            strip.addStretch(1)
            self._info_lay.addLayout(strip)

        # ── 7. Interactive ChatGPT-Style Narrow-Down / Follow-Up Question Section ──
        self._info_lay.addWidget(self._build_chatgpt_question_section(query_txt, intent, bool(products), related_queries))

        # ── 8. Related Website Source Links (clean pills + readable white cards -> open in Chrome!) ──
        if articles:
            self._info_lay.addWidget(self._chatgpt_divider())
            src_hdr = QLabel("Related Website Sources")
            src_hdr.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
            src_hdr.setStyleSheet("color: #0D0D0D; background: transparent;")
            self._info_lay.addWidget(src_hdr)

            # Quick source chips strip
            chip_row = QHBoxLayout()
            chip_row.setSpacing(6)
            seen_domains: set[str] = set()
            for art in articles[:6]:
                u = str(art.get("url") or "").strip()
                dom = str(art.get("source_name") or "Source").strip()
                if u.startswith("http") and dom.lower() not in seen_domains:
                    seen_domains.add(dom.lower())
                    chip_row.addWidget(self._chatgpt_source_chip(dom[:26], u))
            chip_row.addStretch(1)
            self._info_lay.addLayout(chip_row)

            # Clean editorial source cards (image/icon + title + description + Chrome link)
            for a_idx, art in enumerate(articles[:7]):
                ac = QFrame()
                ac.setStyleSheet("""
                    QFrame {
                        background: #FFFFFF;
                        border: 1px solid #E5E7EB;
                        border-radius: 12px;
                    }
                    QFrame:hover {
                        border-color: #93C5FD;
                        background: #F8FAFC;
                    }
                """)
                al = QVBoxLayout(ac)
                al.setContentsMargins(14, 10, 14, 10)
                al.setSpacing(4)

                meta_parts = [p for p in (art.get("source_name"), art.get("published_at")) if p]
                meta = QLabel("  •  ".join(str(p) for p in meta_parts))
                meta.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
                meta.setStyleSheet("color: #6B7280; background: transparent; border: none;")
                al.addWidget(meta)

                url = str(art.get("url") or "").strip()
                ttl_btn = QPushButton(str(art.get("title") or "Article"))
                ttl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                ttl_btn.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
                ttl_btn.setStyleSheet("""
                    QPushButton {
                        text-align: left; background: transparent;
                        color: #111827; border: none; padding: 0;
                    }
                    QPushButton:hover { color: #2563EB; text-decoration: underline; }
                """)
                if url.startswith("http"):
                    ttl_btn.clicked.connect(lambda _c=False, u=url: _open_url_in_chrome(u))
                al.addWidget(ttl_btn)

                snip = str(art.get("snippet") or "").strip()
                if snip:
                    sn = QLabel(snip[:220])
                    sn.setWordWrap(True)
                    sn.setFont(QFont("Segoe UI", 9))
                    sn.setStyleSheet("color: #4B5563; background: transparent; border: none;")
                    al.addWidget(sn)

                if url.startswith("http"):
                    lnk_row = QHBoxLayout()
                    lnk_row.addWidget(self._chatgpt_source_chip("Open Website in Chrome", url))
                    url_lbl = QLabel(_html.escape(url[:72] + ("…" if len(url) > 72 else "")))
                    url_lbl.setFont(QFont("Segoe UI", 7))
                    url_lbl.setStyleSheet("color: #9CA3AF; background: transparent; border: none;")
                    lnk_row.addWidget(url_lbl, stretch=1)
                    al.addLayout(lnk_row)
                self._info_lay.addWidget(ac)

        # ── 9. Recommended Videos (when returned by smart_media) ──────────────
        if videos:
            vid_hdr = QLabel("Related Videos")
            vid_hdr.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
            vid_hdr.setStyleSheet("color: #0D0D0D; background: transparent; padding-top: 4px;")
            self._info_lay.addWidget(vid_hdr)
            for idx, v_it in enumerate(videos[:3]):
                self._info_lay.addWidget(self._build_bright_video_card(idx, v_it, tag_prefix="info_vid"))

        self._info_lay.addStretch(1)
        if hasattr(self, "_info_scroll"):
            self._info_scroll.verticalScrollBar().setValue(0)
        stat_parts = [f"{len(articles)} sources"]
        if products:
            stat_parts.append(f"{len(products)} products")
        if images:
            stat_parts.append(f"{len(images)} photos")
        self._switch_page(3, "SEARCH RESULTS", " • ".join(stat_parts))

    def show_videos(self, query: str, items: list[dict[str, Any]], error: str = "") -> None:
        self._thumb_targets.clear()
        self._clear_layout(self._video_lay)
        self._videos = list(items or [])
        self._video_idx = 0 if self._videos else -1
        if self._on_title_update:
            self._on_title_update(f"VIDEOS — {query}")
        if not self._videos:
            self.show_error(error or f"No playable videos found for '{query}'.")
            return

        hdr = QLabel(f"Recommended Videos for “{query}”")
        hdr.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {_FEED_HEADING}; background: transparent; padding-bottom: 2px;")
        self._video_lay.addWidget(hdr)

        for idx, it in enumerate(self._videos):
            self._video_lay.addWidget(self._build_bright_video_card(idx, it, tag_prefix="vid"))

        self._video_lay.addStretch(1)
        self._switch_page(4, "VIDEOS", f"{len(self._videos)} results for '{query}'")

    def _play_video_at(self, idx: int, item: dict[str, Any]) -> None:
        self._video_idx = idx
        self._play_video_internal(item)

    def play_next_video(self) -> bool:
        """Advance to the next video in the active YouTube results playlist."""
        if not self._videos:
            return False
        nxt = (self._video_idx + 1) % len(self._videos)
        self._play_video_at(nxt, self._videos[nxt])
        return True

    def play_prev_video(self) -> bool:
        """Go back to the previous video in the active YouTube results playlist."""
        if not self._videos:
            return False
        prv = (self._video_idx - 1) % len(self._videos)
        self._play_video_at(prv, self._videos[prv])
        return True

    def has_video_playlist(self) -> bool:
        return len(self._videos) > 1

    def _play_video_internal(self, item: dict[str, Any]) -> None:
        url = str(item.get("url") or "")
        title = str(item.get("title") or "Video")
        if not url:
            return
        self._video_req_seq += 1
        req_seq = self._video_req_seq
        self._status_lbl.setText(f"Resolving video stream: {title[:36]}…")
        def _worker():
            v_url, a_url, real_title, err = resolve_video_streams(url)
            if req_seq == self._video_req_seq:
                self._video_resolved.emit(v_url, a_url, real_title or title, err)
        threading.Thread(target=_worker, daemon=True).start()

    def _on_video_stream_ready(self, v_url: str, a_url: str, title: str, err: str) -> None:
        if v_url and self._on_play_video:
            self._status_lbl.setText(f"Playing: {title[:44]}")
            self._on_play_video(v_url, title, False, a_url)
            self._log(f"SYS: Playing video inside ULTRON — {title}")
        else:
            self._status_lbl.setText(f"Playback unavailable: {err[:60]}")
            self._log(f"ERR: Video cannot embed ({err})")

    # ── Mini Music Player ─────────────────────────────────────────────────────
    def _handle_music_fullscreen_click(self) -> None:
        if self._on_toggle_fullscreen:
            self._on_toggle_fullscreen()

    def set_fullscreen_state(self, is_fs: bool) -> None:
        """Keep the embedded music player's fullscreen button synchronized with the panel."""
        self._music_in_fullscreen = bool(is_fs)
        btn = getattr(self, "_music_fs_btn", None)
        if btn is None:
            return
        if self._music_in_fullscreen:
            btn.setText("↙ EXIT FULLSCREEN")
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: {_MAGENTA}; color: #FFFFFF;
                    border: 1.2px solid #FFFFFF; border-radius: 6px; padding: 0 9px;
                }}
                QPushButton:hover {{ background: #d600b3; }}
            """)
        else:
            btn.setText("⛶ FULLSCREEN")
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(0,48,105,220); color: #FFFFFF;
                    border: 1.2px solid {_CYAN}; border-radius: 6px; padding: 0 9px;
                }}
                QPushButton:hover {{ background: rgba(0, 229, 255, 55); border-color: #FFFFFF; }}
            """)

    def _build_music_track_card(self, idx: int, it: dict[str, Any]) -> QFrame:
        card = QFrame()
        card.setCursor(Qt.CursorShape.PointingHandCursor)
        card.setMinimumHeight(56)
        card.setMaximumHeight(68)
        row = QHBoxLayout(card)
        row.setContentsMargins(10, 7, 12, 7)
        row.setSpacing(10)

        idx_lbl = QLabel(f"{idx + 1:02d}")
        idx_lbl.setFixedWidth(28)
        idx_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        idx_lbl.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
        idx_lbl.setStyleSheet("color: #64748B; background: transparent; border: none;")
        row.addWidget(idx_lbl)

        thumb = QLabel("♪")
        thumb.setFixedSize(62, 42)
        thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb.setFont(QFont("Segoe UI", 13))
        thumb.setStyleSheet(
            "background: #0a1026; color: #00E5FF; "
            "border: 1px solid rgba(148,163,184,0.22); border-radius: 6px;"
        )
        row.addWidget(thumb)
        t_url = str(it.get("thumb_url") or "").strip()
        if t_url.startswith("http"):
            self._fetch_thumb_async(f"mrec_{idx}_{self._music_seq}", t_url, thumb, 62, 42)

        info_col = QVBoxLayout()
        info_col.setSpacing(2)
        title_lbl = _ElidedLabel(str(it.get("title") or "Untitled Track"))
        title_lbl.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        title_lbl.setStyleSheet("color: #F1F5F9; background: transparent; border: none;")
        info_col.addWidget(title_lbl)

        sub_parts = [p for p in (str(it.get("artist") or "").strip(), str(it.get("source") or "YouTube").strip()) if p]
        sub_lbl = _ElidedLabel("  •  ".join(sub_parts) or "Audio Track")
        sub_lbl.setFont(QFont("Segoe UI", 8))
        sub_lbl.setStyleSheet("color: #93C5FD; background: transparent; border: none;")
        info_col.addWidget(sub_lbl)
        row.addLayout(info_col, stretch=1)

        dur = str(it.get("duration") or "").strip()
        if dur:
            dur_lbl = QLabel(dur)
            dur_lbl.setFont(QFont("Consolas", 8))
            dur_lbl.setStyleSheet(
                "color: #CBD5E1; background: rgba(255,255,255,0.06); "
                "border: 1px solid rgba(148,163,184,0.20); border-radius: 5px; padding: 2px 7px;"
            )
            row.addWidget(dur_lbl)

        pill = QLabel("▶ PLAY")
        pill.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        pill.setFixedWidth(92)
        pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(pill)

        card.mousePressEvent = lambda _e, r=idx: self._select_music_row(r)
        self._music_cards.append((card, idx_lbl, pill, title_lbl))
        return card

    def _refresh_music_cards_style(self) -> None:
        is_playing = self.is_music_playing()
        is_paused = (
            self._music_player is not None
            and _HAVE_MEDIA
            and self._music_player.playbackState() == QMediaPlayer.PlaybackState.PausedState
        )
        for i, (card, idx_lbl, pill, title_lbl) in enumerate(self._music_cards):
            if i == self._music_idx:
                border = _CYAN if is_playing else (_AMBER if is_paused else _MAGENTA)
                bg_end = "#102857" if is_playing else "#1d143f"
                card.setStyleSheet(f"""
                    QFrame {{
                        background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #0d1d47, stop:1 {bg_end});
                        border: 1.5px solid {border};
                        border-radius: 9px;
                    }}
                """)
                title_lbl.setStyleSheet("color: #FFFFFF; background: transparent; border: none;")
                if is_playing:
                    idx_lbl.setText("▶")
                    idx_lbl.setStyleSheet(f"color: {_GREEN}; background: transparent; border: none;")
                    pill.setText("● PLAYING")
                    pill.setStyleSheet(
                        f"color: #02120a; background: {_GREEN}; border: none; border-radius: 6px; padding: 3px 6px;"
                    )
                elif is_paused:
                    idx_lbl.setText("❚❚")
                    idx_lbl.setStyleSheet(f"color: {_AMBER}; background: transparent; border: none;")
                    pill.setText("PAUSED")
                    pill.setStyleSheet(
                        f"color: #1f1400; background: {_AMBER}; border: none; border-radius: 6px; padding: 3px 6px;"
                    )
                else:
                    idx_lbl.setText("♪")
                    idx_lbl.setStyleSheet(f"color: {_CYAN}; background: transparent; border: none;")
                    pill.setText("SELECTED")
                    pill.setStyleSheet(
                        f"color: {_CYAN}; background: rgba(0,229,255,22); "
                        f"border: 1px solid {_CYAN}; border-radius: 6px; padding: 2px 6px;"
                    )
            else:
                card.setStyleSheet("""
                    QFrame {
                        background: #0b1433;
                        border: 1px solid #1d2a54;
                        border-radius: 9px;
                    }
                    QFrame:hover {
                        background: #142454;
                        border: 1px solid #8B5CF6;
                    }
                """)
                title_lbl.setStyleSheet("color: #E2E8F0; background: transparent; border: none;")
                idx_lbl.setText(f"{i + 1:02d}")
                idx_lbl.setStyleSheet("color: #64748B; background: transparent; border: none;")
                pill.setText("▶ PLAY")
                pill.setStyleSheet(
                    "color: #CBD5E1; background: rgba(255,255,255,0.06); "
                    "border: 1px solid rgba(148,163,184,0.28); border-radius: 6px; padding: 2px 6px;"
                )

    def _update_music_play_btn(self, playing: bool) -> None:
        if playing:
            self._music_play_btn.setText("❚❚ PAUSE")
            self._music_play_btn.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(120,75,0,220); color: #FFFFFF;
                    border: 1.2px solid {_AMBER}; border-radius: 6px; padding: 0 9px;
                }}
                QPushButton:hover {{ background: rgba(255,184,0,85); border-color: #FFFFFF; }}
            """)
        else:
            self._music_play_btn.setText("▶ PLAY")
            self._music_play_btn.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(0,75,45,220); color: #FFFFFF;
                    border: 1.2px solid {_GREEN}; border-radius: 6px; padding: 0 9px;
                }}
                QPushButton:hover {{ background: rgba(0,255,136,70); border-color: #FFFFFF; }}
            """)

    def show_music(self, query: str, items: list[dict[str, Any]], auto_play: bool = True, error: str = "") -> None:
        # Deduplicate identical URLs while preserving exact order & titles
        seen_urls: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for it in (items or []):
            u = str(it.get("url") or "").strip()
            key = u or str(it.get("title") or "").strip().lower()
            if key and key in seen_urls:
                continue
            if key:
                seen_urls.add(key)
            deduped.append(it)

        self._music_items = deduped
        self._music_cards.clear()
        self._clear_layout(self._music_rec_lay)
        if self._on_title_update:
            self._on_title_update(f"MUSIC — {query}")
        if not self._music_items:
            self._music_idx = -1
            self._music_rec_count.setText("0 tracks")
            self.show_error(error or f"No playable songs found for '{query}'.")
            return

        self._music_idx = 0
        self._music_seq += 1  # Unique tag scope for async rec thumbnails
        self._music_rec_count.setText(f"{len(self._music_items)} track{'s' if len(self._music_items) != 1 else ''}")
        for idx, it in enumerate(self._music_items):
            self._music_rec_lay.addWidget(self._build_music_track_card(idx, it))
        self._music_rec_lay.addStretch(1)
        self._refresh_music_cards_style()
        self._switch_page(5, "MUSIC", f"{len(self._music_items)} match(es) — click any track to play")
        if auto_play:
            self._load_music_item(self._music_items[0])

    def _select_music_row(self, row: int) -> None:
        if 0 <= row < len(self._music_items):
            self._music_idx = row
            self._refresh_music_cards_style()
            self._load_music_item(self._music_items[row])

    def _load_music_item(self, it: dict[str, Any]) -> None:
        self._music_seq += 1
        seq = self._music_seq
        self._current_music_url = str(it.get("url") or "")
        self._music_title.setText(str(it.get("title") or "Loading…"))
        self._music_artist.setText(f"{it.get('artist','')}  •  Resolving authorized stream…")
        if it.get("thumb_url"):
            self._fetch_thumb_async(f"mus_{seq}", it["thumb_url"], self._music_art, 76, 76)

        def _worker():
            a_url, title, artist, err = resolve_audio_stream(self._current_music_url)
            if seq == self._music_seq:
                self._music_resolved.emit(a_url, title or it.get("title", ""), artist or it.get("artist", ""), err)
        threading.Thread(target=_worker, daemon=True).start()

    def _dispose_music_player(self) -> None:
        p = self._music_player
        if p is not None:
            for sig_name in ("positionChanged", "durationChanged", "playbackStateChanged", "errorOccurred"):
                try:
                    getattr(p, sig_name).disconnect()
                except Exception:
                    pass
            try:
                p.stop()
                p.setAudioOutput(None)
                p.setSource(QUrl())
                p.deleteLater()
            except Exception:
                pass
            self._music_player = None
        ao = self._music_audio
        if ao is not None:
            try:
                ao.setMuted(True)
                ao.deleteLater()
            except Exception:
                pass
            self._music_audio = None

    def _start_music_playback(self, audio_url: str, title: str, artist: str, err: str) -> None:
        if not audio_url or not _HAVE_MEDIA:
            self._music_artist.setText(f"Unavailable: {(err or 'QtMultimedia missing')[:60]}")
            self._log(f"ERR: Music stream unavailable — {err}")
            return
        # Stop any active HUD video first so dual decoders/streams never overload RAM/CPU
        if self._on_before_music_play:
            try:
                self._on_before_music_play()
            except Exception:
                pass
        self._music_gen += 1
        gen = self._music_gen
        had_prev = self._music_player is not None
        self._dispose_music_player()
        self._music_title.setText(title)
        self._music_artist.setText(artist)
        self._music_seek.setValue(0)
        self._music_pos_lbl.setText("0:00")

        def _launch():
            if gen != self._music_gen:
                return
            try:
                ao = QAudioOutput(self)
                ao.setVolume(self._music_vol.value() / 100.0)
                mp = QMediaPlayer(self)
                mp.setAudioOutput(ao)
                mp.positionChanged.connect(lambda pos, g=gen: g == self._music_gen and self._on_music_pos(pos))
                mp.durationChanged.connect(lambda dur, g=gen: g == self._music_gen and self._on_music_dur(dur))
                mp.playbackStateChanged.connect(lambda st, g=gen: g == self._music_gen and self._on_music_state(st))
                mp.errorOccurred.connect(lambda e, m, g=gen: g == self._music_gen and self._on_music_error(e, m))
                self._music_audio = ao
                self._music_player = mp
                mp.setSource(QUrl(audio_url))
                mp.play()
                self._log(f"SYS: Playing '{title}' inside ULTRON Mini Music Player")
            except Exception as e:
                self._music_artist.setText(f"Playback error: {str(e)[:60]}")
                self._log(f"ERR: Music player failed — {e}")

        QTimer.singleShot(80 if had_prev else 10, _launch)

    def has_music_loaded(self) -> bool:
        if self._music_player is not None:
            return True
        return bool(self._music_items and self._stack.currentIndex() == 5)

    def is_music_playing(self) -> bool:
        if not self._music_player or not _HAVE_MEDIA:
            return False
        try:
            return self._music_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        except Exception:
            return False

    def current_music_title(self) -> str:
        t = (self._music_title.text() or "").strip()
        return t if t and t != "Select a song to play" else "current track"

    def control_music(self, action: str) -> tuple[bool, str]:
        """Thread-confined (Qt GUI thread) verified control for ULTRON's Mini Music Player.
        Returns (handled, honest_status_message)."""
        act = (action or "").strip().lower()
        title = self.current_music_title()
        mp = self._music_player
        on_music_page = (self._stack.currentIndex() == 5)

        if act == "pause":
            if mp is None:
                if on_music_page:
                    return (True, f"No audio is currently playing inside ULTRON ({title} is stopped).")
                return (False, "")
            try:
                if mp.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                    return (True, f"'{title}' is already paused inside ULTRON.")
                mp.pause()
                ok = mp.playbackState() != QMediaPlayer.PlaybackState.PlayingState
                self._update_music_play_btn(False)
                self._refresh_music_cards_style()
                if ok:
                    self._log(f"SYS: Paused '{title}' inside ULTRON Mini Music Player")
                    return (True, f"Paused '{title}' inside ULTRON.")
                return (True, f"Tried to pause '{title}', but playback state is still {mp.playbackState()}.")
            except Exception as e:
                return (True, f"Failed to pause '{title}': {e}")

        if act in ("play", "resume"):
            if mp is None:
                if on_music_page and self._music_items:
                    idx = max(0, min(self._music_idx, len(self._music_items) - 1))
                    self._select_music_row(idx)
                    return (True, f"Loading and playing '{self._music_items[idx].get('title', title)}' inside ULTRON.")
                return (False, "")
            try:
                if mp.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                    return (True, f"'{title}' is already playing inside ULTRON.")
                if mp.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
                    mp.setPosition(0)
                mp.play()
                playing = mp.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                self._update_music_play_btn(playing)
                self._refresh_music_cards_style()
                if playing:
                    self._log(f"SYS: Resumed '{title}' inside ULTRON Mini Music Player")
                    return (True, f"Playing '{title}' inside ULTRON.")
                return (True, f"Could not resume '{title}' inside ULTRON (state={mp.playbackState()}).")
            except Exception as e:
                return (True, f"Failed to play '{title}': {e}")

        if act in ("play_pause", "toggle"):
            if mp is None:
                if on_music_page and self._music_items:
                    return self.control_music("play")
                return (False, "")
            if self.is_music_playing():
                return self.control_music("pause")
            return self.control_music("play")

        if act == "stop":
            if mp is not None or on_music_page:
                self.stop_music()
                return (True, f"Stopped '{title}' inside ULTRON.")
            return (False, "")

        if act in ("next", "next_track", "skip"):
            if self._music_items and (mp is not None or on_music_page):
                nxt = (self._music_idx + 1) % len(self._music_items)
                self._select_music_row(nxt)
                return (True, f"Switched to next track: '{self._music_items[nxt].get('title', 'track')}'.")
            return (False, "")

        if act in ("prev", "previous", "previous_track", "back"):
            if self._music_items and (mp is not None or on_music_page):
                prv = (self._music_idx - 1) % len(self._music_items)
                self._select_music_row(prv)
                return (True, f"Switched to previous track: '{self._music_items[prv].get('title', 'track')}'.")
            return (False, "")

        return (False, "")

    def _toggle_music_play(self) -> None:
        if not self._music_player:
            if self._music_items:
                idx = max(0, min(self._music_idx, len(self._music_items) - 1))
                self._select_music_row(idx)
            return
        try:
            if self._music_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self._music_player.pause()
            else:
                if self._music_player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
                    self._music_player.setPosition(0)
                self._music_player.play()
        except Exception as e:
            self._log(f"ERR: Music toggle failed — {e}")

    def stop_music(self) -> None:
        self._music_seq += 1  # Cancel any in-flight stream resolution
        self._music_gen += 1  # Cancel any queued playback start
        self._dispose_music_player()
        self._update_music_play_btn(False)
        self._refresh_music_cards_style()

    def cleanup(self) -> None:
        """Release media player, streams, pending thumbnail targets, and pixmaps."""
        self.stop_music()
        if getattr(self, "_fs_img_win", None) is not None:
            try:
                self._fs_img_win.close()
            except Exception:
                pass
        self._thumb_targets.clear()
        try:
            self._viewer_img.clear()
            self._music_art.clear()
        except Exception:
            pass
        try:
            self._clear_layout(self._gallery_grid)
            self._clear_layout(self._music_rec_lay)
        except Exception:
            pass

    def _seek_music(self, val: int) -> None:
        if self._music_player and self._music_player.duration() > 0:
            pos = int((val / 1000.0) * self._music_player.duration())
            self._music_player.setPosition(pos)

    def _on_music_pos(self, pos: int) -> None:
        self._music_pos_lbl.setText(_fmt_ms(pos))
        dur = self._music_player.duration() if self._music_player else 0
        if dur > 0 and not self._music_seek.isSliderDown():
            self._music_seek.setValue(int(pos * 1000 / dur))

    def _on_music_dur(self, dur: int) -> None:
        self._music_dur_lbl.setText(_fmt_ms(dur))

    def _on_music_state(self, state) -> None:
        self._update_music_play_btn(state == QMediaPlayer.PlaybackState.PlayingState)
        self._refresh_music_cards_style()

    def _on_music_error(self, _err, msg: str) -> None:
        self._music_artist.setText(f"Playback error: {msg[:60]}")

    def _open_music_external(self) -> None:
        if self._current_music_url.startswith("http"):
            _open_url_in_chrome(self._current_music_url)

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

_THUMB_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="media-thumb")

from PyQt6.QtCore import Qt, QTimer, QUrl, pyqtSignal, QSize
from PyQt6.QtGui import QPixmap, QFont, QDesktopServices
from PyQt6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QScrollArea, QSizePolicy, QSlider, QStackedWidget,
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
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._on_play_video = on_play_video
        self._on_before_music_play = on_before_music_play
        self._on_title_update = on_title_update
        self._on_log = on_log

        self._thumb_targets: dict[str, tuple[QLabel, int, int]] = {}
        self._images: list[dict[str, Any]] = []
        self._image_idx: int = 0
        self._info_payload: dict[str, Any] = {}
        self._videos: list[dict[str, Any]] = []
        self._video_idx: int = -1
        self._music_items: list[dict[str, Any]] = []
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
        scroll.setStyleSheet(f"""
            QScrollArea {{ background: {_FEED_BG}; border: 1px solid {_FEED_BORDER}; border-radius: 10px; }}
            QScrollBar:vertical {{ background: {_FEED_BG}; width: 7px; }}
            QScrollBar::handle:vertical {{ background: #CBD5E1; border-radius: 3px; }}
            QScrollBar::handle:vertical:hover {{ background: #94A3B8; }}
        """)
        self._info_host = QWidget()
        self._info_host.setStyleSheet(f"background: {_FEED_BG};")
        self._info_lay = QVBoxLayout(self._info_host)
        self._info_lay.setContentsMargins(12, 10, 12, 14)
        self._info_lay.setSpacing(10)
        scroll.setWidget(self._info_host)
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
        ctrl.addStretch(1)
        ctrl.addWidget(vol_lbl)
        ctrl.addWidget(self._music_vol)
        meta.addLayout(ctrl)

        cl.addLayout(meta, stretch=1)
        v.addWidget(card)

        # Multiple-match bright recommendations picker list
        rec_hdr = QLabel("Recommended Tracks & Matches")
        rec_hdr.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        rec_hdr.setStyleSheet(f"color: {_CYAN}; background: transparent; padding-left: 2px;")
        v.addWidget(rec_hdr)

        self._music_list = QListWidget()
        self._music_list.setMaximumHeight(130)
        self._music_list.setStyleSheet(f"""
            QListWidget {{
                background: {_FEED_CARD};
                color: {_FEED_HEADING};
                border: 1px solid {_FEED_BORDER};
                border-radius: 8px;
                font-size: 11px;
                padding: 2px;
            }}
            QListWidget::item {{
                padding: 6px 10px;
                border-bottom: 1px solid #F1F5F9;
                color: {_FEED_HEADING};
            }}
            QListWidget::item:selected {{
                background: {_FEED_ACCENT_BG};
                color: {_FEED_LINK};
                font-weight: 600;
            }}
            QListWidget::item:hover {{ background: {_FEED_BG}; }}
        """)
        self._music_list.itemClicked.connect(self._on_music_item_clicked)
        v.addWidget(self._music_list)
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
            self._on_title_update(message[:46])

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

    def show_info(self, title: str, payload: dict[str, Any]) -> None:
        self._thumb_targets.clear()
        self._clear_layout(self._info_lay)
        self._info_payload = dict(payload or {})
        if self._on_title_update:
            self._on_title_update(title[:46])

        summary = str(payload.get("summary") or "").strip()
        status = str(payload.get("status") or "").upper()
        verif = str(payload.get("verification") or "").strip()
        articles = list(payload.get("articles") or [])
        images = list(payload.get("images") or [])
        videos = list(payload.get("videos") or [])
        self._images = images
        if videos:
            self._videos = videos
            self._video_idx = 0

        if not summary and not articles and not images and not videos:
            self.show_error(payload.get("error") or f"No verified information found for '{title}'.")
            return

        # Phase 11: Crisp white summary card with high-contrast dark slate typography
        sc = QFrame()
        sc.setStyleSheet(f"""
            QFrame {{
                background: {_FEED_CARD};
                border: 1px solid {_FEED_ACCENT_BORDER};
                border-radius: 10px;
            }}
        """)
        sl = QVBoxLayout(sc)
        sl.setContentsMargins(14, 12, 14, 12)
        sl.setSpacing(6)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(8)
        is_confirmed = status in ("LIVE", "CONFIRMED", "CURRENT")
        badge_fg = _FEED_SUCCESS if is_confirmed else (_FEED_WARN if "DEV" in status else _FEED_LINK)
        badge_bg = _FEED_SUCCESS_BG if is_confirmed else (_FEED_WARN_BG if "DEV" in status else _FEED_ACCENT_BG)
        badge = QLabel(f"● {status or 'INFO'}" + (f"  •  {verif[:80]}" if verif else ""))
        badge.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        badge.setStyleSheet(
            f"color: {badge_fg}; background: {badge_bg}; border: none; "
            f"border-radius: 6px; padding: 3px 9px;"
        )
        hdr_row.addWidget(badge, alignment=Qt.AlignmentFlag.AlignLeft)
        hdr_row.addStretch(1)
        sl.addLayout(hdr_row)

        q_heading = QLabel(str(payload.get("query") or title))
        q_heading.setWordWrap(True)
        q_heading.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        q_heading.setStyleSheet(f"color: {_FEED_HEADING}; background: transparent; border: none;")
        sl.addWidget(q_heading)

        sum_lbl = QLabel(summary or "See verified sources below.")
        sum_lbl.setWordWrap(True)
        sum_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        sum_lbl.setFont(QFont("Segoe UI", 9))
        sum_lbl.setStyleSheet(f"color: {_FEED_BODY}; background: transparent; border: none; line-height: 1.4;")
        sl.addWidget(sum_lbl)
        self._info_lay.addWidget(sc)

        # Related Image Strip on bright cards
        if images:
            strip = QHBoxLayout()
            strip.setSpacing(8)
            for idx, it in enumerate(images[:5]):
                il = QLabel("…")
                il.setFixedSize(112, 74)
                il.setAlignment(Qt.AlignmentFlag.AlignCenter)
                il.setCursor(Qt.CursorShape.PointingHandCursor)
                il.setStyleSheet(
                    f"background: {_FEED_CARD}; color: {_FEED_MUTED}; "
                    f"border: 1px solid {_FEED_BORDER}; border-radius: 8px;"
                )
                il.mousePressEvent = lambda _e, i=idx: self._open_image_viewer(i)
                strip.addWidget(il)
                self._fetch_thumb_async(f"info_img_{idx}", it.get("thumb_url") or it.get("image_url", ""), il, 112, 74)
            strip.addStretch(1)
            self._info_lay.addLayout(strip)

        # Verified Article Cards (bright white cards, readable dark text, blue Chrome links)
        if articles:
            src_hdr = QLabel("Verified Sources & Articles")
            src_hdr.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            src_hdr.setStyleSheet(f"color: {_FEED_HEADING}; background: transparent; padding-top: 2px;")
            self._info_lay.addWidget(src_hdr)

        for art in articles[:8]:
            ac = QFrame()
            ac.setStyleSheet(f"""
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
            al = QVBoxLayout(ac)
            al.setContentsMargins(12, 9, 12, 9)
            al.setSpacing(4)

            meta_parts = [p for p in (art.get("source_name"), art.get("published_at"), art.get("bucket")) if p]
            meta = QLabel("  •  ".join(str(p) for p in meta_parts))
            meta.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            meta.setStyleSheet(f"color: {_FEED_MUTED}; background: transparent; border: none;")
            al.addWidget(meta)

            ttl = QLabel(str(art.get("title") or "Article"))
            ttl.setWordWrap(True)
            ttl.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            ttl.setStyleSheet(f"color: {_FEED_HEADING}; background: transparent; border: none;")
            al.addWidget(ttl)

            snip = str(art.get("snippet") or "").strip()
            if snip:
                sn = QLabel(snip[:220])
                sn.setWordWrap(True)
                sn.setFont(QFont("Segoe UI", 9))
                sn.setStyleSheet(f"color: {_FEED_BODY}; background: transparent; border: none;")
                al.addWidget(sn)

            url = str(art.get("url") or "").strip()
            if url.startswith("http"):
                lnk_row = QHBoxLayout()
                lnk_btn = _light_pill_btn(
                    "Open Source in Chrome ↗",
                    bg=_FEED_ACCENT_BG,
                    fg=_FEED_LINK,
                    border=_FEED_ACCENT_BORDER,
                    hover_bg="#DBEAFE",
                )
                lnk_btn.clicked.connect(lambda _c=False, u=url: _open_url_in_chrome(u))
                url_lbl = QLabel(_html.escape(url[:68] + ("…" if len(url) > 68 else "")))
                url_lbl.setFont(QFont("Segoe UI", 7))
                url_lbl.setStyleSheet(f"color: {_FEED_MUTED}; background: transparent; border: none;")
                lnk_row.addWidget(lnk_btn)
                lnk_row.addWidget(url_lbl, stretch=1)
                al.addLayout(lnk_row)
            self._info_lay.addWidget(ac)

        # Phase 12: Recommended Videos & Music section below search results
        if videos:
            vid_hdr = QLabel("Recommended Videos")
            vid_hdr.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            vid_hdr.setStyleSheet(f"color: {_FEED_HEADING}; background: transparent; padding-top: 4px;")
            self._info_lay.addWidget(vid_hdr)
            for idx, v_it in enumerate(videos[:4]):
                self._info_lay.addWidget(self._build_bright_video_card(idx, v_it, tag_prefix="info_vid"))

        self._info_lay.addStretch(1)
        stat_parts = [f"{len(articles)} sources"]
        if images:
            stat_parts.append(f"{len(images)} photos")
        if videos:
            stat_parts.append(f"{len(videos)} videos")
        self._switch_page(3, "SEARCH FEED", " • ".join(stat_parts))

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
    def show_music(self, query: str, items: list[dict[str, Any]], auto_play: bool = True, error: str = "") -> None:
        self._music_items = list(items or [])
        self._music_list.clear()
        if self._on_title_update:
            self._on_title_update(f"MUSIC — {query}")
        if not self._music_items:
            self.show_error(error or f"No playable songs found for '{query}'.")
            return
        for it in self._music_items:
            dur = f"  [{it['duration']}]" if it.get("duration") else ""
            li = QListWidgetItem(f"♪  {it['title']}  —  {it.get('artist','')}{dur}")
            self._music_list.addItem(li)
        self._music_list.setCurrentRow(0)
        self._switch_page(5, "MUSIC", f"{len(self._music_items)} match(es) — select to switch")
        if auto_play:
            self._load_music_item(self._music_items[0])

    def _on_music_item_clicked(self, item: QListWidgetItem) -> None:
        row = self._music_list.row(item)
        if 0 <= row < len(self._music_items):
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

    def _toggle_music_play(self) -> None:
        if not self._music_player:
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
        self._music_play_btn.setText("▶ PLAY")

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
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self._music_play_btn.setText("❚❚ PAUSE")
        else:
            self._music_play_btn.setText("▶ PLAY")

    def _on_music_error(self, _err, msg: str) -> None:
        self._music_artist.setText(f"Playback error: {msg[:60]}")

    def _open_music_external(self) -> None:
        if self._current_music_url.startswith("http"):
            _open_url_in_chrome(self._current_music_url)

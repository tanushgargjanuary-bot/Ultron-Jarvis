"""The desktop window: a PyQt6 HUD with the animated face, the log, and the settings panels.

Top to bottom: the colour palette `C`, which `apply_ui_accent` re-tints at run time; small widgets
(system gauges, the typing activity log, the file drop zone, the camera preview); the overlays that
open over the window (first-run setup, customize, tools, plugins, confirmations, audio devices,
memory, providers, clipboard); `MainWindow`, which lays all of it out; and `JarvisUI`, the handle
the rest of the program holds.

Widgets are only touched on the Qt thread. Other threads go through `JarvisUI`, whose "Thread-safe"
methods emit signals. Video playback and the animated face are optional: if their modules fail to
import, that feature is switched off and the window still opens.
"""

from __future__ import annotations

import json
import math
import os
import platform
import random
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import psutil

if platform.system() == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}

# Qt's video backend prints the ffmpeg stream banner — codec, bitrate, the
# whole signed googlevideo URL — to the console for every stream it opens. That
# is two screenfuls per video, it looks like an error to anyone reading the log,
# and it puts a URL carrying the viewer's IP address into a terminal people
# paste into bug reports. Silenced here, before Qt initialises its logging.
# An explicit setting from the user is left alone.
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.*=false")

from PyQt6.QtCore import (
    QEasingCurve, QLineF, QMimeData, QParallelAnimationGroup, QPointF,
    QPoint, QPropertyAnimation, QRect, QRectF, QSize, QSizeF, Qt, QTimer,
    QUrl, pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush, QColor, QConicalGradient, QCursor, QDragEnterEvent, QDropEvent, QFont,
    QFontDatabase, QKeySequence, QLinearGradient, QPainter, QPainterPath,
    QPen, QPixmap, QRadialGradient, QShortcut,
)
# Video playback for the HUD. Part of PyQt6, so it costs no new dependency —
# but the multimedia plugins are a separate piece of the Qt install and can be
# absent on a stripped-down system, so a failure here disables one feature
# rather than stopping JARVIS from starting.
# Qt Multimedia loads lazily, on the first video (_ensure_video below):
# its import and plugin load are a measurable slice of cold-start time,
# and most launches never play a video. Until then HAVE_VIDEO is False
# and the player names are None — the same state the old try/except
# produced on a Qt build without multimedia, which every video method
# already handles.
QAudioOutput = QMediaPlayer = QGraphicsVideoItem = None
HAVE_VIDEO = False
_VIDEO_TRIED = False

from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QMainWindow, QPushButton, QScrollArea, QSizePolicy, QSplitter,
    QGraphicsScene, QGraphicsView,
    QStackedWidget, QTabWidget, QTextEdit, QVBoxLayout, QWidget, QProgressBar, QSlider,
)

from core import display_text
from core import expression as expression_mod
from core import failures
from core import identity
from core import personas as personas_mod
from core import themes as themes_mod

try:
    from core.avatar import HoloAvatar
except Exception:      # pragma: no cover — HUD must never die over cosmetics
    HoloAvatar = None


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent

BASE_DIR   = _base_dir()
CONFIG_DIR = BASE_DIR / "config"
API_FILE   = CONFIG_DIR / "api_keys.json"


def _read_full_config() -> dict:
    """Read api_keys.json config dict. Returns {} on any error."""
    try:
        return json.loads(API_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


# Single source of truth for the release name — the window title, the header
# badge and the readme must never disagree again.
APP_VERSION  = "MARK LVI"
APP_PROTOCOL = APP_VERSION.split()[-1]

_DEFAULT_W, _DEFAULT_H = 980, 700
_MIN_W,     _MIN_H     = 820, 580
_LEFT_W  = 148
_RIGHT_W = 340

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"


def _ensure_video() -> bool:
    """Import Qt Multimedia on first use. True when video can play."""
    global QAudioOutput, QMediaPlayer, QGraphicsVideoItem, HAVE_VIDEO, _VIDEO_TRIED
    if _VIDEO_TRIED:
        return HAVE_VIDEO
    _VIDEO_TRIED = True
    try:
        from PyQt6.QtMultimedia import QAudioOutput as _audio_output
        from PyQt6.QtMultimedia import QMediaPlayer as _media_player
        from PyQt6.QtMultimediaWidgets import QGraphicsVideoItem as _video_item

        QAudioOutput, QMediaPlayer, QGraphicsVideoItem = (
            _audio_output, _media_player, _video_item)
        HAVE_VIDEO = True
    except Exception as _e:  # noqa: BLE001 - reported, never fatal
        print(f"[Video] playback unavailable ({_e}) — the HUD will not show video.")
    return HAVE_VIDEO


class C:
    """The colours the whole window draws with, as class attributes.

    `apply_ui_accent` rewrites the accent-linked ones in place. Painting code therefore reads them
    on every frame instead of keeping a copy, and `retheme_all_widgets` re-tints the widgets that
    already hold them in a stylesheet.
    """

    BG        = "#00060a"
    PANEL     = "#010d14"
    PANEL2    = "#010f18"
    BORDER    = "#0d3347"
    BORDER_B  = "#1a5c7a"
    BORDER_A  = "#0f4060"
    PRI       = "#00d4ff"
    PRI_DIM   = "#007a99"
    PRI_GHO   = "#001f2e"
    ACC       = "#ff6b00"
    ACC2      = "#ffcc00"
    GREEN     = "#00ff88"
    GREEN_D   = "#00aa55"
    RED       = "#ff3355"
    MUTED_C   = "#ff3366"
    TEXT      = "#8ffcff"
    TEXT_DIM  = "#3a8a9a"
    TEXT_MED  = "#5ab8cc"
    WHITE     = "#d8f8ff"
    DARK      = "#000d14"
    BAR_BG    = "#011520"


# Keys tied to the accent colour — status colours (ACC, GREEN, RED…) stay fixed
_HUE_LINKED = (
    "BG", "PANEL", "PANEL2", "BORDER", "BORDER_B", "BORDER_A",
    "PRI", "PRI_DIM", "PRI_GHO", "TEXT", "TEXT_DIM", "TEXT_MED",
    "WHITE", "DARK", "BAR_BG",
)
_PALETTE_DEFAULTS: dict[str, str] = {k: getattr(C, k) for k in _HUE_LINKED}

DEFAULT_UI_COLOR = _PALETTE_DEFAULTS["PRI"]


def _ghost_btn_qss(color: str | None = None, radius: int = 3, extra: str = "") -> str:
    fg = color or C.TEXT_MED
    return (
        f"QPushButton {{ background: transparent; color: {fg}; "
        f"border: 1px solid {C.BORDER}; border-radius: {radius}px;{extra} }} "
        f"QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}"
    )


def _pri_btn_qss() -> str:
    return (
        f"QPushButton {{ background: transparent; color: {C.PRI}; "
        f"border: 1px solid {C.PRI_DIM}; border-radius: 3px; }} "
        f"QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}"
    )


def _green_btn_qss(extra: str = "") -> str:
    return (
        f"QPushButton {{ background: #001a08; color: {C.GREEN}; "
        f"border: 1px solid {C.GREEN_D}; border-radius: 3px;{extra} }} "
        f"QPushButton:hover {{ background: #002010; }}"
    )


def _style_toggle_btn(btn: QPushButton, label: str, enabled: bool) -> None:
    btn.setText(f"{label}: {'ON' if enabled else 'OFF'}")
    if enabled:
        btn.setStyleSheet(
            f"QPushButton {{ background: #001a08; color: {C.GREEN}; "
            f"border: 1px solid {C.GREEN_D}; border-radius: 3px; text-align: left; padding: 0 8px; }} "
            f"QPushButton:hover {{ background: #002010; }}"
        )
    else:
        btn.setStyleSheet(_ghost_btn_qss(C.TEXT_DIM, extra=" text-align: left; padding: 0 8px;"))


def _mix_colour(a, b, k: float):
    """Move colour `a` a fraction `k` of the way to colour `b`, alpha included.

    Qt already has a way to blend two colours, and using it keeps this honest:
    `QColor` interpolation here is linear in RGBA, which is what the eye expects
    for a short cross-fade between two close hues.
    """
    k = 0.0 if k < 0.0 else (1.0 if k > 1.0 else k)
    try:
        from PyQt6.QtGui import QColor
        out = QColor(a)
        out.setRed(round(out.red() + (b.red() - out.red()) * k))
        out.setGreen(round(out.green() + (b.green() - out.green()) * k))
        out.setBlue(round(out.blue() + (b.blue() - out.blue()) * k))
        out.setAlpha(round(out.alpha() + (b.alpha() - out.alpha()) * k))
        return out
    except Exception:                                       # noqa: BLE001
        return QColor(b) if k >= 0.5 else QColor(a)


def apply_ui_accent(accent_hex: str) -> bool:
    """
    Re-derives the whole teal-family palette from the chosen accent colour
    (hue shift — brightness/saturation ratios are preserved, design stays intact).
    Painted elements (HUD, waveform, metrics) pick up the new colour on the next
    frame; stylesheet-based panels pick it up when they are rebuilt.
    """
    import colorsys

    accent_hex = (accent_hex or "").strip().lower()
    if not (accent_hex.startswith("#") and len(accent_hex) == 7):
        return False
    try:
        int(accent_hex[1:], 16)
    except ValueError:
        return False

    def _hsv(h: str) -> tuple[float, float, float]:
        r = int(h[1:3], 16) / 255
        g = int(h[3:5], 16) / 255
        b = int(h[5:7], 16) / 255
        return colorsys.rgb_to_hsv(r, g, b)

    base_h            = _hsv(_PALETTE_DEFAULTS["PRI"])[0]
    acc_h, acc_s, _av = _hsv(accent_hex)
    dh   = acc_h - base_h
    grey = acc_s < 0.08   # near-grey accent → the whole theme is desaturated

    for key, hex0 in _PALETTE_DEFAULTS.items():
        h, s, v = _hsv(hex0)
        if grey:
            s *= 0.15
        r, g, b = colorsys.hsv_to_rgb((h + dh) % 1.0, s, v)
        setattr(C, key, "#{:02x}{:02x}{:02x}".format(
            int(r * 255 + 0.5), int(g * 255 + 0.5), int(b * 255 + 0.5)))
    return True


def apply_ui_theme(theme_id: str) -> bool:
    """Apply one named preset through the same hue-linked palette as custom colour."""
    preset = themes_mod.theme(theme_id)
    if preset is None:
        return False
    return apply_ui_accent(preset["accent"])


def current_palette() -> dict[str, str]:
    """A snapshot of the accent-linked colours currently on class C."""
    return {k: getattr(C, k) for k in _HUE_LINKED}


def retheme_all_widgets(old: dict[str, str], new: dict[str, str]) -> None:
    """
    LIVE full theme change. Replaces the old palette colours with the new ones
    in EVERY widget's stylesheet across the app and repaints them. This way the
    colour change applies INSTANTLY across the whole interface — panels, buttons,
    borders included — not just the painted elements. No restart needed.
    """
    mapping = {old[k].lower(): new[k].lower()
               for k in old if old[k].lower() != new.get(k, old[k]).lower()}
    if not mapping:
        return
    app = QApplication.instance()
    if app is None:
        return
    for w in app.allWidgets():
        try:
            ss = w.styleSheet()
            if ss:
                s2 = ss
                for o, n in mapping.items():
                    if o in s2:
                        s2 = s2.replace(o, n)
                if s2 != ss:
                    w.setStyleSheet(s2)
            w.update()
        except Exception:
            pass


from ui_hud import HudCanvas, _SysMetrics, _metrics, _nvml_gpu_windows, qcol  # noqa: F401, E402


class MetricBar(QWidget):
    """A small gauge for one system reading: a label, a text value and a bar that changes colour above
    65 and above 85 percent.
    """

    def __init__(self, label: str, color: str = C.PRI, parent=None):
        super().__init__(parent)
        self._label = label
        self._color = color
        self._value = 0.0       # 0–100
        self._text  = "--"
        self.setFixedHeight(38)
        self.setMinimumWidth(80)

    def set_value(self, pct: float, text: str):
        """Set the bar (0 to 100, clamped) and its text. Does nothing, and skips the repaint, when
        neither changed.
        """
        v = max(0.0, min(100.0, pct))
        if v == self._value and text == self._text:
            return          # unchanged — skip the repaint
        self._value = v
        self._text  = text
        self.update()

    def paintEvent(self, _):
        """Draw the rounded box, the label, the bar and the value text."""
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()

        p.setBrush(QBrush(qcol(C.PANEL2)))
        p.setPen(QPen(qcol(C.BORDER_A), 1))
        p.drawRoundedRect(QRectF(1, 1, W - 2, H - 2), 4, 4)

        bar_h   = 4
        bar_y   = H - bar_h - 5
        bar_w   = W - 12
        bar_x   = 6
        fill_w  = int(bar_w * self._value / 100)

        p.setBrush(QBrush(qcol(C.BAR_BG)))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, bar_h), 2, 2)

        if self._value > 85:
            bar_col = qcol(C.RED)
        elif self._value > 65:
            bar_col = qcol(C.ACC)
        else:
            bar_col = qcol(self._color)

        if fill_w > 0:
            p.setBrush(QBrush(bar_col))
            p.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, bar_h), 2, 2)

        p.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(8, 5, 50, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._label)

        p.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        p.setPen(QPen(bar_col if self._text != "--" else qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(0, 4, W - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self._text)

        p.end()

class LogWidget(QTextEdit):
    """The activity log: a read-only text box that types each line out one character at a time.

    Lines are queued, so a burst does not fall far behind. A line that repeats the last one is
    collapsed into a "(previous line xN)" note at counts 2, 4, 8 and so on. How a line starts
    ("you:", the assistant's name, "file:", ...) picks its colour. Only the last 600 lines are kept.
    """

    _sig = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        # Cap scrollback so an hours-long session can't grow the document
        # without bound — keeps memory flat and every insert cheap. Oldest
        # lines drop off the top automatically.
        self.document().setMaximumBlockCount(600)
        self.setFont(QFont("Courier New", 9))
        self.setStyleSheet(f"""
            QTextEdit {{
                background: {C.PANEL};
                color: {C.TEXT};
                border: 1px solid {C.BORDER};
                border-radius: 4px;
                padding: 6px;
                selection-background-color: {C.PRI_GHO};
            }}
            QScrollBar:vertical {{
                background: {C.BG};
                width: 8px;
                border: none;
            }}
            QScrollBar::handle:vertical {{
                background: {C.BORDER_B};
                border-radius: 4px;
                min-height: 20px;
            }}
        """)
        self._queue: list[str] = []
        self._typing  = False
        self._text    = ""
        self._pos     = 0
        self._tag     = "sys"
        self._ai_name_lc = "jarvis"   # updated when assistant name changes
        # Consecutive-duplicate suppression. A reconnect storm used to print the
        # same SYS line until it filled the panel, burying the one line that
        # matters. Identical consecutive lines are counted instead, and the count
        # is shown at 2, 4, 8 ... so the panel stays readable without hiding that
        # something is repeating.
        self._last_text = ""
        self._last_count = 0
        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._step)
        self._sig.connect(self._enqueue)

    def append_log(self, text: str):
        self._sig.emit(text)

    def _enqueue(self, text: str):
        """Queue a line for typing.

        A repeat of the previous line is not queued again. A "(previous line xN)" note is queued
        when the repeat count reaches 2, 4, 8, ..., so a flood of one message stays short.
        """
        if text == self._last_text:
            self._last_count += 1
            if self._last_count & (self._last_count - 1) == 0:   # 2, 4, 8, 16 ...
                self._queue.append(f"      (previous line x{self._last_count})")
                if not self._typing:
                    self._next()
            return
        self._last_text, self._last_count = text, 1
        self._queue.append(text)
        if not self._typing:
            self._next()

    def _next(self):
        """Take the next queued line, choose its colour from how it starts, and start typing it.

        Types faster (no delay between characters) when four or more lines are waiting, so a
        reconnect burst does not fall seconds behind.
        """
        if not self._queue:
            self._typing = False
            return
        self._typing = True
        self._text   = self._queue.pop(0)
        self._pos    = 0
        tl = self._text.lower()
        _ai_pfx = f"{self._ai_name_lc}:"
        if   tl.startswith("you:"):                              self._tag = "you"
        elif tl.startswith(_ai_pfx) or tl.startswith("jarvis:"): self._tag = "ai"
        elif tl.startswith("file:"):                             self._tag = "file"
        elif "err" in tl:                                        self._tag = "err"
        else:                                                    self._tag = "sys"
        # The typewriter is a flourish, not a queue: when several lines arrive at
        # once (a reconnect burst) it must not fall seconds behind reality.
        self._tmr.start(6 if len(self._queue) < 4 else 0)

    def _step(self):
        """Type the next character of the current line in its colour. At the end of the line, finish it
        and queue the next one 20 ms later.
        """
        if self._pos < len(self._text):
            ch  = self._text[self._pos]
            cur = self.textCursor()
            fmt = cur.charFormat()
            col = {
                "you":  qcol(C.WHITE),
                "ai":   qcol(C.PRI),
                "err":  qcol(C.RED),
                "file": qcol(C.GREEN),
                # SYS lines are the bulk of the log. Amber fought the cyan HUD
                # and, being a fixed status colour rather than a hue-linked one,
                # stayed amber even after the accent picker retinted everything
                # else. TEXT_MED follows the theme and drops the contrast to a
                # level you can read past.
                "sys":  qcol(C.TEXT_MED),
            }.get(self._tag, qcol(C.TEXT))
            fmt.setForeground(QBrush(col))
            cur.movePosition(cur.MoveOperation.End)
            cur.insertText(ch, fmt)
            self.setTextCursor(cur)
            self.ensureCursorVisible()
            self._pos += 1
        else:
            self._tmr.stop()
            cur = self.textCursor()
            cur.movePosition(cur.MoveOperation.End)
            cur.insertText("\n")
            self.setTextCursor(cur)
            self.ensureCursorVisible()
            QTimer.singleShot(20, self._next)

_FILE_ICONS = {
    "image":   ("🖼", "#00d4ff"), "video":   ("🎬", "#ff6b00"),
    "audio":   ("🎵", "#cc44ff"), "pdf":     ("📄", "#ff4444"),
    "word":    ("📝", "#4488ff"), "excel":   ("📊", "#44bb44"),
    "code":    ("💻", "#ffcc00"), "archive": ("📦", "#ff8844"),
    "pptx":    ("📊", "#ff6622"), "text":    ("📃", "#aaaaaa"),
    "data":    ("🔧", "#88ddff"), "unknown": ("📎", "#888888"),
    "folder":  ("📁", "#ffcc00"),
}
_EXT_TO_CAT = {
    **dict.fromkeys(["jpg","jpeg","png","gif","webp","bmp","tiff","svg","ico"], "image"),
    **dict.fromkeys(["mp4","avi","mov","mkv","wmv","flv","webm","m4v"],         "video"),
    **dict.fromkeys(["mp3","wav","ogg","m4a","aac","flac","wma","opus"],        "audio"),
    **dict.fromkeys(["pdf"],                                                     "pdf"),
    **dict.fromkeys(["doc","docx"],                                              "word"),
    **dict.fromkeys(["xls","xlsx","ods"],                                        "excel"),
    **dict.fromkeys(["ppt","pptx"],                                              "pptx"),
    **dict.fromkeys(["py","js","ts","jsx","tsx","html","css","java","c","cpp",
                     "cs","go","rs","rb","php","swift","kt","sh","sql","lua"],   "code"),
    **dict.fromkeys(["zip","rar","tar","gz","7z","bz2","xz"],                   "archive"),
    **dict.fromkeys(["txt","md","rst","log"],                                    "text"),
    **dict.fromkeys(["csv","tsv","json","xml"],                                  "data"),
}

def _file_category(path: Path) -> str:
    if path.is_dir():
        return "folder"
    return _EXT_TO_CAT.get(path.suffix.lower().lstrip("."), "unknown")


# Folders nobody means when they say "this project": dependencies, build output,
# version control. The same list dev_agent skips, so the count on the card is
# the count of files the coding model will actually look at.
_SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "venv", ".venv", "env",
              "__pycache__", ".mypy_cache", ".pytest_cache", "dist", "build",
              ".idea", ".vscode", ".next", "target", ".jarvis_backup"}


def _count_files(folder: Path, cap: int = 5000) -> int:
    """Files in a project folder, stopping at `cap` — a whole drive dropped by
    mistake must not freeze the window while it is counted."""
    import os
    n = 0
    for _root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        n += len(files)
        if n >= cap:
            return cap
    return n

def _fmt_size(size: int) -> str:
    if   size < 1024:    return f"{size} B"
    elif size < 1024**2: return f"{size/1024:.1f} KB"
    elif size < 1024**3: return f"{size/1024**2:.1f} MB"
    else:                return f"{size/1024**3:.1f} GB"


class FileDropZone(QWidget):
    """A strip where a file or folder is dropped, or picked by clicking. Emits `file_selected` with the
    path.
    """

    file_selected = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(100)
        self._current_file: str | None = None
        self._folder_files = 0
        self._hovering  = False
        self._drag_over = False
        self._dash_offset = 0.0
        self._anim_tmr = QTimer(self)
        self._anim_tmr.timeout.connect(self._animate)
        self._anim_tmr.start(40)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._canvas = _DropCanvas(self)
        layout.addWidget(self._canvas)

    def _animate(self):
        """Step the marching-ants border, but only while the pointer or a drag is over the zone, so an
        idle window does not repaint it 25 times a second.
        """
        # The marching-ants dashed border is only meaningful while the user is
        # hovering or dragging a file over the zone. When idle, skip the repaint
        # entirely instead of redrawing the whole zone 25×/s forever — that idle
        # repaint held the GIL and stole time from the audio/response threads.
        if not (self._hovering or self._drag_over):
            return
        self._dash_offset = (self._dash_offset + 0.8) % 20
        self._canvas.update()

    def dragEnterEvent(self, e: QDragEnterEvent):
        """Accept a drag that carries files or links, and highlight the zone."""
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._drag_over = True; self._canvas.update()

    def dragLeaveEvent(self, e):
        self._drag_over = False; self._canvas.update()

    def dropEvent(self, e: QDropEvent):
        """Take the first dropped item if it is a file or a folder."""
        self._drag_over = False
        urls = e.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if Path(path).is_file() or Path(path).is_dir():
                self._set_file(path)
        self._canvas.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._browse()

    def enterEvent(self, e):
        self._hovering = True; self._canvas.update()

    def leaveEvent(self, e):
        self._hovering = False; self._canvas.update()

    def current_file(self) -> str | None:
        return self._current_file

    def clear_file(self):
        self._current_file = None; self._canvas.update()

    def _browse(self):
        """Ask whether to pick a file or a folder, then open the matching dialog.

        Qt has no single dialog for both, and a folder is what the coding model works on. Does
        nothing if the menu or the dialog is cancelled.
        """
        # Qt has no single dialog that picks "a file or a folder", so the click
        # asks which — a folder is what the coding model works on.
        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background: {C.DARK}; color: {C.TEXT}; "
            f"border: 1px solid {C.BORDER_B}; font-family: 'Courier New'; }}"
            f"QMenu::item {{ padding: 6px 18px; }}"
            f"QMenu::item:selected {{ background: {C.PRI_GHO}; }}")
        pick_file = menu.addAction("📄  Choose a file…")
        pick_dir = menu.addAction("📁  Choose a folder…  (for coding)")
        chosen = menu.exec(QCursor.pos())
        if chosen is pick_dir:
            path = QFileDialog.getExistingDirectory(
                self, f"Select a project folder for {identity.NAME}", str(Path.home()))
            if path:
                self._set_file(path)
            return
        if chosen is not pick_file:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, f"Select a file for {identity.NAME}", str(Path.home()),
            "All Files (*.*);;"
            "Images (*.jpg *.jpeg *.png *.gif *.webp *.bmp *.svg);;"
            "Documents (*.pdf *.docx *.txt *.md *.pptx);;"
            "Data (*.csv *.xlsx *.json *.xml);;"
            "Code (*.py *.js *.ts *.html *.css *.java *.cpp *.go);;"
            "Audio (*.mp3 *.wav *.ogg *.m4a *.aac *.flac);;"
            "Video (*.mp4 *.avi *.mov *.mkv *.wmv *.webm);;"
            "Archives (*.zip *.rar *.tar *.gz *.7z)",
        )
        if path:
            self._set_file(path)

    def _set_file(self, path: str):
        self._current_file = path
        self._folder_files = _count_files(Path(path)) if Path(path).is_dir() else 0
        self._canvas.update()
        self.file_selected.emit(path)


class _DropCanvas(QWidget):
    """The painted surface of a `FileDropZone`: the idle hint, the drag-over prompt, or the chosen
    file's icon, name and size.
    """

    def __init__(self, zone: FileDropZone):
        super().__init__(zone)
        self._z = zone

    def paintEvent(self, _):
        """Draw the zone's background and border, then one of three faces: the chosen file, the
        drag-over prompt, or the idle hint.
        """
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        z    = self._z
        W, H = self.width(), self.height()
        pad  = 6
        rect = QRectF(pad, pad, W - pad * 2, H - pad * 2)

        bg_col = qcol("#001a24" if z._drag_over else ("#001218" if z._hovering else C.PANEL))
        p.setBrush(QBrush(bg_col)); p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(rect, 6, 6)

        if z._current_file:   border_col = qcol(C.GREEN, 200)
        elif z._drag_over:    border_col = qcol(C.PRI, 230)
        elif z._hovering:     border_col = qcol(C.BORDER_B, 200)
        else:                 border_col = qcol(C.BORDER, 160)

        pen = QPen(border_col, 1.5, Qt.PenStyle.DashLine)
        pen.setDashOffset(z._dash_offset)
        p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 6, 6)

        if z._current_file:   self._paint_file(p, W, H)
        elif z._drag_over:    self._paint_drag_over(p, W, H)
        else:                 self._paint_idle(p, W, H, z._hovering)

        p.end()

    def _paint_idle(self, p, W, H, hover):
        """Draw the upload arrow and the "Drop a file or folder or Click to Browse" hint, brighter
        while the pointer is over it.
        """
        cx, cy = W / 2, H / 2
        col = qcol(C.PRI_DIM if not hover else C.PRI)
        p.setPen(QPen(col, 2)); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(cx, cy - 14), QPointF(cx, cy + 4))
        p.drawLine(QPointF(cx - 8, cy - 6), QPointF(cx, cy - 14))
        p.drawLine(QPointF(cx + 8, cy - 6), QPointF(cx, cy - 14))
        p.drawLine(QPointF(cx - 14, cy + 4), QPointF(cx + 14, cy + 4))
        p.setFont(QFont("Courier New", 8))
        p.setPen(QPen(qcol(C.PRI_DIM if not hover else C.TEXT), 1))
        p.drawText(QRectF(0, cy + 8, W, 16), Qt.AlignmentFlag.AlignCenter,
                   "Drop a file or folder  or  Click to Browse")
        p.setFont(QFont("Courier New", 8))
        p.setPen(QPen(qcol("#1a4a5a"), 1))
        p.drawText(QRectF(0, cy + 24, W, 14), Qt.AlignmentFlag.AlignCenter,
                   "Images · Video · Audio · PDF · Docs · Code · Project folders")

    def _paint_drag_over(self, p, W, H):
        """Draw the "Release to load" prompt under a down arrow."""
        cx, cy = W / 2, H / 2
        p.setFont(QFont("Courier New", 20))
        p.setPen(QPen(qcol(C.PRI), 1))
        p.drawText(QRectF(0, cy - 24, W, 32), Qt.AlignmentFlag.AlignCenter, "⬇")
        p.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.PRI), 1))
        p.drawText(QRectF(0, cy + 12, W, 16), Qt.AlignmentFlag.AlignCenter, "Release to load")

    def _paint_file(self, p, W, H):
        """Draw the chosen item: an icon for its kind, its name (cut after 34 characters), its type and
        size.

        A folder shows its file count instead (capped at 5000+), and a file that was removed after
        it was chosen shows "gone".
        """
        path = Path(self._z._current_file)
        cat  = _file_category(path)
        icon, icon_col = _FILE_ICONS.get(cat, _FILE_ICONS["unknown"])
        try:
            size_str = _fmt_size(path.stat().st_size)
        except OSError:                       # moved or deleted since loading
            size_str = "gone"
        ext_str  = path.suffix.upper().lstrip(".") or "FILE"
        if cat == "folder":
            n = self._z._folder_files
            ext_str, size_str = "FOLDER", f"{n}{'+' if n >= 5000 else ''} files"

        block_x, block_w = 10, 60
        p.setFont(QFont("Segoe UI Emoji", 22) if _OS == "Windows" else QFont("Arial", 22))
        p.setPen(QPen(qcol(icon_col), 1))
        p.drawText(QRectF(block_x, 0, block_w, H), Qt.AlignmentFlag.AlignCenter, icon)

        tx = block_x + block_w + 6
        tw = W - tx - 38

        p.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.WHITE), 1))
        name = path.name if len(path.name) <= 34 else path.name[:31] + "..."
        p.drawText(QRectF(tx, H * 0.18, tw, 16),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)

        p.setFont(QFont("Courier New", 8))
        p.setPen(QPen(qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(tx, H * 0.18 + 18, tw, 14),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   f"{ext_str}  ·  {size_str}")

        p.setFont(QFont("Courier New", 8))
        p.setPen(QPen(qcol("#1e5c6a"), 1))
        par = str(path.parent)
        if len(par) > 42: par = "…" + par[-41:]
        p.drawText(QRectF(tx, H * 0.18 + 34, tw, 12),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, par)

        p.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.RED, 180), 1))
        p.drawText(QRectF(W - 34, 0, 28, H), Qt.AlignmentFlag.AlignCenter, "✕")

    def mousePressEvent(self, e):
        """A click on the clear mark at the right edge removes the chosen file. A click anywhere else
        is passed on to the zone.
        """
        z = self._z
        if z._current_file and e.pos().x() > self.width() - 34:
            z.clear_file()
        else:
            z.mousePressEvent(e)


class _CameraPreview(QWidget):
    """Floating overlay that briefly shows what the camera captured."""

    _W, _H = 244, 188

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            _CameraPreview {{
                background: rgba(0, 6, 10, 242);
                border: 1px solid {C.PRI};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._W)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 5, 6, 6)
        lay.setSpacing(4)

        hdr = QHBoxLayout()
        title = QLabel("◈  VISUAL INPUT")
        title.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(title)
        hdr.addStretch()
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(16, 16)
        close_btn.setFont(QFont("Courier New", 8))
        close_btn.setStyleSheet(
            f"color: {C.TEXT_DIM}; background: transparent; border: none;"
        )
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.hide)
        hdr.addWidget(close_btn)
        lay.addLayout(hdr)

        self._img_lbl = QLabel()
        self._img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img_lbl.setStyleSheet("background: transparent;")
        lay.addWidget(self._img_lbl)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

        self.hide()

    def show_frame(self, img_bytes: bytes) -> None:
        """Show a captured frame (image bytes) scaled to fit, bring the preview to the front, and let
        it dismiss itself after 6 seconds.
        """
        px = QPixmap()
        px.loadFromData(img_bytes)
        if not px.isNull():
            max_w = self._W - 12
            scaled = px.scaled(
                max_w, 160,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._img_lbl.setPixmap(scaled)
            self._img_lbl.setFixedSize(scaled.width(), scaled.height())
            self.adjustSize()
        self.show()
        self.raise_()
        self._timer.start(6_000)   # auto-dismiss after 6 s


class SetupOverlay(QWidget):
    """First run: pick a brain, enter only what that brain needs.

    WHAT THIS REPLACES, AND WHY
        The old overlay had one field — GEMINI API KEY — and would not let the
        app start without it. That contradicted the standing requirement that
        any or several provider APIs can be configured at launch: an owner with
        a Groq key or a local Ollama had to type a Gemini key they did not have,
        or not start at all.

        This screen accepts a Gemini key, any number of OpenAI-compatible
        services, or both. Services come from the provider's own CATALOG, so the
        address is filled in rather than typed from memory, and a local server is
        known to need no key before you are asked for one. Nothing is written
        here: the answers are emitted and MainWindow writes them through
        config_manager.apply_first_run, which merges instead of overwriting.
    """

    done = pyqtSignal(dict)          # {"os": str, "gemini_api_key": str, "providers": [...]}

    _OW, _OH = 660, 660

    def __init__(self, parent=None, saved_gemini_key="", saved_providers=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            SetupOverlay {{
                background: rgba(0, 6, 10, 247);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)

        detected = {"darwin": "mac", "windows": "windows"}.get(_OS.lower(), "linux")
        self._sel_os = detected
        self._added: list[dict] = []
        self._key_bad = False
        self._rejected_key = ""
        # Diagnostics results arrive through a plain deque (issue #175):
        # the worker thread must never touch Qt — no widget, no signal.
        # This overlay's own timer drains the deque on the UI thread.
        self._diag_inbox: deque = deque()
        self._diag_generation = 0
        self._diag_timer = QTimer(self)  # destroyed with the overlay
        self._diag_timer.setInterval(250)
        self._diag_timer.timeout.connect(self._drain_diag_inbox)
        self._diag_timer.start()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 18, 26, 18)
        layout.setSpacing(6)

        def _lbl(txt, font_size=9, bold=False, color=C.PRI,
                 align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt)
            w.setAlignment(align)
            w.setFont(QFont("Courier New", font_size,
                            QFont.Weight.Bold if bold else QFont.Weight.Normal))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            return w

        def _field(placeholder=""):
            w = QLineEdit()
            w.setPlaceholderText(placeholder)
            w.setFont(QFont("Courier New", 10))
            w.setFixedHeight(30)
            w.setStyleSheet(f"""
                QLineEdit {{
                    background: #000d12; color: {C.TEXT};
                    border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 8px;
                }}
                QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
            """)
            return w

        def _sep():
            line = QFrame(); line.setFrameShape(QFrame.Shape.HLine)
            line.setStyleSheet(f"color: {C.BORDER};")
            return line

        layout.addWidget(_lbl("◈  INITIALISATION", 13, True))
        layout.addWidget(_lbl(f"Configure {identity.NAME} — one brain, or several.",
                              8, color=C.PRI_DIM))
        # Shown only when reopened because Google refused the saved Gemini
        # key: names the box that needs the new key (see mark_key_rejected).
        self._key_banner = _lbl("", 9, color=C.RED, align=Qt.AlignmentFlag.AlignLeft)
        self._key_banner.setWordWrap(True)
        self._key_banner.setVisible(False)
        layout.addWidget(self._key_banner)
        layout.addWidget(_sep())

        # ── 0. paste any key; the platform is recognised ─────────────────────
        # One field for every machine, including one with no room for a local
        # model: paste whatever API key the user has and the platform is
        # detected from the key's format, selected below, and named in the
        # hint line. Detection is offline (providers.key_detect); ambiguous
        # shapes are shown as options, never guessed.
        layout.addWidget(_lbl("START HERE — PASTE ANY API KEY", 8,
                              color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        layout.addWidget(_lbl("One key is enough — no downloads and no local model needed. "
                              "A cloud key runs on any PC.",
                              8, color=C.PRI_DIM, align=Qt.AlignmentFlag.AlignLeft))
        self._any_key_input = _field("paste a Gemini / Groq / OpenAI / DeepSeek / … key")
        self._any_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._any_key_input.textChanged.connect(self._on_any_key_hint)
        self._any_key_input.textChanged.connect(self._update_key_previews)
        self._any_key_input.editingFinished.connect(self._apply_any_key)
        layout.addWidget(self._any_key_input)
        self._any_hint = _lbl("", 8, color=C.ACC2, align=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self._any_hint)
        self._any_key_preview = _lbl("", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self._any_key_preview)

        # ── 1. the Live brain ────────────────────────────────────────────────
        layout.addWidget(_lbl("GEMINI LIVE  (voice, camera, the conversation)",
                              8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        self._key_input = _field("Google AI Studio key   —  leave blank to use a provider below")
        self._key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_input.textChanged.connect(self._on_key_edited)
        self._key_input.textChanged.connect(self._update_key_previews)
        layout.addWidget(self._key_input)
        self._key_preview = _lbl("", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft)
        self._diag_btn = QPushButton("RUN LIVE DIAGNOSTICS")
        self._diag_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._diag_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._diag_btn.setToolTip(
            "Ask Google about the key in the box above: does REST accept it, "
            "is any Live model offered, does the Live handshake succeed? "
            "Answers go to the Activity Log and logs/live_diag.log. "
            "The key itself is never shown or saved by this check.")
        self._diag_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                padding: 3px 8px;
            }}
            QPushButton:hover {{
                background: {C.PRI_GHO}; color: {C.TEXT};
            }}
        """)
        self._diag_btn.clicked.connect(self._run_diagnostics)
        _key_row = QHBoxLayout()
        _key_row.addWidget(self._key_preview)
        _key_row.addStretch()
        _key_row.addWidget(self._diag_btn)
        layout.addLayout(_key_row)

        layout.addWidget(_sep())
        # ── 2. any other provider ────────────────────────────────────────────
        prov_hdr = QHBoxLayout()
        prov_hdr.addWidget(_lbl("OTHER PROVIDERS  (add as many as you like)", 8,
                                color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        prov_hdr.addStretch()
        self._prov_hint = _lbl("", 8, color=C.ACC2, align=Qt.AlignmentFlag.AlignRight)
        prov_hdr.addWidget(self._prov_hint)
        layout.addLayout(prov_hdr)

        self._catalog = self._load_catalog()
        self._svc_combo = QComboBox()
        self._svc_combo.setFont(QFont("Courier New", 9))
        self._svc_combo.setFixedHeight(28)
        # Styled explicitly: an unstyled combo comes out light grey in the middle
        # of a dark HUD, which reads as somebody else's dialog.
        self._svc_combo.setStyleSheet(f"""
            QComboBox {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 2px 8px;
            }}
            QComboBox:hover {{ border: 1px solid {C.BORDER_B}; }}
            QComboBox::drop-down {{ border: none; width: 18px; }}
            QComboBox::down-arrow {{
                image: none; border-left: 4px solid transparent;
                border-right: 4px solid transparent;
                border-top: 5px solid {C.PRI_DIM}; margin-right: 6px;
            }}
            QComboBox QAbstractItemView {{
                background: #00060a; color: {C.TEXT};
                border: 1px solid {C.BORDER_B};
                selection-background-color: {C.PRI_GHO};
                selection-color: {C.PRI};
            }}
        """)
        for entry in self._catalog:
            note = entry.get("note", "")
            self._svc_combo.addItem(f"{entry['label']}   ·  {note}" if note else entry["label"],
                                    entry["id"])
        self._svc_combo.currentIndexChanged.connect(self._on_service_changed)
        layout.addWidget(self._svc_combo)

        addr_row = QHBoxLayout(); addr_row.setSpacing(6)
        self._base_input = _field("address, e.g. http://127.0.0.1:11434/v1")
        self._model_input = _field("model name")
        addr_row.addWidget(self._base_input, 3)
        addr_row.addWidget(self._model_input, 2)
        layout.addLayout(addr_row)

        self._prov_key_input = _field("API key (not needed for a local server)")
        self._prov_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._prov_key_input.textChanged.connect(self._on_prov_key_hint)
        self._prov_key_input.textChanged.connect(self._update_key_previews)
        layout.addWidget(self._prov_key_input)
        self._prov_key_preview = _lbl("", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self._prov_key_preview)

        add_row = QHBoxLayout(); add_row.setSpacing(6)
        add_btn = QPushButton("＋  ADD PROVIDER")
        add_btn.setFixedHeight(28)
        add_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.setStyleSheet(_pri_btn_qss())
        add_btn.clicked.connect(self._add_provider)
        add_row.addWidget(add_btn)
        add_row.addStretch()
        layout.addLayout(add_row)

        self._added_box = QVBoxLayout()
        self._added_box.setSpacing(2)
        layout.addLayout(self._added_box)

        layout.addWidget(_sep())
        # ── 3. the machine ───────────────────────────────────────────────────
        layout.addWidget(_lbl("OPERATING SYSTEM", 8, color=C.TEXT_DIM,
                               align=Qt.AlignmentFlag.AlignLeft))
        det_name = {"windows": "Windows", "mac": "macOS", "linux": "Linux"}[detected]
        layout.addWidget(_lbl(f"Auto-detected: {det_name}", 8, color=C.ACC2,
                               align=Qt.AlignmentFlag.AlignLeft))
        os_row = QHBoxLayout(); os_row.setSpacing(6)
        self._os_btns: dict[str, QPushButton] = {}
        for key, label in [("windows", "⊞  Windows"), ("mac", "  macOS"), ("linux", "🐧  Linux")]:
            btn = QPushButton(label)
            btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
            btn.setFixedHeight(30)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, k=key: self._sel_os_btn(k))
            os_row.addWidget(btn)
            self._os_btns[key] = btn
        layout.addLayout(os_row)
        self._sel_os_btn(detected)

        layout.addSpacing(4)
        self._error = _lbl("", 8, color=C.RED)
        layout.addWidget(self._error)

        init_btn = QPushButton("▸  INITIALISE SYSTEMS")
        init_btn.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
        init_btn.setFixedHeight(34)
        init_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        init_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{
                background: {C.PRI_GHO}; border: 1px solid {C.PRI};
            }}
        """)
        init_btn.clicked.connect(self._submit)
        layout.addWidget(init_btn)

        self._on_service_changed(0)
        self.prefill(saved_gemini_key, saved_providers)

    def hideEvent(self, event):
        """Repaint the HUD underneath.

        This panel is a child of the central widget and sits in no layout, so Qt
        never invalidates the region it covered: without this its last frame
        stays on screen as a ghost over the HUD — the same defect _HudOverlay
        exists to prevent for the other panels.
        """
        parent = self.parentWidget()
        if parent is not None:
            parent.update(self.geometry())
        super().hideEvent(event)

    # ── the provider catalog ─────────────────────────────────────────────────
    def _load_catalog(self) -> list[dict]:
        """The OpenAI-compatible services this build knows, from the provider.

        Imported here rather than at module scope: providers/ is deliberately not
        touched on an ordinary launch, and this screen only exists on the first
        one. If the import fails the screen still works with a manual address —
        a setup screen that refuses to open is worse than one with fewer presets.
        """
        fallback = [{"id": "custom", "label": "OpenAI-compatible",
                     "note": "type the address yourself", "local": None, "values": {}}]
        try:
            from providers.llm_openai import CATALOG
            rows = [dict(entry) for entry in CATALOG if isinstance(entry, dict)]
        except Exception:
            return fallback
        # An empty CATALOG is not the same as a successful import: _current_entry
        # indexes [0], so an empty list here was an IndexError on the first click.
        return rows or fallback

    def _current_entry(self) -> dict:
        service = self._svc_combo.currentData()
        return next((e for e in self._catalog if e["id"] == service), self._catalog[0])

    def _on_service_changed(self, _index: int):
        """Fill the address and model boxes with the chosen provider's defaults.

        A local provider needs no key, so its key box is disabled and cleared.
        """
        entry = self._current_entry()
        values = entry.get("values") or {}
        self._base_input.setText(str(values.get("base_url", "") or ""))
        self._model_input.setText(str(values.get("model", "") or ""))
        local = entry.get("local")
        self._prov_key_input.setEnabled(local is not True)
        self._prov_key_input.setPlaceholderText(
            "not needed on this computer" if local is True
            else "API key"
        )
        if local is True:
            self._prov_key_input.clear()

    def _combo_index_for(self, provider_id: str) -> int:
        """Row of the service combo carrying this catalog id, or -1."""
        for index in range(self._svc_combo.count()):
            if self._svc_combo.itemData(index) == provider_id:
                return index
        return -1

    def _detect_any_key(self):
        """(key, detection, plan) for the paste-any-key field, or None.

        Imported lazily like the catalog: the detector is pure stdlib, but
        providers/ stays untouched on an ordinary launch, and this screen
        must still open if the import ever fails.
        """
        key = self._any_key_input.text().strip()
        if not key:
            return None
        try:
            from providers.key_detect import application_plan, detect_api_key
            det = detect_api_key(key)
            return key, det, application_plan(det)
        except Exception:
            return None

    def _on_any_key_hint(self, _text: str):
        """Live, non-destructive: name the platform the pasted key looks like.

        Fires per keystroke, so it only ever sets the hint line — applying
        (moving the key into its field, selecting the platform) waits for
        editingFinished, when a typed key is complete rather than truncated
        mid-entry at the first recognisable prefix.
        """
        found = self._detect_any_key()
        if found is None:
            self._any_hint.setText("")
            return
        _key, det, plan = found
        if plan["slot"] == "gemini_api_key":
            self._any_hint.setText(f"Looks like {det.label} — press Tab or Enter to set the voice brain.")
        elif plan["slot"] == "provider":
            self._any_hint.setText(f"Looks like {det.label} — press Tab or Enter to select that platform.")
        elif det.incomplete:
            # Recognised shape, implausible length: a truncated paste (e.g.
            # the masked list display copied instead of the full key).
            # Routing refuses to slot it (manual), so say that plainly
            # instead of promising a Tab-apply that will not happen.
            self._any_hint.setText(
                f"That looks truncated ({len(_key)} chars) — copy the full key "
                "again (Google AI Studio: open the key, then Copy key) and paste it whole.")
        elif det.confidence == "ambiguous":
            names = " or ".join(label for _pid, label, _kind in det.candidates)
            self._any_hint.setText(f"That key shape matches {names} — pick the platform below.")
        elif det.provider_id and not det.supported:
            self._any_hint.setText(f"Detected {det.label} — no preset in this build; choose 'Something else' below.")
        elif det.confidence != "unknown":
            self._any_hint.setText(f"Looks like {det.label} — press Tab or Enter to apply.")
        else:
            self._any_hint.setText(
                "Key shape not recognized — if this is a Google AI Studio key, "
                "paste it into the GEMINI LIVE box below.")

    def _apply_any_key(self):
        """editingFinished: move the key into its detected home and select it.

        Gemini keys go to the Live-brain field; catalog platforms select
        their combo row (which fills address/model defaults) and receive
        the key in the provider key field. Ambiguous, unknown and
        preset-less detections change nothing — the hint already said why.
        """
        found = self._detect_any_key()
        if found is None:
            return
        key, det, plan = found
        if plan["slot"] not in ("gemini_api_key", "provider"):
            return
        self._any_key_input.blockSignals(True)
        self._any_key_input.clear()
        self._any_key_input.blockSignals(False)
        if plan["slot"] == "gemini_api_key":
            self._key_input.setText(key)
            self._any_hint.setText(f"✓ {det.label} detected — voice brain set (field 2 below).")
            self._update_key_previews()
            return
        index = self._combo_index_for(plan["provider_id"])
        if index >= 0:
            self._svc_combo.setCurrentIndex(index)
        self._prov_key_input.setText(key)
        self._any_hint.setText(
            f"✓ Detected: {det.label} — platform set below. Type the model name, then ADD PROVIDER.")
        self._update_key_previews()

    def _on_prov_key_hint(self, _text: str):
        """Hint only, never auto-switch: flag a key/platform mismatch live.

        The platform combo is the user's explicit choice; silently changing
        it while they type would fight them. A certain/likely detection for
        a different supported platform just says so in the hint line.
        """
        key = self._prov_key_input.text().strip()
        if len(key) < 20:
            return
        try:
            from providers.key_detect import detect_api_key
            det = detect_api_key(key)
        except Exception:
            return
        if det.confidence not in ("certain", "likely") or not det.supported:
            return
        if det.provider_id == "gemini":
            self._any_hint.setText("That is a Gemini key — it belongs in the voice-brain field (2 below).")
        elif det.provider_id != self._current_entry()["id"]:
            self._any_hint.setText(
                f"That looks like a {det.label} key — the platform below is set to something else.")

    def _add_provider(self):
        """Check the address, model and key typed for a provider and add it to the list that will be
        saved.

        Shows the first problem under the form and adds nothing. Adding the same provider again
        replaces the earlier entry.
        """
        entry = self._current_entry()
        base = self._base_input.text().strip()
        model = self._model_input.text().strip()
        key = self._prov_key_input.text().strip()
        needs_key = entry.get("local") is not True

        if not base:
            self._error.setText("That provider needs an address.")
            return
        if not base.lower().startswith(("http://", "https://")):
            # Stored as-is, this reaches the HTTP client and fails there, long
            # after the screen that could have explained it is gone.
            self._error.setText("The address should start with http:// or https://")
            self._base_input.setFocus()
            return
        if not model:
            self._error.setText("That provider needs a model name.")
            return
        if needs_key and not key:
            self._error.setText("That provider needs an API key.")
            return

        pid = f"openai_compat@{entry['id']}"
        values = {"base_url": base, "model": model}
        if key:
            values["api_key"] = key
        self._added = [row for row in self._added if row["id"] != pid]
        self._added.append({"id": pid, "label": entry["label"], "model": model,
                            "values": values})
        self._prov_key_input.clear()
        self._error.setText("")
        self._prov_hint.setText(f"{len(self._added)} added")
        self._refresh_added()

    def _remove_provider(self, pid: str):
        self._added = [row for row in self._added if row["id"] != pid]
        self._prov_hint.setText(f"{len(self._added)} added" if self._added else "")
        self._refresh_added()

    def _refresh_added(self):
        """Rebuild the list of added providers, one row each with a button to remove it.

        Old rows are hidden and unparented before they are deleted. Taking a widget out of the
        layout is not enough: `deleteLater` only queues the deletion, and a ghost of the previous
        row stayed on screen until the next event-loop turn.
        """
        while self._added_box.count():
            item = self._added_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Taken out of the layout is not the same as gone: deleteLater
                # only queues the deletion, so without setParent(None) the old
                # row stayed on screen until the next event-loop turn — which
                # drew a ghost copy of the previous row over the combo box.
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        for row in self._added:
            line = QWidget()
            line.setStyleSheet("background: transparent;")
            box = QHBoxLayout(line)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(6)
            name = QLabel(f"  ✓  {row['label']}  ·  {row['model']}")
            name.setFont(QFont("Courier New", 8))
            name.setStyleSheet(f"color: {C.GREEN}; background: transparent;")
            box.addWidget(name)
            box.addStretch()
            kill = QPushButton("✕")
            kill.setFixedSize(20, 18)
            kill.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            kill.setCursor(Qt.CursorShape.PointingHandCursor)
            kill.setStyleSheet(f"""
                QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px; }}
                QPushButton:hover {{ color: {C.RED}; border-color: {C.RED}; }}
            """)
            kill.clicked.connect(lambda _, pid=row["id"]: self._remove_provider(pid))
            kill.setToolTip("Remove this provider.")
            box.addWidget(kill)
            self._added_box.addWidget(line)

    # ── operating system ─────────────────────────────────────────────────────
    def _sel_os_btn(self, key: str):
        """Remember the chosen operating system and highlight its button; the other two are drawn
        plain.
        """
        self._sel_os = key
        pal = {"windows": (C.PRI, "#001a22"), "mac": (C.ACC2, "#1a1400"),
               "linux": (C.GREEN, "#001a0d")}
        for k, btn in self._os_btns.items():
            if k == key:
                fg, bg = pal[k]
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: {fg}; color: {bg};
                        border: none; border-radius: 3px; font-weight: bold;
                    }}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: #000d12; color: {C.TEXT_DIM};
                        border: 1px solid {C.BORDER}; border-radius: 3px;
                    }}
                    QPushButton:hover {{
                        color: {C.TEXT}; border: 1px solid {C.BORDER_B};
                    }}
                """)

    def prefill(self, gemini_key="", providers=None):
        """Show what is already saved, so a reopened setup does not look wiped.

        Nothing was lost on disk — apply_first_run merges and ignores blanks —
        but a blank-looking panel reads as "nothing saved", and after a refusal
        it cannot say which box the refusal was about. Password-echo fields
        show their dots, so "saved" reads differently from "empty". Providers
        arrive as config rows ({id, values}); the label comes from this panel's
        own catalog, the same source the combo is built from. Fields the owner
        has already typed into are never overwritten.
        """
        key = str(gemini_key or "").strip()
        if key and not self._key_input.text().strip():
            self._key_input.setText(key)
        labels = {entry.get("id"): entry.get("label", "")
                  for entry in self._catalog if isinstance(entry, dict)}
        rows = []
        for row in providers or []:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            pid = str(row["id"])
            values = row.get("values") if isinstance(row.get("values"), dict) else {}
            service = pid.split("@", 1)[-1]
            rows.append({"id": pid,
                         "label": row.get("label") or labels.get(service) or service,
                         "model": str(values.get("model", "") or ""),
                         "values": dict(values)})
        if rows and not self._added:
            self._added = rows
            self._prov_hint.setText(f"{len(rows)} added")
            self._refresh_added()

    def mark_key_rejected(self):
        """The reopened-because-refused state: name the box, mark it, focus it.

        Without this the panel came back blank and identical to first run, so
        the owner could not tell whether Google had refused the Gemini key or
        a provider key was wanted — and resubmitting the same refused key
        looped straight back here. The banner says which box; _submit refuses
        the unchanged key by name.
        """
        self._rejected_key = self._key_input.text().strip()
        self._key_banner.setText(
            "The GEMINI LIVE key was refused by Google. Paste a Google AI Studio "
            "key (AIza… or AQ.… format) into the GEMINI LIVE box — a Groq, OpenAI or "
            "DeepSeek key in a provider row cannot open the voice session.")
        self._key_banner.setVisible(True)
        self._mark_key_bad(True)
        self._key_input.setFocus()

    @staticmethod
    def _key_preview_text(text) -> str:
        """What a key field may show about its contents: first/last 4 + length.

        Enough to tell two keys apart and catch a truncated paste, never
        enough to reconstruct the key. Under 12 characters only the length
        shows — first+last would be most of a short secret. The field
        itself keeps Password echo; this label is the only cleartext.
        """
        key = str(text or "").strip()
        if not key:
            return ""
        if len(key) < 12:
            return f"•••• · {len(key)} chars"
        return f"{key[:4]}…{key[-4:]} · {len(key)} chars"

    def _update_key_previews(self, *_a):
        for label, field in ((self._any_key_preview, self._any_key_input),
                             (self._key_preview, self._key_input),
                             (self._prov_key_preview, self._prov_key_input)):
            label.setText(self._key_preview_text(field.text()))

    def _on_key_edited(self, _text: str):
        """Typing a replacement key ends the refused state: banner and red
        border clear, and the unchanged-key guard in _submit no longer applies
        because the text itself has changed."""
        if self._key_bad or self._key_banner.isVisible():
            self._key_banner.setVisible(False)
            self._mark_key_bad(False)

    def _run_diagnostics(self):
        """Ask Google about the key currently in the box, in the background.

        Uses the box text as-is — the check must measure what the owner pasted,
        and it must never save it: submitting the panel afterwards does that.
        """
        key = self._key_input.text().strip()
        if not key:
            self._error.setText(
                "Paste a key in the GEMINI LIVE box first, then run diagnostics.")
            return
        self._diag_btn.setEnabled(False)
        self._error.setText("Asking Google… (a few seconds)")
        self._diag_generation += 1
        generation = self._diag_generation
        threading.Thread(
            target=self._diag_worker,
            args=(key, self._diag_inbox, generation),
            daemon=True,
        ).start()

    @staticmethod
    def _diag_worker(key, inbox, generation):
        """Background thread: run the probe and report through a plain deque.

        This must never touch Qt — no widget and no signal (the AGENTS.md
        threading rule, written after the 2026-11-25 crash). It holds only
        the inbox deque the overlay handed it, so it stays safe even if the
        overlay is closed and destroyed while the probe is still running;
        the overlay's own timer drains the deque on the UI thread and
        discards results from a run that has been superseded.
        """
        try:
            import asyncio
            from core import live_probe
            try:
                from core import gemini as _gemini
                model = _gemini.live_model()
            except Exception:                                         # noqa: BLE001
                model = live_probe.PREVIEW_LIVE_MODEL
            lines, _summary = asyncio.run(
                live_probe.run_probe_detailed(key, model))
        except Exception as error:                                    # noqa: BLE001
            lines = [f"DIAG: diagnostics failed ({type(error).__name__}) "
                     "— app unaffected."]
        inbox.append((generation, lines))

    def _drain_diag_inbox(self):
        """UI thread (this overlay's own timer): show finished diagnostics.

        A result from a superseded run is discarded. If the overlay was
        closed while the probe ran, this timer was destroyed with it, so
        nothing here can ever touch a deleted widget.
        """
        while self._diag_inbox:
            generation, lines = self._diag_inbox.popleft()
            if generation != self._diag_generation:
                continue
            self._on_diag_done(lines)

    def _on_diag_done(self, lines):
        """Diagnostics drained on the UI thread: re-enable the button
        and put every line in the Activity Log — it is behind this overlay
        until the panel closes, so say here that it is there."""
        try:
            self._diag_btn.setEnabled(True)
        except Exception as error:                                    # noqa: BLE001
            from core import failures
            failures.note("ui._on_diag_done", error)
        log = getattr(self.window(), "_log", None)
        if log is not None:
            for line in lines:
                try:
                    log.append_log(line)
                except Exception as error:                            # noqa: BLE001
                    from core import failures
                    failures.note("ui._on_diag_done", error)
        self._error.setText(
            "Diagnostics done — full DIAG lines are in the Activity Log "
            "(close this panel with ✕ to read them) and in logs/live_diag.log.")

    def _mark_key_bad(self, bad: bool):
        """One border, set or cleared — not a new stylesheet on every click.

        The old code appended a rule to the field's own stylesheet each time the
        button was pressed without a key, so the string grew without limit, and
        the red border stayed after a key had been typed because nothing ever
        cleared it.
        """
        if bad == self._key_bad:
            return
        self._key_bad = bad
        border = C.RED if bad else C.BORDER
        self._key_input.setStyleSheet(f"""
            QLineEdit {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {border}; border-radius: 3px; padding: 3px 8px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """)

    def _submit(self):
        """Finish setup. Needs a Gemini key or at least one added provider; otherwise it shows an error
        and marks the key box.

        Emits `done` with the operating system, the key and the added providers.
        """
        key = self._key_input.text().strip()
        if key and self._rejected_key and key == self._rejected_key:
            # Resubmitting the refused key unchanged would reconnect with it,
            # be refused again, and reopen this panel — the loop the owner
            # was stuck in, with no hint which box mattered.
            self._error.setText(
                "That is the same key Google just refused — paste a different "
                "Google AI Studio key into the GEMINI LIVE box.")
            self._mark_key_bad(True)
            self._key_input.setFocus()
            return
        if key:
            # A key shaped like another platform's cannot open the voice
            # session however correct or unexpired it is — saving a Groq key
            # here is exactly how it ends up refused by Google in a loop.
            # Detection is format-only and offline (providers.key_detect, the
            # same one the paste-any-key field uses): a certain/likely
            # other-platform shape is refused by name; a real Google key, or a
            # shape nobody recognises, goes through and Google arbitrates.
            try:
                from providers.key_detect import detect_api_key
                det = detect_api_key(key)
            except Exception as exc:  # noqa: BLE001 — detection must never break setup
                print(f"key detection unavailable ({exc})")
                det = None
            if det is not None and det.provider_id and det.provider_id != "gemini" \
                    and det.confidence in ("certain", "likely"):
                self._error.setText(
                    f"That looks like a {det.label} key — it belongs in a provider "
                    "row below, not the GEMINI LIVE box. Paste a Google AI "
                    "Studio key here.")
                self._mark_key_bad(True)
                self._key_input.setFocus()
                return
        if not key and not self._added:
            self._error.setText("Paste an API key at the top, or add at least one provider below.")
            self._mark_key_bad(True)
            return
        self._mark_key_bad(False)
        self.done.emit({
            "os": self._sel_os,
            "gemini_api_key": key,
            "providers": list(self._added),
        })


class HueWheel(QWidget):
    """
    Circular colour picker. The user drags the handle (small white circle)
    around the wheel to choose from ALL hues. The filled circle in the centre
    is a live preview of the selected colour.
    """

    hue_picked    = pyqtSignal(str)   # while dragging (live)
    hue_committed = pyqtSignal(str)   # when the handle is released

    _RING = 16   # ring thickness (px)

    def __init__(self, initial_hex: str = DEFAULT_UI_COLOR, parent=None):
        super().__init__(parent)
        self.setFixedSize(148, 148)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hue  = 0.53
        self._drag = False
        self.set_color(initial_hex)

    # ── API ──────────────────────────────────────────────────────────────────
    def color(self) -> str:
        return QColor.fromHsvF(self._hue, 1.0, 1.0).name()

    def set_color(self, hex_str: str):
        """Move the handle to the hue of a hex colour. Ignores text that is not a colour, and greys,
        which have no hue.
        """
        c = QColor((hex_str or "").strip())
        if c.isValid() and c.hsvHueF() >= 0:
            self._hue = c.hsvHueF()
            self.update()

    # ── geometry helpers ─────────────────────────────────────────────────────
    def _ring_rect(self) -> QRectF:
        m = self._RING / 2 + 3
        return QRectF(self.rect()).adjusted(m, m, -m, -m)

    def _hue_from_pos(self, pos: QPointF) -> float:
        c  = QRectF(self.rect()).center()
        dx = pos.x() - c.x()
        dy = c.y() - pos.y()          # screen y goes down — flip to math axis
        ang = math.atan2(dy, dx)      # [-π, π], counter-clockwise
        return (ang / (2 * math.pi)) % 1.0

    # ── drawing ──────────────────────────────────────────────────────────────
    def paintEvent(self, _):
        """Draw the rainbow ring, the preview circle (the chosen hue) inside it, and the draggable
        handle on the ring.
        """
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect   = self._ring_rect()
        center = rect.center()

        grad = QConicalGradient(center, 0)
        for i in range(0, 361, 20):
            grad.setColorAt(i / 360.0, QColor.fromHsvF((i % 360) / 360.0, 1.0, 1.0))
        p.setPen(QPen(QBrush(grad), self._RING))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(rect)

        # centre preview circle
        preview = QColor.fromHsvF(self._hue, 1.0, 1.0)
        inner   = rect.adjusted(30, 30, -30, -30)
        p.setPen(QPen(qcol(C.BORDER_B), 1))
        p.setBrush(QBrush(preview))
        p.drawEllipse(inner)

        # draggable handle
        r   = rect.width() / 2
        ang = self._hue * 2 * math.pi
        hx  = center.x() + r * math.cos(ang)
        hy  = center.y() - r * math.sin(ang)
        p.setPen(QPen(QColor("#00060a"), 2))
        p.setBrush(QBrush(QColor("#ffffff")))
        p.drawEllipse(QPointF(hx, hy), 7.5, 7.5)
        p.end()

    # ── fare ─────────────────────────────────────────────────────────────────
    def mousePressEvent(self, e):
        """Start a drag: jump to the hue under the pointer and announce it with `hue_picked`."""
        self._drag = True
        self._hue  = self._hue_from_pos(e.position())
        self.update()
        self.hue_picked.emit(self.color())

    def mouseMoveEvent(self, e):
        """While dragging, follow the pointer and announce each new hue with `hue_picked`."""
        if self._drag:
            self._hue = self._hue_from_pos(e.position())
            self.update()
            self.hue_picked.emit(self.color())

    def mouseReleaseEvent(self, e):
        """End the drag and announce the final hue with `hue_committed`."""
        if self._drag:
            self._drag = False
            self.hue_committed.emit(self.color())


class CustomizeOverlay(QWidget):
    """Floating overlay — change assistant name, user name, UI colour and voice."""

    saved = pyqtSignal(str, str, str, str, str)   # name, user, colour, voice, theme id
    restart_requested = pyqtSignal()              # the scale changed; relaunch to apply it
    _OW, _OH = 420, 704

    def __init__(self, assistant_name="", user_name="",
                 ui_color=DEFAULT_UI_COLOR, voice="", theme_id="classic_cyan", parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            CustomizeOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 18)
        lay.setSpacing(8)

        def _lbl(txt, fs=9, bold=False, color=C.PRI, align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt); w.setAlignment(align)
            w.setFont(QFont("Courier New", fs,
                            QFont.Weight.Bold if bold else QFont.Weight.Normal))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            return w

        _fs = (f"QLineEdit {{ background: #000d12; color: {C.TEXT}; "
               f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
               f"QLineEdit:focus {{ border: 1px solid {C.PRI}; }}")

        lay.addWidget(_lbl("⚙  CUSTOMISE ASSISTANT", 12, True))
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        lay.addWidget(_lbl("ASSISTANT NAME", 8, color=C.TEXT_DIM,
                            align=Qt.AlignmentFlag.AlignLeft))
        self._name_input = QLineEdit(assistant_name or identity.NAME)
        self._name_input.setFont(QFont("Courier New", 10))
        self._name_input.setFixedHeight(32)
        self._name_input.setStyleSheet(_fs)
        lay.addWidget(self._name_input)

        lay.addSpacing(4)
        lay.addWidget(_lbl("YOUR NAME  (leave blank for default sir / efendim)", 8,
                            color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        self._user_input = QLineEdit(user_name)
        self._user_input.setPlaceholderText("e.g.  Tony   (leave blank for auto)")
        self._user_input.setFont(QFont("Courier New", 10))
        self._user_input.setFixedHeight(32)
        self._user_input.setStyleSheet(_fs)
        lay.addWidget(self._user_input)

        # ── Assistant voice — Gemini prebuilt voices ─────────────────────────
        # Names are language-neutral proper nouns, so the row reads the same in
        # every locale. Selecting one and applying rebuilds the Live session.
        from memory.config_manager import AVAILABLE_VOICES, DEFAULT_VOICE
        lay.addSpacing(4)
        lay.addWidget(_lbl("ASSISTANT VOICE", 8, color=C.TEXT_DIM,
                            align=Qt.AlignmentFlag.AlignLeft))
        self._sel_voice   = (voice or DEFAULT_VOICE)
        if self._sel_voice not in AVAILABLE_VOICES:
            self._sel_voice = DEFAULT_VOICE
        self._voice_btns: dict[str, QPushButton] = {}
        voice_row = QHBoxLayout(); voice_row.setSpacing(4)
        for _v in AVAILABLE_VOICES:
            b = QPushButton(_v)
            b.setCheckable(True)
            b.setFixedHeight(28)
            b.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, name=_v: self._on_voice_pick(name))
            self._voice_btns[_v] = b
            voice_row.addWidget(b)
        lay.addLayout(voice_row)
        self._refresh_voice_btns()

        # ── Interface scale ──────────────────────────────────────────────────
        # Reported twice by the owner: the HUD is too small, and there is no way
        # to change it without editing config/api_keys.json by hand. Qt takes a
        # global scale factor only at start-up, so this writes the choice and
        # offers the relaunch that applies it — the honest version of "restart
        # to apply" rather than a control that silently does nothing.
        lay.addSpacing(4)
        scale_hdr = QHBoxLayout()
        scale_hdr.addWidget(_lbl("INTERFACE SCALE", 8, color=C.TEXT_DIM,
                                 align=Qt.AlignmentFlag.AlignLeft))
        # Anything from the floor to the ceiling, in 5% steps — the six presets
        # below are shortcuts, not the range.
        for _sym, _delta, _tip, _keys in (("−", -1, "Smaller", "Ctrl+-"),
                                          ("+", 1, "Larger", "Ctrl+=")):
            _b = QPushButton(_sym)
            _b.setFixedSize(22, 20)
            _b.setToolTip(f"{_tip} ({_keys})")
            _b.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
            _b.setCursor(Qt.CursorShape.PointingHandCursor)
            _b.setStyleSheet(f"""
                QPushButton {{ background: transparent; color: {C.TEXT_MED};
                    border: 1px solid {C.BORDER}; border-radius: 3px; }}
                QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI}; }}
            """)
            _b.clicked.connect(lambda _=False, d=_delta: self._nudge_scale(d))
            scale_hdr.addWidget(_b)
        scale_hdr.addStretch()
        self._scale_hint = _lbl("", 8, color=C.ACC2,
                                align=Qt.AlignmentFlag.AlignRight)
        scale_hdr.addWidget(self._scale_hint)
        lay.addLayout(scale_hdr)

        try:
            from memory.config_manager import get_ui_scale
            self._stored_scale = get_ui_scale()
            self._cur_scale = self._stored_scale or _auto_ui_scale()
        except Exception:
            self._stored_scale = 0.0
            self._cur_scale = 1.0
        # "Automatic" is a choice the user made, not something inferred from the
        # number matching a preset — on a 1080p screen the automatic value is
        # 1.40, and on a 1000-pixel screen it is exactly the 100% preset.
        self._auto_mode = not self._stored_scale
        self._scale_btns: dict[float, QPushButton] = {}
        scale_row = QHBoxLayout(); scale_row.setSpacing(4)
        for _pct in (100, 115, 130, 145, 165, 185):
            _v = _pct / 100.0
            b = QPushButton(f"{_pct}%")
            b.setCheckable(True)
            b.setFixedHeight(26)
            b.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, val=_v: self._on_scale_pick(val))
            self._scale_btns[_v] = b
            scale_row.addWidget(b)
        lay.addLayout(scale_row)

        restart_row = QHBoxLayout(); restart_row.setSpacing(6)
        self._restart_btn = QPushButton("⟲  RESTART TO APPLY")
        self._restart_btn.setFixedHeight(26)
        self._restart_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._restart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._restart_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.ACC2};
                border: 1px solid {C.BORDER_B}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; color: {C.PRI}; }}
        """)
        self._restart_btn.clicked.connect(self.restart_requested.emit)
        self._restart_btn.hide()
        restart_row.addWidget(self._restart_btn)
        self._auto_btn = QPushButton("AUTO")
        self._auto_btn.setFixedSize(52, 26)
        self._auto_btn.setToolTip("Let the screen decide (Ctrl+0)")
        self._auto_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._auto_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._auto_btn.setCheckable(True)
        self._auto_btn.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI}; }}
            QPushButton:checked {{ background: {C.PRI_GHO}; color: {C.PRI};
                border: 1px solid {C.PRI}; }}
        """)
        self._auto_btn.clicked.connect(self._on_auto_scale)
        restart_row.addWidget(self._auto_btn)
        restart_row.addStretch()
        lay.addLayout(restart_row)
        self._refresh_scale_btns()

        # ── Named visual presets ────────────────────────────────────────────
        lay.addSpacing(4)
        self._initial_theme = (theme_id if themes_mod.theme(theme_id) or theme_id == "custom"
                               else themes_mod.theme_id_for_color(ui_color))
        self._sel_theme = self._initial_theme
        theme_row = QHBoxLayout(); theme_row.setSpacing(8)
        theme_row.addWidget(_lbl("VISUAL THEME", 8, color=C.TEXT_DIM,
                                 align=Qt.AlignmentFlag.AlignLeft))
        self._theme_combo = QComboBox()
        for _theme_id, _theme in themes_mod.THEMES.items():
            self._theme_combo.addItem(_theme["label"], _theme_id)
        self._theme_combo.addItem("Custom colour", "custom")
        self._theme_combo.setFixedHeight(28)
        self._theme_combo.setStyleSheet(f"""
            QComboBox {{ background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 8px; }}
            QComboBox:hover {{ border-color: {C.PRI}; }}
            QComboBox QAbstractItemView {{ background: {C.PANEL}; color: {C.TEXT};
                selection-background-color: {C.PRI_GHO}; }}
        """)
        _theme_index = self._theme_combo.findData(self._sel_theme)
        self._theme_combo.setCurrentIndex(max(0, _theme_index))
        _theme = themes_mod.theme(self._sel_theme)
        self._theme_combo.setToolTip(_theme["description"] if _theme else "Custom accent colour.")
        self._theme_combo.currentIndexChanged.connect(self._on_theme_pick)
        theme_row.addWidget(self._theme_combo, 1)
        lay.addLayout(theme_row)

        # ── UI colour — colour wheel ─────────────────────────────────────────
        lay.addSpacing(4)
        clr_hdr = QHBoxLayout()
        clr_hdr.addWidget(_lbl("UI COLOUR  —  drag the handle", 8,
                               color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        clr_hdr.addStretch()
        df_btn = QPushButton("DEFAULT")
        df_btn.setFixedSize(64, 20)
        df_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        df_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        df_btn.setStyleSheet(_ghost_btn_qss())
        df_btn.clicked.connect(lambda: self._choose_theme("classic_cyan"))
        clr_hdr.addWidget(df_btn)
        lay.addLayout(clr_hdr)

        self._initial_color = (ui_color or DEFAULT_UI_COLOR).strip().lower()
        self._sel_color     = self._initial_color
        self.on_preview     = None   # callable(hex) — live preview; MainWindow wires it

        self._wheel = HueWheel(self._sel_color)
        wheel_row = QHBoxLayout()
        wheel_row.addStretch(); wheel_row.addWidget(self._wheel); wheel_row.addStretch()
        lay.addLayout(wheel_row)
        self._wheel.hue_picked.connect(self._on_wheel_pick)
        self._wheel.hue_committed.connect(self._on_wheel_commit)

        self._hex_input = QLineEdit(self._sel_color)
        self._hex_input.setPlaceholderText("#00d4ff   (custom hex colour)")
        self._hex_input.setFont(QFont("Courier New", 10))
        self._hex_input.setFixedHeight(28)
        self._hex_input.setStyleSheet(_fs)
        self._hex_input.textEdited.connect(self._on_hex_edited)
        lay.addWidget(self._hex_input)

        lay.addSpacing(6)
        btn_row = QHBoxLayout(); btn_row.setSpacing(8)

        save_btn = QPushButton("▸  APPLY CHANGES")
        save_btn.setFixedHeight(34)
        save_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setStyleSheet(_pri_btn_qss())
        save_btn.clicked.connect(self._save)
        btn_row.addWidget(save_btn)

        cancel_btn = QPushButton("CANCEL")
        cancel_btn.setFixedHeight(34)
        cancel_btn.setFont(QFont("Courier New", 9))
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setStyleSheet(_ghost_btn_qss())
        cancel_btn.clicked.connect(self._cancel)
        btn_row.addWidget(cancel_btn)
        lay.addLayout(btn_row)

    # ── voice selection ──────────────────────────────────────────────────────
    def _on_voice_pick(self, name: str):
        self._sel_voice = name
        self._refresh_voice_btns()

    def _refresh_voice_btns(self):
        """Highlight the selected voice pill; dim the rest."""
        for name, b in self._voice_btns.items():
            on = (name == self._sel_voice)
            b.setChecked(on)
            if on:
                b.setStyleSheet(f"""
                    QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI};
                        border: 1px solid {C.PRI}; border-radius: 3px; }}
                """)
            else:
                b.setStyleSheet(_ghost_btn_qss())

    # ── interface scale ──────────────────────────────────────────────────────
    def _on_scale_pick(self, value: float):
        """Persist the choice and offer the relaunch that makes it real."""
        lo, hi = _scale_bounds()
        try:
            value = round(max(lo, min(hi, float(value))), 2)
        except (TypeError, ValueError):
            return
        self._cur_scale = value
        self._auto_mode = False
        try:
            from memory.config_manager import save_ui_scale
            save_ui_scale(value)
        except Exception:
            pass
        self._refresh_scale_btns()
        self._restart_btn.show()
        self._scale_hint.setText(f"saved {int(round(value * 100))}% — restart to apply")

    def _nudge_scale(self, direction: int):
        """One 5% step up or down from whatever is in force now."""
        lo, hi = _scale_bounds()
        base = self._cur_scale or _auto_ui_scale()
        self._on_scale_pick(max(lo, min(hi, base + 0.05 * direction)))

    def _on_auto_scale(self):
        """Hand the scale back to the screen and say what that works out as."""
        try:
            from memory.config_manager import reset_ui_scale
            reset_ui_scale()
        except Exception:
            pass
        self._cur_scale = _auto_ui_scale()
        self._auto_mode = True
        self._refresh_scale_btns()
        self._restart_btn.show()
        self._scale_hint.setText(
            f"automatic — {int(round(self._cur_scale * 100))}% — restart to apply")

    def _refresh_scale_btns(self):
        """Check the scale button that matches the current scale (and the Auto button when auto mode is
        on), and draw the others plain.
        """
        if getattr(self, "_auto_btn", None) is not None:
            self._auto_btn.setChecked(bool(getattr(self, "_auto_mode", False)))
        for value, btn in self._scale_btns.items():
            on = abs(value - self._cur_scale) < 0.004
            btn.setChecked(on)
            if on:
                btn.setStyleSheet(f"""
                    QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI};
                        border: 1px solid {C.PRI}; border-radius: 3px; }}
                """)
            else:
                btn.setStyleSheet(_ghost_btn_qss())

    # ── theme and colour flow ────────────────────────────────────────────────
    def _choose_theme(self, theme_id: str):
        """Select a theme in the drop-down by its id.

        Selecting the theme that is already current sends no Qt signal, so the handler is called
        directly.
        """
        index = self._theme_combo.findData(theme_id)
        if index >= 0:
            if self._theme_combo.currentIndex() == index:
                # Selecting the already-current theme does not emit the Qt signal.
                self._on_theme_pick(index)
            else:
                self._theme_combo.setCurrentIndex(index)

    def _on_theme_pick(self, index: int):
        theme_id = str(self._theme_combo.itemData(index) or "custom")
        self._sel_theme = theme_id
        preset = themes_mod.theme(theme_id)
        self._theme_combo.setToolTip(preset["description"] if preset else "Custom accent colour.")
        if preset:
            self._set_color(preset["accent"], update_wheel=True, preview=True)

    def _mark_custom_theme(self):
        """Switch the theme drop-down to "custom" without triggering its change handler. Used when the
        colour is set by hand.
        """
        self._sel_theme = "custom"
        if getattr(self, "_theme_combo", None) is not None:
            index = self._theme_combo.findData("custom")
            if index >= 0 and self._theme_combo.currentIndex() != index:
                self._theme_combo.blockSignals(True)
                self._theme_combo.setCurrentIndex(index)
                self._theme_combo.blockSignals(False)
    def _set_color(self, hx: str, update_wheel: bool = True, preview: bool = True):
        """Updates the selected colour; hex box + wheel stay in sync, theme is live-previewed."""
        self._sel_color = hx.strip().lower()
        self._hex_input.blockSignals(True)
        self._hex_input.setText(self._sel_color)
        self._hex_input.blockSignals(False)
        if update_wheel:
            self._wheel.set_color(self._sel_color)
        if preview and self.on_preview:
            self.on_preview(self._sel_color)

    def _on_wheel_pick(self, hx: str):
        # While dragging: update the hex box, don't apply the theme yet
        self._mark_custom_theme()
        self._sel_color = hx
        self._hex_input.blockSignals(True)
        self._hex_input.setText(hx)
        self._hex_input.blockSignals(False)

    def _on_wheel_commit(self, hx: str):
        # Handle released → live-preview the whole interface
        self._set_color(hx, update_wheel=False)

    def _on_hex_edited(self, text: str):
        """Apply a typed colour once it is a full `#rrggbb` value: mark the theme custom, move the
        wheel and preview it. Anything shorter or invalid is ignored while the user is still typing.
        """
        t = text.strip().lower()
        if t.startswith("#") and len(t) == 7:
            try:
                int(t[1:], 16)
            except ValueError:
                return
            self._mark_custom_theme()
            self._set_color(t, update_wheel=True, preview=True)

    def _cancel(self):
        """Close without saving. Undoes a live preview by restoring the colour and theme the panel was
        opened with, and resets the theme box and its tooltip.
        """
        # If a preview was applied, revert to the colour/theme from launch.
        if self.on_preview and self._sel_color != self._initial_color:
            self.on_preview(self._initial_color)
        self._sel_color = self._initial_color
        self._sel_theme = self._initial_theme
        _index = self._theme_combo.findData(self._initial_theme)
        if _index >= 0:
            self._theme_combo.blockSignals(True)
            self._theme_combo.setCurrentIndex(_index)
            self._theme_combo.blockSignals(False)
        _preset = themes_mod.theme(self._initial_theme)
        self._theme_combo.setToolTip(_preset["description"] if _preset else "Custom accent colour.")
        self.hide()

    def _save(self):
        name = self._name_input.text().strip() or identity.NAME
        user = self._user_input.text().strip()
        self.saved.emit(name, user, self._sel_color or DEFAULT_UI_COLOR,
                        self._sel_voice, self._sel_theme)
        self.hide()


class ToolsOverlay(QWidget):
    """The tool list, in tabs: what Ultron can do, grouped, and what is missing.

    This is the panel that makes the catalog visible. It reads `core.tool_catalog`
    lazily on open — never at import — so a slow or broken tool file cannot delay
    the window, and it shows unavailable tools with the loader's own reason
    instead of hiding them. A capability that is silently absent is the fault
    this panel exists to stop repeating.
    """

    _OW, _OH = 720, 520

    health_result = pyqtSignal(str)   # full report text from RUN HEALTH CHECK

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            ToolsOverlay {{
                background: rgba(0, 6, 10, 250);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedSize(self._OW, self._OH)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(8)

        header = QLabel("🛠  TOOLS")
        header.setFont(QFont("Courier New", 12, QFont.Weight.Bold))
        header.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(header)

        self._count = QLabel("reading the tool list…")
        self._count.setFont(QFont("Courier New", 8))
        self._count.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        lay.addWidget(self._count)

        self._tabs = QTabWidget()
        self._tabs.setFont(QFont("Courier New", 8))
        self._tabs.setStyleSheet(f"""
            QTabWidget::pane {{ border: 1px solid {C.BORDER}; }}
            QTabBar::tab {{
                background: transparent; color: {C.TEXT_MED};
                padding: 5px 10px; border: 1px solid {C.BORDER};
            }}
            QTabBar::tab:selected {{ color: {C.PRI}; border-color: {C.BORDER_B}; }}
        """)
        lay.addWidget(self._tabs, 1)

        health_btn = QPushButton("▸  RUN HEALTH CHECK")
        health_btn.setFixedHeight(30)
        health_btn.setFont(QFont("Courier New", 9))
        health_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        health_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{
                background: {C.PRI_GHO}; border: 1px solid {C.PRI};
            }}
        """)
        health_btn.clicked.connect(self._run_health_check)
        lay.addWidget(health_btn)

        close_btn = QPushButton("CLOSE")
        close_btn.setFixedHeight(30)
        close_btn.setFont(QFont("Courier New", 9))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.BORDER_B}; }}
        """)
        close_btn.clicked.connect(self.close)
        lay.addWidget(close_btn)

        self.reload()

    # -- data -----------------------------------------------------------------
    def _run_health_check(self):
        """Run the predetermined checks in a subprocess; the report is typed into the log.

        Off the UI thread (a disk scan can take seconds) and out of process
        (a hung probe times out in the child, never freezes this window).
        The signal crosses threads exactly the way LogWidget._sig does.
        """
        import subprocess
        import sys
        import threading
        from pathlib import Path

        def _worker():
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "ultron_workers.health_check",
                     "--root", str(Path(__file__).resolve().parent)],
                    capture_output=True, text=True, timeout=180, check=False,
                )
                text = (proc.stdout or proc.stderr or "").strip()
            except Exception as exc:  # reported in the log, never raised into Qt
                text = f"health check could not run: {exc!r}"
            self.health_result.emit(text or "health check produced no output")

        self._count.setText("running health checks…")
        threading.Thread(target=_worker, daemon=True, name="health-check").start()

    def reload(self):
        """Build the tabs from the catalog. Failure is shown, never swallowed."""
        try:
            from core import tool_catalog
            entries = tool_catalog.build()
            groups = tool_catalog.grouped(entries)
        except Exception as exc:                                # noqa: BLE001
            self._count.setText(f"the tool list could not be read: {exc}")
            return
        while self._tabs.count():
            widget = self._tabs.widget(0)
            self._tabs.removeTab(0)
            widget.deleteLater()

        ready = sum(1 for entry in entries if entry.available)
        self._count.setText(f"{len(entries)} tools · {ready} usable on this machine")
        for category, items in groups.items():
            self._tabs.addTab(self._build_tab(items), category.upper())

    def _build_tab(self, entries) -> QWidget:
        """Build one tab page that lists the given tools, one wrapped line each.

        Available tools are drawn brighter than unavailable ones, and bridges use the accent colour
        when available.
        """
        page = QWidget()
        inner = QVBoxLayout(page)
        inner.setContentsMargins(10, 8, 10, 8)
        inner.setSpacing(6)
        for entry in entries:
            row = QLabel(entry.line())
            row.setWordWrap(True)
            row.setFont(QFont("Courier New", 8))
            colour = C.TEXT_MED if entry.available else C.TEXT_DIM
            if entry.kind == "bridge":
                colour = C.PRI if entry.available else C.TEXT_DIM
            row.setStyleSheet(f"color: {colour}; background: transparent;")
            inner.addWidget(row)
        inner.addStretch(1)
        return page


class PluginManagerOverlay(QWidget):
    """Floating overlay — lists discovered plugins with per-plugin ON/OFF toggles."""

    _OW = 420

    def __init__(self, plugins: list[dict], parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            PluginManagerOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(6)

        hdr = QLabel("🧩  PLUGIN MANAGER")
        hdr.setFont(QFont("Courier New", 12, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(hdr)
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        if not plugins:
            empty = QLabel("No plugins found in /plugins.")
            empty.setFont(QFont("Courier New", 8))
            empty.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(empty)

        for p in plugins:
            lay.addLayout(self._build_row(p))

        lay.addSpacing(4)
        close_btn = QPushButton("CLOSE")
        close_btn.setFixedHeight(30)
        close_btn.setFont(QFont("Courier New", 9))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(_ghost_btn_qss())
        close_btn.clicked.connect(self.hide)
        lay.addWidget(close_btn)
        self.adjustSize()

    def _build_row(self, p: dict) -> QHBoxLayout:
        """Build one plugin's row: its name and an ON/OFF button.

        A broken plugin shows its file name with a warning, a disabled BROKEN button, and its error
        as the tooltip.
        """
        row = QHBoxLayout(); row.setSpacing(6)

        label_text = p["name"] if p["valid"] else f"{p['name']}  (⚠ {p['file']})"
        lbl = QLabel(label_text)
        lbl.setFont(QFont("Courier New", 8))
        lbl.setStyleSheet(f"color: {C.TEXT if p['valid'] else C.TEXT_DIM}; background: transparent;")
        lbl.setToolTip(p["description"] if p["valid"] else p["error"])
        lbl.setWordWrap(False)
        row.addWidget(lbl, stretch=1)

        btn = QPushButton()
        btn.setToolTip("Enable or disable this plugin.")
        btn.setFixedSize(72, 24)
        btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        if not p["valid"]:
            btn.setText("BROKEN")
            btn.setEnabled(False)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
            """)
        else:
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._style_toggle(btn, p["enabled"])
            btn.clicked.connect(lambda _, name=p["name"], b=btn: self._toggle(name, b))
        row.addWidget(btn)
        return row

    def _style_toggle(self, btn: QPushButton, enabled: bool):
        """Draw the toggle button as ON (green) or OFF (dim)."""
        if enabled:
            btn.setText("ON")
            btn.setStyleSheet(_green_btn_qss())
        else:
            btn.setText("OFF")
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
            """)

    def _toggle(self, name: str, btn: QPushButton):
        from memory.config_manager import get_plugin_enabled, save_plugin_enabled
        new_val = not get_plugin_enabled(name)
        save_plugin_enabled(name, new_val)
        self._style_toggle(btn, new_val)


class _HudOverlay(QWidget):
    """Base for the floating panels placed by hand over the HUD.

    They are children of the central widget but sit in no layout, so Qt never
    invalidates the region they occupy when they hide or shrink: the HUD keeps
    painting around them and their last frame stays on screen as a ghost. Any
    overlay positioned with _centre_overlay needs this."""

    def hideEvent(self, e):
        """Repaint the part of the parent this overlay was covering, just before it stops covering it.
        """
        p = self.parentWidget()
        if p is not None:
            # Repaint exactly what we were covering, before we stop covering it.
            p.update(self.geometry())
        super().hideEvent(e)

    def closeEvent(self, e):
        """Repaint the part of the parent this overlay was covering, then close."""
        p = self.parentWidget()
        if p is not None:
            p.update(self.geometry())
        super().closeEvent(e)


class ConfirmBanner(_HudOverlay):
    """The gate in front of an action that cannot be taken back.

    The old confirmation was a tool parameter the model filled in itself, which
    means it confirmed its own shutdown requests. This is the interface asking,
    and the answer travels from a human finger to core/confirm.py without the
    model in the loop. Nothing blocks while it is up: the assistant keeps
    talking, so this costs no latency — unlike the old gate, which spent two
    tool round trips on every power command."""

    answered = pyqtSignal(bool)
    _OW = 430
    _DETAIL_MAX_H = 240        # taller than this and the details scroll, and the banner says so

    def __init__(self, title: str, detail: str, parent=None):
        super().__init__(parent)
        # What is drawn is what was sent: written-out invisible characters, plain text only, and a
        # marker (never silence) if anything is clipped. See core/display_text.py.
        title, detail = display_text.for_banner(title, detail)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            ConfirmBanner {{
                background: rgba(14, 3, 0, 250);
                border: 1px solid {C.ACC};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(8)

        hdr = QLabel("⚠  CONFIRM")
        hdr.setFont(QFont("Courier New", 11, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.ACC}; background: transparent;")
        lay.addWidget(hdr)

        ttl = QLabel(title)
        ttl.setTextFormat(Qt.TextFormat.PlainText)       # a QLabel guesses HTML unless told
        ttl.setWordWrap(True)
        ttl.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
        ttl.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
        lay.addWidget(ttl)

        if detail:
            # A read-only box, set with setPlainText: nothing in it is ever read as markup. It grows
            # to fit the text up to _DETAIL_MAX_H and scrolls beyond that, so a long change or a long
            # argument is read in full, with the buttons still on the screen.
            box = QTextEdit()
            box.setReadOnly(True)
            box.setAcceptRichText(False)
            box.setFrameShape(QFrame.Shape.NoFrame)
            box.setFont(QFont("Courier New", 8))
            box.setStyleSheet(
                f"QTextEdit {{ color: {C.TEXT_MED}; background: transparent; border: none; }}")
            box.setPlainText(detail)
            inner = self._OW - 40                         # the layout margins are 20 a side
            box.setFixedWidth(inner)
            box.document().setTextWidth(inner - 22)       # room for the scroll bar
            wanted = int(box.document().size().height()) + 14
            box.setFixedHeight(min(wanted, self._DETAIL_MAX_H))
            lay.addWidget(box)
            if wanted > self._DETAIL_MAX_H:
                more = QLabel(f"{len(detail):,} characters. Scroll the box above to read all of "
                              f"it before you press CONFIRM.")
                more.setTextFormat(Qt.TextFormat.PlainText)
                more.setWordWrap(True)
                more.setFont(QFont("Courier New", 8))
                more.setStyleSheet(f"color: {C.ACC}; background: transparent;")
                lay.addWidget(more)

        row = QHBoxLayout(); row.setSpacing(8)

        yes = QPushButton("▸  CONFIRM")
        yes.setFixedHeight(32)
        yes.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        yes.setCursor(Qt.CursorShape.PointingHandCursor)
        yes.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.ACC};
                border: 1px solid {C.ACC}; border-radius: 3px; }}
            QPushButton:hover {{ background: rgba(255,107,0,40); }}
        """)
        yes.clicked.connect(lambda: self.answered.emit(True))
        row.addWidget(yes)

        no = QPushButton("CANCEL")
        no.setFixedHeight(32)
        no.setFont(QFont("Courier New", 9))
        no.setCursor(Qt.CursorShape.PointingHandCursor)
        no.setStyleSheet(_ghost_btn_qss())
        no.clicked.connect(lambda: self.answered.emit(False))
        row.addWidget(no)
        lay.addLayout(row)

        # Default focus on CANCEL: if someone hits Enter without reading, the
        # safe answer wins.
        no.setDefault(True)
        no.setFocus()


class AudioDeviceOverlay(_HudOverlay):
    """Choose which microphone JARVIS listens to and which speakers it uses.

    Both audio streams used to open with no `device=` at all, so they always
    took the OS default — which on Windows moves by itself the moment a headset
    is plugged in. 'JARVIS can't hear me' is usually 'JARVIS is listening to the
    webcam'."""

    picked = pyqtSignal()      # emitted after Apply, when something changed

    # THESE EXIST BECAUSE QTimer.singleShot FROM A WORKER THREAD NEVER FIRES.
    #
    # The first version posted results back with `QTimer.singleShot(0, fn)` from
    # inside the audio thread. A QTimer belongs to the thread that creates it,
    # and that thread has no event loop — so the timer was created, never ran,
    # and the panel sat on "Speak now…" for ever while the recording finished
    # silently behind it. Reported as "I saw no sign of anything at all", which
    # is precisely what it looked like.
    #
    # A signal is the thread-safe way across: Qt queues it onto the receiving
    # object's thread, which for a widget is the GUI thread. Both carry only
    # plain values — never a widget — because the widgets belong to the GUI
    # thread and the worker must not touch them even to pass them along.
    _level_seen = pyqtSignal(int)          # 0-100, while recording
    _test_result = pyqtSignal(str, bool)   # sentence, was it good

    _OW = 460

    def __init__(self, parent=None):
        super().__init__(parent)
        from core.audio_devices import list_devices, DEFAULT_LABEL
        from memory.config_manager import get_input_device, get_output_device

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            AudioDeviceOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(6)

        hdr = QLabel("🎧  AUDIO DEVICES")
        hdr.setFont(QFont("Courier New", 12, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(hdr)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        _combo_css = (
            f"QComboBox {{ background: #000d12; color: {C.TEXT}; "
            f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
            f"QComboBox:hover {{ border-color: {C.BORDER_B}; }}"
            f"QComboBox QAbstractItemView {{ background: #000d12; color: {C.TEXT}; "
            f"selection-background-color: {C.PRI_GHO}; border: 1px solid {C.BORDER}; }}"
        )

        _test_css = (
            f"QPushButton {{ background: transparent; color: {C.TEXT_DIM}; "
            f"border: 1px solid {C.BORDER}; border-radius: 3px; }}"
            f"QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI_DIM}; }}"
            f"QPushButton:disabled {{ color: {C.BORDER}; }}"
        )

        def _row(label: str, kind: str, current: str) -> QComboBox:
            cap = QLabel(label)
            cap.setFont(QFont("Courier New", 8))
            cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(cap)

            box = QComboBox()
            box.setFont(QFont("Courier New", 9))
            box.setFixedHeight(30)
            box.setStyleSheet(_combo_css)
            # The list is served from a cache warmed on a background thread at
            # startup, so opening this panel never blocks the Qt thread on the
            # host audio API.
            box.addItem(DEFAULT_LABEL, "")
            for name in list_devices(kind):
                box.addItem(name, name)
            idx = box.findData(current) if current else 0
            box.setCurrentIndex(idx if idx >= 0 else 0)
            if current and idx < 0:
                # Saved device is not plugged in right now. Show it rather than
                # silently resetting the user's choice to default.
                box.addItem(f"{current}  (not connected)", current)
                box.setCurrentIndex(box.count() - 1)

            # THE ONE CHECK THE STARTUP PROBE CANNOT MAKE.
            #
            # core/audio_devices decides at launch whether a device opens and
            # whether it moves audio, and it does that with silence. A muted
            # microphone, a level slider at zero and a privacy shutter all pass
            # every one of those tests and still deliver a flat line — the only
            # thing that separates them from a working microphone is a person
            # speaking into it.
            #
            # So the button is here, beside the dropdown, in the panel somebody
            # opens when JARVIS cannot hear them. It replaces a loose
            # `ses_testi.py` in the project root that nobody would ever find.
            btn_row = QHBoxLayout(); btn_row.setSpacing(6)
            btn_row.addWidget(box, 1)
            test = QPushButton("TEST")
            test.setFixedSize(64, 30)
            test.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            test.setCursor(Qt.CursorShape.PointingHandCursor)
            test.setStyleSheet(_test_css)
            btn_row.addWidget(test)
            lay.addLayout(btn_row)

            # A meter, because a static label is indistinguishable from a hang.
            # Three seconds of "Speak now" with nothing moving was reported as
            # "I saw no sign of anything" — correctly, since nothing on screen
            # responded to the user's voice.
            meter = QProgressBar()
            meter.setRange(0, 100)
            meter.setValue(0)
            meter.setTextVisible(False)
            meter.setFixedHeight(6)
            meter.setStyleSheet(
                f"QProgressBar {{ background: #000d12; border: 1px solid {C.BORDER}; "
                f"border-radius: 3px; }}"
                f"QProgressBar::chunk {{ background: {C.PRI}; border-radius: 2px; }}")
            meter.hide()
            lay.addWidget(meter)

            result = QLabel("")
            result.setWordWrap(True)
            result.setFont(QFont("Courier New", 8))
            result.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(result)

            test.clicked.connect(
                lambda _=False, k=kind, b=box, t=test, r=result, m=meter:
                    self._run_test(k, b, t, r, m))
            return box

        # Which row is being tested right now. One at a time — the button is
        # disabled for the duration — so a single slot is enough, and it keeps
        # widgets off the signal payload.
        self._active = None                # (button, label, meter)
        self._level_seen.connect(self._on_level)
        self._test_result.connect(self._on_result)

        self._in_box  = _row(f"MICROPHONE — what {identity.NAME} hears you with",
                             "input", get_input_device())
        lay.addSpacing(4)
        self._out_box = _row(f"SPEAKERS — what {identity.NAME} talks through",
                             "output", get_output_device())

        # ── Output volume, beside the output device ──────────────────────────
        #
        # Choosing "Realtek(R) Audio" here and finding it far too quiet used to
        # mean leaving this panel, opening the system sound settings, finding
        # the same endpoint again and moving a slider there. The volume belongs
        # next to the device it applies to.
        _vol_now = None
        try:
            from core.audio_devices import get_output_volume
            # The SELECTED output, not the system default. Somebody puts the
            # assistant on their speakers and keeps everything else in their
            # headphones; a slider labelled with one device that moves the
            # other is worse than no slider at all.
            _vol_now = get_output_volume(self._out_box.currentData() or "")
        except Exception:
            pass

        if _vol_now is not None:
            vcap = QLabel("OUTPUT VOLUME")
            vcap.setFont(QFont("Courier New", 8))
            vcap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addSpacing(4)
            lay.addWidget(vcap)

            vrow = QHBoxLayout(); vrow.setSpacing(8)
            self._vol = QSlider(Qt.Orientation.Horizontal)
            self._vol.setRange(0, 100)
            self._vol.setValue(int(_vol_now))
            self._vol.setFixedHeight(22)
            self._vol.setStyleSheet(
                f"QSlider::groove:horizontal {{ background: #000d12; height: 4px; "
                f"border: 1px solid {C.BORDER}; border-radius: 2px; }}"
                f"QSlider::sub-page:horizontal {{ background: {C.PRI_DIM}; "
                f"border-radius: 2px; }}"
                f"QSlider::handle:horizontal {{ background: {C.PRI}; width: 10px; "
                f"margin: -5px 0; border-radius: 5px; }}")
            self._vol_lbl = QLabel(f"{int(_vol_now)}%")
            self._vol_lbl.setFont(QFont("Courier New", 8))
            self._vol_lbl.setFixedWidth(40)
            self._vol_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
            vrow.addWidget(self._vol, 1)
            vrow.addWidget(self._vol_lbl)
            lay.addLayout(vrow)

            # valueChanged fires for every pixel of a drag, and each one is a
            # COM call into the audio endpoint. sliderReleased fires once, when
            # the user has decided — the label still follows the handle so the
            # number moves while they drag.
            self._vol.valueChanged.connect(
                lambda v: self._vol_lbl.setText(f"{v}%"))
            self._vol.sliderReleased.connect(self._apply_volume)
            self._out_box.currentIndexChanged.connect(
                lambda _i: self._volume_follows_device())

        note = QLabel("Applying reconnects the session. Your conversation is kept.")
        note.setWordWrap(True)
        note.setFont(QFont("Courier New", 8))
        note.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        lay.addSpacing(6)
        lay.addWidget(note)

        row = QHBoxLayout(); row.setSpacing(8)
        ok = QPushButton("▸  APPLY")
        ok.setFixedHeight(32)
        ok.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        ok.setCursor(Qt.CursorShape.PointingHandCursor)
        ok.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px; }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
        """)
        ok.clicked.connect(self._apply)
        row.addWidget(ok)

        cancel = QPushButton("CLOSE")
        cancel.setFixedHeight(32)
        cancel.setFont(QFont("Courier New", 9))
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.setStyleSheet(_ghost_btn_qss())
        cancel.clicked.connect(self.hide)
        row.addWidget(cancel)
        lay.addLayout(row)

    def _apply_volume(self):
        """Set the system output volume from the slider, off the Qt thread.

        The Windows path goes through COM, which can block for tens of
        milliseconds; that is not long enough to see but is long enough to
        stutter a drag, and there is no reason to make the interface wait for
        it.
        """
        import threading
        value = self._vol.value()
        device = self._out_box.currentData() or ""

        def _work():
            from core import audio_devices
            if not audio_devices.set_output_volume(value, device):
                print(f"[Audio] the volume of '{device}' could not be set "
                      f"to {value}%")

        threading.Thread(target=_work, daemon=True, name="audio-volume").start()

    def _volume_follows_device(self):
        """Re-read the slider when the chosen output changes.

        Each device keeps its own level, so leaving the handle where it was
        would show the previous device's volume against the new device's name —
        and the next drag would then jump it there.
        """
        if not hasattr(self, "_vol"):
            return
        try:
            from core.audio_devices import get_output_volume
            now = get_output_volume(self._out_box.currentData() or "")
        except Exception:
            now = None
        if now is None:
            return
        self._vol.blockSignals(True)
        self._vol.setValue(int(now))
        self._vol.blockSignals(False)
        self._vol_lbl.setText(f"{int(now)}%")

    def _run_test(self, kind, box, button, label, meter=None):
        """Record or play for real, off the Qt thread.

        Both calls block for seconds — recording waits for the user to speak,
        the tone waits for itself — and doing that on the Qt thread freezes the
        HUD, which is the mistake Mark LV already paid for once with a 2.1
        second wake-word import in the settings drawer.

        Results come back by signal, not by timer. See the note on
        `_level_seen` above for why that distinction is the whole feature.
        """
        import threading

        name = box.currentData() or ""
        self._active = (button, label, meter)
        button.setEnabled(False)
        label.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        label.setText("Speak now…" if kind == "input" else "Playing a tone…")
        if meter is not None and kind == "input":
            meter.setValue(0)
            meter.show()

        def _work():
            from core import audio_devices
            try:
                if kind == "input":
                    res = audio_devices.measure_input(
                        name,
                        on_level=lambda f: self._level_seen.emit(int(f * 100)))
                    text = f"peak {res['peak']}  —  {res['verdict']}"
                else:
                    res = audio_devices.play_tone(name)
                    text = res["verdict"]
                good = bool(res.get("ok", False))
            except Exception as e:
                text, good = f"The test itself failed: {e}", False
            self._test_result.emit(text, good)

        threading.Thread(target=_work, daemon=True, name=f"audio-test-{kind}").start()

    def _on_level(self, value: int):
        """A live level, already on the GUI thread thanks to the signal."""
        if self._active and self._active[2] is not None:
            self._active[2].setValue(max(0, min(100, value)))

    def _on_result(self, text: str, good: bool):
        """Show the result of a device test: re-enable the test button, reset and hide its level meter,
        and put the text in its label (accent colour for success, dim for failure). Ignored when no
        test is running.
        """
        if not self._active:
            return
        button, label, meter = self._active
        self._active = None
        button.setEnabled(True)
        if meter is not None:
            meter.setValue(0)
            meter.hide()
        label.setStyleSheet(
            f"color: {C.PRI if good else C.TEXT_DIM}; background: transparent;")
        label.setText(text)

    def _apply(self):
        """Save the chosen input and output devices and close.

        Emits `picked` only when a choice changed, so pressing Apply with no change does not cost a
        reconnect.
        """
        from memory.config_manager import (
            get_input_device, get_output_device,
            save_input_device, save_output_device,
        )
        new_in  = self._in_box.currentData()  or ""
        new_out = self._out_box.currentData() or ""
        changed = (new_in != get_input_device()) or (new_out != get_output_device())
        save_input_device(new_in)
        save_output_device(new_out)
        self.hide()
        # Only rebuild the session if something actually moved — a no-op Apply
        # should not cost a reconnect.
        if changed:
            self.picked.emit()


class MemoryOverlay(_HudOverlay):
    """Everything JARVIS has stored about you, and when it learned it.

    Memory used to be a 2200-character store that deleted its oldest entries
    when full and mentioned it only on stdout. The cap is gone; this panel is
    the other half of that change — a memory you cannot inspect is a memory you
    cannot trust, and 'delete' has to be something the person can do."""

    _OW = 520

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            MemoryOverlay {{
                background: rgba(0, 6, 10, 246);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(20, 16, 20, 16)
        self._lay.setSpacing(5)
        self._rebuild()

    def _clear_layout(self):
        """Take every item out of the layout and detach it from the widget tree
        in this call.

        deleteLater() on its own is not enough: it queues destruction for the
        next event-loop pass, and until then the old rows are still children of
        this widget and still paint — which is what drew half of the previous
        panel over the new one. setParent(None) removes them from the tree now;
        deleteLater() then frees them safely."""
        while self._lay.count():
            item = self._lay.takeAt(0)
            w = item.widget()
            if w is not None:
                # hide() stops it painting in this frame; deleteLater() frees it
                # safely afterwards. setParent(None) would also stop the paint,
                # but it turns the widget into a top-level window for the moment
                # between the two calls, which is not something to leave lying
                # around inside a click handler.
                w.hide()
                w.deleteLater()
                continue
            sub = item.layout()
            if sub is not None:
                while sub.count():
                    si = sub.takeAt(0)
                    sw = si.widget()
                    if sw is not None:
                        sw.hide()
                        sw.deleteLater()
                sub.deleteLater()

    def _settle(self, before):
        """Size the panel to its content, re-centre it, and repaint what the old
        size covered.

        The re-size has to happen here rather than at the end of _rebuild
        because Qt has not polished the freshly-created children at that point,
        so the size hint it would read is the empty-layout one. Measured: a
        first adjustSize() returned 32 px for a panel whose content needed 155,
        and a second call — after the same widgets had been through the event
        loop — returned 155. So this runs twice: once now, once on the next
        turn, from _rebuild.

        The re-centre and the repaint are needed because the overlay is placed
        by hand and is in no layout: shrinking it leaves it off-centre and
        leaves its former pixels on screen, since nothing tells the parent that
        region changed. The repaint has to cover the union of the old and new
        rectangles."""
        self._lay.invalidate()
        self._lay.activate()
        self.updateGeometry()
        self.adjustSize()

        p = self.parentWidget()
        if p is None:
            self.update()
            return
        self.move(max(0, (p.width()  - self.width())  // 2),
                  max(0, (p.height() - self.height()) // 2))
        p.update(before.united(self.geometry()))
        self.update()

    def _rebuild(self):
        """Redraw the panel: a header, the number of stored facts, then every fact (newest first) in a
        scrolling list, each with a button to forget it.

        The size is settled again on the next event-loop turn (`_settle`), because the first size
        hint is not final. That is harmless when the first pass was right, since `_settle` can be
        repeated.
        """
        before = self.geometry()
        self._clear_layout()

        from memory.memory_manager import all_entries_for_ui

        hdr = QLabel("🧠  WHAT JARVIS REMEMBERS")
        hdr.setFont(QFont("Courier New", 12, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        self._lay.addWidget(hdr)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        self._lay.addWidget(sep)

        rows = all_entries_for_ui()

        cap = QLabel(f"{len(rows)} stored facts — newest first. "
                     f"Nothing here is sent anywhere; it lives in "
                     f"memory/long_term.json on this machine.")
        cap.setWordWrap(True)
        cap.setFont(QFont("Courier New", 8))
        cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._lay.addWidget(cap)

        if not rows:
            empty = QLabel("Nothing stored yet.")
            empty.setFont(QFont("Courier New", 9))
            empty.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            self._lay.addWidget(empty)
        else:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFixedHeight(min(420, 34 * len(rows) + 10))
            scroll.setStyleSheet(
                f"QScrollArea {{ border: 1px solid {C.BORDER}; border-radius: 3px; "
                f"background: transparent; }}"
            )
            inner = QWidget()
            ilay  = QVBoxLayout(inner)
            ilay.setContentsMargins(6, 6, 6, 6)
            ilay.setSpacing(3)

            for r in rows:
                line = QHBoxLayout(); line.setSpacing(6)
                txt = QLabel(f"<b>{r['key'].replace('_', ' ')}</b> "
                             f"<span style='color:{C.TEXT_MED}'>— {r['value']}</span>")
                txt.setWordWrap(True)
                txt.setFont(QFont("Courier New", 8))
                txt.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
                line.addWidget(txt, 1)

                meta = QLabel(f"{r['category'][:4]} · {r['updated'] or '—'}")
                meta.setFont(QFont("Courier New", 8))
                meta.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
                line.addWidget(meta)

                rm = QPushButton("✕")
                rm.setFixedSize(20, 20)
                rm.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
                rm.setCursor(Qt.CursorShape.PointingHandCursor)
                rm.setToolTip("Forget this")
                rm.setStyleSheet(f"""
                    QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                        border: 1px solid {C.BORDER}; border-radius: 3px; }}
                    QPushButton:hover {{ color: {C.RED}; border-color: {C.RED}; }}
                """)
                rm.clicked.connect(
                    lambda _=False, c=r["category"], k=r["key"]: self._forget(c, k))
                line.addWidget(rm)

                holder = QWidget()
                holder.setLayout(line)
                ilay.addWidget(holder)

            ilay.addStretch()
            scroll.setWidget(inner)
            self._lay.addWidget(scroll)

        close = QPushButton("CLOSE")
        close.setFixedHeight(30)
        close.setFont(QFont("Courier New", 9))
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setStyleSheet(_ghost_btn_qss())
        close.clicked.connect(self.hide)
        self._lay.addWidget(close)

        self._settle(before)
        # …and again once Qt has polished the new children, because the size
        # hint is not final until then. Harmless when the first pass already
        # got it right: _settle is idempotent.
        QTimer.singleShot(0, lambda g=before: self._settle(g))

    def _forget(self, category: str, key: str):
        """Delete one remembered fact, then rebuild the list on the next event-loop turn.

        Rebuilding inside the click handler would destroy the very button that sent the signal, and
        Qt may still touch the sender after the slot returns.
        """
        from memory.memory_manager import forget
        forget(key, category)
        # Rebuild on the NEXT event-loop turn, not inside this click handler.
        # The rebuild destroys the very ✕ button that emitted this signal, and
        # Qt is entitled to touch the sender after a slot returns; tearing it
        # down mid-emission is how a widget ends up half-alive on screen.
        QTimer.singleShot(0, self._rebuild)


class _ScrollSafeCombo(QComboBox):
    """A dropdown that does not change when you scroll past it.

    Qt's default is that a combo box under the pointer swallows the wheel and
    steps its own value with it. Inside a scrolling panel that is not a
    convenience, it is a trap: scrolling down the list of settings silently
    changes whichever ones the pointer crossed on the way, and nothing on screen
    says so. It was reported as "selections move around when I scroll", and it
    is the same bug every Qt settings panel has until somebody fixes it.

    The wheel is only accepted when the box has been clicked into. Otherwise the
    event is passed up, which is what makes the panel scroll instead.
    """

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        # StrongFocus so it can still be tabbed to and used from the keyboard;
        # the wheel is gated on having focus, not on being focusable.
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, e):
        """Change the selection with the wheel only when the box has focus, so scrolling the panel does
        not change a setting by accident.
        """
        if self.hasFocus():
            super().wheelEvent(e)
        else:
            e.ignore()


class _LiveMailbox:
    """What a background read may touch when it finishes, and the only thing it may touch: a counter.

    A panel starts reads in the background: the installed voices, and Piper's list of published voices, which is an
    HTTPS call that can run for twenty seconds. A read that finishes late must not call into Qt. Twice it did, and twice
    the process died with a segmentation fault (CI exit code 245, at providers/tts_piper.py line 170). First the read was
    handed a signal of the PANEL, which was gone. Then it was handed a signal of a shared relay object, which was not
    immortal after all: it is destroyed with the QApplication, and the self-test destroys its application when one test
    returns, as closing the program does. A bound signal keeps a raw pointer, so the late call landed on freed memory.

    A plain counter has no Qt in it. It cannot be freed, and `announce` works from any thread at any time, with the
    application there or not. Each panel looks at the count on a timer of its own (`ProvidersOverlay._poll_live`), and
    that timer belongs to the panel and is destroyed with it. tests/test_providers_panel_threads.py holds this."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._count = 0

    def announce(self) -> None:
        """A read has finished. Called from a worker thread, possibly long after every window is gone."""
        with self._lock:
            self._count += 1

    def count(self) -> int:
        with self._lock:
            return self._count


_LIVE_MAILBOX = _LiveMailbox()
_LIVE_POLL_MS = 250       # how often an open panel looks for news from its background reads


class ProvidersOverlay(_HudOverlay):
    """Choose what runs the assistant: Gemini Live, or your own stack.

    WHAT THE FIRST VERSION GOT WRONG, AND WHY IT IS WORTH WRITING DOWN
        It listed the PROVIDERS, and a provider here covers thirteen services at
        once because they all speak the same protocol. That is the right shape
        for the code — it is why `llm_openai.py` is one file instead of thirteen
        — and it is the wrong shape for a person.

        Watched in use: somebody who wanted to run a model on their own machine
        opened the dropdown, saw a single entry reading "OpenAI-compatible", and
        concluded the feature was not there. They were right to. Nobody looking
        for Ollama searches for the name of a protocol, and "OpenAI" is the last
        word you expect to find under "run it locally".

        So the panel now lists what people are actually looking for — Ollama, LM
        Studio, Groq, DeepSeek — from each provider's own `catalog`. One file
        behind the scenes, thirteen recognisable names in front of them.

    THE OTHER TWO CHANGES
        It was 560 pixels of stacked dropdowns with no grouping, which reads as
        a form to be endured rather than three decisions to be made. It is 760
        wide now, and the three parts of a conversation are three numbered boxes
        that say what they do in plain words.

        And every field a provider declares was shown at once — download folders,
        stability weights, thread counts. A setting almost nobody changes costs
        more in the confusion it adds to the five that matter than it saves for
        the one person who wants it, so `advanced` fields sit behind MORE.

    WHAT IT COSTS WHEN NOBODY OPENS IT
        Nothing. The button is built with the rest of the SETUP drawer, but the
        `providers` package is imported inside `__init__` of THIS class — on the
        click. Same lesson as the wake-word check that spent a measured 2.104
        seconds importing `openwakeword` on the Qt thread and made the drawer
        look broken.
    """

    changed = pyqtSignal()          # emitted on APPLY when the engine moved
    # When something the machine had to be asked for — the installed voices —
    # arrives from a worker thread, the worker only bumps the count in
    # `_LIVE_MAILBOX` (a plain counter: no Qt) and this panel notices on its own
    # timer (`_poll_live`). A worker must never call into Qt: the panel, and the
    # application, can be gone by the time it finishes.
    # What a worker has to SAY (an install finished, a voice was downloaded, an
    # endpoint's list of models) goes into this panel's `_inbox`, a plain deque,
    # and the same timer shows it (`_drain_inbox`). A worker holds the inbox and
    # never the panel. And never `QTimer.singleShot` from a worker: its thread has
    # no event loop, so the callback is dropped (measured: it never ran).
    _OW = 760                       # the window's own minimum is 820

    # Which provider fills each slot, and what the slot is FOR — in the words
    # somebody configuring it would use, not the words the code uses.
    _SLOTS = (
        ("stt", "①", "HEARING",  "turns what you say into words"),
        ("llm", "②", "THINKING", "understands, decides, uses your tools"),
        ("tts", "③", "SPEAKING", "reads the answer out loud"),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        # Imported HERE, on the click — never at startup. See the class docstring.
        from memory.config_manager import (get_coding_provider, get_pipeline,
                                           get_provider_config,
                                           get_provider_mode, get_sidecar_first,
                                           get_sidecar_provider)
        from providers import registry

        self._registry = registry
        self._get_cfg = get_provider_config
        # What the running engine was built from, before any edit here — see
        # _apply for why this cannot be read at APPLY time.
        self._opened_engine = self._engine_fingerprint()
        # Warm anything a provider can only learn by asking the machine, off
        # this thread. The installed voice list costs a PowerShell subprocess —
        # measured at 1.70 seconds — and the form asks for it on every rebuild,
        # so without this the panel freezes for most of two seconds every time
        # a dropdown is touched. Started here rather than at startup, because
        # nothing in this folder may run before somebody opens it.
        self._inbox: deque = deque()                 # what this panel's workers report; see _drain_inbox
        self._live_seen = _LIVE_MAILBOX.count()      # taken before any read starts, so none is missed
        self._live_timer = QTimer(self)              # the panel's own: it is destroyed with the panel
        self._live_timer.setInterval(_LIVE_POLL_MS)
        self._live_timer.timeout.connect(self._poll_live)
        self._live_timer.start()
        self._model_cache: dict[str, list] = {}
        self._fetching: set = set()
        for _kind in ("tts", "stt", "llm"):
            for _decl in registry.discover(_kind):
                try:
                    _mod = __import__(f"providers.{_decl['_module']}",
                                      fromlist=["prefetch"])
                    _pf = getattr(_mod, "prefetch", None)
                    if _pf:
                        _pf(_LIVE_MAILBOX.announce)
                except Exception:
                    pass
        self._edits: dict[str, dict] = {}       # provider id -> {key: (widget, Field)}
        self._status: dict[str, QLabel] = {}    # provider id -> status line
        self._more: dict[str, bool] = {}        # provider id -> advanced shown
        # Fields deliberately not drawn — the catalog already answered them, or
        # they are behind MORE. Tracked rather than asked of Qt: see _fields_into.
        self._hidden: dict[str, set] = {}

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            ProvidersOverlay {{
                background: rgba(0, 6, 10, 249);
                border: 1px solid {C.BORDER_B};
                border-radius: 8px;
            }}
        """)
        self.setFixedWidth(self._OW)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(10)

        title = QLabel("🔌  ENGINE  &  PROVIDERS")
        title.setFont(QFont("Courier New", 13, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        outer.addWidget(title)

        sub = QLabel("Choose what powers the conversation. "
                     "Gemini is the default and needs nothing set up here.")
        sub.setWordWrap(True)
        sub.setFont(QFont("Courier New", 8))
        sub.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        outer.addWidget(sub)

        # ── Mode: two cards, not a dropdown ─────────────────────────────────
        # A dropdown hides the option you did not choose. This is the one
        # decision on the panel that changes everything below it, and both
        # answers deserve to be readable at the same time.
        self._mode = get_provider_mode()
        cards = QHBoxLayout(); cards.setSpacing(10)
        self._card_gemini = self._mode_card(
            "☁  GEMINI LIVE",
            "One connection carries your voice, its voice, the transcript and "
            "the tools together. The fastest option — about half a second to "
            "the first word.",
            "gemini")
        self._card_local = self._mode_card(
            "🖥  MY OWN SETUP",
            "Your choice of hearing, thinking and speaking. Can run entirely on "
            "this computer, with nothing leaving it. Slower: 1.5 to 4 seconds.",
            "pipeline")
        cards.addWidget(self._card_gemini)
        cards.addWidget(self._card_local)
        outer.addLayout(cards)

        # ── Body ────────────────────────────────────────────────────────────
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setStyleSheet(
            "QScrollArea { background: transparent; }"
            f"QScrollBar:vertical {{ background: {C.DARK}; width: 9px; "
            f"margin: 0; border-radius: 4px; }}"
            f"QScrollBar::handle:vertical {{ background: {C.BORDER_B}; "
            f"border-radius: 4px; min-height: 30px; }}"
            "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }"
            "QScrollBar::add-page, QScrollBar::sub-page { background: none; }")
        self._scroll.setMinimumHeight(230)
        self._scroll.setMaximumHeight(360)
        outer.addWidget(self._scroll, 1)

        self._body = QWidget()
        self._body.setStyleSheet("background: transparent;")
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(0, 2, 8, 2)
        self._body_lay.setSpacing(10)
        self._scroll.setWidget(self._body)

        # Built BEFORE the body, because `_rebuild_body` writes into it — and
        # added to the layout after, so it still sits under the scroll area.
        self._footer = QLabel("")
        self._footer.setWordWrap(True)
        self._footer.setFont(QFont("Courier New", 8))
        self._footer.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")

        # Every value below is a service id — "openai_compat@minimax" — so the
        # fallback, the coding model and ② THINKING can each be a different
        # service with settings of its own.
        self._pipe = {slot: self._normalise(sid, slot)
                      for slot, sid in dict(get_pipeline()).items()}
        self._sidecar = self._normalise(get_sidecar_provider(), "llm")
        self._coding = self._normalise(get_coding_provider(), "llm")
        self._sidecar_first = get_sidecar_first()
        self._rebuild_body()

        outer.addWidget(self._footer)

        row = QHBoxLayout(); row.setSpacing(8)
        apply_btn = QPushButton("▸  SAVE  &&  APPLY")
        apply_btn.setFixedHeight(34)
        apply_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_btn.setStyleSheet(f"""
            QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 4px; }}
            QPushButton:hover {{ background: {C.BORDER}; border-color: {C.PRI}; }}
        """)
        apply_btn.clicked.connect(self._apply)
        row.addWidget(apply_btn, 2)

        close = QPushButton("CLOSE")
        close.setFixedHeight(34)
        close.setFont(QFont("Courier New", 9))
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 4px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        close.clicked.connect(self.hide)
        row.addWidget(close, 1)
        outer.addLayout(row)
        self._refresh_cards()

    # ── pieces ───────────────────────────────────────────────────────────────
    def _mode_card(self, title: str, body: str, value: str) -> QPushButton:
        """Build one of the two large mode buttons (a title and a description) that selects `value`
        when clicked.
        """
        b = QPushButton()
        b.setCheckable(True)
        b.setMinimumHeight(84)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setText(f"{title}\n\n{body}")
        b.setFont(QFont("Courier New", 8))
        b.clicked.connect(lambda _=0, v=value: self._set_mode(v))
        b.setProperty("modeValue", value)
        return b

    def _refresh_cards(self) -> None:
        """Highlight the mode card that matches the current mode and draw the other plain."""
        for card in (self._card_gemini, self._card_local):
            on = card.property("modeValue") == self._mode
            card.setChecked(on)
            card.setStyleSheet(f"""
                QPushButton {{
                    text-align: left; padding: 10px 12px;
                    background: {C.PRI_GHO if on else 'transparent'};
                    color: {C.TEXT if on else C.TEXT_DIM};
                    border: 1px solid {C.PRI_DIM if on else C.BORDER};
                    border-radius: 5px;
                }}
                QPushButton:hover {{ border-color: {C.BORDER_B}; }}
            """)

    def _poll_live(self) -> None:
        """Look for news from the background reads. Runs on the interface thread, on this panel's own timer."""
        now = _LIVE_MAILBOX.count()
        if now != self._live_seen:
            self._live_seen = now
            self._on_live_ready()
        self._drain_inbox()

    def _drain_inbox(self) -> None:
        """Show what this panel's workers reported, in the order they reported it. Runs on the interface thread, on
        this panel's own timer. A line that cannot be shown (its label was rebuilt away) is noted and the rest still are."""
        while self._inbox:
            kind, pid, payload, colour = self._inbox.popleft()
            try:
                if kind == "say":
                    self._say(pid, payload, colour)
                elif kind == "models":
                    self._on_models_ready(pid, payload)
            except Exception as error:      # noqa: BLE001 - a timer slot that raises can end the program
                failures.note("ui.providers_inbox", error)

    def _on_live_ready(self) -> None:
        """A machine-supplied list has arrived — redraw once so it appears."""
        if not self.isHidden():
            self._rebuild_body()

    # ── Asking an endpoint what it has, without being asked to ──────────────
    def _fetch_models(self, pid: str) -> None:
        """Go and get the model list in the background.

        Pressing LIST worked, and making somebody press it was still wrong: at
        the moment a local server is chosen, the one thing they need is the list
        of models on it, and the app can simply go and read it. A button whose
        only job is "now do the obvious next thing" is a button that should not
        exist.

        Off the interface thread, because it is a network call — a local server
        answers in milliseconds and a cloud one does not, and a panel that
        freezes while it finds out is worse than one that fills in a second
        later. Failure is silent: not reaching the endpoint yet is the normal
        state while somebody is still typing an address, and TEST is where a
        real answer about reachability belongs."""
        import threading

        if not pid or pid in self._fetching:
            return
        try:
            values = self._values(pid) or dict(self._get_cfg(pid))
        except Exception:
            values = dict(self._get_cfg(pid))
        if not values.get("base_url") and not values.get("api_key"):
            return
        self._fetching.add(pid)
        # The worker holds these three and never the panel: the panel can be destroyed
        # while the read is still out, and a Qt object is not to be touched then.
        inbox, registry, fetching = self._inbox, self._registry, self._fetching

        def work():
            items = []
            try:
                inst = registry.build(pid, values)
                if hasattr(inst, "models"):
                    items = [(m, m) for m in inst.models(timeout=6.0)]
                elif hasattr(inst, "voices"):
                    items = list(inst.voices())
            except Exception:
                items = []
            finally:
                fetching.discard(pid)
            if items:
                inbox.append(("models", pid, items, ""))

        threading.Thread(target=work, daemon=True).start()

    def _prepare(self, pid: str) -> None:
        """Let a provider get itself ready as soon as it is configured.

        Piper uses it to download the chosen voice. Generic on purpose: the
        panel asks whether the module has a `prepare`, and providers that do not
        need one are simply skipped — nothing here knows what a voice is."""
        import threading

        try:
            decl = self._registry.get_declaration(pid)
            mod = __import__(f"providers.{decl['_module']}", fromlist=["prepare"])
            fn = getattr(mod, "prepare", None)
        except Exception:
            fn = None
        if fn is None:
            return
        values = self._values(pid) or dict(self._get_cfg(pid))
        inbox = self._inbox          # the worker reports into this and never touches the panel

        def report(ok, msg):
            colour = C.TEXT_DIM if ok is None else (C.GREEN if ok else C.RED)
            mark = "" if ok is None else ("✓  " if ok else "✕  ")
            inbox.append(("say", pid, mark + msg, colour))

        threading.Thread(target=lambda: fn(values, report), daemon=True).start()

    def _on_models_ready(self, pid: str, items: list) -> None:
        """Fill a provider's model (or voice) drop-down with the list the server returned, keeping the
        current choice, and say how many were found.

        The list is cached even when the panel is hidden. Does nothing else when the panel is hidden
        or the provider has no drop-down.
        """
        self._model_cache[pid] = list(items)
        if self.isHidden():
            return
        key = "voice_id" if any(v != l for v, l in items) else "model"
        entry = self._edits.get(pid, {}).get(key)
        if entry is None:
            entry = self._edits.get(pid, {}).get("model")
        if entry is None or not isinstance(entry[0], QComboBox):
            return
        box = entry[0]
        keep = box.currentText()
        box.clear()
        for value, label in items:
            box.addItem(str(label), str(value))
        j = box.findData(keep)
        if j >= 0:
            box.setCurrentIndex(j)
        elif keep:
            box.setCurrentText(keep)
        self._say(pid, f"{len(items)} model{'s' if len(items) != 1 else ''} "
                       f"found on this server — pick one above.", C.TEXT_DIM)

    def _set_mode(self, value: str) -> None:
        """Switch between the two setups: Gemini Live, or the user's own pipeline.

        Keeps what was typed, restyles the cards and rebuilds the body on the next event-loop turn.
        Choosing the mode that is already on only restyles the cards.
        """
        if value == self._mode:
            self._refresh_cards()
            return
        self._mode = value
        self._remember_edits()
        self._refresh_cards()
        QTimer.singleShot(0, self._rebuild_body)

    def _box(self, title_widgets: list) -> tuple[QWidget, QVBoxLayout]:
        """A bordered section. Grouping is the difference between three
        decisions and eleven controls."""
        w = QWidget()
        w.setStyleSheet(f"background: {C.PANEL}; border: 1px solid {C.BORDER}; "
                        f"border-radius: 5px;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 10, 12, 11)
        lay.setSpacing(5)
        for tw in title_widgets:
            lay.addWidget(tw)
        return w, lay

    def _label(self, text: str, size: int = 8, colour: str = None,
               bold: bool = False) -> QLabel:
        """Build a wrapped, transparent label in the panel's monospace font. The colour is
        medium-bright unless one is given.
        """
        lb = QLabel(text)
        lb.setWordWrap(True)
        lb.setFont(QFont("Courier New", size,
                         QFont.Weight.Bold if bold else QFont.Weight.Normal))
        lb.setStyleSheet(f"color: {colour or C.TEXT_MED}; background: transparent; "
                         f"border: none;")
        return lb

    def _combo(self) -> QComboBox:
        """Build a drop-down in the panel's style that ignores the mouse wheel unless it has focus
        (`_ScrollSafeCombo`).
        """
        box = _ScrollSafeCombo()
        box.setFont(QFont("Courier New", 8))
        box.setFixedHeight(29)
        box.setStyleSheet(
            f"QComboBox {{ background: {C.DARK}; color: {C.TEXT}; "
            f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 9px; }}"
            f"QComboBox:hover {{ border-color: {C.BORDER_B}; }}"
            f"QComboBox::drop-down {{ border: none; width: 18px; }}"
            f"QComboBox QAbstractItemView {{ background: {C.DARK}; color: {C.TEXT}; "
            f"selection-background-color: {C.PRI_GHO}; "
            f"border: 1px solid {C.BORDER_B}; padding: 2px; }}")
        return box

    def _line(self, text: str = "") -> QLineEdit:
        """Build a one-line text box in the panel's style, filled with `text`."""
        w = QLineEdit(text)
        w.setFont(QFont("Courier New", 8))
        w.setFixedHeight(27)
        w.setStyleSheet(
            f"QLineEdit {{ background: {C.DARK}; color: {C.TEXT}; "
            f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 2px 9px; }}"
            f"QLineEdit:focus {{ border-color: {C.PRI_DIM}; }}")
        return w

    def _btn(self, text: str, slot, colour: str | None = None, tip: str | None = None) -> QPushButton:
        """Build a small outlined button in the panel's style that calls `slot` when clicked. `colour`
        sets the text colour.
        """
        b = QPushButton(text)
        if tip:
            b.setToolTip(tip)
        b.setFixedHeight(25)
        b.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        col = colour or C.TEXT_MED
        b.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {col};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 0 12px; }}
            QPushButton:hover {{ border-color: {C.BORDER_B}; color: {C.TEXT}; }}
        """)
        b.clicked.connect(slot)
        return b

    # ── catalog ──────────────────────────────────────────────────────────────
    def _catalog(self, kind: str) -> list[tuple[str, str, dict, dict]]:
        """(provider id, entry id, entry, declaration) for one slot.

        A provider with no catalog contributes itself as a single entry, so
        nothing has to declare one to appear."""
        out = []
        for decl in self._registry.discover(kind):
            entries = decl.get("catalog") or (
                {"id": decl["id"], "label": decl["label"],
                 "note": decl.get("hint", ""), "local": None, "values": {}},)
            for e in entries:
                out.append((decl["id"], e["id"], e, decl))
        return out

    def _current_entry(self, kind: str, pid: str) -> str:
        """Which catalog entry is selected.

        STORED, not derived. The first version worked it out by comparing the
        saved address against each entry's — which is elegant and wrong, and it
        showed up immediately: pick "Whisper on this computer", reopen the
        panel, and the box reads "— not set —" while the form beneath it is
        fully drawn. That entry's address is the empty string, so any config
        whose address had ever been touched matched nothing and fell through to
        no selection at all.

        The entry is a CHOICE somebody made, not a fact about the settings.
        Choices get stored. The derivation is kept only as a fallback for a
        config written before this key existed."""
        if not pid:
            return ""
        cfg = self._get_cfg(pid)
        saved = str(cfg.get("catalog") or "").strip()
        entries = [(eid, entry) for _p, eid, entry, _d in self._catalog(kind)
                   if _p == pid]
        if saved and any(eid == saved for eid, _e in entries):
            return saved

        # Written before the key existed: work it out once, from the address.
        best = ""
        for eid, entry in entries:
            vals = entry.get("values") or {}
            if not vals:
                best = best or eid            # a catch-all like "Something else"
                continue
            if all(str(cfg.get(k, "")).rstrip("/") == str(v).rstrip("/")
                   for k, v in vals.items() if k in ("base_url", "backend")):
                return eid
        return best or (entries[0][0] if len(entries) == 1 else "")

    def _sid(self, pid: str, eid: str) -> str:
        """The service id for one catalog row: "openai_compat@minimax", or the
        bare provider id for a provider without a catalog."""
        if not pid:
            return ""
        decl = self._registry.get_declaration(pid) or {}
        return f"{pid}@{eid}" if decl.get("catalog") and eid else pid

    def _parts(self, sid: str, kind: str) -> tuple[str, str]:
        """(provider id, catalog entry id) for a service id."""
        if not sid:
            return "", ""
        base, entry = self._registry.split_id(sid)
        if "@" not in sid:
            entry = self._current_entry(kind, base) or base
        return base, entry

    def _normalise(self, sid: str, kind: str) -> str:
        """A stored id in its current shape.

        config_manager converts every config that recorded which service it was
        for. What is left is a provider id with no record of that, from before
        the record existed: the service is worked out from the address once,
        and its settings come along to the new id."""
        if not sid or "@" in sid:
            return sid
        base, eid = self._parts(sid, kind)
        new = self._sid(base, eid)
        if new != sid and not self._get_cfg(new) and self._get_cfg(sid):
            from memory.config_manager import save_provider_config
            save_provider_config(new, dict(self._get_cfg(sid), catalog=eid))
        return new

    def _service_combo(self, kind: str, first: tuple, fmt) -> QComboBox:
        """A dropdown of every service for one slot. `first` is the row for
        "nothing chosen"; `fmt(entry, decl)` is the text for each service."""
        box = self._combo()
        box.addItem(*first)
        for pid, eid, entry, decl in self._catalog(kind):
            box.addItem(fmt(entry, decl), self._sid(pid, eid))
        return box

    def _select(self, box: QComboBox, sid: str) -> None:
        i = box.findData(sid) if sid else 0
        box.setCurrentIndex(max(0, i))

    def _apply_entry(self, kind: str, sid: str) -> None:
        """Store a service's shortcut values, the first time it is picked.

        Each service keeps its own settings now, so picking MiniMax again after
        trying OpenAI brings back the MiniMax model and key as they were left.
        Only a preset address is always rewritten — that one belongs to the
        service, not to the person.

        The open form's widgets are dropped afterwards, because the redraw that
        follows saves whatever they hold, and the redraw must not write one
        service's fields into another's settings."""
        from memory.config_manager import save_provider_config
        pid, eid = self._parts(sid, kind)
        stored = self._get_cfg(sid)
        for _p, _e, entry, _d in self._catalog(kind):
            if _p == pid and _e == eid:
                values = {k: v for k, v in (entry.get("values") or {}).items()
                          if k == "base_url" or k not in stored}
                values["catalog"] = eid
                save_provider_config(sid, values)
                break
        self._edits.pop(sid, None)

    # ── body ─────────────────────────────────────────────────────────────────
    def _clear(self, lay) -> None:
        """Remove and delete every widget in a layout, going down into nested layouts."""
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
            elif item.layout() is not None:
                self._clear(item.layout())

    def _rebuild_body(self) -> None:
        """Redraw the body of the panel for the current mode, after keeping what is typed in the boxes.

        A redraw can be triggered by something the person did not do: a model list arriving from a
        background fetch, a slot changing. Each one replaces the widgets, and anything typed and not
        yet saved went with them. A model name entered by hand came back empty on SAVE. In pipeline
        mode it draws one box per slot, otherwise a note that Gemini needs no setup. Both end with
        the background-request and coding boxes and the footer.
        """
        # Keep whatever is in the boxes before they are destroyed.
        #
        # A redraw can be triggered by things the person did not do: a model
        # list arriving from a background fetch, a slot changing, the panel
        # settling after a click. Every one of those replaces the widgets, and
        # anything typed but not yet saved went with them — most visibly a model
        # name entered by hand, which came back empty on SAVE with no
        # indication that it had been dropped.
        self._remember_edits()
        self._clear(self._body_lay)
        self._edits.clear()
        self._status.clear()

        if self._mode == "pipeline":
            for slot, num, name, what in self._SLOTS:
                self._body_lay.addWidget(self._slot_box(slot, num, name, what))
        else:
            w, lay = self._box([])
            lay.addWidget(self._label(
                "Nothing to set up. Your voice goes to Gemini and comes back as "
                "speech over one connection, with the transcript and every tool "
                "call on the same wire.", 8, C.TEXT_DIM))
            lay.addWidget(self._label(
                "Pick MY OWN SETUP above to run it on your own machine, or "
                "through another company's model.", 8, C.TEXT_DIM))
            self._body_lay.addWidget(w)

        self._body_lay.addWidget(self._sidecar_box_widget())
        self._body_lay.addWidget(self._coding_box_widget())
        self._body_lay.addStretch(1)
        self._update_footer()

    def _slot_box(self, slot: str, num: str, name: str, what: str) -> QWidget:
        """Build the box for one pipeline slot: its drop-down of services and, once one is chosen, that
        service's fields.

        Services are marked as running on this computer or in the cloud, and "needs install" when
        their package is missing. A model list is fetched in the background unless one is already
        cached.
        """
        head = self._label(f"{num}  {name}", 9, C.PRI, bold=True)
        w, lay = self._box([head, self._label(what, 8, C.TEXT_DIM)])

        def fmt(entry, decl):
            label = entry["label"]
            if entry.get("local") is True:
                label = f"🖥  {label}"
            elif entry.get("local") is False:
                label = f"☁  {label}"
            else:
                label = f"    {label}"
            note = entry.get("note") or ""
            if not decl.get("_available", True):
                note = (note + " · needs install").strip(" ·")
            return f"{label}{'   —  ' + note if note else ''}"

        box = self._service_combo(slot, ("— not set —", ""), fmt)
        sid = self._pipe.get(slot, "")
        self._select(box, sid)
        box.currentIndexChanged.connect(
            lambda _i, s=slot, b=box: self._slot_changed(s, b))
        if sid:
            QTimer.singleShot(0, lambda p=sid: self._prepare(p))
        lay.addWidget(box)

        if sid:
            self._fields_into(lay, slot, sid)
            # If a list was already fetched, use it; if not, go and get one.
            if self._model_cache.get(sid):
                QTimer.singleShot(0, lambda p=sid: self._on_models_ready(
                    p, self._model_cache[p]))
            else:
                QTimer.singleShot(0, lambda p=sid: self._fetch_models(p))
        return w

    def _slot_changed(self, slot: str, box: QComboBox) -> None:
        """React to a new service picked for a slot: keep what was typed, apply the catalog entry's
        ready-made values (pick Ollama and the address is already right), start fetching its models,
        and rebuild on the next turn.
        """
        sid = box.currentData() or ""
        self._remember_edits()
        self._pipe[slot] = sid
        if sid:
            # Applying the shortcut is the entire point of the catalog: pick
            # Ollama and the address is already right.
            self._apply_entry(slot, sid)
            self._fetch_models(sid)
        QTimer.singleShot(0, self._rebuild_body)

    def _fields_into(self, lay, slot: str, sid: str) -> None:
        """Add the fields of one service to a slot's box, filled from its stored settings, with the
        TEST, REFRESH, MORE and INSTALL buttons that apply.

        Everything is keyed by the service id, so two services of one provider never share a box or
        a setting. Each field lands in one of three groups, decided here and not read back from Qt
        afterwards (`isHidden()` is true for any widget that is not in a layout yet):

        - shown now;
        - carried: kept for saving but never drawn, because the catalog entry already answered it (the address of a ready-made entry, the key of a local server, the backend);
        - advanced: drawn only behind MORE.

        A cloud entry makes the key required whatever the provider declares, since a local server
        takes none and "optional" misled people. The widgets are kept in `_edits` for `_values`, and
        the carried and advanced keys in `_hidden`.
        """
        from dataclasses import replace

        from providers.base import Field

        # Everything this form stores, shows and tests is keyed by the SERVICE
        # id, so two services of one provider never share a box or a setting.
        pid = sid
        base, eid = self._parts(sid, slot)
        decl = self._registry.get_declaration(base)
        if decl is None:
            return
        stored = dict(self._get_cfg(pid))
        entry = next((e for p, i, e, _ in self._catalog(slot)
                      if p == base and i == eid), {})
        is_local = entry.get("local") is True
        entry_values = entry.get("values") or {}
        # An entry that MENTIONS the address has answered it — including
        # answering it with "", which is what the local speech recogniser does
        # because it does not use one at all. Testing the value rather than the
        # presence of the key is what put an empty "API address" box under
        # "Whisper on this computer", inviting somebody to fill in a field that
        # backend never reads.
        custom = "base_url" not in entry_values

        # Three buckets, tracked explicitly.
        #
        # `isHidden()` is NOT a usable test for "I hid this on purpose": a widget
        # that has not been added to a layout yet is already hidden, so asking it
        # returned True for every field and the form came up completely empty.
        # Which of these a field lands in is a decision made here, so it is kept
        # here rather than inferred from Qt afterwards.
        shown: dict = {}        # drawn now
        carried: dict = {}      # kept for saving, never drawn — answered by the catalog
        advanced: list = []     # drawn only behind MORE

        for f in decl.get("needs", ()):
            if not isinstance(f, Field):
                continue
            # Do not show what the catalog entry already answered. The address
            # somebody did not have to type is one more thing to read and one
            # more thing to break; a key a local server never asks for is a box
            # that makes people think they need an account.
            if f.key == "base_url" and not custom:
                carried[f.key] = (self._line(
                    str(stored.get(f.key, f.default) or "")), f)
                continue
            if f.key == "api_key" and is_local:
                carried[f.key] = (self._line(str(stored.get(f.key, "") or "")), f)
                continue
            # The provider declares the key optional because local servers take
            # none — and that one declaration was printing "(optional)" and
            # "Local servers usually need none" under MiniMax and OpenAI, which
            # refuse every request without one.
            if f.key == "api_key" and entry.get("local") is False:
                f = replace(f, required=True,
                            hint=f"Needed — create one in your {entry['label']} account")
            if f.key == "backend":
                carried[f.key] = (self._line(
                    str(entry.get("values", {}).get("backend")
                        or stored.get(f.key, f.default) or "")), f)
                continue
            w = self._make_widget(pid, f, stored.get(f.key, f.default))
            if f.advanced:
                advanced.append((f, w))
            else:
                shown[f.key] = (w, f)

        for _key, (w, f) in shown.items():
            lay.addWidget(self._label(
                f.label + ("" if f.required else "   (optional)"), 8, C.TEXT_DIM))
            lay.addWidget(w)
            # A text box already shows its hint as placeholder text. Adding the
            # label as well printed every hint twice, which is how the panel
            # came to look careless.
            if f.hint and not isinstance(w, QLineEdit):
                lay.addWidget(self._label(f.hint, 8, C.TEXT_DIM))

        fields = dict(shown)
        fields.update(carried)
        self._hidden[pid] = set(carried) | {f.key for f, _w in advanced}

        # Buttons and status.
        status = self._label("", 8, C.TEXT_DIM)
        self._status[pid] = status

        brow = QHBoxLayout(); brow.setSpacing(6)
        brow.addWidget(self._btn("TEST", lambda _=0, p=pid: self._test(p), C.PRI))
        # Not "LIST" any more: the list arrives on its own when a service is
        # chosen. This is the button for when it did not — the server was
        # starting up, or a model has just been pulled.
        if any(k in shown for k in ("model", "voice_id", "voice")):
            brow.addWidget(self._btn("↻ REFRESH", lambda _=0, p=pid: self._list(p)))
        if advanced:
            brow.addWidget(self._btn(
                ("⌃ LESS" if self._more.get(pid) else "⌄ MORE"),
                lambda _=0, p=pid: self._toggle_more(p)))
        if not decl.get("_available", True) and decl.get("install"):
            brow.addWidget(self._btn(f"INSTALL {decl['install']}",
                                     lambda _=0, p=pid: self._install(p), C.ACC2,
                                     tip="Install the package this provider needs."))
        brow.addStretch(1)
        holder = QWidget()
        holder.setStyleSheet("background: transparent; border: none;")
        holder.setLayout(brow)
        lay.addWidget(holder)
        lay.addWidget(status)

        if self._more.get(pid):
            lay.addWidget(self._label("─" * 46, 8, C.BORDER))
            for f, w in advanced:
                lay.addWidget(self._label(f"{f.label}   (optional)", 8, C.TEXT_DIM))
                lay.addWidget(w)
                if f.hint and not isinstance(w, QLineEdit):
                    lay.addWidget(self._label(f.hint, 8, C.TEXT_DIM))
                fields[f.key] = (w, f)
                self._hidden[pid].discard(f.key)
        else:
            for f, w in advanced:
                fields[f.key] = (w, f)

        self._edits[pid] = fields

    def _make_widget(self, pid: str, f, value):
        """Build the input for one provider field from its kind.

        A choice becomes a drop-down (editable for the address, model and voice, with the stored
        value added if it is not in the list). A switch becomes a no/yes drop-down. Anything else is
        a text box, masked for a secret, with the hint as its placeholder.
        """
        if f.kind == "choice":
            w = self._combo()
            choices = list(self._live_choices(pid, f.key) or f.choices)
            if not f.required:
                w.addItem("— default —", "")
            for c in choices:
                w.addItem(str(c), str(c))
            w.setEditable(f.key in ("base_url", "model", "voice_id"))
            if w.isEditable():
                w.lineEdit().setStyleSheet(f"color: {C.TEXT}; background: transparent;")
            if value:
                j = w.findData(str(value))
                if j < 0:
                    w.addItem(str(value), str(value))
                    j = w.count() - 1
                w.setCurrentIndex(j)
                if w.isEditable():
                    w.setCurrentText(str(value))
            return w
        if f.kind == "bool":
            w = self._combo()
            w.addItem("no", "")
            w.addItem("yes", "1")
            w.setCurrentIndex(1 if str(value) in ("1", "True", "true") else 0)
            return w
        w = self._line(str(value if value is not None else ""))
        if f.kind == "secret":
            w.setEchoMode(QLineEdit.EchoMode.Password)
        if f.hint:
            w.setPlaceholderText(f.hint[:64])
        return w

    def _toggle_more(self, pid: str) -> None:
        self._more[pid] = not self._more.get(pid)
        self._remember_edits()
        QTimer.singleShot(0, self._rebuild_body)

    def _sidecar_box_widget(self) -> QWidget:
        """Build the box for background requests: the assistant's own requests (reading a document,
        looking at the screen, writing code), as opposed to the conversation.

        Lets the user send them to another model so they keep working when Gemini's text quota runs
        out, and choose whether to try Gemini or the other one first.
        """
        head = self._label("⚡  BACKGROUND REQUESTS", 9, C.PRI, bold=True)
        w, lay = self._box([head])
        lay.addWidget(self._label(
            "Reading a document, looking at your screen, writing code — the "
            "assistant's own requests, not the conversation. These use Gemini's "
            "text quota, which runs out before the voice does. Sending them "
            "somewhere else keeps them working, and changes nothing you hear.", 8, C.TEXT_DIM))

        # Read the stored choice BEFORE the box exists. The first version asked
        # the combo — and at this point that is the empty box being built, so
        # the answer was always "nothing chosen" and the form never appeared.
        sid = self._sidecar

        def fmt(entry, _decl):
            mark = "🖥" if entry.get("local") else (
                "☁" if entry.get("local") is False else "  ")
            return f"{mark}  Fall back to {entry['label']}"

        self._sidecar_combo = self._service_combo(
            "llm", ("Gemini only  —  the way it has always been", ""), fmt)
        self._select(self._sidecar_combo, sid)
        self._sidecar_combo.currentIndexChanged.connect(self._sidecar_changed)
        lay.addWidget(self._sidecar_combo)

        self._first_combo = self._combo()
        self._first_combo.addItem("Try Gemini first  —  faster", "after")
        self._first_combo.addItem(
            "Try the other one first  —  keeps more on your machine", "before")
        self._first_combo.setCurrentIndex(1 if self._sidecar_first else 0)
        lay.addWidget(self._first_combo)

        # In pipeline mode the model chosen for ② THINKING may answer these too,
        # and then there is nothing more to fill in. In Gemini mode there IS no
        # ② section, so a service picked here gets its own form, right here.
        if sid:
            if self._mode == "pipeline" and sid == self._pipe.get("llm"):
                lay.addWidget(self._label(
                    "Uses the model you chose for ② THINKING.", 8, C.TEXT_DIM))
            else:
                self._fields_into(lay, "llm", sid)
        else:
            lay.addWidget(self._label(
                "Left as it is, these keep using Gemini and stop working when "
                "its text quota runs out.", 8, C.TEXT_DIM))
        return w

    def _coding_box_widget(self) -> QWidget:
        """Which model dev_agent writes code with.

        Separate from background requests because it is the one job where the
        model makes the most difference and the requests are the longest — a
        whole source file at a time. Whatever is picked is tried FIRST for code,
        with Gemini behind it, so a service having a bad day still produces a
        project instead of nothing."""
        head = self._label("🛠  CODING", 9, C.PRI, bold=True)
        w, lay = self._box([head])
        lay.addWidget(self._label(
            "The model that plans, writes and fixes projects when you ask the "
            "assistant to build something. Saved to Desktop/JarvisProjects.", 8, C.TEXT_DIM))

        sid = self._coding

        def fmt(entry, _decl):
            mark = "🖥" if entry.get("local") else (
                "☁" if entry.get("local") is False else "  ")
            star = "   ★ recommended" if entry.get("id") == "minimax" else ""
            return f"{mark}  Code with {entry['label']}{star}"

        self._coding_combo = self._service_combo(
            "llm", ("Same as background requests", ""), fmt)
        # The sponsor's model sits directly under the default, where it is the
        # first real choice anybody sees — not buried twelfth in the list.
        for i in range(self._coding_combo.count()):
            if (self._coding_combo.itemData(i) or "").endswith("@minimax"):
                text = self._coding_combo.itemText(i)
                data = self._coding_combo.itemData(i)
                self._coding_combo.removeItem(i)
                self._coding_combo.insertItem(1, text, data)
                break
        self._select(self._coding_combo, sid)
        self._coding_combo.currentIndexChanged.connect(self._coding_changed)
        lay.addWidget(self._coding_combo)

        if not sid:
            lay.addWidget(self._label(
                "Code is written by whatever answers background requests above.", 8, C.TEXT_DIM))
        elif sid == self._sidecar:
            lay.addWidget(self._label(
                "Uses the settings under BACKGROUND REQUESTS.", 8, C.TEXT_DIM))
        elif self._mode == "pipeline" and sid == self._pipe.get("llm"):
            lay.addWidget(self._label(
                "Uses the model you chose for ② THINKING.", 8, C.TEXT_DIM))
        else:
            self._fields_into(lay, "llm", sid)
        return w

    def _sidecar_changed(self, _ix) -> None:
        """Save the pick for background requests: apply the chosen entry's ready-made values, fetch its
        models and rebuild the body.
        """
        sid = self._sidecar_combo.currentData() or ""
        self._remember_edits()
        self._sidecar = sid
        if sid:
            self._apply_entry("llm", sid)
            self._fetch_models(sid)
        QTimer.singleShot(0, self._rebuild_body)

    def _coding_changed(self, _ix) -> None:
        """Save the pick for the model that writes code, the same way `_sidecar_changed` does for
        background requests.
        """
        sid = self._coding_combo.currentData() or ""
        self._remember_edits()
        self._coding = sid
        if sid:
            self._apply_entry("llm", sid)
            self._fetch_models(sid)
        QTimer.singleShot(0, self._rebuild_body)

    def _update_footer(self) -> None:
        """Say under the form what the current setup will do.

        In Gemini Live mode nothing here changes the conversation. In pipeline mode it warns when
        THINKING is empty (the assistant then falls back to Gemini Live), says which of the other
        two is missing, or says that all three are set.
        """
        if self._mode != "pipeline":
            self._footer.setText(
                "Gemini Live. Nothing on this panel changes the conversation.")
            return
        missing = [name for slot, _n, name, _w in self._SLOTS
                   if not self._pipe.get(slot)]
        if "THINKING" in missing:
            self._footer.setText(
                "⚠  ② THINKING is not set — without it the assistant falls back "
                "to Gemini Live and says so in the log.")
        elif missing:
            words = " and ".join(f"{m.lower()}" for m in missing)
            self._footer.setText(
                f"Only {words} is missing — it will run, but you will type "
                f"instead of speak, or read instead of listen.")
        else:
            self._footer.setText(
                "All three set. SAVE & APPLY reconnects; the conversation is kept.")

    # ── actions ──────────────────────────────────────────────────────────────
    def _live_choices(self, pid: str, key: str) -> tuple:
        """The choices a provider module offers for one field (its `choices_for(key)`), or an empty
        tuple when it has none or the module cannot be loaded.
        """
        try:
            decl = self._registry.get_declaration(pid)
            mod = __import__(f"providers.{decl['_module']}", fromlist=["choices_for"])
            fn = getattr(mod, "choices_for", None)
            return tuple(fn(key)) if fn else ()
        except Exception:
            return ()

    def _values(self, pid: str) -> dict:
        """Read the boxes of one service into a dict of settings.

        A field nobody can see never blanks out a stored setting. The widgets are rebuilt on every
        redraw, and a redraw that raced a background fetch could recreate a hidden address as empty
        and save it over a working one. Clearing a value is still possible, from a box that is on
        screen.
        """
        out = {}
        hidden = self._hidden.get(pid, set())
        stored = self._get_cfg(pid)
        for key, (w, _f) in self._edits.get(pid, {}).items():
            if isinstance(w, QComboBox):
                value = (w.currentText().strip() if w.isEditable()
                         else (w.currentData() or ""))
            else:
                value = w.text().strip()
            # A field nobody can see must never blank out a setting that has
            # one. These widgets are rebuilt on every redraw, and a redraw that
            # raced a background fetch could recreate a hidden address as empty
            # and then save that over a working one — leaving a pipeline that
            # had been configured correctly pointing at nothing, with no visible
            # cause. Clearing a value is still possible; it just has to be done
            # in a box that is on screen.
            if not value and key in hidden and stored.get(key):
                continue
            out[key] = value
        return out

    def _remember_edits(self) -> None:
        """Keep what has been typed when the form is rebuilt.

        Without it, changing the speech engine wiped an API key somebody had
        just entered into the box above."""
        from memory.config_manager import save_provider_config
        for pid in list(self._edits):
            try:
                save_provider_config(pid, self._values(pid))
            except Exception:
                pass

    def _say(self, pid: str, text: str, colour: str) -> None:
        lb = self._status.get(pid)
        if lb is not None:
            lb.setText(text)
            lb.setStyleSheet(f"color: {colour}; background: transparent; border: none;")

    def _test(self, pid: str) -> None:
        """Run the provider's own check (its `probe`) with the values in the boxes and show the result
        next to it.

        The boxes are read before Qt processes events, because a queued rebuild would delete them
        and a deleted widget raises. When the check passes and the model says whether it can see
        images, that answer is saved so the assistant is told the truth about its own eyes.
        """
        # Read the boxes BEFORE letting Qt run. `processEvents` will happily
        # deliver a queued rebuild, which deletes the very widgets this is
        # about to read — and a deleted QWidget raises rather than returning
        # something wrong, so it takes the click down with it.
        values = self._values(pid)
        self._say(pid, "checking…", C.TEXT_DIM)
        QApplication.processEvents()
        try:
            inst = self._registry.build(pid, values)
            probe = getattr(inst, "probe", None)
            if probe is None:
                self._say(pid, "Nothing to check for this one.", C.TEXT_DIM)
                return
            ok, msg = probe()
        except Exception as e:
            self._say(pid, f"✕  {type(e).__name__}: {str(e)[:150]}", C.RED)
            return
        self._say(pid, ("✓  " if ok else "✕  ") + msg, C.GREEN if ok else C.ACC)
        # TEST is also where "can this model see?" gets answered — by asking the
        # endpoint, not the user. Write the answer back into the stored settings
        # so the assistant is told the truth about its own eyes.
        seen = (getattr(inst, "caps", {}) or {}).get("vision")
        if ok and seen is not None:
            from memory.config_manager import save_provider_config
            save_provider_config(pid, {"vision": "1" if seen else ""})
            entry = self._edits.get(pid, {}).get("vision")
            if entry is not None and isinstance(entry[0], QComboBox):
                entry[0].setCurrentIndex(1 if seen else 0)

    def _list(self, pid: str) -> None:
        """Ask a provider for its models (or voices) with the values in the boxes and put them in the
        drop-down, keeping the current choice if it is still listed.

        Shows how many were found, or the error. Reads the boxes before processing events, as
        `_test` does.
        """
        values = self._values(pid)          # before processEvents — see _test
        self._say(pid, "reading…", C.TEXT_DIM)
        QApplication.processEvents()
        try:
            inst = self._registry.build(pid, values)
            if hasattr(inst, "models"):
                items, key = [(m, m) for m in inst.models()], "model"
            elif hasattr(inst, "voices"):
                items, key = list(inst.voices()), "voice_id"
            else:
                self._say(pid, "Nothing to list for this one.", C.TEXT_DIM)
                return
        except Exception as e:
            self._say(pid, f"✕  {type(e).__name__}: {str(e)[:150]}", C.RED)
            return

        entry = self._edits.get(pid, {}).get(key)
        if entry is None or not items:
            self._say(pid, f"✓  {len(items)} found." if items else "None found.",
                      C.GREEN if items else C.TEXT_DIM)
            return
        box = entry[0]
        if isinstance(box, QComboBox):
            keep = box.currentText()
            box.clear()
            for value, label in items:
                box.addItem(str(label), str(value))
            j = box.findData(keep)
            box.setCurrentIndex(j if j >= 0 else 0)
        else:
            self._say(pid, f"✓  {len(items)} available: "
                           f"{', '.join(str(v) for v, _ in items[:8])}", C.GREEN)
            return
        self._say(pid, f"✓  {len(items)} available — pick one above.", C.GREEN)

    def _install(self, pid: str) -> None:
        """Fetch a provider's optional dependency, off the Qt thread — pip takes
        tens of seconds and a frozen window looks like a crashed one."""
        import subprocess
        import sys as _sys
        import threading

        decl = self._registry.get_declaration(pid) or {}
        pkg = decl.get("install")
        if not pkg:
            return
        self._say(pid, f"installing {pkg} — this can take a minute…", C.ACC2)
        inbox = self._inbox          # the worker reports into this and never touches the panel

        def work():
            try:
                r = subprocess.run(
                    [_sys.executable, "-m", "pip", "install", pkg],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=900)
                good = r.returncode == 0
                tail = r.stdout.decode("utf-8", "replace").strip().splitlines()
                msg = ("✓  installed — close and reopen this panel"
                       if good else (tail[-1][:150] if tail else "pip failed"))
            except Exception as e:
                good, msg = False, f"{type(e).__name__}: {str(e)[:120]}"
            inbox.append(("say", pid, msg, C.GREEN if good else C.RED))

        threading.Thread(target=work, daemon=True).start()

    def _apply(self) -> None:
        """Save everything on the panel in one write, drop the cached provider objects, and close.

        Emits `changed` only when something the conversation engine was built from differs from when
        the panel opened. A corrected model name, a new key or another voice counts, not only the
        mode and the slots, because only then must the session be rebuilt. Background-request and
        coding settings apply on the next call, with no reconnect.
        """
        from memory.config_manager import save_providers

        # ONE write, not five. See save_providers for what the five cost.
        creds = {sid: self._values(sid) for sid in list(self._edits)}

        save_providers(
            mode=self._mode,
            pipeline={"stt": self._pipe.get("stt", ""),
                      "llm": self._pipe.get("llm", ""),
                      "tts": self._pipe.get("tts", "")},
            creds=creds,
            sidecar=self._sidecar,
            sidecar_first=self._first_combo.currentData() == "before",
            coding=self._coding,
        )

        # Providers are cached by configuration; a changed setting must not go
        # on being served by an object built from the old one.
        try:
            self._registry.reset()
        except Exception:
            pass

        self.hide()
        # Background-request and coding settings take effect on the next call
        # with no reconnect. Only the conversation engine needs the session
        # rebuilt — and it does whenever anything it was BUILT from changed.
        #
        # Comparing only the mode and which service fills each slot is what
        # made APPLY look broken: a corrected model name, a new key or another
        # voice changed none of those, so nothing reconnected and the running
        # engine went on using the old settings until a restart. And the
        # "before" has to be taken when the panel opened — the form saves as
        # it is edited, so reading it here would compare the new settings with
        # themselves.
        if self._engine_fingerprint() != self._opened_engine:
            self.changed.emit()

    @staticmethod
    def _engine_fingerprint() -> str:
        """Everything the conversation engine is built from, as one string."""
        from memory.config_manager import (get_pipeline, get_provider_config,
                                           get_provider_mode)
        mode, pipe = get_provider_mode(), dict(get_pipeline())
        used = {sid: get_provider_config(sid) for sid in pipe.values() if sid} \
            if mode == "pipeline" else {}
        return json.dumps([mode, pipe, used], sort_keys=True, default=str)


class ClipboardPanel(QWidget):
    """Floating panel shown when text is copied — offers quick Jarvis actions."""

    action_requested = pyqtSignal(str)
    _W, _H = 326, 112

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            ClipboardPanel {{
                background: rgba(0, 8, 14, 248);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._W)
        self._clip_text = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 7)
        lay.setSpacing(4)

        hdr = QHBoxLayout(); hdr.setSpacing(4)
        icon_lbl = QLabel("◈  CLIPBOARD DETECTED")
        icon_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        icon_lbl.setStyleSheet(f"color: {C.ACC2}; background: transparent;")
        hdr.addWidget(icon_lbl); hdr.addStretch()
        x_btn = QPushButton("✕")
        x_btn.setFixedSize(16, 16)
        x_btn.setFont(QFont("Courier New", 8))
        x_btn.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        x_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        x_btn.clicked.connect(self.hide)
        hdr.addWidget(x_btn)
        lay.addLayout(hdr)

        self._preview = QLabel()
        self._preview.setFont(QFont("Courier New", 8))
        self._preview.setStyleSheet(f"""
            color: {C.TEXT}; background: {C.PANEL2};
            border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 6px;
        """)
        self._preview.setWordWrap(False)
        self._preview.setFixedHeight(28)
        lay.addWidget(self._preview)

        btn_row = QHBoxLayout(); btn_row.setSpacing(4)
        _bs = (f"QPushButton {{ background: {C.PANEL2}; color: {C.TEXT_MED}; "
               f"border: 1px solid {C.BORDER}; border-radius: 2px; }}"
               f"QPushButton:hover {{ color: {C.PRI}; border-color: {C.BORDER_B}; }}")
        for label, cmd_fmt in [
            ("TRANSLATE", "Translate this text to English: {text}"),
            ("SUMMARISE", "Summarise this: {text}"),
            ("EXPLAIN",   "Explain this: {text}"),
            ("FIX",       "Fix grammar and spelling: {text}"),
        ]:
            b = QPushButton(label)
            b.setFixedHeight(22)
            b.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(_bs)
            b.clicked.connect(lambda _, c=cmd_fmt: self._trigger(c))
            btn_row.addWidget(b)
        lay.addLayout(btn_row)

        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.timeout.connect(self.hide)
        self.hide()

    def _trigger(self, cmd_fmt: str):
        if self._clip_text:
            self.action_requested.emit(cmd_fmt.format(text=self._clip_text[:800]))
        self.hide()

    def show_clipboard(self, text: str):
        """Show a preview of the clipboard text (the first 58 characters) and dismiss it after 8
        seconds.
        """
        self._clip_text = text
        preview = text[:58].replace('\n', ' ')
        if len(text) > 58:
            preview += "…"
        self._preview.setText(f'"{preview}"')
        self.show(); self.raise_()
        self._dismiss_timer.start(8000)


class PluginSettingsOverlay(QWidget):
    """Floating overlay — renders per-plugin settings forms.

    Fully generic: it iterates the settings schemas a plugin declared via its
    PLUGIN_SETTINGS constant (delivered by PluginRegistry.settings_schemas) and
    builds a form for each. It knows NOTHING about any specific plugin, so the
    core stays clean and plugins remain pure drop-in — install a plugin that
    declares fields (e.g. the 3D-printer suite) and its section appears here;
    install none and this panel simply says there's nothing to configure.
    """

    _test_done = pyqtSignal(str, bool, str)   # namespace, ok, message
    _OW = 460

    def __init__(self, sections: list[dict], parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            PluginSettingsOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self._sections = sections or []
        self._widgets: dict[tuple, object] = {}    # (namespace, key) -> input widget
        self._types:   dict[tuple, str]    = {}     # (namespace, key) -> field type
        self._status_labels: dict[str, QLabel] = {} # namespace -> status QLabel
        self._test_done.connect(self._on_test_done)

        self._fs = (f"QLineEdit {{ background: #000d12; color: {C.TEXT}; "
                    f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
                    f"QLineEdit:focus {{ border: 1px solid {C.PRI}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(8)

        root.addWidget(self._lbl("⚙  PLUGIN SETTINGS", 12, True))
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        root.addWidget(sep)

        if not self._sections:
            root.addWidget(self._lbl(
                "No configurable plugins are installed.\nDrop a plugin that needs "
                "settings (like the 3D-printer suite) into the plugins folder and "
                "it will show up here.", 9, color=C.TEXT_DIM))
        else:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setStyleSheet("QScrollArea { background: transparent; }")
            inner = QWidget()
            inner.setStyleSheet("background: transparent;")
            form = QVBoxLayout(inner)
            form.setContentsMargins(0, 0, 6, 0)
            form.setSpacing(6)
            for sec in self._sections:
                self._build_section(form, sec)
            form.addStretch(1)
            scroll.setWidget(inner)
            root.addWidget(scroll, 1)

        # ── bottom buttons ───────────────────────────────────────────────────
        btn_row = QHBoxLayout(); btn_row.setSpacing(8)
        if self._sections:
            save_btn = QPushButton("▸  SAVE")
            save_btn.setFixedHeight(34)
            save_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
            save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            save_btn.setStyleSheet(f"""
                QPushButton {{ background: transparent; color: {C.PRI};
                    border: 1px solid {C.PRI_DIM}; border-radius: 3px; }}
                QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
            """)
            save_btn.clicked.connect(self._save_all)
            btn_row.addWidget(save_btn)

        close_btn = QPushButton("CLOSE")
        close_btn.setFixedHeight(34)
        close_btn.setFont(QFont("Courier New", 9))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(_ghost_btn_qss())
        close_btn.clicked.connect(self.hide)
        btn_row.addWidget(close_btn)
        root.addLayout(btn_row)

    # ── helpers ───────────────────────────────────────────────────────────────
    def _lbl(self, txt, fs=9, bold=False, color=C.PRI,
             align=Qt.AlignmentFlag.AlignLeft):
        w = QLabel(txt); w.setAlignment(align); w.setWordWrap(True)
        w.setFont(QFont("Courier New", fs,
                        QFont.Weight.Bold if bold else QFont.Weight.Normal))
        w.setStyleSheet(f"color: {color}; background: transparent;")
        return w

    # Add one plugin's section to the form: its title, one input per declared field (choice, toggle,
    # or text or password), a test button when the plugin supplies an action, a status line and a
    # divider.
    #
    # Inputs start from the saved value, else the field's default. Fields without a key are skipped.
    # The widgets are recorded in `_widgets` and `_types` for `_gather`.
    def _build_section(self, form: QVBoxLayout, sec: dict):
        ns     = sec.get("namespace") or sec.get("plugin") or "plugin"
        title  = sec.get("title") or ns
        fields = sec.get("fields") or []
        values = sec.get("values") or {}

        form.addSpacing(4)
        form.addWidget(self._lbl(title, 10, True, C.PRI))

        for field in fields:
            if not isinstance(field, dict) or not field.get("key"):
                continue
            key   = field["key"]
            ftype = (field.get("type") or "text").lower()
            label = field.get("label") or key
            default = field.get("default")
            stored  = values.get(key, default)

            form.addWidget(self._lbl(label.upper(), 8, color=C.TEXT_DIM))

            if ftype == "choice":
                w = QComboBox()
                w.addItems([str(o) for o in field.get("options", [])])
                w.setFont(QFont("Courier New", 9))
                w.setFixedHeight(30)
                w.setStyleSheet(
                    f"QComboBox {{ background: #000d12; color: {C.TEXT}; "
                    f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 2px 8px; }}"
                    f"QComboBox QAbstractItemView {{ background: #000d12; color: {C.TEXT}; "
                    f"selection-background-color: {C.PRI_GHO}; }}")
                if stored is not None:
                    w.setCurrentText(str(stored))
            elif ftype == "toggle":
                w = QPushButton()
                w.setCheckable(True)
                w.setChecked(bool(stored))
                w.setFixedHeight(28)
                w.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
                w.setCursor(Qt.CursorShape.PointingHandCursor)
                w.setToolTip(f"{label}: on/off.")
                self._style_toggle(w)
                w.toggled.connect(lambda _=False, b=w: self._style_toggle(b))
            else:  # text / password
                w = QLineEdit("" if stored is None else str(stored))
                w.setFont(QFont("Courier New", 10))
                w.setFixedHeight(30)
                w.setStyleSheet(self._fs)
                if field.get("placeholder"):
                    w.setPlaceholderText(str(field["placeholder"]))
                if ftype == "password":
                    w.setEchoMode(QLineEdit.EchoMode.Password)

            self._widgets[(ns, key)] = w
            self._types[(ns, key)]   = ftype
            form.addWidget(w)

        # optional test/connect action button + status line
        action = sec.get("action")
        if isinstance(action, dict) and callable(action.get("run")):
            form.addSpacing(2)
            ab = QPushButton(str(action.get("label") or "TEST"))
            ab.setToolTip(str(action.get("description") or action.get("label") or "Run this test."))
            ab.setFixedHeight(30)
            ab.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            ab.setCursor(Qt.CursorShape.PointingHandCursor)
            ab.setStyleSheet(f"""
                QPushButton {{ background: #00091a; color: {C.PRI};
                    border: 1px solid {C.PRI_DIM}; border-radius: 3px; }}
                QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
            """)
            ab.clicked.connect(lambda _=False, n=ns: self._run_action(n))
            form.addWidget(ab)

        status = self._lbl("", 8, color=C.TEXT_DIM)
        self._status_labels[ns] = status
        form.addWidget(status)

        line = QFrame(); line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet(f"color: {C.BORDER}; margin: 4px 0;")
        form.addWidget(line)

    def _style_toggle(self, btn: QPushButton):
        """Draw a toggle as ON (accent colour) or OFF (dim) from its checked state."""
        on = btn.isChecked()
        btn.setText("ON" if on else "OFF")
        if on:
            btn.setStyleSheet(f"QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI}; "
                              f"border: 1px solid {C.PRI}; border-radius: 3px; }}")
        else:
            btn.setStyleSheet(f"QPushButton {{ background: transparent; color: {C.TEXT_MED}; "
                              f"border: 1px solid {C.BORDER}; border-radius: 3px; }}")

    # ── data ──────────────────────────────────────────────────────────────────
    def _gather(self, ns: str) -> dict:
        """Read the inputs of one plugin, by namespace, into a dict: the selected text of a choice, the
        checked state of a toggle, or the trimmed text of a box.
        """
        out = {}
        for (n, key), w in self._widgets.items():
            if n != ns:
                continue
            t = self._types.get((n, key), "text")
            if t == "choice":
                out[key] = w.currentText()
            elif t == "toggle":
                out[key] = w.isChecked()
            else:
                out[key] = w.text().strip()
        return out

    def _save_ns(self, ns: str):
        from memory.config_manager import save_plugin_config
        save_plugin_config(ns, self._gather(ns))

    def _save_all(self):
        """Save every section's settings and mark each one "Saved"."""
        for sec in self._sections:
            ns = sec.get("namespace") or sec.get("plugin")
            if ns:
                self._save_ns(ns)
                lbl = self._status_labels.get(ns)
                if lbl:
                    lbl.setText("Saved ✓")
                    lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")

    def _run_action(self, ns: str):
        """Run a plugin's test action on a background thread with the values typed in its section,
        which are saved first.

        The action may return `ok` or `(ok, message)`, and an exception counts as a failure. The
        thread never touches a widget: it reports through the `_test_done` signal.
        """
        sec = next((s for s in self._sections
                    if (s.get("namespace") or s.get("plugin")) == ns), None)
        if not sec:
            return
        run_fn = (sec.get("action") or {}).get("run")
        if not callable(run_fn):
            return
        self._save_ns(ns)                 # persist what the user typed before testing
        values = self._gather(ns)
        lbl = self._status_labels.get(ns)
        if lbl:
            lbl.setText("Testing…")
            lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")

        def worker():
            try:
                res = run_fn(values)
                if isinstance(res, tuple) and len(res) == 2:
                    ok, msg = bool(res[0]), str(res[1])
                else:
                    ok, msg = bool(res), str(res)
            except Exception as e:
                ok, msg = False, str(e)
            self._test_done.emit(ns, ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _on_test_done(self, ns: str, ok: bool, msg: str):
        lbl = self._status_labels.get(ns)
        if not lbl:
            return
        lbl.setText(msg)
        color = C.PRI if ok else "#ff6b6b"
        lbl.setStyleSheet(f"color: {color}; background: transparent;")


class TaskInboxPanel(QWidget):
    """Floating panel rendering the task inbox view model (issue #173).

    Rows come from core.task_inbox.TaskInbox notices — the exact
    runtime state vocabulary, cancelling never shown as cancelled,
    completed-unverified distinct from completed-verified. The
    Acknowledge/Dismiss buttons operate on the view model only; this
    panel has no runtime authority and starting, cancelling or
    approving a task from here is deliberately impossible.
    """

    _W, _H = 420, 320

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            TaskInboxPanel {{
                background: rgba(0, 8, 14, 248);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedSize(self._W, self._H)
        self._inbox = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 7)
        lay.setSpacing(4)

        hdr = QHBoxLayout()
        hdr.setSpacing(4)
        self._title = QLabel("◈  TASK INBOX")
        self._title.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._title.setStyleSheet(f"color: {C.ACC2}; background: transparent;")
        hdr.addWidget(self._title)
        hdr.addStretch()
        x_btn = QPushButton("✕")
        x_btn.setFixedSize(16, 16)
        x_btn.setFont(QFont("Courier New", 8))
        x_btn.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        x_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        x_btn.clicked.connect(self.hide)
        hdr.addWidget(x_btn)
        lay.addLayout(hdr)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setStyleSheet("background: transparent; border: none;")
        self._rows = QWidget()
        self._rows_lay = QVBoxLayout(self._rows)
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        self._rows_lay.setSpacing(4)
        self._scroll.setWidget(self._rows)
        lay.addWidget(self._scroll)

    def set_inbox(self, inbox) -> None:
        """Bind the view model and render it."""
        self._inbox = inbox
        self.refresh()

    def refresh(self) -> None:
        """Rebuild the rows from the inbox (read-only rendering)."""
        while self._rows_lay.count():
            item = self._rows_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        if self._inbox is None:
            self._title.setText("◈  TASK INBOX")
            return
        unread = self._inbox.unread_count()
        self._title.setText(f"◈  TASK INBOX ({unread} unread)")
        notices = self._inbox.notices()
        if not notices:
            lbl = QLabel("No tasks yet.")
            lbl.setFont(QFont("Courier New", 8))
            lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            self._rows_lay.addWidget(lbl)
        for notice in notices:
            self._rows_lay.addWidget(self._row(notice))
        self._rows_lay.addStretch()

    def _row(self, notice) -> QWidget:
        row = QWidget()
        rlay = QVBoxLayout(row)
        rlay.setContentsMargins(2, 2, 2, 2)
        rlay.setSpacing(1)
        head = QHBoxLayout()
        head.setSpacing(4)
        title = QLabel(notice.title or notice.task_id)
        title.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
        head.addWidget(title)
        state = QLabel(notice.state.value)
        state.setFont(QFont("Courier New", 8))
        state.setStyleSheet(f"color: {C.ACC2}; background: transparent;")
        head.addWidget(state)
        head.addStretch()
        if not notice.acknowledged:
            ack = QPushButton("Acknowledge")
            ack.setFont(QFont("Courier New", 7))
            ack.setCursor(Qt.CursorShape.PointingHandCursor)
            ack.clicked.connect(
                lambda _checked=False, tid=notice.task_id: self._act(tid, "acknowledge"))
            head.addWidget(ack)
        dis = QPushButton("Dismiss")
        dis.setFont(QFont("Courier New", 7))
        dis.setCursor(Qt.CursorShape.PointingHandCursor)
        dis.clicked.connect(
            lambda _checked=False, tid=notice.task_id: self._act(tid, "dismiss"))
        head.addWidget(dis)
        rlay.addLayout(head)
        if notice.detail:
            detail = QLabel(notice.detail)
            detail.setFont(QFont("Courier New", 8))
            detail.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            detail.setWordWrap(True)
            rlay.addWidget(detail)
        return row

    def _act(self, task_id: str, verb: str) -> None:
        """View-model marking only — never a runtime operation."""
        if self._inbox is None:
            return
        if verb == "acknowledge":
            self._inbox.acknowledge(task_id)
        elif verb == "dismiss":
            self._inbox.dismiss(task_id)
        self.refresh()


class MainWindow(QMainWindow):
    """The application window: a header bar, a left and a right panel around the animated HUD, two
    drawers of switches, and the floating panels that open over it.

    Widget work runs on the Qt thread. Other threads reach the window through `JarvisUI` and through
    the signals declared at the top (log lines, state changes, content, coding-job updates,
    reconfigure requests, camera frames). The few worker threads here, the camera loop and the
    custom-operation runner, only emit signals.
    """

    _log_sig        = pyqtSignal(str)
    _state_sig      = pyqtSignal(str)
    _content_sig    = pyqtSignal(str, str)   # (title, text) — thread-safe content display
    _codejob_sig    = pyqtSignal(object)     # dev_agent job state — live coding panel
    _reconfig_sig   = pyqtSignal()           # trigger setup overlay from any thread
    _camera_sig     = pyqtSignal(bytes)      # show camera frame preview (small overlay)
    _cam_stream_sig = pyqtSignal(bool)       # True=start live stream, False=stop
    _cam_frame_sig  = pyqtSignal(bytes)      # live camera frame → HUD area
    _video_open_sig  = pyqtSignal(str, str, bool, str)  # video, title, muted, audio
    _wake_btns_sig   = pyqtSignal()          # wake state resolved off-thread
    _video_close_sig = pyqtSignal()
    _video_mute_sig  = pyqtSignal(bool)
    _clipboard_sig  = pyqtSignal(str)        # clipboard text changed (thread-safe)
    _confirm_sig    = pyqtSignal(str, str)   # (title, detail) — irreversible-action gate
    _confirm_hide_sig = pyqtSignal()
    _wake_dl_sig    = pyqtSignal(bool, str)  # wake-word install finished (ok, message)
    _quiz_sig       = pyqtSignal(str, object, object)  # (topic, questions, grader)
    _quiz_hide_sig  = pyqtSignal()
    _review_sig     = pyqtSignal(str, str, object, object)  # document review payload
    _upd_progress_sig = pyqtSignal(str)      # update download progress (worker thread)
    _upd_done_sig     = pyqtSignal(object)   # core.updater result dict (worker thread)
    _task_event_sig   = pyqtSignal(object)   # task-inbox runtime event dict (issue #173)

    def __init__(self, face_path: str):
        super().__init__()
        self._face_path = face_path

        # Load customization from config
        _cfg = _read_full_config()
        self._persona_id = personas_mod.get_persona(_cfg.get("persona_id")).id
        _persona = personas_mod.get_persona(self._persona_id)
        if self._persona_id == "ultron":
            self._assistant_name = (_cfg.get("assistant_name") or "Ultron").strip()
        else:
            self._assistant_name = _persona.name
        _display = self._assistant_name.upper()

        # Apply the saved UI colour BEFORE panels/stylesheets are built
        _ui_color = (_cfg.get("ui_color") or "").strip()
        _ui_theme = str(_cfg.get("ui_theme") or "")
        if themes_mod.theme(_ui_theme):
            apply_ui_theme(_ui_theme)
        elif _ui_color and _ui_color.lower() != DEFAULT_UI_COLOR:
            apply_ui_accent(_ui_color)

        self.setWindowTitle(f"{_display} — {APP_VERSION}")

        # Size against the screen in LOGICAL pixels, which is what this window
        # is measured in — and a high interface scale leaves few of them. The
        # fixed 820x580 floor was larger than a 1080p screen once the scale
        # reached about 1.85, so the window could not be made to fit and its
        # bottom edge sat below the display with the microphone button on it.
        screen = QApplication.primaryScreen().availableGeometry()
        avail_w = max(320, screen.width() - 40)
        avail_h = max(240, screen.height() - 70)
        min_w, min_h = min(_MIN_W, avail_w), min(_MIN_H, avail_h)
        self.setMinimumSize(min_w, min_h)
        want_w, want_h = _saved_window_size()
        if not want_w or not want_h:
            want_w, want_h = _DEFAULT_W, _DEFAULT_H
        w, h = min(want_w, avail_w), min(want_h, avail_h)
        self.resize(max(min_w, w), max(min_h, h))
        self.move(
            (screen.width()  - self.width()) // 2,
            (screen.height() - self.height()) // 2,
        )

        self.on_text_command   = None
        self.on_interrupt      = None   # callable: () -> None — stop JARVIS mid-speech
        self.on_voice_change   = None   # callable: () -> None — rebuild session with new voice
        self.on_audio_device_change = None  # callable: () -> None — reopen audio streams
        self._confirm_overlay  = None   # live ConfirmBanner, if one is on screen
        self.get_plugins       = None   # callable: () -> list[dict], set by JarvisLive
        self.get_plugin_settings = None # callable: () -> list[dict] settings schemas, set by JarvisLive
        self.on_wake_toggle    = None   # callable: (enable: bool) -> str, set by JarvisLive
        self.on_wake_manual    = None   # callable: () -> None — manual sleep/wake
        self.on_push_to_talk   = None   # callable: (enable: bool) -> str scope
        self.ptt_hold          = None   # callable: (held: bool) -> None — windowed chord
        self.wake_get_state    = None   # callable: () -> dict {enabled, awake, ready}
        self._muted            = False
        self._current_file: str | None = None
        self._customize_overlay: CustomizeOverlay | None = None

        central = QWidget()
        central.setStyleSheet(f"background: {C.BG};")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_header())

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self._left_panel = self._build_left_panel()
        body.addWidget(self._left_panel, stretch=0)

        # Center column: HUD + resizable content panel via QSplitter
        self.hud = HudCanvas(face_path, _display)
        if self.hud._avatar is not None:
            self.hud._avatar.set_persona(self._persona_id)
        self.hud.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._content_panel = self._build_content_panel()
        self._quiz_panel = self._build_quiz_panel()

        # Live camera container — replaces HUD when camera stream is active
        _cam_cont = QWidget()
        _cam_cont.setStyleSheet("background: #000308;")
        _cam_v = QVBoxLayout(_cam_cont)
        _cam_v.setContentsMargins(0, 0, 0, 0)
        _cam_v.setSpacing(0)
        _cam_hdr = QHBoxLayout()
        _cam_hdr.setContentsMargins(8, 5, 8, 5)
        _cam_title = QLabel("◈  CAMERA FEED")
        _cam_title.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        _cam_title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        _cam_hdr.addWidget(_cam_title)
        _cam_hdr.addStretch()
        _cam_x = QPushButton("✕  CLOSE")
        _cam_x.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        _cam_x.setCursor(Qt.CursorShape.PointingHandCursor)
        _cam_x.setStyleSheet(f"""
            QPushButton {{
                color: {C.TEXT_DIM}; background: transparent;
                border: none; padding: 2px 6px;
            }}
            QPushButton:hover {{ color: {C.PRI}; }}
        """)
        _cam_x.clicked.connect(self.stop_camera_stream)
        _cam_hdr.addWidget(_cam_x)
        _cam_v.addLayout(_cam_hdr)
        self._cam_live_lbl = QLabel()
        self._cam_live_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cam_live_lbl.setStyleSheet("background: transparent;")
        self._cam_live_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        _cam_v.addWidget(self._cam_live_lbl, stretch=1)

        # ── Video surface ────────────────────────────────────────────────
        # Built exactly like the camera page above and stacked beside it,
        # because it is the same idea: something takes the centre of the HUD
        # for a while and then gives it back. Sharing the stack rather than
        # inventing a second mechanism means the avatar, the camera and a video
        # can never be on screen at once.
        self._video_split = False        # is the sound a separate stream?
        self._video_auto_muted = False   # did JARVIS close the mic, or the user?
        # A plain flag rather than reading the widget. video_is_playing() is
        # called from plugin threads, and reading a widget's state from one is
        # not something to rely on; an attribute is.
        self._video_on = False
        self._video_cont = QWidget()
        self._video_cont.setStyleSheet(f"background: {C.BG};")
        _vid_v = QVBoxLayout(self._video_cont)
        _vid_v.setContentsMargins(8, 6, 8, 8)
        _vid_v.setSpacing(4)

        _vid_hdr = QHBoxLayout()
        self._video_title = QLabel("▶  VIDEO")
        self._video_title.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        self._video_title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        _vid_hdr.addWidget(self._video_title)
        _vid_hdr.addStretch()

        def _vid_btn(text: str) -> QPushButton:
            b = QPushButton(text)
            b.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(f"""
                QPushButton {{
                    color: {C.TEXT_DIM}; background: transparent;
                    border: none; padding: 2px 6px;
                }}
                QPushButton:hover {{ color: {C.PRI}; }}
            """)
            return b

        # Muted is the default and the button says so, because a soundtrack
        # talking over JARVIS is the one way this feature could make the
        # assistant worse rather than better.
        self._video_mute_btn = _vid_btn("🔇  SOUND OFF")
        self._video_mute_btn.clicked.connect(self._toggle_video_mute)
        _vid_hdr.addWidget(self._video_mute_btn)

        _vid_x = _vid_btn("✕  CLOSE")
        _vid_x.clicked.connect(self.stop_video)
        _vid_hdr.addWidget(_vid_x)
        _vid_v.addLayout(_vid_hdr)

        # Video widgets build lazily on first play (_build_video_widgets):
        # Qt Multimedia's import/plugins and the player objects are
        # start-up time most launches never spend. Every video attribute
        # starts as None — the state the old no-multimedia build always
        # had, and which all video methods already handle.
        self._video_layout = _vid_v
        self._video_scene = None
        self._video_item = None
        self._video_widget = None
        self._video_player = None
        self._video_audio = None
        self._video_sound = None
        self._video_sound_out = None
        self._video_sync = None

        # Stack: 0 = animated HUD, 1 = live camera, 2 = video
        self._hud_cam_stack = QStackedWidget()
        self._hud_cam_stack.addWidget(self.hud)
        self._hud_cam_stack.addWidget(_cam_cont)
        self._hud_cam_stack.addWidget(self._video_cont)

        self._center_split = QSplitter(Qt.Orientation.Vertical)
        self._center_split.setStyleSheet(f"""
            QSplitter::handle {{
                background: {C.BORDER};
                height: 4px;
            }}
            QSplitter::handle:hover {{
                background: {C.PRI_DIM};
            }}
        """)
        self._center_split.addWidget(self._hud_cam_stack)
        self._center_split.addWidget(self._content_panel)
        self._center_split.addWidget(self._quiz_panel)
        self._center_split.setStretchFactor(0, 3)
        self._center_split.setStretchFactor(1, 1)
        self._center_split.setCollapsible(0, False)
        body.addWidget(self._center_split, stretch=5)

        self._right_panel = self._build_right_panel()
        body.addWidget(self._right_panel, stretch=0)

        root.addLayout(body, stretch=1)
        root.addWidget(self._build_footer())

        # Quick-access drawer (floating overlay, built after central widget layout is done)
        self._quick_drawer = self._build_quick_drawer()
        self._ctrl_drawer = self._build_controls_drawer()
        self._warm_wake_state()
        self._update_autostart_btn(self._check_autostart())
        from memory.config_manager import get_brief_enabled as _gbe
        self._update_brief_btn(_gbe())
        from memory.config_manager import get_native_watch_enabled as _gnwe
        self._update_watch_btn(_gnwe())

        # A first stamp: until the timer's first tick, `window_silence` counts from here and not from nothing.
        self._pulse_at = time.monotonic()
        self._clock_tmr = QTimer(self)
        self._clock_tmr.timeout.connect(self._tick_clock)
        self._clock_tmr.start(1000)
        self._tick_clock()

        # Metric update timer
        self._metric_tmr = QTimer(self)
        self._metric_tmr.timeout.connect(self._update_metrics)
        self._metric_tmr.start(2000)
        self._update_metrics()

        self._log_sig.connect(self._log.append_log)
        self._state_sig.connect(self._apply_state)
        self._content_sig.connect(self._show_content)
        self._codejob_sig.connect(self._show_code_job)
        # Reconfig only ever fires on a refused Gemini key (main.py's key-kind
        # branch), so the panel opens in the state that names that box.
        self._reconfig_sig.connect(lambda: self._show_setup(key_rejected=True))
        self._camera_sig.connect(self._show_camera_frame)
        self._confirm_sig.connect(self._show_confirm_banner)
        self._confirm_hide_sig.connect(self._hide_confirm_banner)
        self._cam_stream_sig.connect(self._on_cam_stream)
        self._cam_frame_sig.connect(self._on_cam_frame)
        self._wake_btns_sig.connect(self._refresh_wake_btns)
        self._video_open_sig.connect(self._on_video_open)
        self._video_close_sig.connect(self._on_video_close)
        self._video_mute_sig.connect(self._on_video_mute)
        self._clipboard_sig.connect(self._show_clipboard_panel)
        self._wake_dl_sig.connect(self._on_wake_install_done)
        self._quiz_sig.connect(self._show_quiz)
        self._quiz_hide_sig.connect(self._hide_quiz)
        self._review_sig.connect(self._show_review)
        self._cam_stop = threading.Event()

        # Camera preview overlay (child of central widget, positioned in resizeEvent)
        self._cam_preview = _CameraPreview(self.centralWidget())

        # Clipboard panel (child of central widget, bottom-center)
        self._clipboard_panel = ClipboardPanel(self.centralWidget())
        self._clipboard_panel.action_requested.connect(self._on_clipboard_action)
        QApplication.clipboard().dataChanged.connect(self._on_clipboard_changed)

        # Task inbox (issue #173): view model + floating panel, bottom-right.
        # Events arrive off-thread through _task_event_sig and are applied
        # on the Qt thread; the inbox itself never holds runtime authority.
        from core.task_inbox import TaskInbox
        self._task_inbox = TaskInbox()
        self._task_inbox_panel = TaskInboxPanel(self.centralWidget())
        self._task_inbox_panel.set_inbox(self._task_inbox)
        self._task_event_sig.connect(self._on_task_event)

        self._overlay: SetupOverlay | None = None
        self._ready = self._check_config()
        if not self._ready:
            self._show_setup()

        sc_mute = QShortcut(QKeySequence("F4"), self)
        sc_mute.activated.connect(self._toggle_mute)
        sc_full = QShortcut(QKeySequence("F11"), self)
        sc_full.activated.connect(self._toggle_fullscreen)
        # Ctrl+T opens the tool list — the panel is useless if reaching it needs
        # the drawer, a click and a mouse.
        sc_tools = QShortcut(QKeySequence("Ctrl+T"), self)
        sc_tools.activated.connect(self._open_tools_panel)
        # Ctrl+I opens the task inbox (issue #173).
        sc_inbox = QShortcut(QKeySequence("Ctrl+I"), self)
        sc_inbox.activated.connect(self._toggle_task_inbox_panel)

        sc_intr = QShortcut(QKeySequence("Escape"), self)
        sc_intr.activated.connect(self._do_interrupt)
        # The interface size, on the keyboard, because "I can't edit it" is the
        # complaint this whole group of changes answers. Qt reads a global scale
        # factor only at start-up, so these save the number and say how to apply
        # it in one line — Ctrl+Shift+R, or the button in the panel.
        for keys, delta in (("Ctrl+=", 1), ("Ctrl++", 1), ("Ctrl+-", -1)):
            sc = QShortcut(QKeySequence(keys), self)
            sc.activated.connect(lambda d=delta: self._scale_step(d))
        sc_auto = QShortcut(QKeySequence("Ctrl+0"), self)
        sc_auto.activated.connect(self._scale_auto)
        sc_restart = QShortcut(QKeySequence("Ctrl+Shift+R"), self)
        sc_restart.activated.connect(self._restart_app)
        # Hover help for every button, and a quiet update check a few
        # seconds in (throttled inside core.updater; see there). Guarded:
        # help/update wiring must never be able to break window creation.
        try:
            polish_button_tips(self)
            self._upd_progress_sig.connect(self._on_upd_progress)
            self._upd_done_sig.connect(self._on_upd_done)
            self._refresh_update_btn()
            QTimer.singleShot(6000, self._maybe_auto_check_updates)
        except Exception:  # noqa: BLE001, S110, B110
            pass
        self._start_radar_timer()

    def _scale_step(self, direction: int):
        """Change the saved interface scale by one 5% step, and say so."""
        try:
            from memory.config_manager import get_ui_scale, save_ui_scale
            lo, hi = _scale_bounds()
            current = get_ui_scale() or _auto_ui_scale()
            nxt = round(max(lo, min(hi, current + 0.05 * direction)), 2)
            save_ui_scale(nxt)
        except Exception as exc:
            self._log.append_log(f"ERR: Could not save the interface scale — {exc}")
            return
        self._log.append_log(
            f"SYS: Interface scale {int(round(nxt * 100))}% — Ctrl+Shift+R to apply."
        )

    def _scale_auto(self):
        """Hand the scale back to the screen, from the keyboard."""
        try:
            from memory.config_manager import reset_ui_scale
            reset_ui_scale()
        except Exception as exc:
            self._log.append_log(f"ERR: Could not reset the interface scale — {exc}")
            return
        self._log.append_log(
            f"SYS: Interface scale automatic ({int(round(_auto_ui_scale() * 100))}%) "
            "— Ctrl+Shift+R to apply."
        )

    def closeEvent(self, e):
        """Remember the window size, then close as normal.

        Guarded: closing is the last thing that happens to a working session,
        and nothing about saving a window size may be allowed to stop it.
        """
        try:
            if not self.isFullScreen() and not self.isMaximized():
                from memory.config_manager import save_window_size
                save_window_size(self.width(), self.height())
        except Exception:
            pass
        super().closeEvent(e)

    def _show_camera_frame(self, img_bytes: bytes):
        """Slot — display camera preview overlay (main thread)."""
        self._cam_preview.show_frame(img_bytes)
        cw = self.centralWidget()
        pw = _CameraPreview._W
        ph = self._cam_preview.height()
        self._cam_preview.setGeometry(
            cw.width() - _RIGHT_W - pw - 12,
            cw.height() - ph - 28,
            pw, ph,
        )

    # --- Live camera stream in HUD area ------------------------------------
    def _on_cam_stream(self, start: bool) -> None:
        if start:
            self._hud_cam_stack.setCurrentIndex(1)
        else:
            self._hud_cam_stack.setCurrentIndex(0)
            self._cam_live_lbl.clear()

    def _on_cam_frame(self, data: bytes) -> None:
        """Show a live camera frame (JPEG bytes) in the HUD's camera label, scaled to fit. Frames that
        arrive before the label has a size are dropped.
        """
        px = QPixmap()
        px.loadFromData(data)
        if not px.isNull():
            w, h = self._cam_live_lbl.width(), self._cam_live_lbl.height()
            if w > 1 and h > 1:
                self._cam_live_lbl.setPixmap(
                    px.scaled(w, h,
                              Qt.AspectRatioMode.KeepAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
                )

    def start_camera_stream(self) -> None:
        """Start the live camera view: clear the stop flag, tell the window to show it, and read frames
        on a background thread.
        """
        self._cam_stop.clear()
        self._cam_stream_sig.emit(True)
        t = threading.Thread(target=self._cam_loop, daemon=True, name="cam-stream")
        t.start()

    def _cam_loop(self) -> None:
        """Read the camera on a worker thread and send a JPEG frame to the window about 30 times a
        second.

        Uses the camera index saved in the settings (0 when that cannot be read), opens it with
        DirectShow on Windows, and falls back to camera 0. Skips five warm-up frames and stops when
        the stop flag is set. Always signals that the stream has ended, and never touches a widget
        itself.
        """
        try:
            import cv2
            # Reuse camera index detected by screen_processor (cached in api_keys.json)
            cam_idx = 0
            try:
                import json as _j
                cfg = _j.loads((CONFIG_DIR / "api_keys.json").read_text())
                cam_idx = int(cfg.get("camera_index", 0))
            except Exception:
                pass
            try:
                backend = cv2.CAP_DSHOW if _OS == "Windows" else cv2.CAP_ANY
            except AttributeError:
                backend = 0
            cap = cv2.VideoCapture(cam_idx, backend)
            if not cap.isOpened():
                cap = cv2.VideoCapture(0)
            if not cap.isOpened():
                return
            # warm-up frames
            for _ in range(5):
                cap.read()
            while not self._cam_stop.wait(0.033) and cap.isOpened():
                ret, frame = cap.read()
                if ret and frame is not None:
                    _, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 65])
                    self._cam_frame_sig.emit(buf.tobytes())
            cap.release()
        except Exception as e:
            print(f"[Camera] Stream error: {e}")
        finally:
            self._cam_stream_sig.emit(False)

    def stop_camera_stream(self) -> None:
        self._cam_stop.set()

    # --- Video in the HUD area ---------------------------------------------
    #
    # Everything below runs on the Qt thread. Plugins and the assistant reach it
    # through the signals above, the same way every other panel is driven, so a
    # background thread never touches a widget.
    def _build_video_widgets(self) -> bool:
        """Build the video scene and players on first use; True if video can play.

        Qt Multimedia (import, plugins, player objects) used to load during
        window construction on every start, played or not. It loads here,
        on the first _on_video_open. The "not available" label the eager
        build showed at start-up is added on the first failed attempt
        instead — most launches never try.
        """
        if self._video_player is not None:
            return True
        if not _ensure_video():
            if not getattr(self, "_video_missing_shown", False):
                self._video_missing_shown = True
                _miss = QLabel("Video playback is not available in this Qt install.")
                _miss.setAlignment(Qt.AlignmentFlag.AlignCenter)
                _miss.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
                self._video_layout.addWidget(_miss, stretch=1)
            return False
        # A GRAPHICS ITEM, NOT A QVideoWidget.
        #
        # QVideoWidget gets a native window of its own, and a native window
        # is painted by the compositor above every ordinary widget that
        # shares the screen with it — so the settings drawer opened
        # *underneath* the video and raise_() could not help, because the
        # two are not in the same painting order at all. A video item drawn
        # into a QGraphicsView goes through Qt's own painter like any other
        # widget, and anything laid over it stays over it.
        self._video_scene = QGraphicsScene(self)
        self._video_item = QGraphicsVideoItem()
        self._video_scene.addItem(self._video_item)
        self._video_widget = QGraphicsView(self._video_scene)
        self._video_widget.setStyleSheet("background: #000; border: none;")
        self._video_widget.setFrameShape(QGraphicsView.Shape.NoFrame)
        self._video_widget.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._video_widget.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._video_widget.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._video_layout.addWidget(self._video_widget, stretch=1)

        self._video_audio = QAudioOutput()
        self._video_audio.setMuted(True)
        self._video_player = QMediaPlayer()
        self._video_player.setVideoOutput(self._video_item)
        # Keep the picture filling the view as the window is resized.
        self._video_item.nativeSizeChanged.connect(self._fit_video)
        self._video_player.setAudioOutput(self._video_audio)
        self._video_player.errorOccurred.connect(self._on_video_error)

        # A SECOND player, for sound that arrives separately.
        #
        # YouTube no longer serves a single stream carrying both picture and
        # sound — not for new uploads and not for old ones; checked against
        # three videos including the oldest on the site, and every one of
        # them offered zero combined formats. Picture and sound are two
        # URLs, so they are two players, started together and nudged back
        # into line by the timer below.
        #
        # A local file or a direct video URL still uses the first player
        # alone: one stream, one player, nothing to synchronise.
        self._video_sound = QMediaPlayer()
        self._video_sound_out = QAudioOutput()
        self._video_sound_out.setMuted(True)
        self._video_sound.setAudioOutput(self._video_sound_out)

        self._video_sync = QTimer(self)
        self._video_sync.setInterval(1000)
        self._video_sync.timeout.connect(self._sync_video_sound)
        return True

    def _on_video_open(self, source: str, title: str, muted: bool,
                       audio_source: str = "") -> None:
        """Start a video in the middle of the HUD from a file or an address, with a title and a mute
        setting.

        Without Qt's multimedia support it only says so in the log. The live camera is stopped,
        because the two cannot share the centre. When `audio_source` is given, picture and sound
        come from two sources and a timer keeps them in step. The microphone check is run again once
        the video counts as playing.
        """
        if not self._video_player and not self._build_video_widgets():
            self.write_log("SYS: Video playback is not available in this Qt "
                           "install.")
            return
        # A video and the live camera cannot share the centre of the HUD.
        self._cam_stop.set()

        self._video_title.setText(f"▶  {(title or 'VIDEO')[:44].upper()}")
        self._video_split = bool(audio_source)
        self._set_video_muted(bool(muted))

        url = (QUrl.fromLocalFile(source) if Path(source).exists()
               else QUrl(source))
        self._video_player.setSource(url)
        if self._video_split:
            self._video_sound.setSource(QUrl(audio_source))
        self._hud_cam_stack.setCurrentIndex(2)
        self._video_on = True
        # Re-run now that the video counts as playing: _set_video_muted ran
        # before this line and saw no video, so its mic check was a no-op.
        self._sync_mic_for_video()
        self._video_player.play()
        if self._video_split:
            self._video_sound.play()
            self._video_sync.start()

    def _fit_video(self, *_a) -> None:
        """Size the picture to the panel, keeping its shape."""
        if not (self._video_item and self._video_widget):
            return
        try:
            native = self._video_item.nativeSize()
            if native.isEmpty():
                return
            view = self._video_widget.viewport().size()
            scale = min(view.width() / native.width(),
                        view.height() / native.height())
            w, h = native.width() * scale, native.height() * scale
            self._video_item.setSize(QSizeF(w, h))
            self._video_scene.setSceneRect(0, 0, w, h)
            self._video_widget.centerOn(self._video_item)
        except Exception:
            pass

    def _on_video_close(self) -> None:
        """Stop the video and its separate sound, clear their sources, return the centre to the normal
        HUD and give the microphone back.
        """
        if self._video_sync:
            self._video_sync.stop()
        for p in (self._video_player, self._video_sound):
            if p:
                p.stop()
                p.setSource(QUrl())
        self._video_split = False
        self._video_on = False
        self._hud_cam_stack.setCurrentIndex(0)
        self._sync_mic_for_video()      # gives the microphone back

    def _set_video_muted(self, muted: bool) -> None:
        """Silence whichever output is carrying the sound for this video."""
        muted = bool(muted)
        if self._video_audio:
            # When the sound is a separate stream this player has none, but
            # muting it too costs nothing and keeps the two paths identical.
            self._video_audio.setMuted(muted)
        if self._video_sound_out:
            self._video_sound_out.setMuted(muted)
        self._sync_video_mute_btn()
        self._sync_mic_for_video()

    def _on_video_mute(self, muted: bool) -> None:
        self._set_video_muted(muted)

    def _sync_mic_for_video(self) -> None:
        """Close the microphone while the video is making sound.

        JARVIS subtracts its OWN output from the microphone — that is what
        core/echo.py does — but a video plays through a different output
        entirely, so the guard has never heard of it and the assistant answers
        the film. There is no arrangement in which an open microphone and a
        loudspeaker in the same room do not do that.

        So the microphone closes for exactly as long as the sound is on, and
        opens again by itself the moment it goes off or the video is closed.
        Only if JARVIS closed it: a microphone the user muted themselves stays
        muted, and pressing the mute key during a video hands the decision back
        to them for good.
        """
        sound_on = bool(self._video_on and self._video_sound_out
                        and not self._video_sound_out.isMuted())
        if sound_on and not self._muted:
            self._video_auto_muted = True
            self._set_muted(True, "The video's sound is on — silence it, close "
                                  "it, or press F4 to talk. Typing still works.")
        elif not sound_on and self._video_auto_muted:
            self._video_auto_muted = False
            self._set_muted(False, "The video is quiet again.")

    def _sync_video_sound(self) -> None:
        """Keep the separate soundtrack in step with the picture.

        Two players started at the same moment do not stay together: they buffer
        independently, and measured on a real stream they were about half a
        second apart after nine seconds. So the sound is nudged back to the
        picture whenever it drifts far enough to hear — and only then, because
        correcting a smaller gap is itself audible.
        """
        if not (self._video_split and self._video_sound and self._video_player):
            return
        try:
            if self._video_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                return
            drift = self._video_sound.position() - self._video_player.position()
            if abs(drift) > 300:
                self._video_sound.setPosition(self._video_player.position())
        except Exception:
            pass

    def _sync_video_mute_btn(self) -> None:
        out = self._video_sound_out if self._video_split else self._video_audio
        muted = bool(out and out.isMuted())
        self._video_mute_btn.setText("🔇  SOUND OFF" if muted else "🔊  SOUND ON")

    def _toggle_video_mute(self) -> None:
        out = self._video_sound_out if self._video_split else self._video_audio
        if out:
            self._set_video_muted(not out.isMuted())

    def _on_video_error(self, *_a) -> None:
        """Log that the video could not be played, with Qt's reason when there is one, and close it.
        """
        err = ""
        try:
            err = self._video_player.errorString()
        except Exception:
            pass
        self.write_log(f"SYS: The video could not be played{(' — ' + err) if err else ''}.")
        self._on_video_close()

    def stop_video(self) -> None:
        self._video_close_sig.emit()

    def video_is_playing(self) -> bool:
        return bool(self._video_on)

    # ------------------------------------------------------------------
    # Icon generation — arc-reactor style, rendered with Pillow
    # ------------------------------------------------------------------
    @staticmethod
    def _build_jarvis_icon(out_path: Path) -> bool:
        """
        Render a JARVIS arc-reactor icon at 4× resolution and downsample
        for crisp results at all sizes. Saves a multi-res .ico to out_path.
        Returns True on success.
        """
        try:
            import math
            import PIL.Image
            import PIL.ImageDraw
            import PIL.ImageFilter
        except ImportError:
            return False

        CYAN   = (0, 212, 255)
        DIM    = (0, 100, 140)
        DARK   = (0, 6, 10)
        GLOW   = (0, 160, 200)
        WHITE  = (220, 240, 255)

        def _render(sz: int) -> PIL.Image.Image:
            S  = sz * 4                     # draw at 4× then downscale
            img = PIL.Image.new("RGBA", (S, S), (0, 0, 0, 0))
            d   = PIL.ImageDraw.Draw(img)
            cx = cy = S // 2

            # ── filled background circle ──────────────────────────────────
            R = S // 2 - 2
            d.ellipse([cx-R, cy-R, cx+R, cy+R], fill=(*DARK, 255))

            # ── outer border ring ─────────────────────────────────────────
            lw = max(2, S // 40)
            d.ellipse([cx-R, cy-R, cx+R, cy+R],
                      outline=(*CYAN, 220), width=lw)

            # ── mid decorative ring ───────────────────────────────────────
            R2 = int(R * 0.72)
            d.ellipse([cx-R2, cy-R2, cx+R2, cy+R2],
                      outline=(*DIM, 180), width=max(1, lw // 2))

            # ── 6 radial spokes (hex bolt) ────────────────────────────────
            R_inner = int(R * 0.30)
            R_outer = int(R * 0.62)
            spoke_w = max(1, S // 80)
            for i in range(6):
                angle = math.radians(i * 60 - 30)
                x1 = cx + int(R_inner * math.cos(angle))
                y1 = cy + int(R_inner * math.sin(angle))
                x2 = cx + int(R_outer * math.cos(angle))
                y2 = cy + int(R_outer * math.sin(angle))
                d.line([x1, y1, x2, y2], fill=(*GLOW, 200), width=spoke_w)

            # ── 6 tick marks on outer ring ────────────────────────────────
            for i in range(6):
                angle = math.radians(i * 60)
                for dr in range(lw * 2):
                    rx = (R - lw - dr)
                    d.point(
                        [cx + int(rx * math.cos(angle)),
                         cy + int(rx * math.sin(angle))],
                        fill=(*WHITE, 220),
                    )

            # ── inner glowing ring ────────────────────────────────────────
            Ri = int(R * 0.26)
            d.ellipse([cx-Ri, cy-Ri, cx+Ri, cy+Ri],
                      outline=(*CYAN, 255), width=max(2, lw))

            # ── bright glow soft blur applied before core ─────────────────
            # (draw a slightly larger cyan circle on a separate layer)
            glow_layer = PIL.Image.new("RGBA", (S, S), (0, 0, 0, 0))
            gd = PIL.ImageDraw.Draw(glow_layer)
            Rc = int(R * 0.13)
            gd.ellipse([cx-Rc*2, cy-Rc*2, cx+Rc*2, cy+Rc*2],
                       fill=(*CYAN, 110))
            glow_layer = glow_layer.filter(PIL.ImageFilter.GaussianBlur(S // 14))
            img = PIL.Image.alpha_composite(img, glow_layer)
            d   = PIL.ImageDraw.Draw(img)

            # ── core dot ──────────────────────────────────────────────────
            d.ellipse([cx-Rc, cy-Rc, cx+Rc, cy+Rc], fill=(*WHITE, 255))

            # ── downscale to target size ──────────────────────────────────
            return img.resize((sz, sz), PIL.Image.LANCZOS)

        try:
            sizes  = [256, 128, 64, 48, 32, 16]
            frames = [_render(s) for s in sizes]
            frames[0].save(
                out_path,
                format="ICO",
                append_images=frames[1:],
                sizes=[(s, s) for s in sizes],
            )
            return True
        except Exception as e:
            print(f"[Shortcut] ⚠️  Icon generation failed: {e}")
            return False

    @staticmethod
    def _create_lnk_windows(lnk: str, target: str, args: str,
                             work_dir: str, icon_loc: str) -> None:
        """
        Create a Windows .lnk shortcut WITHOUT launching PowerShell or cmd.
        Tries win32com (pywin32) first; falls back to wscript.exe + VBScript.
        wscript.exe is a GUI-mode host — it never opens a console window.
        """
        # ── Option 1: pywin32 (pure Python COM, zero subprocess) ──────────
        try:
            from win32com.client import Dispatch   # type: ignore
            sh = Dispatch("WScript.Shell")
            sc = sh.CreateShortCut(lnk)
            sc.TargetPath       = target
            sc.Arguments        = f'"{args}"'
            sc.WorkingDirectory = work_dir
            sc.Description      = "J.A.R.V.I.S AI Assistant"
            sc.IconLocation     = icon_loc
            sc.save()
            return
        except ImportError:
            pass

        # ── Option 2: wscript.exe + VBScript (always available on Windows,
        #    GUI-mode executable — never opens a console window) ────────────
        vbs = "\n".join([
            'Set ws = CreateObject("WScript.Shell")',
            f'Set sc = ws.CreateShortcut("{lnk}")',
            f'sc.TargetPath = "{target}"',
            f'sc.Arguments = Chr(34) & "{args}" & Chr(34)',
            f'sc.WorkingDirectory = "{work_dir}"',
            'sc.Description = "J.A.R.V.I.S AI Assistant"',
            f'sc.IconLocation = "{icon_loc}"',
            'sc.Save',
        ])
        import tempfile
        fd, tmp = tempfile.mkstemp(suffix=".vbs")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(vbs)
            proc = subprocess.Popen(
                ["wscript.exe", "/nologo", tmp],
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
            )
            proc.wait(timeout=10)
        finally:
            try:
                os.unlink(tmp)
            except Exception:
                pass

    @staticmethod
    def _get_desktop_dir() -> Path:
        """
        Resolve the user's REAL desktop directory instead of assuming
        ~/Desktop, which breaks when:
          • OneDrive "Known Folder Move" relocates the desktop
            (C:/Users/x/OneDrive/Desktop) — very common on Win 10/11;
          • the XDG desktop is localized on Linux (~/Masaüstü,
            ~/Schreibtisch, ~/Bureau, …).
        Falls back to ~/Desktop only as a last resort.
        """
        home = Path.home()
        _os = platform.system()

        if _os == "Windows":
            # ── 1) SHGetKnownFolderPath(FOLDERID_Desktop) — the canonical
            #       answer; follows OneDrive redirection. No dependencies. ──
            try:
                import ctypes
                from ctypes import wintypes

                class _GUID(ctypes.Structure):
                    _fields_ = [("Data1", wintypes.DWORD),
                                ("Data2", wintypes.WORD),
                                ("Data3", wintypes.WORD),
                                ("Data4", ctypes.c_ubyte * 8)]

                # FOLDERID_Desktop {B4BFCC3A-DB2C-424C-B029-7FE99A87C641}
                fid = _GUID(0xB4BFCC3A, 0xDB2C, 0x424C,
                            (ctypes.c_ubyte * 8)(0xB0, 0x29, 0x7F, 0xE9,
                                                 0x9A, 0x87, 0xC6, 0x41))
                buf = ctypes.c_wchar_p()
                if ctypes.windll.shell32.SHGetKnownFolderPath(
                        ctypes.byref(fid), 0, None, ctypes.byref(buf)) == 0:
                    p = Path(buf.value)
                    ctypes.windll.ole32.CoTaskMemFree(buf)
                    if p.is_dir():
                        return p
            except Exception:
                pass

            # ── 2) Registry: User Shell Folders (may contain %VARS%) ──────
            try:
                import winreg
                with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion"
                        r"\Explorer\User Shell Folders") as key:
                    val, _t = winreg.QueryValueEx(key, "Desktop")
                p = Path(os.path.expandvars(val))
                if p.is_dir():
                    return p
            except Exception:
                pass

        elif _os == "Linux":
            # ── xdg-user-dir honours localized names (~/Masaüstü, …) ──────
            try:
                out = subprocess.run(["xdg-user-dir", "DESKTOP"],
                                     capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
                p = Path(out.stdout.strip())
                if out.stdout.strip() and p != home and p.is_dir():
                    return p
            except Exception:
                pass
            try:
                cfg = home / ".config" / "user-dirs.dirs"
                for line in cfg.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("XDG_DESKTOP_DIR"):
                        val = line.split("=", 1)[1].strip().strip('"')
                        p = Path(val.replace("$HOME", str(home)))
                        if p != home and p.is_dir():
                            return p
            except Exception:
                pass

        # macOS: ~/Desktop is always the real path (localization is
        # display-only). Everything else lands here as a last resort.
        return home / "Desktop"

    def _create_desktop_shortcut(self):
        """
        Create a desktop shortcut on Windows / macOS / Linux.
        Never opens a terminal, console, or PowerShell window on any platform.
        """
        import stat as _stat
        script  = Path(__file__).resolve().parent / "main.py"
        python  = Path(sys.executable)
        desktop = self._get_desktop_dir()

        # Arc-reactor icon (.ico — also exported as .png for Linux/macOS)
        ico_path = Path(__file__).resolve().parent / "config" / "jarvis.ico"
        if not ico_path.exists():
            self._build_jarvis_icon(ico_path)

        try:
            _os = platform.system()

            # ── Windows ───────────────────────────────────────────────────────
            if _os == "Windows":
                pythonw  = python.parent / "pythonw.exe"
                target   = str(pythonw if pythonw.exists() else python)
                lnk      = str(desktop / "J.A.R.V.I.S.lnk")
                icon_loc = str(ico_path) if ico_path.exists() else f"{target},0"
                self._create_lnk_windows(lnk, target, str(script),
                                         str(script.parent), icon_loc)

            # ── macOS — proper .app bundle (no Terminal window) ───────────────
            elif _os == "Darwin":
                app     = desktop / "J.A.R.V.I.S.app"
                mac_dir = app / "Contents" / "MacOS"
                res_dir = app / "Contents" / "Resources"
                mac_dir.mkdir(parents=True, exist_ok=True)
                res_dir.mkdir(exist_ok=True)

                # Launcher executable (bash — runs as background process,
                # macOS does NOT open Terminal for executables inside .app bundles)
                launcher = mac_dir / "JARVIS"
                launcher.write_text(
                    "#!/usr/bin/env bash\n"
                    f'cd "{script.parent}"\n'
                    f'exec "{python}" "{script}"\n'
                )
                launcher.chmod(launcher.stat().st_mode
                               | _stat.S_IEXEC | _stat.S_IXGRP | _stat.S_IXOTH)

                # Minimal Info.plist (required for .app recognition)
                (app / "Contents" / "Info.plist").write_text(
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                    '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                    '<plist version="1.0"><dict>\n'
                    '  <key>CFBundleExecutable</key><string>JARVIS</string>\n'
                    '  <key>CFBundleIdentifier</key>'
                    '<string>com.jarvis.assistant</string>\n'
                    '  <key>CFBundleName</key><string>J.A.R.V.I.S</string>\n'
                    '  <key>CFBundlePackageType</key><string>APPL</string>\n'
                    '  <key>CFBundleVersion</key><string>1.0</string>\n'
                    '</dict></plist>\n'
                )

                # Optional: copy icon as .icns (skip silently if Pillow is missing)
                try:
                    import PIL.Image
                    icns = res_dir / "AppIcon.icns"
                    PIL.Image.open(ico_path).save(icns, format="ICNS")
                    # Inject icon reference into plist
                    plist = app / "Contents" / "Info.plist"
                    txt = plist.read_text()
                    plist.write_text(
                        txt.replace(
                            '</dict></plist>',
                            '  <key>CFBundleIconFile</key>'
                            '<string>AppIcon</string>\n</dict></plist>\n',
                        )
                    )
                except Exception:
                    pass  # icon is optional

            # ── Linux — .desktop file (Terminal=false, no console) ────────────
            else:
                # Export .ico → .png for better desktop integration
                png_path = ico_path.with_suffix(".png")
                if not png_path.exists() and ico_path.exists():
                    try:
                        import PIL.Image
                        PIL.Image.open(ico_path).resize(
                            (256, 256), PIL.Image.LANCZOS
                        ).save(png_path, format="PNG")
                    except Exception:
                        png_path = ico_path  # fallback to .ico

                icon_line = f"Icon={png_path}\n" if png_path.exists() else ""
                desk = desktop / "J.A.R.V.I.S.desktop"
                desk.write_text(
                    "[Desktop Entry]\n"
                    "Name=J.A.R.V.I.S\n"
                    f"Exec={python} {script}\n"
                    f"Path={script.parent}\n"
                    "Type=Application\n"
                    "Terminal=false\n"
                    "Categories=Utility;\n"
                    + icon_line
                )
                desk.chmod(desk.stat().st_mode | 0o755)

            self._log.append_log("SYS: Desktop shortcut created.")
        except Exception as e:
            self._log.append_log(f"ERR: Shortcut failed — {e}")

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def resizeEvent(self, event):
        """Keep the floating panels in place after a resize.

        Re-centres the setup and customize panels, puts the camera preview in the bottom-right
        corner of the HUD area, repositions the clipboard panel and the two drawers if they are
        open, and refits the video.
        """
        super().resizeEvent(event)
        cw = self.centralWidget()
        # Every floating panel goes through _place_overlay, which centres it and
        # clamps it inside the window. This block used to hardcode 460x390 for
        # the setup panel — a size that belongs to a different dialog — so any
        # resize squashed the first-run screen to two-thirds of its size and put
        # its contents in the wrong place, undoing the centring on the way.
        for panel, w, h in (
            (getattr(self, "_overlay", None), SetupOverlay._OW, SetupOverlay._OH),
            (getattr(self, "_customize_overlay", None), CustomizeOverlay._OW, CustomizeOverlay._OH),
        ):
            if panel is not None and panel.isVisible():
                self._place_overlay(panel, w, h)
        # Camera preview — bottom-right corner of the center/HUD area
        pw = _CameraPreview._W
        ph = self._cam_preview.height() or _CameraPreview._H
        self._cam_preview.setGeometry(
            cw.width() - _RIGHT_W - pw - 12,
            cw.height() - ph - 28,
            pw, ph,
        )
        # Clipboard panel — bottom-center
        if hasattr(self, '_clipboard_panel') and self._clipboard_panel.isVisible():
            self._position_clipboard_panel()
        # Task inbox panel — bottom-right (issue #173)
        if hasattr(self, '_task_inbox_panel') and self._task_inbox_panel.isVisible():
            self._position_task_inbox_panel()
        # Quick drawer — reposition if open
        if hasattr(self, '_quick_drawer') and self._quick_drawer.isVisible():
            self._position_quick_drawer()
        if hasattr(self, '_ctrl_drawer') and self._ctrl_drawer.isVisible():
            self._position_ctrl_drawer()
        self._fit_video()

    def _update_metrics(self):
        """Refresh the left-panel gauges from the latest system readings.

        Network shows in KB/s or MB/s with a full bar at 10 MB/s, GPU shows "N/A" when it cannot be
        read, and the process count is shown or "--".
        """
        snap = _metrics.snapshot()

        # CPU
        cpu = snap["cpu"]
        self._bar_cpu.set_value(cpu, f"{cpu:.0f}%")

        # MEM
        mem = snap["mem"]
        self._bar_mem.set_value(mem, f"{mem:.0f}%")

        # NET
        net = snap["net"]
        if net < 1.0:
            net_str = f"{net*1024:.0f}KB/s"
        else:
            net_str = f"{net:.1f}MB/s"
        net_pct = min(100, net * 10)  # 10 MB/s = %100
        self._bar_net.set_value(net_pct, net_str)

        # GPU
        gpu = snap["gpu"]
        if gpu >= 0:
            self._bar_gpu.set_value(gpu, f"{gpu:.0f}%")
        else:
            self._bar_gpu.set_value(0, "N/A")

        # TMP
        tmp = snap["tmp"]
        if tmp >= 0:
            tmp_pct = min(100, (tmp / 100) * 100)
            self._bar_tmp.set_value(tmp_pct, f"{tmp:.0f}°C")
        else:
            self._bar_tmp.set_value(0, "N/A")

        try:
            boot_t  = psutil.boot_time()
            elapsed = time.time() - boot_t
            h = int(elapsed // 3600)
            m = int((elapsed % 3600) // 60)
            self._uptime_lbl.setText(f"UP  {h:02d}:{m:02d}")
        except Exception:
            self._uptime_lbl.setText("UP  --:--")

        try:
            proc_count = len(psutil.pids())
            self._proc_lbl.setText(f"PROC  {proc_count}")
        except Exception:
            self._proc_lbl.setText("PROC  --")


    def _build_header(self) -> QWidget:
        """Build the top bar: the version, the setup (gear), controls and persona buttons, the
        assistant's name and subtitle, and the clock and date.
        """
        w = QWidget()
        w.setFixedHeight(54)
        w.setStyleSheet(f"background: {C.DARK}; border-bottom: 1px solid {C.BORDER_B};")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(16, 0, 16, 0)

        def _badge(txt, color=C.TEXT_MED):
            l = QLabel(txt)
            l.setFont(QFont("Courier New", 8))
            l.setStyleSheet(f"color: {color}; background: transparent;")
            return l

        lay.addWidget(_badge(APP_VERSION, C.PRI_DIM))
        lay.addSpacing(8)
        self._drawer_btn = QPushButton("⚙")
        self._drawer_btn.setFixedSize(26, 26)
        self._drawer_btn.setFont(QFont("Courier New", 11))
        self._drawer_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._drawer_btn.setToolTip("Settings & Controls")
        self._drawer_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 4px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI_DIM}; }}
            QPushButton:checked {{ color: {C.PRI}; border-color: {C.PRI}; background: {C.PRI_GHO}; }}
        """)
        self._drawer_btn.setCheckable(True)
        self._drawer_btn.setToolTip("Setup — things you set once")
        self._drawer_btn.clicked.connect(self._toggle_drawer)
        lay.addWidget(self._drawer_btn)

        # A SECOND drawer, and the split is by how often a thing is touched.
        #
        # One panel held twelve buttons: the ones you press once when you set
        # the assistant up sitting next to the ones you flick on and off every
        # day. Separating them by that — setup behind ⚙, everyday behind 🎛 —
        # is what makes each list short enough to read at a glance.
        self._ctrl_btn = QPushButton("🎛")
        self._ctrl_btn.setFixedSize(26, 26)
        self._ctrl_btn.setFont(QFont("Courier New", 11))
        self._ctrl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ctrl_btn.setToolTip("Controls — the everyday switches")
        self._ctrl_btn.setStyleSheet(self._drawer_btn.styleSheet())
        self._ctrl_btn.setCheckable(True)
        self._ctrl_btn.clicked.connect(self._toggle_controls)
        lay.addSpacing(4)
        lay.addWidget(self._ctrl_btn)

        self._persona_btn = QPushButton("◈")
        self._persona_btn.setFixedSize(26, 26)
        self._persona_btn.setFont(QFont("Courier New", 11))
        self._persona_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._persona_btn.setToolTip("Switch assistant persona and visual theme")
        self._persona_btn.setStyleSheet(self._drawer_btn.styleSheet())
        self._persona_btn.clicked.connect(self._open_persona_menu)
        lay.addSpacing(4)
        lay.addWidget(self._persona_btn)
        lay.addSpacing(4)
        self._update_btn = QPushButton("UPDATE ULTRON")
        self._update_btn.setFixedHeight(26)
        self._update_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        self._update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_btn.setToolTip(_UPDATE_TIP_DEFAULT)
        self._update_btn.setStyleSheet(self._drawer_btn.styleSheet())
        self._update_btn.clicked.connect(self._on_update_clicked)
        lay.addWidget(self._update_btn)
        lay.addStretch()

        mid = QVBoxLayout(); mid.setSpacing(1)
        _disp = self._assistant_name.upper()
        self._title_lbl = QLabel(_disp)
        self._title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title_lbl.setFont(QFont("Courier New", 17, QFont.Weight.Bold))
        self._title_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        mid.addWidget(self._title_lbl)
        _persona_id = getattr(self, "_persona_id", "ultron")
        _persona = personas_mod.get_persona(_persona_id)
        _sub_text = _persona.audience_label
        self._sub_lbl = QLabel(_sub_text)
        self._sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._sub_lbl.setFont(QFont("Courier New", 8))
        self._sub_lbl.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent;")
        mid.addWidget(self._sub_lbl)
        lay.addLayout(mid)
        lay.addStretch()

        right_col = QVBoxLayout(); right_col.setSpacing(2)
        self._clock_lbl = QLabel("00:00:00")
        self._clock_lbl.setFont(QFont("Courier New", 14, QFont.Weight.Bold))
        self._clock_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        self._clock_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(self._clock_lbl)
        self._date_lbl = QLabel("")
        self._date_lbl.setFont(QFont("Courier New", 8))
        self._date_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._date_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(self._date_lbl)
        lay.addLayout(right_col)
        return w

    def _open_persona_menu(self):
        """Show one-action persona/theme combinations; both choices stay independent."""
        menu = QMenu(self)
        _current_persona_id = getattr(self, "_persona_id", "ultron")
        quick = (
            ("Ultron — Normal · Classic Cyan", "ultron", "classic_cyan"),
            ("Nova — Teenager · Holographic", "teenager", "holographic"),
            ("Cipher — Hacker · Classic Cyan", "hacker", "classic_cyan"),
            ("Cipher — Hacker · Rose Glow", "hacker", "girly_rose"),
            ("Vanta — Villain · Crimson Shadow", "villain", "villain_red"),
            ("Luna — Girly · Rose Glow", "girly", "girly_rose"),
        )
        for label, persona_id, theme_id in quick:
            action = menu.addAction(label)
            action.triggered.connect(
                lambda _checked=False, p=persona_id, t=theme_id:
                    self._select_persona_theme(p, t)
            )
        menu.addSeparator()
        all_combos = menu.addMenu("All persona and theme combinations")
        for persona_id, persona in personas_mod.PERSONAS.items():
            sub = all_combos.addMenu(f"{persona.name} — {persona.audience_label}")
            for theme_id, theme in themes_mod.THEMES.items():
                action = sub.addAction(theme["label"])
                action.triggered.connect(
                    lambda _checked=False, p=persona_id, t=theme_id:
                        self._select_persona_theme(p, t)
                )
        theme_only = menu.addMenu("Keep current persona, change theme")
        for theme_id, theme in themes_mod.THEMES.items():
            action = theme_only.addAction(theme["label"])
            action.triggered.connect(
                lambda _checked=False, p=_current_persona_id, t=theme_id:
                    self._select_persona_theme(p, t)
            )
        current_config = _read_full_config()
        current_theme = str(current_config.get("ui_theme") or "classic_cyan")
        if current_theme == "custom" and current_config.get("ui_color"):
            custom_action = theme_only.addAction("Custom current color")
            custom_action.triggered.connect(
                lambda _checked=False, p=_current_persona_id:
                    self._select_persona_theme(p, "custom")
            )
        persona_only = menu.addMenu("Keep current theme, change persona")
        if not themes_mod.theme(current_theme) and current_theme != "custom":
            current_theme = "classic_cyan"
        for persona_id, persona in personas_mod.PERSONAS.items():
            action = persona_only.addAction(f"{persona.name} — {persona.audience_label}")
            action.triggered.connect(
                lambda _checked=False, p=persona_id, t=current_theme:
                    self._select_persona_theme(p, t)
            )
        menu.exec(self._persona_btn.mapToGlobal(self._persona_btn.rect().bottomLeft()))

    def _select_persona_theme(self, persona_id: str, theme_id: str) -> None:
        """Apply the selected identity and look without changing tools or context."""
        persona = personas_mod.get_persona(persona_id)
        data = _read_full_config()
        theme = themes_mod.theme(theme_id)
        if theme is None and theme_id == "custom":
            accent = str(data.get("ui_color") or "").strip().lower()
            if len(accent) != 7 or not accent.startswith("#"):
                return
            try:
                int(accent[1:], 16)
            except ValueError:
                return
            theme = {"label": "Custom", "accent": accent}
        if theme is None:
            return

        try:
            from memory.config_manager import get_voice, AVAILABLE_VOICES
            current_voice = get_voice()
        except Exception:
            current_voice = "Charon"
            AVAILABLE_VOICES = ("Charon", "Puck", "Kore", "Fenrir", "Aoede")

        voice_map = data.get("persona_voices")
        if not isinstance(voice_map, dict):
            voice_map = {}
        # Remember the outgoing persona's voice so a later return restores it.
        _current_persona_id = getattr(self, "_persona_id", "ultron")
        voice_map[_current_persona_id] = current_voice
        if persona.id == _current_persona_id:
            target_voice = current_voice
        else:
            candidate = voice_map.get(persona.id, persona.voice)
            target_voice = candidate if candidate in AVAILABLE_VOICES else persona.voice

        persona_changed = persona.id != _current_persona_id
        old_palette = current_palette()
        if themes_mod.theme(theme_id):
            apply_ui_theme(theme_id)
        else:
            apply_ui_accent(theme["accent"])
        retheme_all_widgets(old_palette, current_palette())
        self._persona_id = persona.id
        self._assistant_name = persona.name
        display = self._assistant_name.upper()
        self.setWindowTitle(f"{display} — {APP_VERSION}")
        self._title_lbl.setText(display)
        self._sub_lbl.setText(persona.audience_label)
        self._log._ai_name_lc = self._assistant_name.lower()
        self.hud._assistant_name = display
        if self.hud._avatar is not None:
            self.hud._avatar.set_persona(persona.id)

        voice_changed = target_voice != current_voice
        voice_map[persona.id] = target_voice
        try:
            # Through the settings module, not API_FILE.write_text: that wrote the whole file
            # from a snapshot taken at the top of this method (and from {} if the read had
            # failed), outside the lock, and said "Switched" whether or not it landed.
            from memory.config_manager import save_settings_strict
            chosen = {"persona_id": persona.id, "persona_voices": voice_map,
                      "ui_theme": theme_id, "ui_color": theme["accent"],
                      "voice_name": target_voice}
            if persona.id == "ultron":
                chosen["assistant_name"] = "Ultron"
            save_settings_strict(**chosen)
            self._log.append_log(
                f"SYS: Switched to {persona.name} — {persona.audience_label}; "
                f"theme {theme['label']}"
            )
            if voice_changed:
                self._log.append_log(f"SYS: Voice set — {target_voice}; carrying conversation context forward")
        except Exception as error:
            self._log.append_log(f"ERR: Could not save persona selection — {error}")
        if (voice_changed or persona_changed) and self.on_voice_change:
            self.on_voice_change()

    def _tick_clock(self):
        # The pulse the freeze watch reads (`JarvisUI.window_silence`): this runs only while the Qt thread does.
        self._pulse_at = time.monotonic()
        self._clock_lbl.setText(time.strftime("%H:%M:%S"))
        self._date_lbl.setText(time.strftime("%a %d %b %Y"))

    def _build_left_panel(self) -> QWidget:
        """Build the left column: the SYS MONITOR gauges (CPU, MEM, NET, GPU, TMP), the uptime, process
        count and operating system, and the status badges.
        """
        w = QWidget()
        w.setFixedWidth(_LEFT_W)
        w.setStyleSheet(f"background: {C.DARK}; border-right: 1px solid {C.BORDER};")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 10, 8, 10)
        lay.setSpacing(6)

        hdr = QLabel("◈ SYS MONITOR")
        hdr.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent; "
                          f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(hdr)
        lay.addSpacing(2)

        self._bar_cpu = MetricBar("CPU", C.PRI)
        self._bar_mem = MetricBar("MEM", C.ACC2)
        self._bar_net = MetricBar("NET", C.GREEN)
        self._bar_gpu = MetricBar("GPU", C.ACC)
        self._bar_tmp = MetricBar("TMP", "#ff6688")

        for bar in [self._bar_cpu, self._bar_mem, self._bar_net,
                    self._bar_gpu, self._bar_tmp]:
            lay.addWidget(bar)

        lay.addSpacing(4)

        info_panel = QWidget()
        info_panel.setStyleSheet(
            f"background: {C.PANEL2}; border: 1px solid {C.BORDER}; border-radius: 4px;"
        )
        ip_lay = QVBoxLayout(info_panel)
        ip_lay.setContentsMargins(6, 5, 6, 5)
        ip_lay.setSpacing(3)

        self._uptime_lbl = QLabel("UP  --:--")
        self._uptime_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._uptime_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent; border: none;")
        ip_lay.addWidget(self._uptime_lbl)

        self._proc_lbl = QLabel("PROC  --")
        self._proc_lbl.setFont(QFont("Courier New", 8))
        self._proc_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent; border: none;")
        ip_lay.addWidget(self._proc_lbl)

        os_name = {"Windows": "WIN", "Darwin": "macOS", "Linux": "LINUX"}.get(_OS, _OS.upper())
        os_lbl = QLabel(f"OS  {os_name}")
        os_lbl.setFont(QFont("Courier New", 8))
        os_lbl.setStyleSheet(f"color: {C.ACC2}; background: transparent; border: none;")
        ip_lay.addWidget(os_lbl)

        lay.addWidget(info_panel)
        lay.addSpacing(4)

        lay.addStretch()

        for txt, col in [
            ("AI CORE\nACTIVE",  C.GREEN),
            ("SEC\nCLEARED",     C.PRI),
            ("PROTOCOL\n" + APP_PROTOCOL,   C.TEXT_DIM),
        ]:
            lbl = QLabel(txt)
            lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet(
                f"color: {col}; background: {C.PANEL2};"
                f"border: 1px solid {C.BORDER_A}; border-radius: 3px; padding: 4px;"
            )
            lay.addWidget(lbl)

        return w
    def _build_right_panel(self) -> QWidget:
        """Build the right column: the activity log, the file drop zone, the command input, the
        INTERRUPT button and the microphone mute button.
        """
        w = QWidget()
        w.setFixedWidth(_RIGHT_W)
        w.setStyleSheet(f"background: {C.DARK}; border-left: 1px solid {C.BORDER};")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        def _sec(txt):
            l = QLabel(f"▸ {txt}")
            l.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
            l.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            return l

        lay.addWidget(_sec("ACTIVITY LOG"))
        self._log = LogWidget()
        lay.addWidget(self._log, stretch=1)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        lay.addWidget(_sec("FILE UPLOAD"))
        self._drop_zone = FileDropZone()
        self._drop_zone.file_selected.connect(self._on_file_selected)
        lay.addWidget(self._drop_zone)

        self._file_hint = QLabel("No file loaded — drop or click above to upload")
        self._file_hint.setFont(QFont("Courier New", 8))
        self._file_hint.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._file_hint.setWordWrap(True)
        lay.addWidget(self._file_hint)

        sep2 = QFrame(); sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep2)

        lay.addWidget(_sec("COMMAND INPUT"))
        lay.addLayout(self._build_input_row())

        self._interrupt_btn = QPushButton("✋  INTERRUPT  [ESC]")
        self._interrupt_btn.setFixedHeight(34)
        self._interrupt_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._interrupt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._interrupt_btn.setStyleSheet(f"""
            QPushButton {{
                background: #140008; color: {C.MUTED_C};
                border: 1px solid {C.MUTED_C}; border-radius: 3px;
            }}
            QPushButton:hover {{
                background: #200010; border: 1px solid #ff6688;
            }}
            QPushButton:pressed {{
                background: #300018;
            }}
        """)
        self._interrupt_btn.clicked.connect(self._do_interrupt)
        lay.addWidget(self._interrupt_btn)

        self._mute_btn = QPushButton("🎙  MICROPHONE ACTIVE")
        self._mute_btn.setFixedHeight(30)
        self._mute_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mute_btn.clicked.connect(self._toggle_mute)
        self._style_mute_btn()
        lay.addWidget(self._mute_btn)

        return w

    def _build_quick_drawer(self) -> QWidget:
        """Floating overlay panel shown when the ⚙ header button is toggled."""
        _BTN_STYLE_PRI = f"""
            QPushButton {{
                background: #00091a; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
                text-align: left; padding: 0 8px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
        """
        _BTN_STYLE_DIM = f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                text-align: left; padding: 0 8px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.BORDER_B}; }}
        """

        self._BTN_PRI, self._BTN_DIM = _BTN_STYLE_PRI, _BTN_STYLE_DIM
        w = QWidget(self.centralWidget())
        w.setObjectName("QuickDrawer")
        w.setStyleSheet(f"""
            QWidget#QuickDrawer {{
                background: {C.DARK};
                border: 1px solid {C.BORDER_B};
                border-top: none;
                border-radius: 0 0 6px 6px;
            }}
        """)
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(5)

        hdr = QLabel("◈ SETUP")
        hdr.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent; "
                          f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(hdr)

        sc_btn = QPushButton("⊞  CREATE DESKTOP SHORTCUT")
        sc_btn.setFixedHeight(26)
        sc_btn.setFont(QFont("Courier New", 8))
        sc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        sc_btn.setStyleSheet(_BTN_STYLE_DIM)
        sc_btn.clicked.connect(self._create_desktop_shortcut)
        lay.addWidget(sc_btn)

        self._autostart_btn = QPushButton("◉  AUTO-START: OFF")
        self._autostart_btn.setFixedHeight(26)
        self._autostart_btn.setFont(QFont("Courier New", 8))
        self._autostart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._autostart_btn.clicked.connect(self._toggle_autostart)
        lay.addWidget(self._autostart_btn)

        cust_btn = QPushButton("⚙  CUSTOMISE ASSISTANT")
        cust_btn.setFixedHeight(26)
        cust_btn.setFont(QFont("Courier New", 8))
        cust_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cust_btn.setStyleSheet(_BTN_STYLE_DIM)
        cust_btn.clicked.connect(self._open_customize)
        lay.addWidget(cust_btn)

        audio_btn = QPushButton("🎧  AUDIO DEVICES")
        audio_btn.setFixedHeight(26)
        audio_btn.setFont(QFont("Courier New", 8))
        audio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        audio_btn.setStyleSheet(_BTN_STYLE_DIM)
        audio_btn.clicked.connect(self._open_audio_devices)
        lay.addWidget(audio_btn)

        mem_btn = QPushButton("🧠  MEMORY")
        mem_btn.setFixedHeight(26)
        mem_btn.setFont(QFont("Courier New", 8))
        mem_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        mem_btn.setStyleSheet(_BTN_STYLE_DIM)
        mem_btn.clicked.connect(self._open_memory_panel)
        lay.addWidget(mem_btn)

        plugin_btn = QPushButton("🧩  PLUGINS")
        plugin_btn.setFixedHeight(26)
        plugin_btn.setFont(QFont("Courier New", 8))
        plugin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        plugin_btn.setStyleSheet(_BTN_STYLE_DIM)
        plugin_btn.clicked.connect(self._open_plugin_manager)
        lay.addWidget(plugin_btn)

        tools_btn = QPushButton("🛠  TOOLS")
        tools_btn.setFixedHeight(26)
        tools_btn.setFont(QFont("Courier New", 8))
        tools_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        tools_btn.setStyleSheet(_BTN_STYLE_DIM)
        tools_btn.clicked.connect(self._open_tools_panel)
        lay.addWidget(tools_btn)

        settings_btn = QPushButton("⚙  PLUGIN SETTINGS")
        settings_btn.setFixedHeight(26)
        settings_btn.setFont(QFont("Courier New", 8))
        settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        settings_btn.setStyleSheet(_BTN_STYLE_DIM)
        settings_btn.clicked.connect(self._open_plugin_settings)
        lay.addWidget(settings_btn)

        # The button is built here with the rest of the drawer; the panel behind
        # it — and the whole providers package — is imported on the click. The
        # drawer used to stutter for a measured 2.104 seconds because a state
        # check imported openwakeword while it was being built, and adding a
        # second thing that does that would undo the fix rather than repeat it.
        prov_btn = QPushButton("🔌  ENGINE && PROVIDERS")
        prov_btn.setFixedHeight(26)
        prov_btn.setFont(QFont("Courier New", 8))
        prov_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        prov_btn.setStyleSheet(_BTN_STYLE_DIM)
        prov_btn.clicked.connect(self._open_providers)
        lay.addWidget(prov_btn)

        w.adjustSize()
        return w

    def _build_controls_drawer(self) -> QWidget:
        """The switches that get flicked every day, in their own panel."""
        w = QWidget(self.centralWidget())
        w.setObjectName("QuickDrawer")
        w.setStyleSheet(self._quick_drawer.styleSheet())
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(5)

        hdr = QLabel("◈ CONTROLS")
        hdr.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent; "
                          f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(hdr)

        def _row(button, style=None, height=26):
            button.setFixedHeight(height)
            button.setFont(QFont("Courier New", 8))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if style:
                button.setStyleSheet(style)
            lay.addWidget(button)
            return button

        self._custom_workspace_btn = _row(QPushButton("CUSTOM: SELECT WORKSPACE"), self._BTN_DIM)
        self._custom_workspace_btn.clicked.connect(self._custom_select_workspace)
        self._custom_skills_btn = _row(QPushButton("CUSTOM: WORKSPACE SKILLS"), self._BTN_DIM)
        self._custom_skills_btn.clicked.connect(lambda: self._custom_operation("list_skills"))
        self._custom_status_btn = _row(QPushButton("CUSTOM: STATUS / EVIDENCE"), self._BTN_DIM)
        self._custom_status_btn.clicked.connect(lambda: self._custom_operation("status"))
        self._custom_insights_btn = _row(QPushButton("CUSTOM: INSIGHTS / NEXT STEPS"), self._BTN_DIM)
        self._custom_insights_btn.clicked.connect(self._custom_insight_menu)
        self._custom_stop_btn = _row(QPushButton("CUSTOM: STOP TASK"), self._BTN_DIM)
        self._custom_stop_btn.clicked.connect(lambda: self._custom_operation("stop"))

        fs_btn = _row(QPushButton("⛶  FULLSCREEN  [F11]"), self._BTN_DIM)
        fs_btn.clicked.connect(self._toggle_fullscreen)

        self._brief_btn = _row(QPushButton())
        self._brief_btn.clicked.connect(self._toggle_brief)

        self._watch_btn = _row(QPushButton())
        self._watch_btn.clicked.connect(self._toggle_watch)

        self._wake_btn = _row(QPushButton())
        self._wake_btn.clicked.connect(self._toggle_wake_word)
        self._wake_sleep_btn = _row(QPushButton())
        self._wake_sleep_btn.clicked.connect(self._tap_wake_manual)
        # Neutral until the real state lands from the background warm-up.
        self._wake_btn.setText("🎙  WAKE WORD")
        self._wake_btn.setStyleSheet(self._BTN_DIM)
        self._wake_sleep_btn.hide()

        self._ptt_btn = _row(QPushButton())
        self._ptt_btn.clicked.connect(self._toggle_ptt)
        self._refresh_talk_btns()

        self._hud_btn = _row(QPushButton())
        self._hud_btn.clicked.connect(self._toggle_hud_style)
        self._refresh_hud_btn()

        w.adjustSize()
        return w

    def _custom_insight_menu(self):
        """Pop up the menu of insight actions (view, review, dismiss or forget saved preferences) and
        run the chosen one through `_custom_operation`. Menu work stays on the Qt thread.
        """
        # All menu/widget work stays on the Qt main thread; actual work uses
        # the existing worker/signals bridge and real confirmation banner.
        menu = QMenu(self)
        choices = {
            menu.addAction("View insights and next-step checklists"): "insights",
            menu.addAction("Review next preference for saving"): "review_insight",
            menu.addAction("Dismiss next proposed preference"): "reject_insight",
            menu.addAction("Forget approved insight preferences"): "forget_insights",
        }
        selected = menu.exec(QCursor.pos())
        if selected in choices:
            self._custom_operation(choices[selected])

    def _custom_select_workspace(self):
        # Native file picker runs only on the Qt thread. Selection alone does
        # not authorize writes: the service separately asks for human approval.
        folder = QFileDialog.getExistingDirectory(self, "Select custom JARVIS workspace")
        if folder:
            self._custom_operation("set_workspace", {"path": folder})

    def _custom_operation(self, operation, payload=None):
        """Run one Custom JARVIS plugin operation on a worker thread and show its result in the content
        panel and the log.

        The worker is given a stand-in player whose methods only emit signals, because workers may
        never touch widgets. A result whose state is "started" means the real result arrives
        separately.
        """
        from types import SimpleNamespace
        # Workers may only emit signals, never touch widgets.
        player = SimpleNamespace(
            show_content=lambda title, text: self._content_sig.emit(title, text),
            write_log=lambda text: self._log_sig.emit(text),
        )
        def worker():
            try:
                from plugins.custom_jarvis import run
                result = run({"operation": operation, "payload_json": json.dumps(payload or {})}, player=player)
                try:
                    started = json.loads(result).get("state") == "started"
                except (ValueError, AttributeError):
                    started = False
                if started:
                    self._log_sig.emit("Custom task started; waiting for its separate result.")
                else:
                    self._content_sig.emit("Custom JARVIS", result)
            except Exception as exc:
                self._content_sig.emit("Custom JARVIS stopped", str(exc))
        threading.Thread(target=worker, name="custom-controls", daemon=True).start()

    def _warm_wake_state(self) -> None:
        """Work out the wake-word state off the UI thread, once.

        It used to be resolved when the drawer opened, and that made opening the
        drawer take two seconds the first time — measured at 2.10s, all of it
        `import openwakeword` dragging in onnxruntime behind it. The button
        count had nothing to do with it; the Qt thread was simply waiting on an
        import. Afterwards the same check costs about a millisecond, so it only
        ever needed to happen somewhere other than in front of the user.
        """
        def work():
            try:
                self._wake_state()
            except Exception:
                pass
            try:
                self._wake_btns_sig.emit()
            except Exception as error:      # the window may be gone: closed during start-up
                failures.note("ui.wake_state_warm", error)
        threading.Thread(target=work, daemon=True, name="wake-state-warm").start()

    def _toggle_drawer(self, checked: bool):
        """Open the setup drawer (the gear button) under its button, closing the controls drawer first,
        or hide it.
        """
        if checked:
            self._close_controls()
            self._position_quick_drawer()
            self._quick_drawer.show()
            self._quick_drawer.raise_()
        else:
            self._quick_drawer.hide()

    def _toggle_controls(self, checked: bool):
        """Open the controls drawer, closing the setup panel first and refreshing the wake-word
        buttons, or hide it.
        """
        if checked:
            self._close_setup()
            self._refresh_wake_btns()   # cheap now: the state was warmed at boot
            self._position_ctrl_drawer()
            self._ctrl_drawer.show()
            self._ctrl_drawer.raise_()
        else:
            self._ctrl_drawer.hide()

    def _close_setup(self):
        if hasattr(self, "_quick_drawer"):
            self._quick_drawer.hide()
        if hasattr(self, "_drawer_btn"):
            self._drawer_btn.setChecked(False)

    def _close_controls(self):
        if hasattr(self, "_ctrl_drawer"):
            self._ctrl_drawer.hide()
        if hasattr(self, "_ctrl_btn"):
            self._ctrl_btn.setChecked(False)

    def _place_drawer(self, drawer, left: int):
        _W = 220
        drawer.setFixedWidth(_W)
        drawer.adjustSize()
        drawer.setGeometry(left, 54, _W, drawer.sizeHint().height())

    def _position_quick_drawer(self):
        if hasattr(self, "_quick_drawer"):
            self._place_drawer(self._quick_drawer, 12)

    def _position_ctrl_drawer(self):
        """Put the controls drawer under its own header button, at least 12 pixels from the left edge.
        """
        # Under its own header button rather than under the other one's.
        if hasattr(self, "_ctrl_drawer"):
            left = 12
            try:
                left = max(12, self._ctrl_btn.mapTo(self.centralWidget(),
                                                    QPoint(0, 0)).x() - 8)
            except Exception:
                pass
            self._place_drawer(self._ctrl_drawer, left)

    def _build_input_row(self) -> QHBoxLayout:
        """Build the row for typing: a box for a command or question (Enter sends it) and a send
        button.
        """
        row = QHBoxLayout(); row.setSpacing(5)
        self._input = QLineEdit()
        self._input.setPlaceholderText("Type a command or question…")
        self._input.setFont(QFont("Courier New", 9))
        self._input.setFixedHeight(30)
        self._input.setStyleSheet(f"""
            QLineEdit {{
                background: #000d14; color: {C.WHITE};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 7px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """)
        self._input.returnPressed.connect(self._send)
        row.addWidget(self._input)

        send = QPushButton("▸")
        send.setFixedSize(30, 30)
        send.setFont(QFont("Courier New", 11, QFont.Weight.Bold))
        send.setCursor(Qt.CursorShape.PointingHandCursor)
        send.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        send.clicked.connect(self._send)
        row.addWidget(send)
        return row

    def _build_content_panel(self) -> QWidget:
        """
        Collapsible panel below the HUD — shows search results, news, briefings.
        Hidden by default; appears when show_content() is called.
        """
        w = QWidget()
        w.setObjectName("ContentPanel")
        w.setStyleSheet(f"""
            QWidget#ContentPanel {{
                background: {C.PANEL};
                border-top: 1px solid {C.BORDER_B};
            }}
        """)
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 7, 12, 8)
        lay.setSpacing(5)

        # ── header row ───────────────────────────────────────────────────────
        hdr = QHBoxLayout(); hdr.setSpacing(6)

        dot = QLabel("◈")
        dot.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        dot.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(dot)

        self._content_title_lbl = QLabel("BRIEFING")
        self._content_title_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._content_title_lbl.setStyleSheet(
            f"color: {C.PRI}; background: transparent; letter-spacing: 1px;"
        )
        hdr.addWidget(self._content_title_lbl)
        hdr.addStretch()

        self._content_ts_lbl = QLabel("")
        self._content_ts_lbl.setFont(QFont("Courier New", 8))
        self._content_ts_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        hdr.addWidget(self._content_ts_lbl)

        dismiss = QPushButton("DISMISS  ✕")
        dismiss.setFont(QFont("Courier New", 8))
        dismiss.setFixedHeight(18)
        dismiss.setCursor(Qt.CursorShape.PointingHandCursor)
        dismiss.setStyleSheet(_ghost_btn_qss(C.TEXT_DIM, radius=2, extra=" padding: 0 5px;"))
        dismiss.clicked.connect(w.hide)
        hdr.addWidget(dismiss)
        lay.addLayout(hdr)

        # ── separator ─────────────────────────────────────────────────────────
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER};"); lay.addWidget(sep)

        # ── text display ──────────────────────────────────────────────────────
        self._content_display = QTextEdit()
        self._content_display.setReadOnly(True)
        self._content_display.setFont(QFont("Courier New", 8))
        self._content_display.setMinimumHeight(60)
        self._content_display.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._content_display.setStyleSheet(f"""
            QTextEdit {{
                background: {C.DARK};
                color: {C.TEXT};
                border: 1px solid {C.BORDER};
                border-radius: 3px;
                padding: 6px 8px;
                selection-background-color: {C.PRI_GHO};
            }}
            QScrollBar:vertical {{
                background: {C.BG}; width: 6px; border: none;
            }}
            QScrollBar::handle:vertical {{
                background: {C.BORDER_B}; border-radius: 3px; min-height: 16px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0; border: none;
            }}
        """)
        lay.addWidget(self._content_display)

        return w

    def _show_content(self, title: str, text: str):
        """Slot — runs on Qt main thread. Updates and shows the content panel."""
        import time as _time
        # The panel opens below the head, so the head looks down at it. It is a
        # tiny thing that answers "did that land?" before you read a word.
        self.hud.glance(0.0, -0.85, hold=1.3)
        self._content_title_lbl.setText(title.upper()[:48])
        self._content_ts_lbl.setText(_time.strftime("%H:%M:%S"))
        self._content_display.setPlainText(text)
        self._content_display.moveCursor(
            self._content_display.textCursor().MoveOperation.Start
        )
        first_show = not self._content_panel.isVisible()
        self._content_panel.show()
        if first_show:
            total = self._center_split.height()
            self._center_split.setSizes([max(total - 220, 120), 220])

    # ── the coding agent, live ───────────────────────────────────────────────
    # The panel under the head shows a folder job while it runs: what was asked,
    # the plan, every file with its state, and the steps as they happen. Drawn
    # from a snapshot the job publishes on every step, so this slot never reads
    # anything a worker thread is still changing.
    _JOB_STATES = {
        "waiting": ("TEXT_DIM", "○"), "writing": ("PRI", "✎"),
        "done": ("GREEN", "✓"), "fixing": ("ACC2", "↻"),
        "skipped": ("TEXT_DIM", "–"), "failed": ("RED", "✕"),
        "broken": ("RED", "!"),
    }
    _JOB_PHASES = ("reading", "planning", "writing", "checking")

    def _show_code_job(self, job: dict):
        """Slot — Qt main thread. Draws the coding agent's progress."""
        import time as _time
        if not job:
            return
        e = self._esc
        col = lambda name: getattr(C, name, C.TEXT)
        status = job.get("status", "")
        finished = job.get("finished")
        took = (finished or _time.time()) - job.get("started", _time.time())

        # Phase strip: where in the job it is, readable at a glance.
        strip = []
        phases = list(job.get("phases") or self._JOB_PHASES)
        here = phases.index(status) if status in phases else (
            len(phases) if finished else -1)
        for i, ph in enumerate(phases):
            c = C.GREEN if i < here else (C.PRI if i == here else C.TEXT_DIM)
            mark = "●" if i <= here else "○"
            strip.append(f'<span style="color:{c};">{mark} {ph.upper()}</span>')
        if finished:
            fin = C.GREEN if status == "done" else (C.RED if status == "failed" else C.ACC2)
            strip.append(f'<span style="color:{fin};"><b>● {e(status.upper())}</b></span>')

        parts = [f'<div style="color:{C.TEXT}; font-family:Courier New;">',
                 f'<div style="color:{C.TEXT_DIM};">{"  ".join(strip)}'
                 f'&nbsp;&nbsp;·&nbsp;&nbsp;{took:.0f}s</div>',
                 f'<div style="margin-top:6px;"><span style="color:{C.TEXT_DIM};">'
                 f'REQUEST&nbsp;</span>{e(job.get("request", ""))}</div>']
        if job.get("summary"):
            parts.append(
                f'<div style="color:{C.WHITE}; border-left:2px solid {C.PRI};'
                f' padding-left:8px; margin:8px 0;">{e(job["summary"])}</div>')
        files = job.get("files") or {}
        if files:
            parts.append(f'<div style="color:{C.TEXT_DIM}; margin-top:4px;">FILES</div>')
            for path, f in files.items():
                cname, mark = self._JOB_STATES.get(f.get("state", ""), ("TEXT_DIM", "·"))
                verb = "new " if f.get("action") == "create" else ""
                parts.append(
                    f'<div><span style="color:{col(cname)};">{mark}</span>&nbsp;'
                    f'<span style="color:{C.WHITE};">{e(path)}</span>&nbsp;'
                    f'<span style="color:{C.TEXT_DIM};">{verb}{e(f.get("what", ""))[:110]}'
                    f'</span></div>')
        # Newest first, so the latest step sits under the plan and the whole
        # state of the job is visible without scrolling in a 220-pixel panel.
        steps = job.get("steps") or []
        if steps:
            parts.append(f'<div style="color:{C.TEXT_DIM}; margin-top:8px;">'
                         f'STEPS — newest first</div>')
            for t, msg in reversed(steps[-14:]):
                parts.append(f'<div><span style="color:{C.TEXT_DIM};">{float(t):6.1f}s'
                             f'</span>&nbsp;{e(msg)}</div>')
        parts.append("</div>")

        title = f"CODE AGENT — {job.get('folder', '')} · {job.get('model', '')}"
        first = self._content_title_lbl.text() != title.upper()[:48]
        self._content_title_lbl.setText(title.upper()[:48])
        self._content_ts_lbl.setText(_time.strftime("%H:%M:%S"))
        bar = self._content_display.verticalScrollBar()
        keep = 0 if first else bar.value()
        self._content_display.setHtml("".join(parts))
        # setHtml jumps to the top; put the reader back where they were.
        bar.setValue(keep)
        if not self._content_panel.isVisible():
            self.hud.glance(0.0, -0.85, hold=1.3)
            self._content_panel.show()
            total = self._center_split.height()
            self._center_split.setSizes([max(total - 260, 120), 260])

    # ── document review ──────────────────────────────────────────────────────
    # Rendered as rich text into the content panel that already exists, rather
    # than into a panel of its own. A review is read, not clicked, so QTextEdit
    # gives scrolling, selection and copy for nothing, and the HUD gains no
    # widget it has to lay out. Severity decides colour and order here because
    # that is presentation; the plugin supplies no styling and knows no palette,
    # which is also what lets a re-theme repaint a review correctly.

    # Severity is marked by a symbol and a colour, not by a word. The findings
    # themselves are in the user's language, and "[SERIOUS]" sitting inside a
    # Turkish sentence is the kind of seam this project tries not to have —
    # while translating the tag would mean a table per language, which is worse.
    # A shape carries it in every language, and shape plus colour still reads
    # for someone who cannot separate red from amber. What the marks mean
    # arrives the way everything else does: JARVIS says it out loud.
    _REVIEW_MARKS = {"serious": ("RED", "▲"), "caution": ("ACC2", "●"), "note": ("PRI_DIM", "·")}

    @staticmethod
    def _esc(s) -> str:
        return (str(s or "").replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace("\n", "<br>"))

    def _show_review(self, title: str, summary: str, findings, unclear):
        """Slot — Qt main thread. Lays a document review into the content panel."""
        e = self._esc
        parts = [f'<div style="color:{C.TEXT}; font-family:Courier New;">']

        if summary:
            parts.append(
                f'<div style="color:{C.WHITE}; border-left:2px solid {C.PRI};'
                f' padding-left:8px; margin-bottom:10px;">{e(summary)}</div>')

        for f in (findings or []):
            key, mark = self._REVIEW_MARKS.get(f.get("severity"), ("PRI_DIM", "·"))
            colour = getattr(C, key)
            parts.append(f'<div style="margin-bottom:11px;">')
            parts.append(
                f'<span style="color:{colour}; font-weight:bold;">{mark}</span> '
                f'<span style="color:{C.WHITE}; font-weight:bold;">'
                f'{e(f.get("heading"))}</span>')
            if f.get("detail"):
                parts.append(f'<div style="margin-left:12px;">{e(f["detail"])}</div>')
            if f.get("quote"):
                # The document's own wording, visually separated from the
                # explanation so the two are never mistaken for each other.
                parts.append(
                    f'<div style="margin-left:12px; color:{C.TEXT_DIM};'
                    f' border-left:1px solid {C.BORDER}; padding-left:7px;">'
                    f'&ldquo;{e(f["quote"])}&rdquo;</div>')
            if f.get("suggestion"):
                parts.append(
                    f'<div style="margin-left:12px; color:{C.PRI};">'
                    f'&rarr; {e(f["suggestion"])}</div>')
            parts.append('</div>')

        if unclear:
            parts.append(
                f'<div style="margin-top:6px; border-top:1px solid {C.BORDER};'
                f' padding-top:7px; color:{C.TEXT_MED};">'
                'The document does not settle:</div>')
            for u in unclear:
                parts.append(
                    f'<div style="margin-left:12px; color:{C.TEXT_MED};">'
                    f'&middot; {e(u)}</div>')
        parts.append('</div>')

        import time as _time
        self.hud.glance(0.0, -0.85, hold=1.3)
        # Left as written, not upper-cased. The other content-panel titles are
        # the app's own English labels, but this one is the document's name in
        # the user's language, and str.upper() applies English casing rules to
        # it: Turkish "Sözleşmesi" comes back "SÖZLEŞMESI", having lost the
        # dotted capital İ. Python has no locale-aware upper to reach for, and
        # imposing one language's rules on all of them is the bug, not the fix.
        self._content_title_lbl.setText((title or "Document")[:48])
        self._content_ts_lbl.setText(_time.strftime("%H:%M:%S"))
        self._content_display.setHtml("".join(parts))
        self._content_display.moveCursor(
            self._content_display.textCursor().MoveOperation.Start)
        first_show = not self._content_panel.isVisible()
        self._content_panel.show()
        if first_show:
            total = self._center_split.height()
            self._center_split.setSizes([max(total - 260, 120), 260, 0])

    # ── quiz panel ───────────────────────────────────────────────────────────
    # An interactive twin of the content panel. The plugin only ever hands over
    # questions; everything about asking, marking and reporting happens here,
    # and the finished result is pushed back into the conversation the same way
    # a dropped file is — as a message JARVIS reads and responds to. That keeps
    # the tool call short (it returns the moment the board is up) and leaves the
    # talking to the assistant, in the user's own language.

    def _quiz_btn(self, text: str, primary: bool = False) -> QPushButton:
        """Build a button for the quiz panel: plain, or highlighted when it is the main action."""
        b = QPushButton(text)
        b.setFont(QFont("Courier New", 8))
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setMinimumHeight(24)
        edge = C.BORDER_B if primary else C.BORDER
        col = C.PRI if primary else C.TEXT_MED
        b.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL2}; color: {col};
                border: 1px solid {edge}; border-radius: 2px;
                padding: 3px 9px; text-align: left;
            }}
            QPushButton:hover {{ color: {C.WHITE}; border-color: {C.PRI_DIM}; }}
            QPushButton:disabled {{ color: {C.TEXT_DIM}; border-color: {C.BORDER}; }}
        """)
        return b

    def _build_quiz_panel(self) -> QWidget:
        """Build the quiz panel, hidden until a quiz starts: a title, the question counter, the
        question, the answer area, a result note and a NEXT or FINISH button.
        """
        w = QWidget()
        w.setObjectName("QuizPanel")
        w.setStyleSheet(f"""
            QWidget#QuizPanel {{
                background: {C.PANEL};
                border-top: 1px solid {C.BORDER_B};
            }}
        """)
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 7, 12, 8)
        lay.setSpacing(6)

        hdr = QHBoxLayout(); hdr.setSpacing(6)
        dot = QLabel("◈")
        dot.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        dot.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(dot)

        self._quiz_title_lbl = QLabel("QUIZ")
        self._quiz_title_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._quiz_title_lbl.setStyleSheet(
            f"color: {C.PRI}; background: transparent; letter-spacing: 1px;")
        hdr.addWidget(self._quiz_title_lbl)
        hdr.addStretch()

        self._quiz_count_lbl = QLabel("")
        self._quiz_count_lbl.setFont(QFont("Courier New", 8))
        self._quiz_count_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        hdr.addWidget(self._quiz_count_lbl)

        quit_btn = QPushButton("DISMISS  ✕")
        quit_btn.setFont(QFont("Courier New", 8))
        quit_btn.setFixedHeight(18)
        quit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        quit_btn.setStyleSheet(_ghost_btn_qss(C.TEXT_DIM, radius=2, extra=" padding: 0 5px;"))
        quit_btn.clicked.connect(self._hide_quiz)
        hdr.addWidget(quit_btn)
        lay.addLayout(hdr)

        rule = QFrame(); rule.setFixedHeight(1)
        rule.setStyleSheet(f"background: {C.BORDER};")
        lay.addWidget(rule)

        self._quiz_q_lbl = QLabel("")
        self._quiz_q_lbl.setWordWrap(True)
        self._quiz_q_lbl.setFont(QFont("Courier New", 9))
        self._quiz_q_lbl.setStyleSheet(f"color: {C.WHITE}; background: transparent;")
        lay.addWidget(self._quiz_q_lbl)

        self._quiz_answers = QWidget()
        self._quiz_answers.setStyleSheet("background: transparent;")
        self._quiz_answers_lay = QVBoxLayout(self._quiz_answers)
        self._quiz_answers_lay.setContentsMargins(0, 2, 0, 0)
        self._quiz_answers_lay.setSpacing(4)
        lay.addWidget(self._quiz_answers)

        self._quiz_note_lbl = QLabel("")
        self._quiz_note_lbl.setWordWrap(True)
        self._quiz_note_lbl.setFont(QFont("Courier New", 8))
        self._quiz_note_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._quiz_note_lbl.hide()
        lay.addWidget(self._quiz_note_lbl)

        foot = QHBoxLayout()
        foot.addStretch()
        self._quiz_next_btn = self._quiz_btn("NEXT  →", primary=True)
        self._quiz_next_btn.setFixedWidth(110)
        self._quiz_next_btn.clicked.connect(self._quiz_next)
        self._quiz_next_btn.hide()
        foot.addWidget(self._quiz_next_btn)
        lay.addLayout(foot)

        self._quiz = None
        return w

    def _show_quiz(self, topic: str, questions, grader=None):
        """Slot — Qt main thread. Puts a fresh quiz on the board."""
        if not questions:
            return
        self._quiz = {
            "topic": topic or "",
            "questions": list(questions),
            "grader": grader,
            "i": 0,
            "results": [],
            "answered": False,
        }
        self._quiz_title_lbl.setText((topic or "quiz").upper()[:48])
        self.hud.glance(0.0, -0.85, hold=1.3)
        first_show = not self._quiz_panel.isVisible()
        self._quiz_panel.show()
        if first_show:
            total = self._center_split.height()
            self._center_split.setSizes([max(total - 250, 120), 0, 250])
        self._quiz_render()

    def _hide_quiz(self):
        self._quiz = None
        self._quiz_panel.hide()

    def _quiz_clear_answers(self):
        while self._quiz_answers_lay.count():
            item = self._quiz_answers_lay.takeAt(0)
            child = item.widget()
            if child is not None:
                child.setParent(None)
                child.deleteLater()

    def _quiz_render(self):
        """Show the current question: its counter and text, then one button per option for a
        multiple-choice question, or a text box with an ANSWER button for an open one. Hides the
        previous result.
        """
        q = self._quiz["questions"][self._quiz["i"]]
        n, total = self._quiz["i"] + 1, len(self._quiz["questions"])
        self._quiz_count_lbl.setText(f"{n} / {total}")
        self._quiz_q_lbl.setText(q.get("question", ""))
        self._quiz_note_lbl.hide()
        self._quiz_next_btn.hide()
        self._quiz["answered"] = False
        self._quiz_clear_answers()

        opts = q.get("options") or []
        if opts:
            for text in opts:
                b = self._quiz_btn("   " + text)
                b.clicked.connect(lambda _=False, t=text: self._quiz_submit(t))
                self._quiz_answers_lay.addWidget(b)
        else:
            row = QWidget(); row.setStyleSheet("background: transparent;")
            h = QHBoxLayout(row); h.setContentsMargins(0, 0, 0, 0); h.setSpacing(6)
            field = QLineEdit()
            field.setFont(QFont("Courier New", 9))
            field.setPlaceholderText("your answer")
            field.setStyleSheet(f"""
                QLineEdit {{
                    background: {C.PANEL2}; color: {C.WHITE};
                    border: 1px solid {C.BORDER}; border-radius: 2px; padding: 4px 7px;
                }}
                QLineEdit:focus {{ border-color: {C.PRI_DIM}; }}
            """)
            send = self._quiz_btn("ANSWER", primary=True)
            send.setFixedWidth(90)
            field.returnPressed.connect(lambda: self._quiz_submit(field.text()))
            send.clicked.connect(lambda: self._quiz_submit(field.text()))
            h.addWidget(field, stretch=1)
            h.addWidget(send)
            self._quiz_answers_lay.addWidget(row)
            field.setFocus()

    def _quiz_submit(self, given: str):
        """Record an answer, mark it and show the result.

        The quiz's grader, if there is one, gives True, False or None. Right and wrong are shown at
        once. An open answer or a near miss (None) is left for the assistant to judge, because
        marking it wrong here would be a guess. Disables the answer buttons and offers NEXT, or
        FINISH on the last question. Ignored when no quiz is running or the question was already
        answered.
        """
        if self._quiz is None or self._quiz["answered"]:
            return
        self._quiz["answered"] = True
        q = self._quiz["questions"][self._quiz["i"]]
        grader = self._quiz.get("grader")
        verdict = None
        if callable(grader):
            try:
                verdict = grader(q, given)
            except Exception:
                verdict = None
        self._quiz["results"].append({
            "question": q.get("question", ""),
            "type": q.get("type", ""),
            "given": str(given or "").strip(),
            "answer": q.get("answer", ""),
            "correct": verdict,
        })

        for i in range(self._quiz_answers_lay.count()):
            wdg = self._quiz_answers_lay.itemAt(i).widget()
            if wdg is not None:
                wdg.setEnabled(False)

        if verdict is True:
            mark, colour = "✓  correct", C.GREEN
        elif verdict is False:
            mark, colour = "✕  " + str(q.get("answer", "")), C.RED
        else:
            # Open answers and near-miss gap-fills are JARVIS's to judge. Saying
            # so is honest; marking it wrong here would be a guess.
            mark, colour = "…  noted — I'll go over this one with you", C.ACC2
        note = q.get("note") or ""
        self._quiz_note_lbl.setText(mark + (("\n" + note) if note else ""))
        self._quiz_note_lbl.setStyleSheet(f"color: {colour}; background: transparent;")
        self._quiz_note_lbl.show()

        last = self._quiz["i"] >= len(self._quiz["questions"]) - 1
        self._quiz_next_btn.setText("FINISH  →" if last else "NEXT  →")
        self._quiz_next_btn.show()
        self._quiz_next_btn.setFocus()

    def _quiz_next(self):
        """Go to the next question, or finish the quiz after the last one."""
        if self._quiz is None:
            return
        if self._quiz["i"] >= len(self._quiz["questions"]) - 1:
            self._quiz_finish()
        else:
            self._quiz["i"] += 1
            self._quiz_render()

    def _quiz_finish(self):
        """End the quiz: hide the panel, log the score and hand the results to the assistant as a
        message, the same way a dropped file arrives.

        It is a message and not a tool result because the tool call that started the quiz ended
        minutes ago. The message lists each question with the answer given, the answer expected and
        whether it was right, flags the ones that still need marking, and says how to report back
        and when a memory is worth keeping.
        """
        if self._quiz is None:
            return
        topic = self._quiz["topic"]
        results = self._quiz["results"]
        right = sum(1 for r in results if r["correct"] is True)
        unsure = sum(1 for r in results if r["correct"] is None)
        total = len(results)
        self._quiz_panel.hide()
        self._quiz = None

        self._log.append_log(f"QUIZ: {topic or 'quiz'} — {right}/{total} correct")

        # Hand it back to JARVIS as a message, not as a tool return: the tool
        # call ended minutes ago. This is the same channel a dropped file uses.
        lines = [f"[QUIZ_DONE] topic={topic or 'general'} | "
                 f"auto-marked {right}/{total} correct"
                 + (f", {unsure} still need your marking" if unsure else "")]
        for i, r in enumerate(results, 1):
            state = ("correct" if r["correct"] is True
                     else "wrong" if r["correct"] is False else "NEEDS MARKING")
            lines.append(
                f"{i}. [{r['type']}] {r['question']} | they answered: "
                f"{r['given'] or '(blank)'} | expected: {r['answer']} | {state}")
        lines.append(
            "Mark every question flagged NEEDS MARKING yourself — accept an answer "
            "that means the same thing. Then tell them how they did in their own "
            "language: the score, what they got wrong and why, in a couple of "
            "sentences. Offer another round only if it fits. "
            "Remember something only if it would still matter next week — that they "
            "are working through a subject, or keep missing the same thing. A score "
            "from one session is not worth a memory, and a memory per quiz would "
            "bury the things that are.")
        msg = "\n".join(lines)
        if self.on_text_command:
            threading.Thread(target=self.on_text_command, args=(msg,), daemon=True).start()

    def _build_footer(self) -> QWidget:
        """Build the thin bottom bar: the key hints ([F4] Mute, [F11] Fullscreen) and the credit line.
        """
        w = QWidget()
        w.setFixedHeight(22)
        w.setStyleSheet(f"background: {C.DARK}; border-top: 1px solid {C.BORDER};")
        lay = QHBoxLayout(w); lay.setContentsMargins(14, 0, 14, 0)

        def _fl(txt, color=C.TEXT_MED):
            l = QLabel(txt); l.setFont(QFont("Courier New", 8))
            l.setStyleSheet(f"color: {color}; background: transparent;")
            return l

        lay.addWidget(_fl("[F4] Mute  ·  [F11] Fullscreen"))
        lay.addStretch()
        lay.addWidget(_fl("By FatihMakes", C.PRI_DIM))
        return w

    def _on_file_selected(self, path: str):
        """React to a file or folder chosen in the drop zone: show it in the hint line, log it, and
        tell the assistant about it from a background thread.

        A folder is announced with `[FOLDER_UPLOADED]`, and the assistant is told to offer to
        improve it with the coding model (`dev_agent`, mode "improve"). A file is announced with
        `[FILE_UPLOADED]`, and the assistant asks what to do with it. Nothing is sent when no
        text-command handler is set.
        """
        self._current_file = path
        p    = Path(path)
        cat  = _file_category(p)
        icon, _ = _FILE_ICONS.get(cat, _FILE_ICONS["unknown"])
        if cat == "folder":
            n = self._drop_zone._folder_files
            self._file_hint.setText(
                f"{icon}  {p.name}  ·  {n} files  ·  Tell {self._assistant_name} "
                f"what to change in it")
            self._log.append_log(f"FOLDER: {p.name} ({n} files) loaded")
            if self.on_text_command:
                msg = (
                    f"[FOLDER_UPLOADED] path={path} | name={p.name} | files={n} | "
                    f"Briefly tell the user the project folder '{p.name}' is loaded "
                    f"and that you can improve, fix or extend it with the coding "
                    f"model — ask what they want changed. When they say, call "
                    f"dev_agent with mode='improve' and their request as the "
                    f"description."
                )
                threading.Thread(target=self.on_text_command, args=(msg,),
                                 daemon=True).start()
            return
        size = _fmt_size(p.stat().st_size)
        self._file_hint.setText(f"{icon}  {p.name}  ·  {size}  ·  Tell {self._assistant_name} what to do with it")
        self._log.append_log(f"FILE: {p.name} ({size}) loaded")
        if self.on_text_command:
            msg = (
                f"[FILE_UPLOADED] path={path} | name={p.name} | "
                f"type={p.suffix.lstrip('.')} | size={size} | "
                f"Briefly tell the user you can see the file '{p.name}' "
                f"({size}) has been uploaded and ask what they'd like to do with it."
            )
            threading.Thread(target=self.on_text_command, args=(msg,), daemon=True).start()

    # ── Auto-start ──────────────────────────────────────────────────────────────

    def _check_autostart(self) -> bool:
        """Returns True if auto-start is currently registered on this OS."""
        try:
            if _OS == "Windows":
                import winreg
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ)
                try:
                    winreg.QueryValueEx(key, "JARVIS_AI")
                    return True
                except FileNotFoundError:
                    return False
                finally:
                    winreg.CloseKey(key)
            elif _OS == "Darwin":
                return (Path.home() / "Library" / "LaunchAgents"
                        / "com.jarvis.assistant.plist").exists()
            else:
                return (Path.home() / ".config" / "autostart" / "jarvis.desktop").exists()
        except Exception:
            return False

    def _toggle_autostart(self):
        """Switch "start with the computer" on or off for this operating system, and say what happened
        in the log.

        Windows uses the current user's Run registry key (value `JARVIS_AI`, preferring
        `pythonw.exe` so no console opens), macOS a LaunchAgent plist, and Linux an autostart
        `.desktop` file. A failure is logged and changes nothing else.
        """
        currently_on = self._check_autostart()
        try:
            script = str(Path(__file__).resolve().parent / "main.py")
            if _OS == "Windows":
                import winreg
                reg = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_ALL_ACCESS)
                if currently_on:
                    winreg.DeleteValue(reg, "JARVIS_AI")
                else:
                    pythonw = Path(sys.executable).parent / "pythonw.exe"
                    exe = str(pythonw if pythonw.exists() else sys.executable)
                    winreg.SetValueEx(reg, "JARVIS_AI", 0, winreg.REG_SZ,
                                      f'"{exe}" "{script}"')
                winreg.CloseKey(reg)
            elif _OS == "Darwin":
                plist_dir = Path.home() / "Library" / "LaunchAgents"
                plist_dir.mkdir(parents=True, exist_ok=True)
                plist = plist_dir / "com.jarvis.assistant.plist"
                if currently_on:
                    plist.unlink(missing_ok=True)
                else:
                    plist.write_text(
                        '<?xml version="1.0" encoding="UTF-8"?>\n'
                        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                        '<plist version="1.0"><dict>\n'
                        '  <key>Label</key><string>com.jarvis.assistant</string>\n'
                        '  <key>ProgramArguments</key><array>\n'
                        f'    <string>{sys.executable}</string>\n'
                        f'    <string>{script}</string>\n'
                        '  </array>\n'
                        '  <key>RunAtLoad</key><true/>\n'
                        '</dict></plist>\n'
                    )
            else:
                desk_dir = Path.home() / ".config" / "autostart"
                desk_dir.mkdir(parents=True, exist_ok=True)
                desk = desk_dir / "jarvis.desktop"
                if currently_on:
                    desk.unlink(missing_ok=True)
                else:
                    desk.write_text(
                        "[Desktop Entry]\n"
                        f"Name={self._assistant_name}\n"
                        f"Exec={sys.executable} {script}\n"
                        "Type=Application\nTerminal=false\n"
                        "X-GNOME-Autostart-enabled=true\n"
                    )
            enabled = not currently_on
            self._update_autostart_btn(enabled)
            self._log.append_log(
                f"SYS: Auto-start {'enabled' if enabled else 'disabled'}.")
        except Exception as e:
            self._log.append_log(f"ERR: Auto-start failed — {e}")

    def _update_autostart_btn(self, enabled: bool):
        """Draw the auto-start button as ON (green) or OFF (dim)."""
        if not hasattr(self, '_autostart_btn'):
            return
        if enabled:
            self._autostart_btn.setText("◉  AUTO-START: ON")
            self._autostart_btn.setStyleSheet(_green_btn_qss())
        else:
            self._autostart_btn.setText("◉  AUTO-START: OFF")
            self._autostart_btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
            """)

    def _toggle_brief(self):
        from memory.config_manager import get_brief_enabled, save_brief_enabled
        new_val = not get_brief_enabled()
        save_brief_enabled(new_val)
        self._update_brief_btn(new_val)

    def _toggle_watch(self):
        """The freeze watch switch (`docs/FREEZE_WATCH.md`). It takes effect the next time Ultron starts, and the
        line says so; a save that fails leaves the switch where it was and says that too."""
        from core import native_core
        from memory.config_manager import get_native_watch_enabled, save_native_watch_enabled
        new_val = not get_native_watch_enabled()
        try:
            save_native_watch_enabled(new_val)
        except Exception as error:  # noqa: BLE001 — a setting that did not save must be said, not raised into Qt
            self._log_sig.emit(f"ERR: Could not save the freeze watch setting: {error}")
            return
        self._update_watch_btn(new_val)
        if not new_val:
            self._log_sig.emit("SYS: Freeze watch is off. It stops the next time Ultron starts.")
        elif native_core.binary_path() is None:
            self._log_sig.emit(f"SYS: Freeze watch is on, but {native_core.why_missing()}")
        else:
            self._log_sig.emit("SYS: Freeze watch is on. It starts the next time Ultron starts, and what it "
                               f"notes goes to logs/{native_core.log_path().name}.")

    # ── Wake word settings ───────────────────────────────────────────────────

    def _wake_state(self) -> dict:
        """Combined state for the two wake-word buttons. Readiness is a cheap,
        deterministic on-disk check now (see core.wake_word.is_ready), so there
        is nothing to cache — the button never flickers to a stale value."""
        if self.wake_get_state:
            try:
                s = self.wake_get_state()
                return {"ready": bool(s.get("ready")),
                        "enabled": bool(s.get("enabled")),
                        "awake": bool(s.get("awake"))}
            except Exception:
                pass
        # Before JarvisLive has wired its callback (drawer built at startup).
        ready, enabled = False, False
        try:
            from core.wake_word import is_ready
            from memory.config_manager import get_wake_word_enabled
            ready, enabled = is_ready(), get_wake_word_enabled()
        except Exception:
            pass
        return {"ready": ready, "enabled": enabled, "awake": True}

    def _refresh_wake_btns(self):
        """Draw the wake-word buttons from the current wake state.

        Not downloaded yet: a DOWNLOAD button and no sleep button. On: ON, plus a SLEEP NOW or WAKE
        NOW button depending on whether it is awake. Off: OFF.
        """
        if not hasattr(self, '_wake_btn'):
            return
        st = self._wake_state()
        self._wake_btn.setToolTip(
            "Say the wake word to talk hands-free. Not downloaded yet — "
            "clicking downloads the wake-word model (one-time)."
            if not st["ready"] else
            "Wake word on — say the wake word and ULTRON starts listening."
            if st["enabled"] else
            "Wake word off — click to turn hands-free listening on.")
        self._wake_sleep_btn.setToolTip(
            "Sleep or wake ULTRON right now, without saying the wake word.")
        _on = f"""
            QPushButton {{ background: #001a08; color: {C.GREEN};
                border: 1px solid {C.GREEN_D}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ background: #002010; }}"""
        _off = f"""
            QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}"""
        self._wake_btn.setEnabled(True)
        if not st["ready"]:
            self._wake_btn.setText("⬇  WAKE WORD: DOWNLOAD")
            self._wake_btn.setStyleSheet(_off)
            self._wake_sleep_btn.hide()
        elif st["enabled"]:
            self._wake_btn.setText("🎙  WAKE WORD: ON")
            self._wake_btn.setStyleSheet(_on)
            self._wake_sleep_btn.show()
            self._wake_sleep_btn.setText("😴  SLEEP NOW" if st["awake"] else "👂  WAKE NOW")
            self._wake_sleep_btn.setStyleSheet(_off)
        else:
            self._wake_btn.setText("🎙  WAKE WORD: OFF")
            self._wake_btn.setStyleSheet(_off)
            self._wake_sleep_btn.hide()

    def _refresh_talk_btns(self):
        """Repaint the push-to-talk row from the saved setting."""
        if not hasattr(self, "_ptt_btn"):
            return
        from core.hotkey import chord_label
        from memory.config_manager import get_push_to_talk_enabled
        _on = f"""
            QPushButton {{ background: #001a08; color: {C.GREEN};
                border: 1px solid {C.GREEN_D}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ background: #002010; }}"""
        _off = f"""
            QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}"""

        ptt = get_push_to_talk_enabled()
        self._ptt_btn.setText(f"🎚  PUSH-TO-TALK: {chord_label()}" if ptt
                              else "🎚  PUSH-TO-TALK: OFF")
        self._ptt_btn.setStyleSheet(_on if ptt else _off)
        self._ptt_btn.setToolTip(
            "Microphone stays closed until you hold the key — nothing is sent "
            "while you are not holding it." if ptt
            else "Hold a key to talk instead of streaming the mic continuously.")


    def _refresh_hud_btn(self):
        """Show the chosen HUD style (animated face or reactor core) on its button, with a tooltip that
        describes it and the other one.

        Both states are drawn as active, because this is a choice between two things and not a
        switch with a disabled side.
        """
        from memory.config_manager import get_hud_style
        face = get_hud_style() == "face"
        # Neither state is "off", so both read as active — this is a choice
        # between two things, not a switch with a disabled side.
        style = f"""
            QPushButton {{ background: {C.PANEL2}; color: {C.PRI};
                border: 1px solid {C.BORDER_A}; border-radius: 3px;
                text-align: left; padding: 0 8px; }}
            QPushButton:hover {{ color: {C.WHITE}; border: 1px solid {C.BORDER_B}; }}"""
        self._hud_btn.setText("🧑  HUD: ANIMATED FACE" if face
                              else "◉  HUD: REACTOR CORE")
        self._hud_btn.setStyleSheet(style)
        self._hud_btn.setToolTip(
            "An animated head that speaks your words and shows what JARVIS is "
            "doing. Tap to switch to the reactor core."
            if face else
            "A reactor core that turns with the state and moves with your voice. "
            "Tap to switch to the animated head.")

    def _toggle_hud_style(self):
        """Swap the centrepiece. Both objects stay in memory, so the change is
        instant and switching back costs nothing."""
        from memory.config_manager import get_hud_style, save_hud_style
        want = "core" if get_hud_style() == "face" else "face"
        save_hud_style(want)
        try:
            self.hud.hud_style = want
            self.hud.update()
        except Exception:
            pass
        self._refresh_hud_btn()
        self._log.append_log(
            "SYS: HUD switched to the animated face." if want == "face"
            else "SYS: HUD switched to the reactor core.")

    def _toggle_ptt(self):
        """Flip push-to-talk: save the new choice and tell the listener.

        If the listener fails, the failure is logged and push-to-talk is saved as off. The window's
        own shortcut is used only when the listener does not already cover the whole system (scope
        is not "global").
        """
        from memory.config_manager import (get_push_to_talk_enabled,
                                           save_push_to_talk_enabled)
        want = not get_push_to_talk_enabled()
        save_push_to_talk_enabled(want)
        scope = None
        if self.on_push_to_talk:
            try:
                scope = self.on_push_to_talk(want)
            except Exception as e:
                self._log.append_log(f"ERR: Push-to-talk failed — {e}")
                save_push_to_talk_enabled(False)
                want = False
        self._apply_ptt_shortcut(want and scope != "global")
        self._refresh_talk_btns()

    def _apply_ptt_shortcut(self, needed: bool):
        """Bind the chord inside the window when no global hook is available.

        On macOS and Linux there is no dependency-free way to read global key
        state, so the chord is at least live whenever this window has focus.
        Qt gives no key-release for a QShortcut, so a press latches the mic open
        and a short timer closes it; held down, auto-repeat keeps pushing that
        timer out, which behaves like holding a key.
        """
        from PyQt6.QtGui import QKeySequence, QShortcut
        from core.hotkey import qt_sequence

        if not needed:
            sc = getattr(self, "_ptt_sc", None)
            if sc is not None:
                sc.setEnabled(False)
                self._ptt_sc = None
            self._ptt_hold(False)
            return
        if getattr(self, "_ptt_sc", None) is not None:
            return

        self._ptt_release = QTimer(self)
        self._ptt_release.setSingleShot(True)
        self._ptt_release.setInterval(420)
        self._ptt_release.timeout.connect(lambda: self._ptt_hold(False))

        def _press():
            self._ptt_hold(True)
            self._ptt_release.start()

        self._ptt_sc = QShortcut(QKeySequence(qt_sequence()), self)
        self._ptt_sc.setAutoRepeat(True)
        self._ptt_sc.activated.connect(_press)

    def _ptt_hold(self, held: bool):
        """Report a windowed press/release to whoever owns the microphone."""
        cb = getattr(self, "ptt_hold", None)
        if cb:
            try:
                cb(bool(held))
            except Exception:
                pass

    def _toggle_wake_word(self):
        """Turn the wake word on or off.

        The first time, the wake-word package and model are downloaded on a worker thread, the
        button shows the download, and the word is switched on afterwards if that worked. The result
        comes back through `_wake_dl_sig`. Once downloaded, this only flips the setting through the
        `on_wake_toggle` callback.
        """
        st = self._wake_state()
        if not st["ready"]:
            # First time: download openwakeword + model in a worker thread.
            self._wake_btn.setText("⬇  DOWNLOADING… (one-time)")
            self._wake_btn.setEnabled(False)
            def _work():
                try:
                    from core.wake_word import install_and_download
                    ok, msg = install_and_download(
                        logger=lambda m: self._log_sig.emit(f"SYS: {m}"))
                except Exception as e:
                    ok, msg = False, str(e)
                if ok and self.on_wake_toggle:
                    try:
                        self.on_wake_toggle(True)   # auto-enable after a successful download
                    except Exception:
                        pass
                self._wake_dl_sig.emit(ok, msg)
            threading.Thread(target=_work, daemon=True).start()
            return
        # Already downloaded → just flip enabled/disabled through JarvisLive.
        if self.on_wake_toggle:
            try:
                self.on_wake_toggle(not st["enabled"])
            except Exception:
                pass
        self._refresh_wake_btns()

    def _on_wake_install_done(self, ok: bool, msg: str):
        self._log_sig.emit(f"SYS: {'Wake word ready.' if ok else 'Wake word setup failed: ' + msg}")
        self._refresh_wake_btns()

    def _tap_wake_manual(self):
        if self.on_wake_manual:
            try:
                self.on_wake_manual()
            except Exception:
                pass
        self._refresh_wake_btns()

    def _update_watch_btn(self, enabled: bool):
        """Draw the freeze watch switch: green when on, dim when off. It shows the saved choice, not whether the
        helper is running right now: the program may be missing, and `_toggle_watch` says so."""
        if hasattr(self, '_watch_btn'):
            _style_toggle_btn(self._watch_btn, "◈  FREEZE WATCH", enabled)
            self._watch_btn.setToolTip(
                "Freeze watch — notices if ULTRON freezes. Takes effect next launch.")

    def _update_brief_btn(self, enabled: bool):
        """Draw the morning-brief button as ON (green) or OFF (dim)."""
        if hasattr(self, '_brief_btn'):
            _style_toggle_btn(self._brief_btn, "☀  MORNING BRIEF", enabled)
            self._brief_btn.setToolTip("Turn the morning briefing on or off.")

    # ── Customization ────────────────────────────────────────────────────────────

    def _open_customize(self):
        """Open the Customize panel (names, colour, theme, voice) filled from the saved settings and
        centred in the window. A panel that is already open is hidden first.

        Colour changes preview live through `_preview_ui_color`, saving goes to
        `_apply_name_update`, and a requested restart goes to `_restart_app`.
        """
        cfg = _read_full_config()
        if self._customize_overlay:
            self._customize_overlay.hide()
        cw = self.centralWidget()
        ov = CustomizeOverlay(
            cfg.get("assistant_name", "Ultron") or "Ultron",
            cfg.get("user_name", ""),
            cfg.get("ui_color", "") or DEFAULT_UI_COLOR,
            cfg.get("voice_name", ""),
            theme_id=(cfg.get("ui_theme") or
                      ("custom" if cfg.get("ui_color") else "classic_cyan")),
            parent=cw,
        )
        ow, oh = CustomizeOverlay._OW, CustomizeOverlay._OH
        oh = min(oh, cw.height() - 16)
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.on_preview = self._preview_ui_color
        ov.saved.connect(self._apply_name_update)
        ov.restart_requested.connect(self._restart_app)
        ov.show()
        polish_button_tips(ov)
        self._customize_overlay = ov

    def _spawn_detached(self, argv, cwd, env):
        """Start `argv` as a detached child and keep the handle.

        A relaunched Ultron must outlive this process, so the child goes out
        detached (detached/new process group on Windows, own session
        elsewhere) with an explicit environment and working directory. This
        goes through stdlib subprocess, not QProcess: Qt's static
        startDetached has no environment slot in this PyQt6 build (the
        round-15 crash), and Popen's (argv, cwd=, env=) shape is the same on
        every platform. The handle is kept on self so the child's exit is
        never reported into a closing interpreter.
        """
        kwargs = {"env": env}
        if cwd:
            kwargs["cwd"] = str(cwd)
        if sys.platform == "win32":
            kwargs["creationflags"] = (
                subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(argv, **kwargs)
        self._relaunched_proc = proc
        return proc

    def _restart_app(self):
        """Relaunch so a new interface scale takes effect.

        Qt reads a global scale factor once, before QApplication exists, so the
        only honest way to apply the choice is to start the process again — and
        starting it for the user is better than telling them to close the window
        and double-click run.bat.
        """
        env = dict(os.environ)
        # The relaunch inherits this process's environment, and _apply_ui_scale
        # set QT_SCALE_FACTOR in it at start-up. Without removing it the child
        # sees the variable already set, decides it is "too late or the user's
        # choice", keeps the OLD scale — and the button restarts the app to no
        # effect at all. Measured, not assumed: this is the whole feature.
        env.pop("QT_SCALE_FACTOR", None)
        try:
            cwd = str(Path(sys.argv[0]).resolve().parent)
        except Exception as exc:
            print(f"restart working directory unavailable ({exc})")
            cwd = None
        try:
            self._spawn_detached([sys.executable, *sys.argv], cwd, env)
        except Exception as exc:  # noqa: BLE001 — reported in the log, window stays open
            self._log.append_log(f"ERR: Could not restart — {exc}. Close and reopen.")
            return
        self.close()

    # ── Updates (core/updater.py) ─────────────────────────────────────────
    # The worker thread only computes and emits signals (the house rule for
    # threads here); this window does the logging, the asking and the restart.

    def _refresh_update_btn(self, result=None) -> None:
        """Paint the header update button for the state we know: ready or not."""
        btn = getattr(self, "_update_btn", None)
        if btn is None:
            return
        ready = bool(result and result.get("status") in ("ready", "staged"))
        if not ready:
            try:
                from core.updater import read_state
                st = read_state(BASE_DIR)
                ready = bool(st.get("latest_seen_sha") and st.get("sha")
                             and st.get("latest_seen_sha") != st.get("sha"))
            except Exception:  # noqa: BLE001 — state is a hint, never fatal
                ready = False
        if ready:
            btn.setText("UPDATE READY")
            btn.setToolTip(_UPDATE_TIP_READY)
        else:
            btn.setText("UPDATE ULTRON")
            btn.setToolTip(_UPDATE_TIP_DEFAULT)

    def _start_update_worker(self, check_only: bool) -> None:
        thread = getattr(self, "_upd_thread", None)
        if thread is not None and thread.is_alive():
            self._log.append_log("SYS: Already checking for updates…")
            return
        btn = getattr(self, "_update_btn", None)
        if btn is not None:
            btn.setEnabled(False)
            btn.setText("CHECKING…")
        thread = threading.Thread(
            target=self._upd_worker, args=(bool(check_only),), daemon=True)
        self._upd_thread = thread
        thread.start()

    def _upd_worker(self, check_only: bool) -> None:
        """Worker thread: run core.updater, report back only through signals."""
        try:
            from core.updater import prepare
            result = prepare(
                BASE_DIR, download=not check_only,
                log=lambda msg: self._upd_progress_sig.emit(str(msg)))
        except Exception as exc:  # noqa: BLE001 — prepare promises never to raise; belt and braces
            result = {"status": "failed", "detail": str(exc)}
        if not isinstance(result, dict):
            result = {"status": "failed", "detail": "update check returned nothing"}
        result["check_only"] = bool(check_only)
        self._upd_done_sig.emit(result)

    def _maybe_auto_check_updates(self) -> None:
        """Quiet launch-time check, throttled inside core.updater (6 hours)."""
        # Headless runs (CI, proofs, tests) never check: an offline suite
        # must not discover the network, threads or files mid-test.
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        try:
            from core.updater import should_check
            if should_check(BASE_DIR):
                self._start_update_worker(check_only=True)
        except Exception:  # noqa: BLE001, S110, B110
            pass

    def _on_update_clicked(self) -> None:
        self._start_update_worker(check_only=False)

    def _on_upd_progress(self, msg: str) -> None:
        try:
            self._log.append_log(msg)
            if "ownload" in msg:
                btn = getattr(self, "_update_btn", None)
                if btn is not None:
                    btn.setText("DOWNLOADING…")
        except Exception:  # noqa: BLE001, S110, B110 — the window may already be gone (tests delete it)
            pass

    def _on_upd_done(self, result) -> None:
        result = result if isinstance(result, dict) else {}
        try:
            btn = getattr(self, "_update_btn", None)
            if btn is not None:
                btn.setEnabled(True)
            status = str(result.get("status") or "failed")
            if status == "failed":
                # A background check that found no network is not news; a manual
                # click that failed is, so say so only then.
                if not result.get("check_only"):
                    detail = str(result.get("detail") or "unknown error")
                    self._log.append_log(f"ERR: Update check failed — {detail}")
                self._refresh_update_btn()
                return
            if status == "current":
                when = str(result.get("date") or "just now")
                self._log.append_log(f"SYS: ULTRON is up to date (checked {when}).")
                self._refresh_update_btn()
                return
            if status == "newer":
                self._log.append_log(
                    "SYS: A newer ULTRON is on GitHub — press UPDATE ULTRON "
                    "(top-right) to download it beside this copy and restart into it.")
                self._refresh_update_btn(result)
                return
            # ready / staged: a finished copy is waiting beside this one.
            path = str(result.get("path") or "")
            self._log.append_log(f"SYS: Update downloaded to {path}")
            self._refresh_update_btn(result)
            ov = ConfirmBanner(
                "Update downloaded",
                f"New copy:\n{path}\n\nYour keys and settings (config) were "
                "copied over automatically. Restart into the new copy now?\n"
                "This copy stays untouched — delete the old folder whenever.",
                parent=self.centralWidget())
            ov.answered.connect(lambda ok, p=path: self._on_update_restart_choice(ok, p))
            self._centre_overlay(ov)
            self._update_overlay = ov
        except Exception:  # noqa: BLE001, S110, B110 — the window may already be gone (tests delete it)
            pass

    def _on_update_restart_choice(self, accepted: bool, path: str) -> None:
        ov = getattr(self, "_update_overlay", None)
        try:
            if ov is not None:
                ov.hide()
                ov.deleteLater()
                self._update_overlay = None
            if accepted and path:
                self._restart_into(path)
            elif path:
                self._log.append_log(
                    f"SYS: New copy is waiting at {path} — press UPDATE ULTRON "
                    "again or open that folder's run.ps1 when ready.")
        except Exception:  # noqa: BLE001, S110, B110 — the window may already be gone (tests delete it)
            pass

    def _restart_into(self, new_dir) -> None:
        """Restart into a freshly downloaded copy, mirroring `_restart_app`.

        Same interpreter, new folder: the environment this session already runs
        on carries the dependencies, so the new copy starts without waiting for
        its own first-run install. If a future update adds a package, the log
        line below says to run the new folder's run.ps1 once.

        The launch itself is delegated to the new copy's
        scripts/restart_handoff.py — a tiny detached program whose only job
        is starting the new copy and logging the outcome. That is the
        portable-app version of how installed apps restart: a separate
        updater process does the launching, so this window never has to exec
        its replacement itself, and a failed handoff leaves a log line in
        the new folder instead of silence.
        """
        new_dir = Path(str(new_dir))
        env = dict(os.environ)
        env.pop("QT_SCALE_FACTOR", None)   # same reason as _restart_app
        handoff = new_dir / "scripts" / "restart_handoff.py"
        if handoff.is_file():
            # -S: the handoff needs no site-packages, so skipping site
            # initialisation is free speed on every update restart. It
            # then waits for THIS process to actually exit (polling,
            # timeout-capped) instead of a blind fixed grace sleep.
            argv = [sys.executable, "-S", str(handoff),
                    "--cwd", str(new_dir),
                    "--log", str(new_dir / "logs" / "restart-handoff.log"),
                    "--exe", sys.executable,
                    "--main", str(new_dir / "main.py"),
                    "--wait-pid", str(os.getpid()),
                    "--wait-timeout", "3.0",
                    "--", *sys.argv[1:]]
        else:
            # A staged copy without the handoff script: launch it directly.
            argv = [sys.executable, str(new_dir / "main.py"), *sys.argv[1:]]
        try:
            self._spawn_detached(argv, new_dir, env)
        except Exception as exc:  # noqa: BLE001 — reported in the log with the manual fallback
            self._log.append_log(
                f"ERR: Could not restart into the new copy — {exc}. "
                f"Open {new_dir} and run run.ps1.")
            return
        self._log.append_log(
            "SYS: Restarting into the updated copy… (if nothing opens in a "
            "few seconds, open the new folder and run run.ps1; the handoff "
            "log is logs/restart-handoff.log there)")
        self.close()

    def _preview_ui_color(self, hex_color: str):
        """Live preview — paints the whole interface the new colour (does NOT write to config)."""
        old = current_palette()
        if apply_ui_accent(hex_color):
            retheme_all_widgets(old, current_palette())

    def _apply_name_update(self, name: str, user_name: str, ui_color: str = "",
                           voice: str = "", ui_theme: str = "custom"):
        """Update all name/theme-dependent UI elements and persist to config."""
        self._assistant_name = name.strip() or "Ultron"
        display = self._assistant_name.upper()
        self.setWindowTitle(f"{display} — {APP_VERSION}")
        self._title_lbl.setText(display)
        _current_persona_id = getattr(self, "_persona_id", "ultron")
        self._sub_lbl.setText(personas_mod.get_persona(_current_persona_id).audience_label)
        self._log._ai_name_lc = self._assistant_name.lower()
        self.hud._assistant_name = display

        color_changed = False
        if ui_color:
            old = current_palette()
            _theme_ok = (apply_ui_theme(ui_theme) if themes_mod.theme(ui_theme)
                         else apply_ui_accent(ui_color))
            if _theme_ok:
                # Live-paint the whole interface (panels, buttons, borders, HUD)
                retheme_all_widgets(old, current_palette())
                color_changed = old["PRI"] != C.PRI

        # Voice change → persist and, if it actually changed, rebuild the Live
        # session so the new voice takes effect (it's fixed at connect time).
        voice_changed = False
        if voice:
            from memory.config_manager import get_voice, save_voice
            if voice != get_voice():
                save_voice(voice)
                voice_changed = True

        try:
            from memory.config_manager import load_api_keys, save_settings_strict
            chosen = {"assistant_name": self._assistant_name, "user_name": user_name.strip()}
            if ui_color:
                chosen["ui_color"] = ui_color.strip().lower()
                chosen["ui_theme"] = (ui_theme if themes_mod.theme(ui_theme) else "custom")
            if voice:
                voice_map = load_api_keys().get("persona_voices")
                voice_map = dict(voice_map) if isinstance(voice_map, dict) else {}
                voice_map[_current_persona_id] = voice
                chosen["persona_voices"] = voice_map
            save_settings_strict(**chosen)
            self._log.append_log(f"SYS: Identity updated — {display}")
            if color_changed:
                self._log.append_log(f"SYS: UI colour applied — {ui_color}")
            if voice_changed:
                self._log.append_log(f"SYS: Voice set — {voice}")
        except Exception as e:
            self._log.append_log(f"ERR: Config save failed — {e}")

        if voice_changed and self.on_voice_change:
            self.on_voice_change()

    def _centre_overlay(self, ov) -> None:
        """Place a floating overlay in the middle of the HUD and show it."""
        cw = self.centralWidget()
        ov.adjustSize()
        ov.setGeometry(
            max(0, (cw.width()  - ov.width())  // 2),
            max(0, (cw.height() - ov.height()) // 2),
            ov.width(), ov.height(),
        )
        ov.show()
        ov.raise_()
        polish_button_tips(ov)

    # ── Audio devices ────────────────────────────────────────────────────────

    def _open_audio_devices(self):
        ov = AudioDeviceOverlay(parent=self.centralWidget())
        ov.picked.connect(self._on_audio_devices_applied)
        self._centre_overlay(ov)
        self._audio_overlay = ov            # keep a reference so it isn't GC'd

    def _on_audio_devices_applied(self):
        self._log.append_log("SYS: Audio devices updated.")
        if self.on_audio_device_change:
            self.on_audio_device_change()

    # ── Engine & providers ───────────────────────────────────────────────────

    def _open_providers(self):
        """Open the engine panel. Everything it needs is imported on this call.

        A failure here must not take the drawer with it — the folder can be
        deleted, which is the point of it being a folder, and the honest answer
        to that is a line in the log rather than a traceback.
        """
        try:
            ov = ProvidersOverlay(parent=self.centralWidget())
        except ImportError:
            self._log.append_log(
                "SYS: The providers folder is not installed — "
                "the assistant runs on Gemini Live.")
            return
        except Exception as e:
            self._log.append_log(f"SYS: Provider settings unavailable: {e}")
            return
        ov.changed.connect(self._on_providers_applied)
        self._centre_overlay(ov)
        self._providers_overlay = ov        # keep a reference so it isn't GC'd

    def _on_providers_applied(self):
        """Rebuild the session so the new engine takes over.

        Reuses the audio-device callback rather than adding a second one: both
        mean 'the conversation has to be rebuilt', main.py already keeps the
        transcript across such a rebuild through session resumption, and one
        path that is known to work is better than two that look alike."""
        self._log.append_log("SYS: Engine settings saved — reconnecting.")
        if self.on_audio_device_change:
            self.on_audio_device_change()

    # ── Memory panel ─────────────────────────────────────────────────────────

    def _open_tools_panel(self):
        """Show the tool list. Rebuilt on every open, because plugins change."""
        existing = getattr(self, "_tools_overlay", None)
        if existing is not None:
            try:
                existing.close()
                existing.deleteLater()
            except Exception:
                pass
        ov = ToolsOverlay(parent=self.centralWidget())
        ov.health_result.connect(self._on_health_result)
        self._centre_overlay(ov)
        self._tools_overlay = ov

    def _open_memory_panel(self):
        ov = MemoryOverlay(parent=self.centralWidget())
        self._centre_overlay(ov)
        self._memory_overlay = ov

    # ── Irreversible-action confirmation ─────────────────────────────────────

    def _show_confirm_banner(self, title: str, detail: str):
        self._hide_confirm_banner()
        ov = ConfirmBanner(title, detail, parent=self.centralWidget())
        ov.answered.connect(self._on_confirm_answered)
        self._centre_overlay(ov)
        self._confirm_overlay = ov

    def _hide_confirm_banner(self):
        ov = getattr(self, "_confirm_overlay", None)
        if ov is not None:
            ov.hide()
            ov.deleteLater()
            self._confirm_overlay = None

    def _on_confirm_answered(self, accepted: bool):
        """Handle the user's answer to the confirmation banner: take the banner down first, then pass
        the answer to `core.confirm.resolve`.

        The banner goes first because resolving may shut the machine down, and a live widget should
        not be in the middle of a callback then. A failure is logged.
        """
        # Tear the banner down first: core.confirm.resolve() may be about to
        # shut the machine down, and a live widget mid-callback is not where you
        # want to be when that happens.
        self._hide_confirm_banner()
        try:
            from core.confirm import resolve
            resolve(bool(accepted))
        except Exception as e:
            self._log.append_log(f"ERR: Confirmation failed — {e}")

    def _open_plugin_manager(self):
        """Open the plugin manager panel for the plugins the program reports, centred in the window.
        """
        plugins = self.get_plugins() if self.get_plugins else []
        cw = self.centralWidget()
        ov = PluginManagerOverlay(plugins, parent=cw)
        ov.adjustSize()
        ov.setGeometry(
            (cw.width()  - ov.width())  // 2,
            (cw.height() - ov.height()) // 2,
            ov.width(), ov.height(),
        )
        ov.show()
        ov.raise_()
        self._plugin_manager_overlay = ov   # keep a reference so it isn't GC'd

    def _open_plugin_settings(self):
        """Open the plugin settings panel for the sections the plugins declare, centred and at most 560
        pixels tall.
        """
        sections = self.get_plugin_settings() if self.get_plugin_settings else []
        cw = self.centralWidget()
        ov = PluginSettingsOverlay(sections, parent=cw)
        ow = PluginSettingsOverlay._OW
        oh = min(560, cw.height() - 16)
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.show()
        ov.raise_()
        self._plugin_settings_overlay = ov   # keep a reference so it isn't GC'd

    # ── Clipboard intelligence ───────────────────────────────────────────────────

    def _on_clipboard_changed(self):
        try:
            text = QApplication.clipboard().text().strip()
            if len(text) >= 10:
                self._clipboard_sig.emit(text)
        except Exception:
            pass

    def _show_clipboard_panel(self, text: str):
        self._clipboard_panel.show_clipboard(text)
        self._position_clipboard_panel()

    def _position_clipboard_panel(self):
        """Put the clipboard panel at the bottom centre of the window."""
        cw = self.centralWidget()
        pw = ClipboardPanel._W
        ph = self._clipboard_panel.sizeHint().height() or ClipboardPanel._H
        x = (cw.width() - pw) // 2
        y = cw.height() - ph - 6
        self._clipboard_panel.setGeometry(x, y, pw, ph)
        self._clipboard_panel.raise_()

    def _on_clipboard_action(self, cmd: str):
        if self.on_text_command:
            threading.Thread(target=self.on_text_command, args=(cmd,), daemon=True).start()

    # ── Opportunity radar (issue #172) ─────────────────────────────────────
    def _start_radar_timer(self):
        """Run one radar cycle every ten minutes on the Qt thread.

        The cycle loads the persisted Radar, folds the process's own
        failure notes and the live route recorder's measured stats
        through the producers (#167 route degradation, #172 tool
        failures), persists the dedupe memory, and announces only
        NEW findings to the log.
        A restart therefore never re-surfaces what was surfaced —
        that guarantee lives in the store, not in this timer.
        """
        self._radar_timer = QTimer(self)
        self._radar_timer.setInterval(10 * 60 * 1000)
        self._radar_timer.timeout.connect(self._run_radar_cycle)
        self._radar_timer.start()

    def _run_radar_cycle(self):
        from core import failures

        def announce(finding):
            self.write_log(f"Radar: {finding.subject} - {finding.detail}")

        try:
            from core.radar_schedule import run_radar_cycle
            from core.route_scorecard import LIVE_RECORDER

            run_radar_cycle(failure_events=failures.recent(200),
                            recorder=LIVE_RECORDER,
                            announce=announce)
        except Exception as exc:  # noqa: BLE001 - a radar fault must not break the window
            failures.note("ui.radar_cycle", exc)

    # ── Task inbox (issue #173) ──────────────────────────────────────────────
    def notify_task_event(self, event) -> None:
        """Thread-safe: queue a runtime task event for the inbox."""
        self._task_event_sig.emit(event)

    def _on_task_event(self, event) -> None:
        """Apply one runtime event to the inbox view model (Qt thread)."""
        try:
            self._task_inbox.apply_event(event)
        except Exception:
            return
        self._task_inbox_panel.refresh()

    def _toggle_task_inbox_panel(self):
        if self._task_inbox_panel.isVisible():
            self._task_inbox_panel.hide()
        else:
            self._task_inbox_panel.refresh()
            self._position_task_inbox_panel()
            self._task_inbox_panel.show()
            self._task_inbox_panel.raise_()

    def _position_task_inbox_panel(self):
        """Put the task inbox panel at the bottom right of the window."""
        cw = self.centralWidget()
        pw = TaskInboxPanel._W
        ph = TaskInboxPanel._H
        x = max(0, cw.width() - pw - 12)
        y = max(0, cw.height() - ph - 28)
        self._task_inbox_panel.setGeometry(x, y, pw, ph)

    # ────────────────────────────────────────────────────────────────────────────

    def _do_interrupt(self):
        if self.on_interrupt:
            self.on_interrupt()

    def _toggle_mute(self):
        # A deliberate press settles the question: whatever the video did, or is
        # about to do, the user has now said what they want.
        self._video_auto_muted = False
        self._set_muted(not self._muted)

    def _set_muted(self, muted: bool, note: str = ""):
        """Set the mute state: update the HUD and the button, switch the state to MUTED or LISTENING,
        and log it with an optional note. Does nothing when the state is unchanged.
        """
        muted = bool(muted)
        if muted == self._muted:
            return
        self._muted = muted
        self.hud.muted = muted
        self._style_mute_btn()
        if muted:
            self._apply_state("MUTED")
            self._log.append_log("SYS: Microphone muted." + (f" {note}" if note else ""))
        else:
            self._apply_state("LISTENING")
            self._log.append_log("SYS: Microphone active." + (f" {note}" if note else ""))

    def _style_mute_btn(self):
        """Draw the microphone button for the muted or the active state."""
        if self._muted:
            self._mute_btn.setText("🔇  MICROPHONE MUTED")
            self._mute_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #140006; color: {C.MUTED_C};
                    border: 1px solid {C.MUTED_C}; border-radius: 3px;
                }}
            """)
        else:
            self._mute_btn.setText("🎙  MICROPHONE ACTIVE")
            self._mute_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #00140a; color: {C.GREEN};
                    border: 1px solid {C.GREEN}; border-radius: 3px;
                }}
                QPushButton:hover {{ background: #001f10; }}
            """)

    def _send(self):
        txt = self._input.text().strip()
        if not txt: return
        self._input.clear()
        self._log.append_log(f"You: {txt}")
        if self.on_text_command:
            threading.Thread(target=self.on_text_command, args=(txt,), daemon=True).start()

    def _apply_state(self, state: str):
        self.hud.state    = state
        self.hud.speaking = (state == "SPEAKING")

    def _check_config(self) -> bool:
        """Can this install start at all?

        Deliberately not "is there a Gemini key": a local server or a Groq key is
        a valid brain, and the old check turned a configured install into the
        first-run screen because it could not see past Gemini.
        """
        try:
            from memory.config_manager import has_a_brain
            return bool(has_a_brain())
        except Exception:
            if not API_FILE.exists():
                return False
            try:
                d = json.loads(API_FILE.read_text(encoding="utf-8"))
                return bool(d.get("gemini_api_key")) and bool(d.get("os_system"))
            except Exception:
                return False

    def _place_overlay(self, ov, width: int, height: int):
        """Centre a panel inside the window, clamped so no edge leaves the screen.

        Measured, not guessed: the setup panel was being placed while the central
        widget still reported no layout, which put it at (-10, -90) — the top and
        left of the first-run screen sat outside the window on a 1920x1080 display.
        An overlay that is half off-screen reads as a rendering bug, and it is
        the very first thing a new install shows.
        """
        cw = self.centralWidget()
        width = max(240, min(width, cw.width() - 24))
        height = max(180, min(height, cw.height() - 24))
        ov.setGeometry(
            max(0, (cw.width() - width) // 2),
            max(0, (cw.height() - height) // 2),
            width, height,
        )
        ov.raise_()

    def _show_setup(self, key_rejected: bool = False):
        """Show the first-run setup panel, making sure there is only ever one.

        The invalid-key path calls `prompt_reconfig` each time, and each call used to build another
        panel on top of the last, with the older one still wired to the handler and whatever was
        typed in it lost. An existing panel is reused, even before the window has been shown. The
        panel is placed now and again on the next event-loop turn, when the window has a real size.
        """
        # What is already saved, read fresh at every show: the panel is reused
        # across shows, and the config may have changed under it. Shown in the
        # panel so a reopen never looks wiped; `key_rejected` is the refusal
        # case, where the GEMINI LIVE box is named, marked and focused.
        saved_key = ""
        saved_providers = []
        try:
            from memory.config_manager import get_gemini_key, get_providers
            saved_key = get_gemini_key() or ""
            creds = get_providers().get("creds")
            if isinstance(creds, dict):
                saved_providers = [
                    {"id": pid, "values": dict(vals)}
                    for pid, vals in creds.items()
                    if isinstance(vals, dict) and vals
                ]
        except Exception:
            pass
        # One panel, ever. The invalid-key path calls prompt_reconfig, and each
        # call used to build another SetupOverlay on top of the last one: two
        # identical panels, the older one still wired to the same handler, and
        # whatever the user typed into the hidden one lost.
        existing = getattr(self, "_overlay", None)
        if existing is not None:
            # A panel that exists is the panel to reuse — including before this
            # window has been shown, where nothing reports itself visible yet.
            if existing.isVisible() or not self.isVisible():
                existing.prefill(saved_key, saved_providers)
                self._place_overlay(existing, SetupOverlay._OW, SetupOverlay._OH)
                existing.show()
                existing.raise_()
                if key_rejected:
                    existing.mark_key_rejected()
                return
            existing.deleteLater()
            self._overlay = None
        ov = SetupOverlay(self.centralWidget(), saved_gemini_key=saved_key,
                          saved_providers=saved_providers)
        ov.done.connect(self._on_setup_done)
        ov.show()
        polish_button_tips(ov)
        self._overlay = ov
        # Place it now, and again on the next event-loop turn — by then the window
        # has a real size even when this runs during construction.
        self._place_overlay(ov, SetupOverlay._OW, SetupOverlay._OH)
        QTimer.singleShot(0, lambda o=ov: self._place_overlay(
            o, SetupOverlay._OW, SetupOverlay._OH))
        if key_rejected:
            ov.mark_key_rejected()

    def _on_health_result(self, text: str):
        """Type a health-check report into the log, one predetermined line at a time."""
        for line in str(text).splitlines() or ["health check produced no output"]:
            self._log.append_log(line)

    def _on_setup_done(self, answer: dict):
        """Write the first-run answers WITHOUT erasing what is already set.

        The old version wrote a two-key file over api_keys.json. Opening setup
        again after an authentication error therefore reset the assistant's name,
        voice, colour, interface scale and every configured provider — a data
        loss disguised as a settings screen.
        """
        answer = answer if isinstance(answer, dict) else {}
        key = str(answer.get("gemini_api_key", "") or "").strip()
        os_name = str(answer.get("os", "") or "").strip() or "windows"
        providers = [row for row in (answer.get("providers") or []) if isinstance(row, dict)]
        saved = True
        try:
            from memory.config_manager import apply_first_run, get_provider_mode
            # The box is prefilled with the saved key, so an empty box at
            # submit is a deliberate clear ("run without Gemini"), not "not
            # typed" — honor it, or a refused key can never be removed from
            # this screen and the provider-only mode never engages.
            apply_first_run(os_name=os_name, gemini_api_key=key,
                            providers=providers, clear_gemini_key=not key)
            mode = get_provider_mode()
        except Exception as exc:
            # On screen, not on a console nobody opens. The window closes the
            # setup screen either way, so silence here reads as "it worked" and
            # the next launch shows the same screen again for no visible reason.
            saved = False
            self._log.append_log(f"ERR: Could not save the setup answers — {exc}")
            mode = "gemini" if key else "pipeline"
        self._ready = saved or self._check_config()
        if self._overlay:
            self._overlay.hide()
            self._overlay.deleteLater()
            self._overlay = None
        self._apply_state("LISTENING")
        self._assistant_name = ((_read_full_config().get("assistant_name") or "").strip()
                                or identity.NAME)
        self._log.append_log(f"SYS: Initialised. OS={os_name.upper()}. {self._assistant_name} online.")
        if providers:
            names = ", ".join(row.get("label") or row.get("id", "?") for row in providers)
            self._log.append_log(f"SYS: Providers configured: {names}.")
        if mode == "pipeline" and not key:
            # Say the honest thing rather than letting it look broken later: the
            # microphone needs a speech path, and that lives in ⚙ → ENGINE.
            self._log.append_log(
                "SYS: No Gemini Live key — text runs on your provider. "
                "Choose speech in ⚙ → ENGINE & PROVIDERS for voice."
            )


class _RootShim:
    """The small part of a Tk-style root that `main.py` uses: `mainloop` runs the Qt event loop
    (`main.py` calls `ui.root.mainloop()`), and `protocol` accepts window-close hooks and ignores
    them.
    """

    def __init__(self, app: QApplication):
        self._app = app
    def mainloop(self):
        self._app.exec()
    def protocol(self, *_):
        pass


def _scale_bounds() -> tuple[float, float]:
    """The smallest and largest interface scale this build will store.

    Read from config_manager so there is one answer to "how far can it go",
    with a local fallback: the panel must still work if that import fails.
    """
    try:
        from memory.config_manager import UI_SCALE_MAX, UI_SCALE_MIN
        return float(UI_SCALE_MIN), float(UI_SCALE_MAX)
    except Exception:
        return 0.85, 2.50


def _saved_window_size() -> tuple[int, int]:
    """The window size from last time, or (0, 0) for the designed default."""
    try:
        from memory.config_manager import get_window_size
        return get_window_size()
    except Exception:
        return (0, 0)


def _auto_ui_scale() -> float:
    """A scale for the interface from the primary screen's usable height.

    Every size in this file — 7 and 8 point text, fixed button heights, panel
    widths — was laid out on a 1080-pixel-tall screen. Windows only enlarges it
    when the user has raised display scaling, so on a 1440p monitor left at 100%
    the whole HUD came out at three-quarters size and the settings text was hard
    to read. Measured against 900 logical pixels rather than 1080 because the
    designed sizes were on the small side even there — reported as "generally
    small" on a 1440p screen already at 125%.

    The divisor moved from 900 to 760 after the owner reported the HUD still
    "small" on a 1080p laptop: 1080/900 gave 1.20, a fifth larger and still not
    large. It now gives 1.40 (1080/760 = 1.42, rounded down to a 0.05 step).
    The Customise panel also carries a scale control with an AUTO button, so
    nobody has to edit a config file to disagree with this number.

    Windows only, through calls that are not DPI-virtualised — so nothing about
    the process's DPI awareness is touched before Qt sets it. Elsewhere the
    system's own scaling is trusted and this returns 1."""
    if sys.platform != "win32":
        return 1.0
    try:
        import ctypes
        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        hdc = user32.GetDC(0)
        try:
            physical_h = gdi32.GetDeviceCaps(hdc, 117)      # DESKTOPVERTRES
        finally:
            user32.ReleaseDC(0, hdc)
        percent = ctypes.windll.shcore.GetScaleFactorForDevice(0) or 100
        logical_h = physical_h * 100.0 / percent
    except Exception:
        return 1.0
    return max(1.0, min(2.2, round(logical_h / 760.0 * 20) / 20))


def _apply_ui_scale() -> None:
    """Set Qt's global scale factor. Must run before QApplication exists."""
    if QApplication.instance() is not None or os.environ.get("QT_SCALE_FACTOR"):
        return              # too late, or the user set it themselves
    try:
        from memory.config_manager import get_ui_scale
        scale = get_ui_scale() or _auto_ui_scale()
    except Exception:
        scale = _auto_ui_scale()
    if abs(scale - 1.0) > 0.01:
        os.environ["QT_SCALE_FACTOR"] = f"{scale:.2f}"


class JarvisUI:
    """The handle the rest of the program holds for the window. It builds the `QApplication` and the
    `MainWindow` and shows it.

    The callbacks the window needs (`on_text_command`, `on_interrupt`, `on_wake_toggle` and so on)
    are properties that read and write the window's own. Methods that other threads may call say
    "Thread-safe" at the start of their docstring and work by emitting a signal or storing one
    value. `core/code_checks.py` lists exactly the public methods whose docstring starts with that
    word as the `player` API the in-app agent may use, so start a docstring with it only for a
    method that really is safe.
    """

    def __init__(self, face_path: str, size=None):
        _apply_ui_scale()
        self._app = QApplication.instance() or QApplication(sys.argv)
        self._app.setStyle("Fusion")
        self._win = MainWindow(face_path)
        self.root = _RootShim(self._app)
        self._win.show()

    def window_silence(self) -> float:
        """Seconds since the window last ran its one-second timer, which is how long the Qt thread has been
        unresponsive. Safe from any thread: it reads one number and touches no Qt object. The freeze watch's
        heartbeat is held back while this is long (`core/native_core.py`, `window_gate`)."""
        return max(0.0, time.monotonic() - self._win._pulse_at)

    @property
    def muted(self) -> bool:
        return self._win._muted

    @muted.setter
    def muted(self, v: bool):
        if v != self._win._muted:
            self._win._toggle_mute()

    @property
    def current_file(self) -> str | None:
        return self._win._drop_zone.current_file()

    @property
    def on_text_command(self):
        return self._win.on_text_command

    @on_text_command.setter
    def on_text_command(self, cb):
        self._win.on_text_command = cb

    @property
    def on_interrupt(self):
        return self._win.on_interrupt

    @on_interrupt.setter
    def on_interrupt(self, cb):
        self._win.on_interrupt = cb

    @property
    def on_voice_change(self):
        return self._win.on_voice_change

    @on_voice_change.setter
    def on_voice_change(self, cb):
        self._win.on_voice_change = cb

    @property
    def on_audio_device_change(self):
        return self._win.on_audio_device_change

    @on_audio_device_change.setter
    def on_audio_device_change(self, cb):
        self._win.on_audio_device_change = cb

    def show_confirm(self, title: str, detail: str) -> None:
        """Thread-safe: raise the irreversible-action gate. Called from action
        handlers running in executor threads, so it goes through a signal.

        The text is passed on whole. It used to be sliced here to 120 and 300 characters, without
        a word, so an approval of "exact tool arguments" (up to 64 KB) showed about the first 230.
        What the banner may clip, and how it says so, is decided in core/display_text.py."""
        self._win._confirm_sig.emit(str(title), str(detail))

    def hide_confirm(self) -> None:
        """Thread-safe: take the gate down."""
        self._win._confirm_hide_sig.emit()

    @property
    def get_plugins(self):
        return self._win.get_plugins

    @get_plugins.setter
    def get_plugins(self, cb):
        self._win.get_plugins = cb

    @property
    def get_plugin_settings(self):
        return self._win.get_plugin_settings

    @get_plugin_settings.setter
    def get_plugin_settings(self, cb):
        self._win.get_plugin_settings = cb

    @property
    def on_wake_toggle(self):
        return self._win.on_wake_toggle

    @on_wake_toggle.setter
    def on_wake_toggle(self, cb):
        self._win.on_wake_toggle = cb

    @property
    def on_wake_manual(self):
        return self._win.on_wake_manual

    @on_wake_manual.setter
    def on_wake_manual(self, cb):
        self._win.on_wake_manual = cb

    @property
    def wake_get_state(self):
        return self._win.wake_get_state

    @wake_get_state.setter
    def wake_get_state(self, cb):
        self._win.wake_get_state = cb

    def set_audio_level(self, level: float) -> None:
        """Thread-safe: feed a 0.0–1.0 live audio level to the HUD waveform.
        Called from the audio threads; a plain float store is atomic under the
        GIL, so no signal/lock is needed for this cosmetic value."""
        try:
            self._win.hud.set_audio_level(level)
        except Exception:
            pass

    def glance(self, dx: float, dy: float, hold: float = 1.1) -> None:
        """Ask the avatar to look somewhere for a moment (see HoloAvatar.glance)."""
        try:
            if self._avatar is not None:
                self._avatar.glance(dx, dy, hold)
        except Exception:
            pass

    @property
    def ptt_hold(self):
        return self._win.ptt_hold

    @ptt_hold.setter
    def ptt_hold(self, cb):
        self._win.ptt_hold = cb

    @property
    def on_push_to_talk(self):
        return self._win.on_push_to_talk

    @on_push_to_talk.setter
    def on_push_to_talk(self, cb):
        self._win.on_push_to_talk = cb

    def push_visemes(self, frames, hop: float, at: float) -> None:
        """Thread-safe: post a schedule of (level, openness, width) mouth frames
        for JARVIS's own speech. `at` is the wall-clock time the batch begins to
        sound, not the time of the call. See HudCanvas.push_visemes()."""
        try:
            self._win.hud.push_visemes(frames, hop, at)
        except Exception as exc:  # noqa: BLE001 - cosmetic only; never break speech  # pylint: disable=broad-exception-caught
            failures.note("ui.push_visemes", exc)

    def set_state(self, state: str):
        self._win._state_sig.emit(state)

    def write_log(self, text: str):
        self._win._log_sig.emit(text)

    def wait_for_api_key(self):
        while not self._win._ready:
            time.sleep(0.1)

    def notify_task_event(self, event):
        """Thread-safe: report a runtime task event to the task inbox (#173).

        `event` is a dict like {"task_id", "state", "title"?, "detail"?,
        "evidence"?}; the inbox accepts only runtime-vocabulary states.
        """
        self._win.notify_task_event(event)

    def show_content(self, title: str, text: str):
        """Thread-safe: display content in the panel below the HUD."""
        self._win._content_sig.emit(title[:48], text[:4000])

    def show_code_job(self, job: dict) -> None:
        """Thread-safe: draw the coding agent's live progress in the panel."""
        self._win._codejob_sig.emit(dict(job))

    def show_quiz(self, topic: str, questions, grade=None) -> None:
        """Thread-safe: put an interactive quiz on the board.

        `grade(question, given)` decides each answer — the plugin supplies it so
        the marking rules live with the questions rather than being duplicated
        here. Returning None from it means "JARVIS should judge this one", which
        is how open answers and near-miss gap-fills are handled.

        Returns immediately: the user answers at their own pace and the finished
        result is delivered back through on_text_command.
        """
        self._win._quiz_sig.emit(str(topic or ""), list(questions or []), grade)

    def hide_quiz(self) -> None:
        """Thread-safe: clear any quiz currently on the board."""
        self._win._quiz_hide_sig.emit()

    def show_review(self, title: str, summary: str, findings, unclear=None) -> None:
        """Thread-safe: lay a document review into the panel below the HUD.

        `findings` is a list of {heading, detail, severity, quote, suggestion};
        severity is one of 'serious' / 'caution' / 'note' and decides colour and
        order here, so the caller supplies no styling of its own.
        """
        self._win._review_sig.emit(str(title or ""), str(summary or ""),
                                   list(findings or []), list(unclear or []))

    def prompt_reconfig(self):
        """Thread-safe: show the API key setup overlay (e.g. after an auth error)."""
        self._win._ready = False
        self._win._reconfig_sig.emit()

    def show_camera_frame(self, img_bytes: bytes):
        """Thread-safe: show a webcam frame in the small overlay (screen captures)."""
        self._win._camera_sig.emit(img_bytes)

    def show_video(self, source: str, title: str = "", muted: bool = True,
                   audio_source: str = "") -> None:
        """Thread-safe: play a video where the avatar normally is.

        `source` is a local path or a direct media URL. `audio_source` is for
        the case where the sound arrives as its own stream — YouTube serves no
        combined format any more — and when it is given the two are played
        together and kept in step.

        Muted by default, and that is a decision rather than a default: a
        soundtrack talking over JARVIS is the one way this could make the
        assistant worse. The user turns sound on from the header button or by
        asking, and closes it the same two ways.
        """
        self._win._video_open_sig.emit(str(source or ""), str(title or ""),
                                       bool(muted), str(audio_source or ""))

    def stop_video(self) -> None:
        """Thread-safe: close the video and give the HUD back to the avatar."""
        self._win._video_close_sig.emit()

    def set_video_muted(self, muted: bool) -> None:
        """Thread-safe: silence or unsilence whatever is playing."""
        self._win._video_mute_sig.emit(bool(muted))

    def video_is_playing(self) -> bool:
        return bool(self._win.video_is_playing())

    def start_camera_stream(self) -> None:
        """Thread-safe: start live camera feed in the full HUD area."""
        self._win.start_camera_stream()

    def stop_camera_stream(self) -> None:
        """Thread-safe: stop the live camera feed."""
        self._win.stop_camera_stream()

    @property
    def assistant_name(self) -> str:
        return self._win._assistant_name


# ── Button help (tooltips) ───────────────────────────────────────────────────
#
# Hover text for the window's buttons, in plain words: what the button does and
# what it changes. The map is keyed on button text because most buttons never
# move; buttons whose text changes with state (wake word, push-to-talk, HUD
# style, the freeze-watch and morning-brief switches) set their own tooltip in
# their refresh method, in the same house style. Polish never overwrites a
# tooltip that is already there — a button that set its own wins, always.

_UPDATE_TIP_DEFAULT = (
    "Check GitHub for a newer ULTRON. If there is one, download it to a fresh "
    "folder beside this copy, carry your keys and settings (config) over "
    "automatically, then offer to restart into it. This copy is never "
    "overwritten — delete the old folder whenever you're happy with the new one."
)
_UPDATE_TIP_READY = (
    "A newer ULTRON is on GitHub. Click to download it beside this copy "
    "(keys/settings carry over) and restart into it."
)

_BUTTON_TIPS = {
    "CLOSE": "Close this panel.",
    "✕": "Close this panel.",
    "✕  CLOSE": "Close the camera preview.",
    "DISMISS  ✕": "Dismiss this notice.",
    "CANCEL": "Cancel — nothing is changed.",
    "▸  CONFIRM": "Yes — do it.",
    "▸": "Send the typed message.",
    "✋  INTERRUPT  [ESC]": "Stop whatever ULTRON is doing right now — speech, tasks, sounds (Esc).",
    "🎙  MICROPHONE ACTIVE": "Mute or unmute the microphone.",
    "🎙  MICROPHONE MUTED": "Mute or unmute the microphone.",
    "⊞  CREATE DESKTOP SHORTCUT": "Put a ULTRON shortcut on the desktop.",
    "◉  AUTO-START: OFF": "Start ULTRON automatically when the computer starts.",
    "◉  AUTO-START: ON": "Start ULTRON automatically when the computer starts.",
    "⚙  CUSTOMISE ASSISTANT": "Persona, your name, colours, theme and voice.",
    "🎧  AUDIO DEVICES": "Choose the microphone and speaker, and test them.",
    "🧠  MEMORY": "See and manage what ULTRON remembers.",
    "🧩  PLUGINS": "Turn plugins on/off and see which are broken.",
    "🛠  TOOLS": "Diagnostics and helpers, including the health check.",
    "⚙  PLUGIN SETTINGS": "Each plugin's own settings page.",
    "🔌  ENGINE && PROVIDERS": "The engine (Gemini Live or a provider pipeline), its keys and models.",
    "CUSTOM: SELECT WORKSPACE": "Choose the folder the custom workspace and skills use.",
    "CUSTOM: WORKSPACE SKILLS": "List the skills available in the selected workspace.",
    "CUSTOM: STATUS / EVIDENCE": "Show the workspace task's status and evidence.",
    "CUSTOM: INSIGHTS / NEXT STEPS": "Your saved insights, and suggested next steps.",
    "CUSTOM: STOP TASK": "Stop the currently running workspace task.",
    "⛶  FULLSCREEN  [F11]": "Toggle fullscreen (F11).",
    "⊞  Windows": "This assistant will run on Windows.",
    "  macOS": "This assistant will run on macOS.",
    "🐧  Linux": "This assistant will run on Linux.",
    "＋  ADD PROVIDER": "Add another provider row. Paste any API key and ULTRON detects which provider it belongs to.",
    "▸  INITIALISE SYSTEMS": "Save this setup (system, keys, providers) and start.",
    "⟲  RESTART TO APPLY": "Restart ULTRON so the new interface scale takes effect.",
    "DEFAULT": "Reset the interface colour to the classic cyan default.",
    "▸  APPLY CHANGES": "Save the name, persona, colour and voice changes.",
    "▸  RUN HEALTH CHECK": "Run the built-in diagnostics and print the report in the activity log.",
    "▸  APPLY": "Use the selected audio devices.",
    "▸  SAVE": "Save these settings.",
    "▸  SAVE  &&  APPLY": "Save the engine/provider settings and switch to them now.",
    "TEST": "Test this now and report what happened.",
    "↻ REFRESH": "Refresh this provider's model/voice list.",
    "⌄ MORE": "Show advanced settings for this provider.",
    "⌃ LESS": "Hide the advanced settings.",
    "TRANSLATE": "Send this clipboard text to the chat, translated into English.",
    "SUMMARISE": "Send this clipboard text to the chat for a summary.",
    "EXPLAIN": "Send this clipboard text to the chat for an explanation.",
    "FIX": "Send this clipboard text to the chat to fix its grammar and spelling.",
    "🔇  SOUND OFF": "Turn the video's sound on or off.",
    "🔊  SOUND ON": "Turn the video's sound on or off.",
}


def polish_button_tips(root) -> None:
    """Give every button under `root` its plain-words tooltip from _BUTTON_TIPS.

    Buttons are matched on their current text, so a stateful button keeps the
    tooltip it was first polished with — which is the point: the tip explains
    the feature, and the features here set their own state-aware tips anyway.
    Never overwrites a tooltip that is already set, and never raises: help
    text must not be able to break a window opening.
    """
    try:
        buttons = root.findChildren(QPushButton)
    except Exception:  # noqa: BLE001, B110 — help text must never break a window opening
        return
    for btn in buttons:
        if btn.toolTip():
            continue
        tip = _BUTTON_TIPS.get(btn.text())
        if tip:
            btn.setToolTip(tip)

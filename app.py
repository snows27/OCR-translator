"""Game screen translator (English -> Thai).
F8  select subtitle area (then auto-translate when it changes)
F9  document: drag an area, translate once
F10 subtitle on/off
F6  show the full translation of the last subtitle
Alt+1..3  hard-word mode: "I know this word"
Ctrl+Shift+Q quit
"""
import ctypes
import html
import json
import re
import sys
import threading
import time
import traceback
from pathlib import Path

import keyboard
import mss
import numpy as np
from PIL import Image
from PyQt6.QtCore import QObject, QPoint, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QCursor, QFont, QIcon, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (QApplication, QLabel, QMenu, QSystemTrayIcon, QTextBrowser,
                             QVBoxLayout, QWidget)

import hotkeys
import ocr
from known import KnownWords
from settings import SettingsDialog
from subtitle import SubtitleTracker
from translator import Translator

# packaged .exe: settings, glossary and log live next to the exe
BASE = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent

if sys.stderr is None:  # started with pythonw (shortcut): no console, write errors to app.log
    sys.stdout = sys.stderr = open(BASE / "app.log", "a", encoding="utf-8", buffering=1)
CFG_PATH = BASE / "config.json"
THAI_FONT = "Leelawadee UI"
# "Leon: Hold the line!" -> speaker "Leon" (max 3 words, starts with a capital letter)
SPEAKER_EN = re.compile(r"^\s*([A-Z][\w.'\-]*(?: [\w.'\-]+){0,2})\s*[:：]\s+(\S.*)$", re.S)
SPEAKER_ANY = re.compile(r"^\s*([^:：\n]{1,30}?)\s*[:：]\s*(\S.*)$", re.S)
MAX_WORDS = 3  # hard words shown at once
DEFAULT_HOTKEYS = {"hotkey_select_subtitle": "f8", "hotkey_document": "f9", "hotkey_toggle_subtitle": "f10",
                   "hotkey_move_overlay": "f7", "hotkey_show_full": "f6",
                   "hotkey_quit": "ctrl+shift+q"}


def load_cfg():
    """config.json is personal (API key) and not in git: create it from the example on first run.
    Keys added in newer versions are filled in from the example."""
    example = json.loads((BASE / "config.example.json").read_text(encoding="utf-8"))
    if not CFG_PATH.exists():
        save_cfg(example)
    cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
    return {**example, **cfg}


def save_cfg(cfg):
    CFG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def new_mss():
    return mss.MSS() if hasattr(mss, "MSS") else mss.mss()


def exclude_from_capture(widget):
    """Hide our own windows from screen capture so OCR never reads our Thai text."""
    try:
        ctypes.windll.user32.SetWindowDisplayAffinity(int(widget.winId()), 0x11)  # WDA_EXCLUDEFROMCAPTURE
    except Exception:
        pass


def screen_native_rect(screen):
    """Qt on Windows: screen top-left is in physical px, size is logical. Return physical rect."""
    g, dpr = screen.geometry(), screen.devicePixelRatio()
    return g.x(), g.y(), round(g.width() * dpr), round(g.height() * dpr)


def monitor_for_screen(sct, screen):
    x, y, w, h = screen_native_rect(screen)
    mons = sct.monitors[1:]
    exact = [m for m in mons if m["left"] == x and m["top"] == y]
    if exact:
        return exact[0]
    return min(mons, key=lambda m: abs(m["left"] - x) + abs(m["top"] - y) + abs(m["width"] - w))


def phys_to_logical(px, py):
    """Physical desktop point -> Qt logical point (handles monitors with different scaling)."""
    for scr in QApplication.screens():
        x, y, w, h = screen_native_rect(scr)
        if x <= px < x + w and y <= py < y + h:
            dpr = scr.devicePixelRatio()
            return x + (px - x) / dpr, y + (py - y) / dpr, dpr
    dpr = QApplication.primaryScreen().devicePixelRatio()
    return px / dpr, py / dpr, dpr


def grab(sct, region):
    """region = dict(left, top, width, height) in physical pixels."""
    shot = sct.grab(region)
    return Image.frombytes("RGB", shot.size, shot.rgb)


class Bridge(QObject):
    select_subtitle = pyqtSignal()
    move_overlay = pyqtSignal()
    document = pyqtSignal()
    toggle = pyqtSignal()
    quit = pyqtSignal()
    subtitle_text = pyqtSignal(str, str, object)  # thai, original, hard words (see show_text)
    subtitle_busy = pyqtSignal(bool)       # a new line is being translated
    show_full = pyqtSignal()
    know_word = pyqtSignal(int)
    doc_result = pyqtSignal(str, str)      # thai, original
    status = pyqtSignal(str)


# ---------------------------------------------------------------- region selector
class RegionSelector(QWidget):
    """Full-screen frozen screenshot; drag a box. Calls on_done(rect in physical px) or None."""

    def __init__(self, image: Image.Image, mon: dict, title: str, on_done, screen=None):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool)
        screen = screen or QApplication.primaryScreen()
        self.mon, self.on_done, self.title = mon, on_done, title
        qimg = QImage(image.tobytes(), image.width, image.height, image.width * 3,
                      QImage.Format.Format_RGB888)
        self.pix = QPixmap.fromImage(qimg.copy())
        self.start = self.end = None
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.showFullScreen()
        self.activateWindow()
        self.raise_()

    def paintEvent(self, _):
        p = QPainter(self)
        p.drawPixmap(self.rect(), self.pix)
        p.fillRect(self.rect(), QColor(0, 0, 0, 110))
        if self.start and self.end:
            r = QRect(self.start, self.end).normalized()
            p.drawPixmap(r, self.pix, self._to_px(r))
            p.setPen(QPen(QColor(0, 200, 255), 2))
            p.drawRect(r)
        p.setPen(QColor("white"))
        p.setFont(QFont(THAI_FONT, 16))
        p.drawText(20, 40, self.title + "   (Esc = ยกเลิก)")

    def _to_px(self, r: QRect) -> QRect:
        sx = self.pix.width() / self.width()
        sy = self.pix.height() / self.height()
        return QRect(int(r.x() * sx), int(r.y() * sy), int(r.width() * sx), int(r.height() * sy))

    def mousePressEvent(self, e):
        self.start = self.end = e.position().toPoint()
        self.update()

    def mouseMoveEvent(self, e):
        self.end = e.position().toPoint()
        self.update()

    def mouseReleaseEvent(self, e):
        self.end = e.position().toPoint()
        r = self._to_px(QRect(self.start, self.end).normalized())
        self.close()
        if r.width() > 10 and r.height() > 8:
            self.on_done(r)
        else:
            self.on_done(None)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.close()
            self.on_done(None)


# ---------------------------------------------------------------- subtitle overlay
class SubtitleOverlay(QWidget):
    """Thai subtitle box. Click-through while playing; F7 = move mode (drag, resize, font size)."""
    EDGE = 14  # px near the right edge = resize width
    BASE_FLAGS = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                  | Qt.WindowType.Tool)

    UNAVAILABLE = "unavailable"  # hard-word mode, but Gemini failed for this line

    def __init__(self, cfg, on_saved, known):
        super().__init__(None, self.BASE_FLAGS | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.cfg, self.on_saved = cfg, on_saved
        self.moving = False
        self.drag = None
        self.known = known
        self.last = ("", "", None)    # line on screen now
        self.recall = ("", "", None)  # last real line; F6 works after the subtitle is gone
        self.words = []               # hard words in the box, in Alt+1..3 order
        self.view = ""                # what the box shows: "auto", "words", "full", "busy" or "note"
        self.busy = self.want_full = self.warned = False
        self.label = QLabel(self)
        self.label.setWordWrap(True)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.label)
        self.hide_timer = QTimer(self, singleShot=True, timeout=self.hide)
        self.apply_style()
        exclude_from_capture(self)

    def apply_style(self):
        border = "border: 2px dashed #00C8FF;" if self.moving else ""
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.label.setStyleSheet(f"QLabel {{ color: {self.cfg.get('subtitle_text_color', '#FFF6C8')}; "
                                 "background: rgba(0,0,0,185); border-radius: 8px; "
                                 f"padding: 8px 14px; {border} }}")
        self.label.setFont(QFont(THAI_FONT, int(self.cfg["subtitle_font_size"])))

    # ---- normal display
    def show_text(self, thai, original, words=None):
        """words: None = full translation mode, list = hard words of this line, or UNAVAILABLE."""
        self.last = (thai, original, words)
        if thai:
            self.recall = self.last
        if self.moving:
            return
        if not thai:  # subtitle gone
            if self.isVisible() and self.view in ("words", "full", "note"):
                self.hide_timer.start(4000)  # leave time to read the words
            elif self.view != "busy":
                self.hide()
            return
        if self.want_full:  # F6 was pressed while this line was being translated
            self.want_full = False
            self._show_full()
        elif words is None:
            self._display(self.to_html(thai, original), "auto")
        elif words == self.UNAVAILABLE:
            if not self.warned:  # say it once, not on every line
                self._display(f"ตอนนี้ Gemini ใช้ไม่ได้ เลยไม่มีคำยาก · กด {self.full_key()} = ดูคำแปลเต็มจาก Google", "note")
            self.warned = True
        else:
            self.warned = False
            new = [w for w in words if not self.known.has(w)][:MAX_WORDS]
            if new:
                self.words = new
                self._display(self.words_html(), "words")
            elif self.view != "full":  # nothing hard; do not close a full translation being read
                self.hide()

    def _display(self, text, view):
        self.hide_timer.stop()
        if not self._place(text):
            return
        self.view = view
        self.show()
        self.raise_()
        secs = self.cfg.get("subtitle_hide_after_seconds", 0)
        if secs:
            self.hide_timer.start(int(secs * 1000))

    def hideEvent(self, _):
        if not self.moving:
            self.view = ""

    # ---- hard-word mode
    def full_key(self):
        return (self.cfg.get("hotkey_show_full") or DEFAULT_HOTKEYS["hotkey_show_full"]).upper()

    def words_html(self):
        color = self.cfg.get("subtitle_speaker_color", "#7FD8FF")
        rows = []
        for i, w in enumerate(self.words, 1):
            row = (f'<span style="color:#A8A8B0">{i}.</span> <b><span style="color:{color}">{html.escape(w["word"])}'
                   f'</span></b> = {html.escape(w["meaning"])}')
            if self.known.has(w):
                row = f'<span style="color:#808088">{i}. {html.escape(w["word"])} ✓ รู้แล้ว</span>'
            rows.append(row)
        return "<br>".join(rows)

    def set_busy(self, on):
        self.busy = on
        if not on and self.want_full:  # translation failed
            self.want_full = False
            if self.view == "busy":
                self.hide()

    def toggle_full(self):
        """F6: full translation of the newest line; press again to close."""
        if self.moving:
            return
        if self.isVisible() and self.view in ("full", "busy"):
            self.want_full = False
            self.hide()
        elif self.busy:
            self.want_full = True
            self._display("กำลังแปล...", "busy")
        elif self.recall[0]:
            self._show_full()

    def _show_full(self):
        thai, original, _ = self.recall
        self._display(self.to_html(thai, original, show_original=True), "full")

    def know_word(self, i):
        """Alt+1..3: mark a word as known (press again to undo). Only while the words are visible."""
        if self.moving or not self.isVisible() or self.view != "words" or i > len(self.words):
            return
        self.known.toggle(self.words[i - 1])
        self._display(self.words_html(), "words")

    def to_html(self, thai, original, extra="", show_original=False):
        """Speaker name in its own color; Thai line; optional English original."""
        esc = lambda t: html.escape(t).replace("\n", "<br>")
        name, body = None, thai
        m = SPEAKER_EN.match(original or "")
        if m:
            mt = SPEAKER_ANY.match(thai)
            # use the name as the translator wrote it (Thai name from glossary), else the English one
            name, body = (mt.group(1), mt.group(2)) if mt else (m.group(1), thai)
        out = ""
        if name:
            color = self.cfg.get("subtitle_speaker_color", "#7FD8FF")
            out += f'<span style="color:{color}; font-weight:bold">{esc(name)}:</span> '
        out += esc(body)
        if (show_original or self.cfg.get("subtitle_show_original")) and original:
            out += f'<br><span style="color:#A8A8B0; font-size:small">{esc(original)}</span>'
        return out + extra

    def _place(self, text) -> bool:
        """Set text and position. Returns False when there is nowhere to put it."""
        self.label.setText(text)
        screen = QApplication.primaryScreen()
        geo = screen.geometry()
        custom = self.cfg.get("subtitle_overlay_custom")
        if self.cfg.get("subtitle_overlay_position") == "custom" and custom:
            width = int(custom["w"])
            self.setFixedWidth(width)
            self.adjustSize()
            x, y = int(custom["x"]), int(custom["y"])
        else:
            region = self.cfg.get("subtitle_region")
            if not region:
                return False
            rx, ry, dpr = phys_to_logical(region["left"], region["top"])
            rw, rh = region["width"] / dpr, region["height"] / dpr
            width = int(max(rw, 420))
            self.setFixedWidth(width)
            self.adjustSize()
            oh = self.sizeHint().height()
            x = int(rx + rw / 2 - width / 2)
            if self.cfg.get("subtitle_overlay_position") == "below" or ry - oh - 6 < 0:
                y = int(ry + rh + 6)
            else:
                y = int(ry - oh - 6)
        oh = self.sizeHint().height()
        # keep it on the screen it belongs to (any monitor); if that monitor is gone, use the main one
        target = QApplication.screenAt(QPoint(x + width // 2, y + oh // 2)) or QApplication.screenAt(QPoint(x, y))
        geo = (target or screen).geometry()
        x = max(geo.left(), min(x, geo.right() - width))
        y = max(geo.top(), min(y, geo.bottom() - oh))
        self.setGeometry(x, y, width, oh)
        return True

    # ---- move mode
    def toggle_move(self):
        self.end_move(True) if self.moving else self.start_move()

    def _set_click_through(self, on):
        flags = self.BASE_FLAGS | (Qt.WindowType.WindowTransparentForInput if on else Qt.WindowType(0))
        self.setWindowFlags(flags)
        exclude_from_capture(self)  # window handle may be recreated

    def start_move(self):
        self.hide_timer.stop()
        self.backup = (self.cfg.get("subtitle_overlay_position"), self.cfg.get("subtitle_overlay_custom"),
                       self.cfg["subtitle_font_size"])
        self.moving = True
        self._set_click_through(False)
        self.apply_style()
        thai, orig = self.last[:2] if self.last[0] else ("Leon: ต้านไว้! พวกมันกำลังบุกมาจากทางทิศตะวันออก",
                                                     "Leon: Hold the line! They are coming from the east.")
        self._place(self.to_html(thai, orig, "<br><br>[ลาก = ย้าย · ลากขอบขวา = กว้าง/แคบ · ล้อเมาส์ = ขนาดตัวอักษร]"
                                             "<br>[Enter หรือ F7 = บันทึก · Esc = ยกเลิก]"))
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def end_move(self, save):
        if not self.moving:
            return
        self.moving = False
        self.drag = None
        if save:
            g = self.geometry()
            self.cfg["subtitle_overlay_position"] = "custom"
            self.cfg["subtitle_overlay_custom"] = {"x": g.x(), "y": g.y(), "w": g.width()}
            self.on_saved()
        else:
            pos, custom, font = self.backup
            self.cfg["subtitle_overlay_position"], self.cfg["subtitle_overlay_custom"] = pos, custom
            self.cfg["subtitle_font_size"] = font
        self.unsetCursor()
        self._set_click_through(True)
        self.apply_style()
        self.hide()
        if self.last[0]:
            self.show_text(*self.last)

    def mousePressEvent(self, e):
        if not self.moving:
            return
        p = e.position().toPoint()
        mode = "resize" if p.x() > self.width() - self.EDGE else "move"
        self.drag = (mode, e.globalPosition().toPoint(), self.geometry())

    def mouseMoveEvent(self, e):
        if not self.moving:
            return
        if not self.drag:
            near = e.position().x() > self.width() - self.EDGE
            self.setCursor(Qt.CursorShape.SizeHorCursor if near else Qt.CursorShape.SizeAllCursor)
            return
        mode, start, geo = self.drag
        d = e.globalPosition().toPoint() - start
        if mode == "move":
            self.move(geo.x() + d.x(), geo.y() + d.y())
        else:
            w = max(240, geo.width() + d.x())
            self.setFixedWidth(w)
            self.adjustSize()
            self.resize(w, self.sizeHint().height())

    def mouseReleaseEvent(self, e):
        self.drag = None

    def wheelEvent(self, e):
        if not self.moving:
            return
        step = 1 if e.angleDelta().y() > 0 else -1
        self.cfg["subtitle_font_size"] = max(10, min(60, int(self.cfg["subtitle_font_size"]) + step))
        self.apply_style()
        w = self.width()
        self.adjustSize()
        self.resize(w, self.sizeHint().height())

    def keyPressEvent(self, e):
        if not self.moving:
            return
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.end_move(True)
        elif e.key() == Qt.Key.Key_Escape:
            self.end_move(False)


# ---------------------------------------------------------------- document window
class DocumentWindow(QWidget):
    def __init__(self, cfg):
        super().__init__(None, Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setWindowTitle("แปลเอกสาร  (Esc = ปิด)")
        self.view = QTextBrowser(self)
        self.view.setFont(QFont(THAI_FONT, cfg["document_font_size"]))
        self.view.setStyleSheet("QTextBrowser { background: #1E1E24; color: #F2F2F2; border: none; padding: 10px; }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.view)
        self.resize(720, 560)
        exclude_from_capture(self)

    def show_loading(self):
        self.view.setPlainText("กำลังอ่านและแปล...")
        geo = QApplication.primaryScreen().availableGeometry()
        self.move(geo.center().x() - self.width() // 2, geo.center().y() - self.height() // 2)
        self.show()
        self.raise_()
        self.activateWindow()

    def show_result(self, thai, original):
        esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br>")
        html = f"<div>{esc(thai)}</div>"
        if original:
            html += ("<hr><div style='color:#8A8A95; font-size:small'>ต้นฉบับ:<br>"
                     f"{esc(original)}</div>")
        self.view.setHtml(html)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.hide()


# ---------------------------------------------------------------- subtitle worker
class SubtitleWorker(threading.Thread):
    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        self.enabled = threading.Event()
        self.reset = threading.Event()

    def run(self):
        sct = new_mss()
        tracker, last_frame, readings = SubtitleTracker(), None, []
        while True:
            cfg = self.app.cfg
            time.sleep(1 / max(cfg.get("subtitle_check_per_second", 4), 1))
            region = cfg.get("subtitle_region")
            if not self.enabled.is_set() or not region:
                continue
            if self.reset.is_set():
                self.reset.clear()
                tracker, last_frame = SubtitleTracker(), None
            try:
                img = grab(sct, region)
                frame = np.asarray(img)
                if last_frame is None or not np.array_equal(frame, last_frame):  # same picture: no need to read again
                    readings = ocr.read_subtitle(img, cfg.get("ocr_scale", 2.0))
                    last_frame = frame
                text = tracker.feed(readings, time.time(), cfg.get("subtitle_stable_ms", 300) / 1000)
                if text is None:
                    continue
                if not text:
                    self.app.bridge.subtitle_text.emit("", "", None)
                    continue
                self.app.bridge.subtitle_busy.emit(True)
                try:
                    words = None
                    if self.app.translator.words_mode():
                        thai, words = self.app.translator.translate_words(text)
                        words = SubtitleOverlay.UNAVAILABLE if words is None else words
                    else:
                        thai = self.app.translator.translate(text, subtitle=True)
                    self.app.bridge.subtitle_text.emit(thai, text, words)
                finally:
                    self.app.bridge.subtitle_busy.emit(False)
            except Exception:
                traceback.print_exc()
                time.sleep(1)


# ---------------------------------------------------------------- app
class App:
    def __init__(self):
        self.qt = QApplication(sys.argv)
        self.qt.setQuitOnLastWindowClosed(False)
        self.cfg = load_cfg()
        self.translator = Translator(self.cfg, BASE)
        self.known = KnownWords(BASE / "known_words.json")
        self.bridge = Bridge()
        self.overlay = SubtitleOverlay(self.cfg, lambda: save_cfg(self.cfg), self.known)
        self.docwin = DocumentWindow(self.cfg)
        self.selectors = []
        self.worker = SubtitleWorker(self)

        b = self.bridge
        b.select_subtitle.connect(self.select_subtitle)
        b.document.connect(self.document)
        b.toggle.connect(self.toggle_subtitle)
        b.move_overlay.connect(self.overlay.toggle_move)
        b.quit.connect(self.quit)
        b.subtitle_busy.connect(self.overlay.set_busy)
        b.show_full.connect(self.overlay.toggle_full)
        b.know_word.connect(self.overlay.know_word)
        b.subtitle_text.connect(self.overlay.show_text)
        b.doc_result.connect(self.docwin.show_result)
        b.status.connect(lambda s: self.tray.showMessage("Game Translator", s))

        self._make_tray()
        for key, sig in (("hotkey_select_subtitle", b.select_subtitle), ("hotkey_document", b.document),
                         ("hotkey_toggle_subtitle", b.toggle), ("hotkey_move_overlay", b.move_overlay),
                         ("hotkey_show_full", b.show_full), ("hotkey_quit", b.quit)):
            self._bind(key, self.cfg.get(key) or DEFAULT_HOTKEYS[key], DEFAULT_HOTKEYS[key], sig.emit)
        for i in range(1, MAX_WORDS + 1):  # scan code of the digit row (1 = 2, 2 = 3...): works with a Thai layout too
            self._bind("hotkey_known_modifier", self.cfg.get("hotkey_known_modifier") or "alt", "alt",
                       lambda i=i: b.know_word.emit(i), i + 1)

        self.worker.start()
        if self.cfg.get("subtitle_region"):
            self.worker.enabled.set()
        self.tray.showMessage(
            "Game Translator พร้อมใช้", f"{self.cfg['hotkey_select_subtitle'].upper()} เลือกซับ  ·  "
            f"{self.cfg['hotkey_document'].upper()} แปลเอกสาร  ·  {self.cfg['hotkey_toggle_subtitle'].upper()} เปิด/ปิดซับ  ·  F7 ย้ายกล่องแปล  ·  "
            f"แปลด้วย {self.translator.engine()}")

    def _bind(self, name, hotkey, default, fn, scan_code=None):
        try:
            hotkeys.bind(hotkey, fn, scan_code)
        except ValueError:  # typo in config.json: use the default key
            print(f"{name}: cannot use '{hotkey}', using '{default}'")
            hotkeys.bind(default, fn, scan_code)

    def _make_tray(self):
        pix = QPixmap(64, 64)
        pix.fill(QColor(0, 0, 0, 0))
        p = QPainter(pix)
        p.setBrush(QColor(0, 150, 220))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(0, 0, 64, 64, 14, 14)
        p.setPen(QColor("white"))
        p.setFont(QFont(THAI_FONT, 22, QFont.Weight.Bold))
        p.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "ก")
        p.end()
        ico = BASE / "icon.ico"
        self.tray = QSystemTrayIcon(QIcon(str(ico)) if ico.exists() else QIcon(pix))
        self.tray.setToolTip("Game Translator (EN → TH)")
        menu = QMenu()
        for text, fn in (("เลือกกรอบซับ (F8)", self.select_subtitle), ("แปลเอกสาร (F9)", self.document),
                         ("เปิด/ปิดซับ (F10)", self.toggle_subtitle),
                         ("ย้ายกล่องแปล / ขนาดตัวอักษร (F7)", self.overlay.toggle_move),
                         (f"ดูคำแปลเต็มของซับล่าสุด ({self.overlay.full_key()})", self.overlay.toggle_full),
                         ("ตั้งค่า / ใส่ API key...", self.open_settings),
                         ("ออก", self.quit)):
            act = QAction(text, menu)
            act.triggered.connect(fn)
            menu.addAction(act)
        self.tray.setContextMenu(menu)
        self.menu = menu
        self.tray.show()

    def _select(self, title, on_rect):
        if self.selectors:
            return
        shots = []
        with new_mss() as sct:  # freeze every monitor first, then show a selector on each
            for scr in QApplication.screens():
                mon = monitor_for_screen(sct, scr)
                shots.append((scr, mon, grab(sct, mon)))

        def done(r, mon, img):
            if not self.selectors:
                return  # already finished on another monitor
            others, self.selectors = self.selectors, []
            for sel in others:
                sel.close()
            if r is not None:
                on_rect({"left": mon["left"] + r.x(), "top": mon["top"] + r.y(),
                         "width": r.width(), "height": r.height()}, img.crop((r.x(), r.y(), r.right() + 1, r.bottom() + 1)))
        self.selectors = [RegionSelector(img, mon, title, lambda r, m=mon, i=img: done(r, m, i), scr)
                          for scr, mon, img in shots]
        cursor_screen = QApplication.screenAt(QCursor.pos())
        for sel in self.selectors:  # keyboard focus (Esc) on the monitor with the mouse
            if sel.screen() == cursor_screen:
                sel.activateWindow()
                sel.raise_()

    def select_subtitle(self):
        self.overlay.end_move(False)
        self.overlay.hide()

        def done(region, _img):
            self.cfg["subtitle_region"] = region
            save_cfg(self.cfg)
            self.worker.reset.set()
            self.worker.enabled.set()
            self.bridge.status.emit("เริ่มแปลซับแล้ว")
        self._select("ลากกรอบคลุมบริเวณซับไตเติล", done)

    def toggle_subtitle(self):
        if self.worker.enabled.is_set():
            self.worker.enabled.clear()
            self.overlay.hide()
            self.bridge.status.emit("ปิดแปลซับ")
        elif self.cfg.get("subtitle_region"):
            self.worker.reset.set()
            self.worker.enabled.set()
            self.bridge.status.emit("เปิดแปลซับ")
        else:
            self.select_subtitle()

    def document(self):
        if self.docwin.isVisible():
            self.docwin.hide()
            return

        def done(_region, img):
            self.docwin.show_loading()

            def work():
                try:
                    text = ocr.read_paragraphs(img, self.cfg.get("ocr_scale", 2.0))
                    thai = self.translator.translate(text) if text else "(อ่านตัวอักษรไม่เจอ)"
                    self.bridge.doc_result.emit(thai, text)
                except Exception as e:
                    traceback.print_exc()
                    self.bridge.doc_result.emit(f"เกิดข้อผิดพลาด: {e}", "")
            threading.Thread(target=work, daemon=True).start()
        self._select("ลากกรอบคลุมข้อความที่จะแปล", done)

    def open_settings(self):
        if getattr(self, "settings_dlg", None) and self.settings_dlg.isVisible():
            self.settings_dlg.raise_()
            return

        def saved():
            save_cfg(self.cfg)
            self.overlay.apply_style()
            self.bridge.status.emit(f"บันทึกแล้ว · แปลด้วย {self.translator.engine()}")
        self.settings_dlg = SettingsDialog(self.cfg, self.translator, saved, self.known)
        self.settings_dlg.show()
        self.settings_dlg.activateWindow()

    def quit(self):
        keyboard.unhook_all()
        self.tray.hide()
        self.qt.quit()

    def run(self):
        sys.exit(self.qt.exec())


def already_running() -> bool:
    """Only one copy at a time (two copies = double hotkeys and overlays)."""
    global _mutex
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "GameTranslatorENTH")
    return ctypes.windll.kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS


def selftest():
    """GameTranslator.exe --selftest : check OCR + translation without the UI, result in selftest.txt."""
    from PIL import ImageDraw, ImageFont
    img = Image.new("RGB", (700, 70), (20, 30, 40))
    ImageDraw.Draw(img).text((15, 18), "Hold the line! They are coming from the east.", fill="white",
                             font=ImageFont.truetype("arial.ttf", 26))
    lines = []
    try:
        text = ocr.read_text(img)
        lines.append(f"OCR: {text}")
        lines.append(f"Translate ({load_cfg().get('translator')}): {Translator(load_cfg(), BASE).translate(text)}")
        tracker, readings = SubtitleTracker(), ocr.read_subtitle(img)
        sub = [r for r in (tracker.feed(readings, i * 0.25) for i in range(4)) if r]
        lines.append(f"Subtitle: {sub}")
        lines.append("RESULT: OK" if "line" in text.lower() and len(sub) == 1 else "RESULT: OCR FAILED")
    except Exception:
        lines.append(traceback.format_exc())
        lines.append("RESULT: ERROR")
    (BASE / "selftest.txt").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
        sys.exit(0)
    if already_running():
        ctypes.windll.user32.MessageBoxW(None, "Game Translator เปิดอยู่แล้ว (ดูไอคอน \"ก\" ที่มุมขวาล่าง)",
                                         "Game Translator", 0x40)
        sys.exit(0)
    App().run()

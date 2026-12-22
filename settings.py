"""Settings window: choose free Google or Gemini (own API key), game info for better context."""
import threading

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog, QFormLayout, QGroupBox, QHBoxLayout,
                             QLabel, QLineEdit, QPlainTextEdit, QPushButton, QRadioButton, QSpinBox, QVBoxLayout)


NONE = "(ไม่ใช้)"


class _Sig(QObject):
    done = pyqtSignal(bool, str)
    models = pyqtSignal(bool, object)


class SettingsDialog(QDialog):
    def __init__(self, cfg: dict, translator, on_save, known):
        super().__init__(None, Qt.WindowType.WindowStaysOnTopHint)
        self.cfg, self.translator, self.on_save, self.known = cfg, translator, on_save, known
        self.setWindowTitle("ตั้งค่า Game Translator")
        self.setFont(QFont("Leelawadee UI", 10))
        self.setMinimumWidth(520)

        # --- engine choice
        self.rb_google = QRadioButton("Google แปลฟรี (ไม่ต้องมี key, แปลตรงตัว)")
        self.rb_gemini = QRadioButton("Gemini (ใช้ API key ของคุณเอง, แปลเป็นธรรมชาติ เข้าใจบริบท)")
        grp = QButtonGroup(self)
        grp.addButton(self.rb_google)
        grp.addButton(self.rb_gemini)
        (self.rb_gemini if cfg.get("translator") == "gemini" else self.rb_google).setChecked(True)
        box_engine = QGroupBox("ตัวแปล")
        v = QVBoxLayout(box_engine)
        v.addWidget(self.rb_google)
        v.addWidget(self.rb_gemini)

        # --- gemini options
        self.key = QLineEdit(cfg.get("gemini_api_key", ""))
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("วาง API key จาก aistudio.google.com")
        show = QCheckBox("แสดง")
        show.toggled.connect(lambda on: self.key.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        key_row = QHBoxLayout()
        key_row.addWidget(self.key)
        key_row.addWidget(show)
        self.model = QComboBox()
        self.model.setEditable(True)  # pick from list or type any name
        self.model.addItem(cfg.get("gemini_model", "gemini-2.5-flash"))
        self.btn_models = QPushButton("ดึงรายชื่อโมเดล")
        self.btn_models.clicked.connect(self.fetch_models)
        self.backup = QComboBox()
        self.backup.setEditable(True)
        fb = cfg.get("gemini_fallback_models", [])
        self.backup.addItems([NONE] + ([fb[0]] if fb else []))
        self.backup.setCurrentText(fb[0] if fb else NONE)
        model_row = QHBoxLayout()
        model_row.addWidget(self.model, 1)
        model_row.addWidget(self.btn_models)
        self.game = QLineEdit(cfg.get("game_info", ""))
        self.game.setPlaceholderText("เช่น Mount & Blade, เกมสงครามยุคกลาง")
        self.ctx = QSpinBox()
        self.ctx.setRange(0, 10)
        self.ctx.setValue(int(cfg.get("context_lines", 4)))
        self.btn_test = QPushButton("ทดสอบ key")
        self.btn_test.clicked.connect(self.test)
        self.result = QLabel("")
        self.result.setWordWrap(True)
        self.box_gemini = QGroupBox("Gemini")
        f = QFormLayout(self.box_gemini)
        f.addRow("API key", key_row)
        f.addRow("โมเดล", model_row)
        f.addRow("รุ่นสำรอง (โควตาหมด)", self.backup)
        f.addRow("ชื่อเกม / แนวเกม", self.game)
        f.addRow("จำซับก่อนหน้า (บรรทัด)", self.ctx)
        f.addRow(self.btn_test, self.result)
        self.rb_gemini.toggled.connect(self.box_gemini.setEnabled)
        self.box_gemini.setEnabled(self.rb_gemini.isChecked())

        # --- what to show: full translation or only hard words
        self.mode = QComboBox()
        self.MODES = [("full", "แปลทั้งประโยค"), ("words", "โชว์เฉพาะคำยาก (ต้องใช้ Gemini)")]
        self.level = QComboBox()
        self.LEVELS = [("easy", "เริ่มต้น (โชว์คำเยอะ)"), ("mid", "กลาง"), ("high", "สูง (โชว์เฉพาะคำยากมาก)")]
        for combo, items, cur in ((self.mode, self.MODES, cfg.get("subtitle_mode", "full")),
                                  (self.level, self.LEVELS, cfg.get("english_level", "mid"))):
            combo.addItems([label for _, label in items])
            combo.setCurrentIndex(max(0, combo.findText(dict(items).get(cur, ""))))
        self.btn_known = QPushButton()
        self.btn_known.clicked.connect(self.edit_known)
        self._count_known()
        full_key = (cfg.get("hotkey_show_full") or "f6").upper()
        mod = (cfg.get("hotkey_known_modifier") or "alt").capitalize()
        hint = QLabel(f"{full_key} = ดูคำแปลเต็มของซับล่าสุด · {mod}+1/2/3 = รู้คำนี้แล้ว ไม่ต้องโชว์อีก (กดซ้ำ = ยกเลิก)")
        hint.setStyleSheet("color: gray")
        hint.setWordWrap(True)
        box_mode = QGroupBox("แปลซับแบบไหน")
        fm = QFormLayout(box_mode)
        fm.addRow("โหมด", self.mode)
        fm.addRow("ระดับอังกฤษของคุณ", self.level)
        fm.addRow("คำที่รู้แล้ว", self.btn_known)
        fm.addRow(hint)
        self.rb_gemini.toggled.connect(self._mode_changed)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self._mode_changed()

        # --- subtitle box display
        self.pos = QComboBox()
        self.POS = [("above", "เหนือกรอบซับ"), ("below", "ใต้กรอบซับ"), ("custom", "ตำแหน่งที่ลากไว้เอง (กด F7 เพื่อลาก)")]
        for _, label in self.POS:
            self.pos.addItem(label)
        cur = cfg.get("subtitle_overlay_position", "above")
        self.pos.setCurrentIndex(next((i for i, (k, _) in enumerate(self.POS) if k == cur), 0))
        self.font_size = QSpinBox()
        self.font_size.setRange(10, 60)
        self.font_size.setValue(int(cfg.get("subtitle_font_size", 22)))
        self.show_orig = QCheckBox("แสดงภาษาอังกฤษต้นฉบับใต้คำแปล")
        self.show_orig.setChecked(bool(cfg.get("subtitle_show_original")))
        self.colors = {"subtitle_speaker_color": cfg.get("subtitle_speaker_color", "#7FD8FF"),
                       "subtitle_text_color": cfg.get("subtitle_text_color", "#FFF6C8")}
        self.color_btns = {}
        color_row = QHBoxLayout()
        for k, label in (("subtitle_speaker_color", "สีชื่อคนพูด"), ("subtitle_text_color", "สีคำแปล")):
            btn = QPushButton(label)
            btn.clicked.connect(lambda _, k=k: self.pick_color(k))
            self.color_btns[k] = btn
            color_row.addWidget(btn)
        color_row.addStretch()
        self._paint_color_btns()
        box_view = QGroupBox("กล่องคำแปลซับ")
        fv = QFormLayout(box_view)
        fv.addRow("ตำแหน่ง", self.pos)
        fv.addRow("ขนาดตัวอักษร", self.font_size)
        fv.addRow("สี", color_row)
        fv.addRow("", self.show_orig)

        # --- buttons
        save = QPushButton("บันทึก")
        save.setDefault(True)
        save.clicked.connect(self.save)
        cancel = QPushButton("ยกเลิก")
        cancel.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(save)
        row.addWidget(cancel)

        note = QLabel("key เก็บอยู่ในไฟล์ config.json ในเครื่องนี้เท่านั้น อย่าแชร์ไฟล์นี้ให้คนอื่น")
        note.setStyleSheet("color: gray")
        note.setWordWrap(True)

        lay = QVBoxLayout(self)
        lay.addWidget(box_engine)
        lay.addWidget(self.box_gemini)
        lay.addWidget(box_mode)
        lay.addWidget(box_view)
        lay.addWidget(note)
        lay.addLayout(row)

        self.sig = _Sig()
        self.sig.done.connect(self._tested)
        self.sig.models.connect(self._got_models)

    def _mode_changed(self, *_):
        gemini = self.rb_gemini.isChecked()
        self.mode.setEnabled(gemini)
        self.level.setEnabled(gemini and self.mode.currentIndex() == 1)

    def _count_known(self):
        self.btn_known.setText(f"ดู / แก้ไข ({len(self.known.words)} คำ)")

    def edit_known(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("คำที่รู้แล้ว (บรรทัดละคำ ลบบรรทัด = โชว์คำนั้นอีก)")
        dlg.resize(420, 420)
        edit = QPlainTextEdit("\n".join(sorted(self.known.words)))
        ok = QPushButton("บันทึก")
        ok.clicked.connect(dlg.accept)
        lay = QVBoxLayout(dlg)
        lay.addWidget(edit)
        lay.addWidget(ok)
        if dlg.exec():
            self.known.replace(edit.toPlainText().splitlines())
            self._count_known()

    def fetch_models(self):
        key = self.key.text().strip()
        if not key:
            self._show(False, "ใส่ key ก่อน แล้วค่อยดึงรายชื่อโมเดล")
            return
        self.btn_models.setEnabled(False)
        self._show(None, "กำลังดึงรายชื่อโมเดล...")

        def work():
            try:
                self.sig.models.emit(True, self.translator.list_models(key))
            except Exception as e:
                self.sig.models.emit(False, str(e)[:300])
        threading.Thread(target=work, daemon=True).start()

    def _got_models(self, ok, data):
        self.btn_models.setEnabled(True)
        if not ok:
            self._show(False, f"ดึงไม่ได้: {data}")
            return
        current = self.model.currentText()
        self.model.clear()
        self.model.addItems(data)
        self.model.setCurrentText(current if current in data else
                                 next((m for m in data if "flash" in m and "lite" not in m), data[0] if data else current))
        cur_b = self.backup.currentText()
        self.backup.clear()
        self.backup.addItems([NONE] + data)
        self.backup.setCurrentText(cur_b)
        self._show(True, f"พบ {len(data)} โมเดล · แนะนำรุ่นที่มีคำว่า flash")
        self.model.showPopup()

    def _show(self, ok, text):
        self.result.setStyleSheet("" if ok is None else ("color: #1a8f3a" if ok else "color: #c62828"))
        self.result.setText(text)

    def test(self):
        key, model = self.key.text().strip(), self.model.currentText().strip()
        if not key:
            self.result.setText("ยังไม่ได้ใส่ key")
            return
        self.btn_test.setEnabled(False)
        self.result.setStyleSheet("")
        self.result.setText("กำลังทดสอบ...")

        def work():
            try:
                self.sig.done.emit(True, self.translator.test_gemini(key, model))
            except Exception as e:
                self.sig.done.emit(False, str(e)[:300])
        threading.Thread(target=work, daemon=True).start()

    def _tested(self, ok, text):
        self.btn_test.setEnabled(True)
        self.result.setStyleSheet("color: #1a8f3a" if ok else "color: #c62828")
        self.result.setText(f"ใช้ได้: \"Hold the line!...\" → {text}" if ok else f"ใช้ไม่ได้: {text}")

    def pick_color(self, k):
        c = QColorDialog.getColor(QColor(self.colors[k]), self, "เลือกสี")
        if c.isValid():
            self.colors[k] = c.name()
            self._paint_color_btns()

    def _paint_color_btns(self):
        for k, btn in self.color_btns.items():
            btn.setStyleSheet(f"QPushButton {{ color: {self.colors[k]}; background: #000; font-weight: bold;"
                              " padding: 4px 12px; }")

    def save(self):
        if self.rb_gemini.isChecked() and not self.key.text().strip():
            self.result.setStyleSheet("color: #c62828")
            self.result.setText("เลือก Gemini ต้องใส่ key ก่อน")
            return
        self.cfg["translator"] = "gemini" if self.rb_gemini.isChecked() else "google"
        self.cfg["gemini_api_key"] = self.key.text().strip()
        self.cfg["gemini_model"] = self.model.currentText().strip() or "gemini-2.5-flash"
        b = self.backup.currentText().strip()
        self.cfg["gemini_fallback_models"] = [] if b in ("", NONE) or b == self.cfg["gemini_model"] else [b]
        self.cfg["subtitle_mode"] = self.MODES[self.mode.currentIndex()][0]
        self.cfg["english_level"] = self.LEVELS[self.level.currentIndex()][0]
        self.cfg["game_info"] = self.game.text().strip()
        self.cfg["context_lines"] = self.ctx.value()
        pos = self.POS[self.pos.currentIndex()][0]
        if pos == "custom" and not self.cfg.get("subtitle_overlay_custom"):
            pos = "above"  # nothing dragged yet
        self.cfg["subtitle_overlay_position"] = pos
        self.cfg["subtitle_font_size"] = self.font_size.value()
        self.cfg["subtitle_show_original"] = self.show_orig.isChecked()
        self.cfg.update(self.colors)
        self.on_save()
        self.accept()

"""
settings_view.py
~~~~~~~~~~~~~~~~
Ayarlar ekranı. Kamera ve haritanın yerine açılır; telemetri, uçuş komutları ve
ACİL DURDUR görünür kalır.

Değerler yazılınca hemen Pixhawk'a gitmez: "bekleyen değişiklik" olur, Değişiklikler
sayfasında gözden geçirilip topluca yazılır.
"""

from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QProgressBar, QScrollArea, QStackedWidget, QTableView, QTextBrowser,
    QVBoxLayout, QWidget,
)
from serial.tools import list_ports

import config
import link_crypto
import theme
from param_pages import CONTEST_PAGE, FLIGHT_PAGE, MOTOR_PAGE, PID_TABLES, SAFETY_PAGE
from params import ParamClient, ParamStore
from theme import button, num, set_prop


def label(text: str, role: str = "") -> QLabel:
    lab = QLabel(text)
    if role:
        lab.setProperty("role", role)
    return lab


def bit_names(meta: dict) -> list[tuple[int, str]]:
    return sorted((int(k), v) for k, v in meta.get("b", {}).items() if k.isdigit())


# ----------------------------------------------------------------------
# Tek parametre düzenleyicisi
# ----------------------------------------------------------------------
class _Wheelless(QComboBox):
    """Sayfa kaydırılırken üstünden geçen tekerlek değeri değiştirmesin."""

    def wheelEvent(self, e):
        e.ignore()


class ParamEditor(QWidget):
    """Seçenekli parametrede açılır liste, diğerlerinde sayı kutusu."""

    def __init__(self, view: "SettingsView", name: str, width: int):
        super().__init__()
        self.view, self.store, self.name = view, view.store, name
        self.edit = self.combo = None
        self._invalid = False
        meta = self.store.meta(name)
        self._values: list[float] = []
        if name in self.store.values and not meta.get("b"):
            opts = sorted((float(k), v) for k, v in meta.get("v", {}).items())
            if opts and self.store.current(name) in [o[0] for o in opts]:
                self._values = [o[0] for o in opts]

        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        if self._values:
            self.combo = _Wheelless()
            self.combo.addItems([f"{v:g}  {text}" for v, text in opts])
            self.combo.activated.connect(self.pick)
            self.input = self.combo
        else:
            self.edit = QLineEdit()
            self.edit.setProperty("num", "true")
            self.edit.textEdited.connect(self.typed)
            self.edit.editingFinished.connect(self._leave)
            self.input = self.edit
        self.input.setFixedWidth(width)
        self.input.setAccessibleName(name)
        self.input.installEventFilter(self)
        box.addWidget(self.input)
        self.refresh()

    def eventFilter(self, _obj, event):
        if event.type() in (event.Type.FocusIn, event.Type.Enter):
            self.view.show_help(self.name)
        return False

    def pick(self, index: int):
        self.view.stage(self.name, self._values[index])
        self._paint()
        self.view.show_help(self.name)

    def typed(self, text: str):
        try:
            value = self.store.parse(self.name, text)
        except ValueError as e:
            self._invalid = True
            set_prop(self.edit, "state", "error")
            return self.view.show_help(self.name, error=str(e))
        self._invalid = False
        self.view.stage(self.name, value)
        self._paint()
        self.view.show_help(self.name)

    def _leave(self):
        if self._invalid:   # geçersiz metin kutuda kalıp yazılmış sanılmasın
            self.refresh()

    def _paint(self):
        changed = self.name in self.store.staged
        warn    = changed and self.store.warnings(self.name, self.store.staged[self.name])
        set_prop(self.input, "state", "error" if self.name in self.store.errors else
                 "warn" if warn else "changed" if changed else "")

    def refresh(self):
        self._invalid = False
        known = self.name in self.store.values
        if self.combo:
            value = self.store.current(self.name)
            self.combo.setCurrentIndex(self._values.index(value) if value in self._values else -1)
        else:
            self.edit.setText(self.store.text(self.name) if known else "yok")
        self.input.setEnabled(known and not self.store.meta(self.name).get("ro"))
        self._paint()


# ----------------------------------------------------------------------
# Tablo modelleri
# ----------------------------------------------------------------------
class ParamModel(QAbstractTableModel):
    HEADERS = ("Ad", "Değer", "Birim", "Açıklama")

    def __init__(self, store: ParamStore):
        super().__init__()
        self.store = store
        self.names: list[str] = []
        self._index: list[tuple[str, str]] = []

    def reload(self):
        s = self.store
        self._index = [(n, f"{n} {s.meta(n).get('n', '')} {s.meta(n).get('d', '')}".lower())
                       for n in sorted(s.values)]

    def filter(self, text: str):
        words = text.lower().split()
        hits  = [n for n, hay in self._index if all(w in hay for w in words)]
        if words:   # adında geçenler, yalnızca açıklamasında geçenlerden önce
            hits.sort(key=lambda n: not all(w in n.lower() for w in words))
        self.beginResetModel()
        self.names = hits
        self.endResetModel()

    def rowCount(self, _parent=QModelIndex()):
        return len(self.names)

    def columnCount(self, _parent=QModelIndex()):
        return len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        n, c = self.names[index.row()], index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            m = self.store.meta(n)
            return (n, self.store.text(n), m.get("u", ""), m.get("n", ""))[c]
        if role == Qt.ItemDataRole.FontRole and c < 2:
            return num(12)
        if role == Qt.ItemDataRole.ForegroundRole:
            if n in self.store.staged:
                return QColor(theme.ACCENT)
            return QColor(theme.MUTED if c >= 2 else theme.TEXT)
        return None


class ChangeModel(QAbstractTableModel):
    HEADERS = ("Ad", "Pixhawk'ta", "Yeni", "Not")

    def __init__(self, store: ParamStore):
        super().__init__()
        self.store = store
        self.rows: list[tuple] = []

    def reload(self):
        self.beginResetModel()
        self.rows = []
        for n in sorted(self.store.staged):
            notes = self.store.warnings(n, self.store.staged[n])
            color = theme.WARN if notes else theme.TEXT
            if self.store.meta(n).get("rb"):
                notes.append("yeniden başlatma ister")
            if n in self.store.errors:
                notes.insert(0, f"Yazılamadı: {self.store.errors[n]}")
                color = theme.ERROR
            self.rows.append((n, self.store.texts[n], self.store.text(n), "; ".join(notes), color))
        self.endResetModel()

    def rowCount(self, _parent=QModelIndex()):
        return len(self.rows)

    def columnCount(self, _parent=QModelIndex()):
        return 4

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return row[index.column()]
        if role == Qt.ItemDataRole.FontRole and index.column() < 3:
            return num(13)
        if role == Qt.ItemDataRole.ForegroundRole:
            return QColor(row[4])
        return None


def make_table(model, widths) -> QTableView:
    t = QTableView()
    t.setModel(model)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(29)
    t.setShowGrid(False)
    t.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
    t.setWordWrap(False)
    head = t.horizontalHeader()
    head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    head.setHighlightSections(False)
    for i, w in enumerate(widths):
        t.setColumnWidth(i, w)
    head.setSectionResizeMode(len(widths), QHeaderView.ResizeMode.Stretch)
    return t


# ----------------------------------------------------------------------
# Sayfalar
# ----------------------------------------------------------------------
class Page(QWidget):
    def __init__(self, view: "SettingsView"):
        super().__init__()
        self.view, self.store = view, view.store
        self.editors: list[ParamEditor] = []

    def refresh(self):
        for e in self.editors:
            e.refresh()

    def scroll_body(self) -> QVBoxLayout:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        body = QVBoxLayout(inner)
        body.setContentsMargins(24, 20, 24, 24)
        body.setSpacing(0)
        area.setWidget(inner)
        outer.addWidget(area)
        return body


class FormPage(Page):
    """Bölümlere ayrılmış, iki sütunlu parametre formu."""

    def __init__(self, view, sections):
        super().__init__(view)
        body = self.scroll_body()
        for i, (title, fields) in enumerate(sections):
            if i:
                body.addSpacing(28)
            body.addWidget(label(title, "heading"))
            body.addSpacing(10)
            grid = QGridLayout()
            grid.setHorizontalSpacing(8)
            grid.setVerticalSpacing(10)
            for n, (name, text) in enumerate(fields):
                r, c = n // 2, (n % 2) * 4
                names = QVBoxLayout()
                names.setSpacing(0)
                names.addWidget(label(text))
                names.addWidget(label(name, "code"))
                holder = QWidget()
                holder.setLayout(names)
                names.setContentsMargins(0, 0, 0, 0)
                holder.setFixedWidth(158)
                editor = ParamEditor(view, name, 160)
                unit = label(self.store.meta(name).get("u", ""), "muted")
                unit.setFixedWidth(38)
                grid.addWidget(holder, r, c)
                grid.addWidget(editor, r, c + 1)
                grid.addWidget(unit, r, c + 2)
                self.editors.append(editor)
            grid.setColumnMinimumWidth(3, 12)
            grid.setColumnStretch(8, 1)
            body.addLayout(grid)
        body.addStretch(1)


class PidPage(Page):
    def __init__(self, view):
        super().__init__(view)
        body = self.scroll_body()
        self.link = QCheckBox("Roll'a yazdığımı Pitch'e de uygula")
        body.addWidget(self.link)
        for title, cols, rows in PID_TABLES:
            body.addSpacing(24)
            body.addWidget(label(title, "heading"))
            body.addSpacing(6)
            grid = QGridLayout()
            grid.setHorizontalSpacing(6)
            grid.setVerticalSpacing(6)
            grid.setColumnMinimumWidth(0, 96)
            for c, col in enumerate(cols, 1):
                head = label(col, "muted")
                head.setAlignment(Qt.AlignmentFlag.AlignCenter)
                grid.addWidget(head, 0, c)
            for r, (text, names) in enumerate(rows, 1):
                grid.addWidget(label(text), r, 0)
                for c, name in enumerate(names, 1):
                    editor = ParamEditor(view, name, 77)
                    grid.addWidget(editor, r, c)
                    self.editors.append(editor)
            grid.setColumnStretch(len(cols) + 1, 1)
            body.addLayout(grid)
        body.addStretch(1)

    def on_stage(self, name: str, value: float):
        """Roll/Pitch bağlantısı açıksa Pitch'teki eşini de değiştirir."""
        if not self.link.isChecked():
            return
        twin = (name.replace("_RLL_", "_PIT_") if "_RLL_" in name else
                "ATC_ACCEL_P_MAX" if name == "ATC_ACCEL_R_MAX" else None)
        if twin in self.store.values:
            self.store.stage(twin, value)
            for e in self.editors:
                if e.name == twin:
                    e.refresh()


class AllPage(Page):
    """Tüm parametreler: aranabilir liste + seçilenin açıklaması ve düzenleyicisi."""

    def __init__(self, view):
        super().__init__(view)
        grid = QGridLayout(self)
        grid.setContentsMargins(16, 14, 16, 14)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(0, 5)
        grid.setColumnStretch(1, 3)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Ad veya açıklama ara: PID, RTL, failsafe...")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedHeight(36)
        self.search.textChanged.connect(lambda _t: self._timer.start())
        self.count = label("", "muted")
        self.model = ParamModel(self.store)
        self.table = make_table(self.model, (190, 92, 66))
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._selected())
        self.detail = QWidget()
        self._detail_box = QVBoxLayout(self.detail)
        self._detail_box.setContentsMargins(0, 0, 0, 0)
        grid.addWidget(self.search, 0, 0)
        grid.addWidget(self.count, 0, 1)
        grid.addWidget(self.table, 1, 0)
        grid.addWidget(self.detail, 1, 1)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self.apply_filter)
        self.shown: str | None = None
        self.refresh()

    def refresh(self):
        self.model.reload()
        self.apply_filter()
        if self.shown in self.store.values:
            self._show(self.shown)

    def apply_filter(self):
        self.model.filter(self.search.text())
        self.count.setText(f"{len(self.model.names)} / {len(self.store.values)} parametre")

    def update_row(self, name: str):
        if name in self.model.names:
            r = self.model.names.index(name)
            self.model.dataChanged.emit(self.model.index(r, 0), self.model.index(r, 3))

    def _selected(self):
        rows = self.table.selectionModel().selectedRows()
        if rows and self.model.names[rows[0].row()] != self.shown:
            self._show(self.model.names[rows[0].row()])

    def _show(self, name: str):
        self.shown = name
        while self._detail_box.count():
            w = self._detail_box.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.editors = []
        m, box = self.store.meta(name), self._detail_box

        head = label(name)
        head.setStyleSheet(f'font-family: "{theme.NUM_FAMILY}"; font-size: 17px; font-weight: 700;')
        box.addWidget(head)
        if m.get("n"):
            sub = label(m["n"], "muted")
            sub.setWordWrap(True)
            box.addWidget(sub)
        editor = ParamEditor(self.view, name, 240)
        self.editors.append(editor)
        box.addWidget(editor, 0, Qt.AlignmentFlag.AlignLeft)

        facts = [f"Şu an Pixhawk'ta: {self.store.texts[name]} {m.get('u', '')}".rstrip()]
        if "r" in m:
            facts.append(f"Önerilen aralık: {m['r'][0]:g} – {m['r'][1]:g}")
        if m.get("rb"):
            facts.append("Etkin olması için Pixhawk yeniden başlatılmalı")
        if m.get("ro"):
            facts.append("Salt okunur")
        box.addWidget(label("\n".join(facts)))

        if m.get("b") and not m.get("ro"):
            box.addWidget(self._bitmask(name, bit_names(m), editor))
        text = QTextBrowser()
        text.setPlainText(m.get("d") or "Bu parametre için açıklama yok (4.6.3 listesinde bulunmuyor).")
        box.addWidget(text, 1)

    def _bitmask(self, name, bits, editor) -> QWidget:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFixedHeight(min(210, 28 * len(bits) + 16))
        inner = QWidget()
        box = QVBoxLayout(inner)
        box.setContentsMargins(4, 4, 4, 4)
        box.setSpacing(4)
        current = int(self.store.current(name))

        def toggle(bit, on):
            value = int(self.store.current(name))
            self.view.stage(name, float(value | (1 << bit) if on else value & ~(1 << bit)))
            editor.refresh()

        for bit, text in bits:
            check = QCheckBox(text)
            check.setChecked(bool(current >> bit & 1))
            check.toggled.connect(lambda on, b=bit: toggle(b, on))
            box.addWidget(check)
        area.setWidget(inner)
        return area


class ChangesPage(Page):
    def __init__(self, view):
        super().__init__(view)
        box = QVBoxLayout(self)
        box.setContentsMargins(16, 14, 16, 14)
        box.setSpacing(12)
        self.model = ChangeModel(self.store)
        self.table = make_table(self.model, (200, 110, 110))
        box.addWidget(self.table, 1)
        self.armed_ok = QCheckBox("Araç ARM: uçarken yazmayı kabul ediyorum")
        self.armed_ok.setStyleSheet(f"color: {theme.ERROR}; font-weight: 700;")
        self.armed_ok.toggled.connect(lambda _on: self.update_buttons())
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(button("Seçileni geri al", self._revert_selected, icon_name="undo-2"))
        row.addWidget(button("Hepsini geri al", self._revert_all, "ghost"))
        row.addStretch(1)
        row.addWidget(self.armed_ok)
        self.write = button("", self.do_write, "primary", "upload", 40)
        row.addWidget(self.write)
        box.addLayout(row)

    def refresh(self):
        self.model.reload()
        self.update_buttons()

    def update_buttons(self):
        n, armed = len(self.store.staged), self.view.is_armed()
        self.armed_ok.setVisible(armed)
        if not armed and self.armed_ok.isChecked():
            self.armed_ok.setChecked(False)
        self.write.setText(f"Pixhawk'a yaz ({n})" if n else "Değişiklik yok")
        self.write.setEnabled(bool(n and not self.view.client.busy
                                   and (not armed or self.armed_ok.isChecked())))

    def _revert_selected(self):
        for name in [self.model.rows[i.row()][0] for i in self.table.selectionModel().selectedRows()]:
            self.store.revert(name)
        self.view.staged_changed(refresh_page=True)

    def _revert_all(self):
        self.store.revert()
        self.view.staged_changed(refresh_page=True)

    def do_write(self):
        self.view.client.write(sorted(self.store.staged), self.armed_ok.isChecked())


class ContestPage(Page):
    """Şartnamenin istediği parametreler, şu anki durumları ve tek tuşla düzeltme."""

    def __init__(self, view):
        super().__init__(view)
        self._checks = []     # (parametre, olması gereken, durum etiketi)
        body = self.scroll_body()
        head = QHBoxLayout()
        self.summary = label("", "heading")
        self.fix_btn = button("Hepsini uygun yap", self.fix, "primary", height=36)
        head.addWidget(self.summary)
        head.addStretch(1)
        head.addWidget(self.fix_btn)
        body.addLayout(head)
        for title, fields in CONTEST_PAGE:
            body.addSpacing(24)
            body.addWidget(label(title, "heading"))
            body.addSpacing(10)
            grid = QGridLayout()
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(14)
            for r, (name, text, want, why) in enumerate(fields):
                names = QVBoxLayout()
                names.setSpacing(0)
                names.addWidget(label(text))
                names.addWidget(label(name, "code"))
                grid.addLayout(names, r, 0)
                editor = ParamEditor(view, name, 190)
                self.editors.append(editor)
                grid.addWidget(editor, r, 1)
                state = label("")
                grid.addWidget(state, r, 2)
                reason = label(why, "muted")
                reason.setWordWrap(True)
                grid.addWidget(reason, r, 3)
                self._checks.append((name, want, state))
            grid.setColumnMinimumWidth(0, 190)
            grid.setColumnMinimumWidth(2, 130)
            grid.setColumnStretch(3, 1)
            body.addLayout(grid)
        body.addStretch(1)
        self.on_stage()

    def _value(self, name):
        return self.store.current(name) if name in self.store.values else None

    def on_stage(self, *_):
        wrong = 0
        for name, want, state in self._checks:
            value = self._value(name)
            if name.endswith("_PIN"):
                bad, need = value is None or value < 0, "Çıkış seç"
            else:
                bad, need = value != want, f"{want} olmalı"
            wrong += bad
            text = "Pixhawk'ta yok" if value is None else need if bad else "Uygun"
            state.setText(text)
            state.setStyleSheet(f"color: {theme.WARN if bad else theme.OK}; font-weight: 700;")
        self.summary.setText(f"{wrong} değer düzeltilmeli" if wrong else "Parametreler yarışmaya uygun")
        self.fix_btn.setEnabled(any(want is not None and self._value(n) not in (None, want)
                                    for n, want, _ in self._checks))

    def refresh(self):
        super().refresh()
        self.on_stage()

    def fix(self):
        for name, want, _ in self._checks:
            if want is not None and self._value(name) not in (None, want):
                self.view.stage(name, float(want))
        self.refresh()


class ConnectionPage(Page):
    BAUDS = ["38400", "57600", "115200"]

    def __init__(self, view):
        super().__init__(view)
        body = self.scroll_body()
        body.addWidget(label("Bu bilgisayarın bağlantıları", "heading"))
        body.addSpacing(8)
        self.port = QComboBox()
        self.port.setEditable(True)
        self.baud = QComboBox()
        self.baud.setEditable(True)
        self.baud.addItems(self.BAUDS)
        self.baud.setCurrentText(str(config.SIK_BAUD))
        self.url = QLineEdit(config.RPI_STREAM_URL)
        for text, w in (("Radyo portu", self.port), ("Radyo hızı (baud)", self.baud),
                        ("Kamera adresi", self.url)):
            body.addSpacing(10)
            body.addWidget(label(text, "muted"))
            body.addSpacing(3)
            w.setFixedWidth(380)
            body.addWidget(w)
        body.addSpacing(20)
        body.addWidget(button("Kaydet ve bağlan", self.save, "primary", height=40), 0,
                       Qt.AlignmentFlag.AlignLeft)
        self.note = label("")
        body.addSpacing(8)
        body.addWidget(self.note)
        body.addSpacing(24)
        body.addWidget(label("Telemetri şifrelemesi", "heading"))
        body.addSpacing(8)
        self.key_note = label("")
        self.key_note.setWordWrap(True)
        self.key_note.setMaximumWidth(560)
        body.addWidget(self.key_note)
        body.addSpacing(10)
        self.key_btn = button("Anahtar oluştur", self.create_key, height=38)
        body.addWidget(self.key_btn, 0, Qt.AlignmentFlag.AlignLeft)
        body.addStretch(1)

    def create_key(self):
        try:
            link_crypto.create_key()
        except OSError as e:
            return self.key_note.setText(f"Anahtar yazılamadı: {e.strerror}")
        self.view.on_connection_saved()
        self.refresh()

    def refresh(self):
        exists = link_crypto.KEY_FILE.exists()
        self.key_btn.setVisible(not exists)
        self.key_note.setText(
            "Açık. link.key dosyasının aynısı RPi'de rp5_codes klasöründe olmalı; yoksa radyo "
            "\"Anahtar uymuyor\" gösterir." if exists else
            "Kapalı. Yarışmada uçtan uca şifreli telemetri zorunlu. Anahtarı oluştur, sonra program "
            "klasöründeki link.key dosyasını RPi'de rp5_codes klasörüne kopyala ve RPi'yi yeniden başlat.")
        ports = [p.device for p in list_ports.comports()]
        if config.SIK_PORT not in ports:
            ports.insert(0, config.SIK_PORT)
        self.port.clear()
        self.port.addItems(ports)
        self.port.setCurrentText(config.SIK_PORT)

    def save(self):
        port, baud, url = (self.port.currentText().strip(), self.baud.currentText().strip(),
                           self.url.text().strip())
        error = ("Port boş olamaz" if not port else
                 "Radyo hızı pozitif bir sayı olmalı" if not baud.isdigit() or not int(baud) else
                 "Kamera adresi http:// ile başlamalı"
                 if not url.startswith(("http://", "https://")) else None)
        if not error:
            try:
                config.save_settings(port, int(baud), url)
            except OSError as e:
                error = f"Kaydedilemedi: {e.strerror}"
        self.note.setText(error or "Kaydedildi, bağlanılıyor")
        self.note.setStyleSheet(f"color: {theme.ERROR if error else theme.OK};")
        if not error:
            self.view.on_connection_saved()


# ----------------------------------------------------------------------
# Ana görünüm
# ----------------------------------------------------------------------
class SettingsView(QFrame):
    PAGES = (
        ("connection", "Bağlantı",             ConnectionPage),
        ("contest",    "Yarışma",              ContestPage),
        ("pid",        "PID",                  PidPage),
        ("flight",     "Uçuş ve iniş",         lambda v: FormPage(v, FLIGHT_PAGE)),
        ("safety",     "Güvenlik",             lambda v: FormPage(v, SAFETY_PAGE)),
        ("motor",      "Motor, mıknatıs, filtre", lambda v: FormPage(v, MOTOR_PAGE)),
        ("all",        "Tüm parametreler",     AllPage),
        ("changes",    "Değişiklikler",        ChangesPage),
    )
    EMPTY_TEXT = "Bu sayfa Pixhawk'taki değerlerle dolar. Önce parametreleri oku."

    def __init__(self, send, is_armed, on_connection_saved, on_reboot):
        """
        send(obj) → id     : parametre mesajı gönderir (uçuş komutlarından ayrı kanal)
        is_armed() → bool  : son bilinen ARM durumu; asıl denetimi bridge yapar
        """
        super().__init__()
        self.setProperty("surface", "panel")
        self.store  = ParamStore()
        self.client = ParamClient(self.store, send, self._client_changed)
        self.is_armed, self.on_connection_saved = is_armed, on_connection_saved
        self.pages: dict[str, Page] = {}
        self._names = None
        self.current = "pid"

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        nav = QFrame()
        nav.setProperty("surface", "bg")
        nav.setFixedWidth(196)
        side = QVBoxLayout(nav)
        side.setContentsMargins(8, 16, 8, 8)
        side.setSpacing(2)
        title = label("Ayarlar")
        title.setStyleSheet("font-size: 22px; font-weight: 700; padding: 0 0 8px 12px;")
        side.addWidget(title)
        self.nav, group = {}, QButtonGroup(self)
        for key, text, _ in self.PAGES:
            b = button(text, lambda k=key: self.show_page(k), "nav", height=38)
            b.setCheckable(True)
            group.addButton(b)
            side.addWidget(b)
            self.nav[key] = b
        side.addStretch(1)
        root.addWidget(nav)

        right = QVBoxLayout()
        right.setSpacing(0)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        right.addWidget(self._build_footer(on_reboot))
        root.addLayout(right, 1)

        self.empty = QWidget()
        box = QVBoxLayout(self.empty)
        box.addStretch(2)
        self.empty_text = label(self.EMPTY_TEXT)
        self.empty_text.setStyleSheet("font-size: 18px;")
        self.empty_btn = button("Pixhawk'tan oku", self.client.read, "primary", height=42)
        box.addWidget(self.empty_text, 0, Qt.AlignmentFlag.AlignHCenter)
        box.addSpacing(14)
        box.addWidget(self.empty_btn, 0, Qt.AlignmentFlag.AlignHCenter)
        box.addStretch(3)
        self.stack.addWidget(self.empty)

        self.show_page("pid")
        self.staged_changed()
        self._client_changed("state")

    def _build_footer(self, on_reboot) -> QWidget:
        foot = QFrame()
        foot.setProperty("surface", "bg")
        box = QVBoxLayout(foot)
        box.setContentsMargins(16, 8, 16, 10)
        box.setSpacing(6)
        self.help = label("")
        self.help.setWordWrap(True)
        self.help.setFixedHeight(40)
        self.help.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        box.addWidget(self.help)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(3)
        box.addWidget(self.bar)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.state = label("")
        row.addWidget(self.state, 1)
        self.reboot_btn = button("Pixhawk'ı yeniden başlat", on_reboot, "danger")
        self.read_btn   = button("Yeniden oku", self.client.read)
        self.load_btn   = button("Dosyadan yükle", self._load_file)
        self.save_btn   = button("Dosyaya kaydet", self._save_file)
        self.review     = button("", lambda: self.show_page("changes"), "primary")
        for b in (self.reboot_btn, self.read_btn, self.load_btn, self.save_btn, self.review):
            row.addWidget(b)
        box.addLayout(row)
        return foot

    # ---------------- yardım satırı
    def show_help(self, name: str, error: str | None = None):
        m, color = self.store.meta(name), theme.MUTED
        if error:
            text, color = f"{name}: {error}", theme.ERROR
        elif name not in self.store.values:
            text = f"{name}: bu Pixhawk'ta yok (sürümü farklı veya özellik kapalı)."
        else:
            text = f"{name}: {m.get('d') or m.get('n') or 'açıklama yok'}"
            text = text if len(text) <= 260 else text[:257] + "..."
            if "r" in m:
                text += f"  [{m['r'][0]:g} – {m['r'][1]:g}{' ' + m['u'] if m.get('u') else ''}]"
            warn = (self.store.warnings(name, self.store.staged[name])
                    if name in self.store.staged else [])
            if warn:
                text, color = f"Dikkat: {'; '.join(warn)}.  {text}", theme.WARN
        self.help.setText(text)
        self.help.setStyleSheet(f"color: {color}; font-size: 14px;")

    # ---------------- sayfa geçişi
    def show_page(self, key: str):
        self.current = key
        self.nav[key].setChecked(True)
        self.help.setText("")
        # Değişiklikler sayfasının kendi "yaz" düğmesi var; iki birincil düğme yan yana durmasın
        self.review.setVisible(key != "changes")
        if key != "connection" and not self.store.values:
            return self.stack.setCurrentWidget(self.empty)
        page = self.pages.get(key)
        if page is None:
            page = self.pages[key] = next(f for k, _, f in self.PAGES if k == key)(self)
            self.stack.addWidget(page)
        page.refresh()
        self.stack.setCurrentWidget(page)

    def on_open(self):
        """Ekran açıldığında: daha önce okunmadıysa listeyi al (RPi önbelleği yeterli)."""
        if not self.store.values and not self.client.busy:
            self.client.read(refresh=False)

    # ---------------- değişiklikler
    def stage(self, name: str, value: float):
        self.store.stage(name, value)
        if self.current in ("pid", "contest"):
            self.pages[self.current].on_stage(name, value)
        elif self.current == "all":
            self.pages["all"].update_row(name)
        self.staged_changed()

    def staged_changed(self, refresh_page: bool = False):
        n = len(self.store.staged)
        self.nav["changes"].setText(f"Değişiklikler ({n})" if n else "Değişiklikler")
        self.review.setText(f"{n} değişikliği incele" if n else "Değişiklik yok")
        self.review.setEnabled(n > 0)
        page = self.pages.get(self.current)
        if page and (refresh_page or self.current == "changes"):
            page.refresh()

    # ---------------- olaylar
    def _client_changed(self, event: str):
        c = self.client
        if event == "loaded":
            names = frozenset(self.store.values)
            if names != self._names:   # yeni parametreler belirdiyse sayfalar baştan kurulur
                self._names = names
                for key in [k for k in self.pages if k != "connection"]:
                    old = self.pages.pop(key)
                    self.stack.removeWidget(old)
                    old.deleteLater()
            self.staged_changed()
            self.show_page(self.current)
        elif event == "written":
            self.staged_changed(refresh_page=True)

        self.state.setText(c.status)
        self.state.setStyleSheet(f"color: {theme.TEXT if c.ok else theme.ERROR};")
        self.empty_text.setText(c.status if c.busy or not c.ok else self.EMPTY_TEXT)
        self.bar.setValue(round((c.progress or 0) * 1000))
        idle, loaded = not c.busy, bool(self.store.values)
        self.read_btn.setEnabled(idle)
        self.empty_btn.setEnabled(idle)
        self.save_btn.setEnabled(idle and loaded)
        self.load_btn.setEnabled(idle and loaded)
        self.reboot_btn.setVisible(bool(self.store.reboot_needed))
        self.armed_changed()

    def armed_changed(self):
        """ARM durumu değişince ve her istemci olayında çağrılır."""
        self.reboot_btn.setEnabled(not self.is_armed())
        page = self.pages.get("changes")
        if page and self.current == "changes":
            page.update_buttons()

    def reboot_done(self, ok: bool, msg: str):
        if ok:
            self.store.reboot_needed.clear()
        self.client._set(f"Pixhawk: {msg}", ok=ok)

    # ---------------- dosya
    def _save_file(self):
        path, _ = QFileDialog.getSaveFileName(self, "Parametreleri kaydet", "pixhawk.param",
                                              "Parametre dosyası (*.param)")
        if path:
            try:
                self.store.save_file(Path(path))
                self.client._set(f"Kaydedildi: {Path(path).name}")
            except OSError as e:
                self.client._set(f"Kaydedilemedi: {e.strerror}", ok=False)

    def _load_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Parametre dosyası seç", "",
                                              "Parametre dosyası (*.param *.parm);;Tüm dosyalar (*)")
        if path:
            self.load_path(Path(path))

    def load_path(self, path: Path):
        try:
            changed, skipped = self.store.stage_file(path)
        except (OSError, UnicodeDecodeError) as e:
            return self.client._set(f"Dosya okunamadı: {e}", ok=False)
        note = f", {len(skipped)} satır atlandı" if skipped else ""
        self.staged_changed()
        self.client._set(f"{path.name}: {changed} farklı değer{note}. Henüz yazılmadı.")
        self.show_page("changes")

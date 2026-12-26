"""
widgets.py
~~~~~~~~~~
Uçuş ekranının parçaları:
  - HorizonWidget : Yapay ufuk; çerçeve sabit, yalnızca içindeki ufuk hareket eder
  - TelemetryCell : Tek telemetri değeri
  - CameraView    : MJPEG canlı yayın
  - EventLog      : Alttan açılan, büyütülebilir olay listesi
  - MagnetPanel   : Yük mıknatısının durumu ve düğmesi
  - ask()         : Onay penceresi
  - Toasts        : Kendiliğinden kapanan bildirimler
"""

import threading
import time
import urllib.request

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QSizePolicy, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

import config
import theme
from theme import button, icon_pixmap, num, ui


# ======================================================================
# Yapay ufuk
# ======================================================================

class HorizonWidget(QWidget):
    """
    Uçaktaki yapay ufuk gibi okunur: gövde ve turuncu uçak simgesi hep sabittir,
    arkadaki gökyüzü/yer dönüp kayar. Sağa yatınca ufuk sola devrilir, burun
    kalkınca ufuk aşağı iner.
    """
    DEG_VISIBLE = 50.0   # camın yüksekliğine sığan pitch derecesi

    def __init__(self):
        super().__init__()
        self.pitch = self.roll = self.yaw = 0.0
        self.valid = False
        self.setMinimumSize(150, 150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_attitude(self, pitch: float, roll: float, yaw: float):
        self.pitch, self.roll, self.yaw, self.valid = pitch, roll, yaw, True
        self.update()

    def mouseMoveEvent(self, e):
        """config.MOUSE_IMU_ENABLED: araç olmadan göstergeyi fareyle dene."""
        if config.MOUSE_IMU_ENABLED:
            c = self.rect().center()
            self.set_attitude((e.position().y() - c.y()) * 0.4, (e.position().x() - c.x()) * 0.6, self.yaw)

    def set_stale(self):
        if self.valid:
            self.valid = False
            self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = min(self.width(), self.height()) - 4
        r    = side / 2
        p.translate(self.width() / 2, self.height() / 2)

        # Gövde (sabit)
        bezel = QLinearGradient(0, -r, 0, r)
        bezel.setColorAt(0, QColor("#3a566a"))
        bezel.setColorAt(1, QColor("#1b303f"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bezel)
        p.drawEllipse(QPointF(0, 0), r, r)
        glass = r - 9
        p.setBrush(QColor(theme.GLASS))
        p.drawEllipse(QPointF(0, 0), glass + 2, glass + 2)

        # Ufuk (hareketli)
        clip = QPainterPath()
        clip.addEllipse(QPointF(0, 0), glass, glass)
        p.save()
        p.setClipPath(clip)
        px = 2 * glass / self.DEG_VISIBLE
        p.rotate(-self.roll)
        p.translate(0, self.pitch * px)
        big = 6 * r
        sky = QLinearGradient(0, -glass * 1.4, 0, 0)
        sky.setColorAt(0, QColor("#1f6fb2"))
        sky.setColorAt(1, QColor("#6fbdee"))
        earth = QLinearGradient(0, 0, 0, glass * 1.4)
        earth.setColorAt(0, QColor("#a5672f"))
        earth.setColorAt(1, QColor("#5b3516"))
        p.fillRect(QRectF(-big, -big, 2 * big, big), sky if self.valid else QColor("#2d4354"))
        p.fillRect(QRectF(-big, 0, 2 * big, big), earth if self.valid else QColor("#1c2d3a"))
        p.setPen(QPen(QColor("white"), 2))
        p.drawLine(QPointF(-big, 0), QPointF(big, 0))
        p.setFont(num(max(9, round(r / 9))))
        for deg in range(-90, 91, 5):
            if deg == 0 or abs(deg - self.pitch) > 17:
                continue
            y, half = -deg * px, glass * (0.30 if deg % 10 == 0 else 0.15)
            p.setPen(QPen(QColor(255, 255, 255, 230), 1.6))
            p.drawLine(QPointF(-half, y), QPointF(half, y))
            if deg % 10 == 0:
                box = QRectF(half + 4, y - 9, 28, 18)
                p.drawText(box, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, str(abs(deg)))
        p.restore()

        # Yatış ölçeği (sabit) ve ibresi (ufukla döner)
        for deg in (-60, -45, -30, -20, -10, 0, 10, 20, 30, 45, 60):
            p.save()
            p.rotate(deg)
            p.setPen(QPen(QColor("white"), 2.4 if deg % 30 == 0 else 1.4))
            p.drawLine(QPointF(0, -glass + 1), QPointF(0, -glass + (10 if deg % 30 == 0 else 6)))
            p.restore()
        p.save()
        p.rotate(-max(-65.0, min(65.0, self.roll)))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("white"))
        p.drawPolygon(QPolygonF([QPointF(0, -glass + 11), QPointF(-6, -glass + 21), QPointF(6, -glass + 21)]))
        p.restore()

        # Uçak simgesi (sabit)
        w = glass * 0.52
        for color, width in ((QColor(0, 0, 0, 150), 7), (QColor(theme.ACCENT), 4)):
            p.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                          Qt.PenJoinStyle.RoundJoin))
            p.drawPolyline([QPointF(-w, 0), QPointF(-w * 0.36, 0), QPointF(-w * 0.2, 8)])
            p.drawPolyline([QPointF(w, 0), QPointF(w * 0.36, 0), QPointF(w * 0.2, 8)])
            p.drawPoint(QPointF(0, 0))

        # Yön kutusu
        tag = QRectF(-27, glass - 30, 54, 22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.rgba(theme.GLASS, 0.82))
        p.drawRoundedRect(tag, 3, 3)
        p.setPen(QColor(theme.TEXT))
        p.setFont(num(13, bold=True))
        p.drawText(tag, Qt.AlignmentFlag.AlignCenter, f"{self.yaw % 360:03.0f}°" if self.valid else "---")


# ======================================================================
# Telemetri hücresi
# ======================================================================

class TelemetryCell(QWidget):
    def __init__(self, title: str, numeric: bool = True):
        super().__init__()
        self._numeric = numeric
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(1)
        head = QLabel(title)
        head.setProperty("role", "muted")
        self._value  = QLabel("--")
        self._detail = QLabel("")
        self._detail.setProperty("role", "code")
        self._value.setFixedHeight(32)
        self._value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._detail.setFixedHeight(15)
        for w in (head, self._value, self._detail):
            box.addWidget(w)
        self._color, self._badge = theme.TEXT, None
        self._restyle()

    def set(self, text: str, color: str = theme.TEXT, detail: str | None = None,
            badge: str | None = None):
        if detail is not None and detail != self._detail.text():
            self._detail.setText(detail)
        if text != self._value.text():
            self._value.setText(text)
        if (color, badge) != (self._color, self._badge):
            self._color, self._badge = color, badge
        self._restyle()

    def _restyle(self):
        text = self._value.text()
        if self._numeric:
            font = f'font-family: "{theme.NUM_FAMILY}"; font-size: 23px; font-weight: 700;'
        else:
            size = 25 if len(text) <= 9 else 20 if len(text) <= 13 else 17
            font = f"font-size: {size}px; font-weight: 700;"
        chip = (f"background: {self._badge}; border-radius: 4px;" if self._badge else "")
        css  = f"color: {self._color}; {font} {chip}"
        if css != self._value.styleSheet():
            self._value.setStyleSheet(css)
            self._value.setAlignment(Qt.AlignmentFlag.AlignCenter if self._badge else
                                     Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    def get(self) -> str:
        return self._value.text()


# ======================================================================
# Elektromıknatıs
# ======================================================================

class MagnetPanel(QWidget):
    """Pixhawk'ın bildirdiği gerçek röle durumu ve elle aç/kapat düğmesi."""

    def __init__(self, on_toggle):
        super().__init__()
        self.on: bool | None = None
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self._state = QLabel()
        self._state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._state.setFixedHeight(40)
        self._button = button("", on_toggle, height=40)
        row.addWidget(self._state, 1)
        row.addWidget(self._button, 1)
        self._show()

    def set_state(self, on: bool | None):
        if on != self.on:
            self.on = on
            self._show()

    def _show(self):
        text, bg, fg = {True: ("Tutuyor", "#1f5a3e", theme.TEXT), False: ("Kapalı", "#4a3c14", theme.WARN),
                        None: ("--", theme.RAISED, theme.MUTED)}[self.on]
        self._state.setText(text)
        self._state.setStyleSheet(f"background: {bg}; color: {fg}; border-radius: 5px; font-weight: 700;")
        self._button.setText("Yükü bırak" if self.on else "Yükü tut")
        self._state.setToolTip("" if self.on is not None else
                               "Pixhawk röle durumu bildirmiyor. RELAY1_FUNCTION ve RELAY1_PIN ayarlı mı?")


# ======================================================================
# Kamera
# ======================================================================

class CameraView(QWidget):
    _frame_ready = Signal(QImage)
    _live_changed = Signal(bool)
    state_changed = Signal(str, str)   # metin, renk

    def __init__(self):
        super().__init__()
        self._image: QImage | None = None
        self.live: bool | None = None
        self._busy = threading.Event()   # arayüz son kareyi çizene kadar yenisi kuyruğa girmesin
        self.setMinimumSize(220, 140)
        self._frame_ready.connect(self._show)
        self._live_changed.connect(self._set_live)
        threading.Thread(target=self._stream_loop, daemon=True).start()

    def _stream_loop(self):
        while True:
            url = config.RPI_STREAM_URL
            try:
                with urllib.request.urlopen(url, timeout=5) as stream:
                    buf = b""
                    while url == config.RPI_STREAM_URL:   # Ayarlar'dan değişirse yeniden bağlan
                        chunk = stream.read1(65536)
                        if not chunk:
                            raise ConnectionError("yayın kapandı")
                        buf += chunk
                        end   = buf.rfind(b"\xff\xd9")
                        start = buf.rfind(b"\xff\xd8", 0, end) if end != -1 else -1
                        if start == -1:
                            continue
                        jpg, buf = buf[start:end + 2], buf[end + 2:]
                        if self._busy.is_set():
                            continue
                        img = QImage.fromData(jpg)
                        if not img.isNull():
                            self._busy.set()
                            self._frame_ready.emit(img)
            except RuntimeError:
                return   # pencere kapandı
            except Exception:
                try:
                    self._live_changed.emit(False)
                except RuntimeError:
                    return
                time.sleep(2.0)

    def _show(self, img: QImage):
        self._image = img
        self._set_live(True)
        self._busy.clear()
        self.update()

    def save_frame(self, path) -> bool:
        """Ekrandaki son kareyi kaydeder."""
        return bool(self.live and self._image is not None and self._image.save(str(path)))

    def _set_live(self, live: bool):
        if live == self.live:
            return
        self.live = live
        if not live:
            self._image = None   # eski kare canlı sanılmasın
        self.state_changed.emit("Canlı" if live else "Bağlantı yok", theme.OK if live else theme.ERROR)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.GLASS))
        if self._image is not None:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            size = self._image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            p.drawImage(QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2,
                               size.width(), size.height()), self._image)
            return
        text = ("Kameraya bağlanılıyor" if self.live is None else
                f"{config.RPI_STREAM_URL} yanıt vermiyor\nvision.py çalışıyor mu? "
                "Adres Ayarlar > Bağlantı sayfasında")
        p.setPen(QColor(theme.MUTED))
        p.setFont(ui(15))
        p.drawText(self.rect().adjusted(16, 16, -16, -16),
                   Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, text)


# ======================================================================
# Olay listesi
# ======================================================================

class EventLog(QFrame):
    """
    Kapalıyken yalnızca son komutun sonucunu gösteren bir şerit. Açılınca liste görünür;
    üst kenarından sürüklenir veya "Büyüt" ile ekranı kaplar.
    """
    HEADER_H = 44
    MAX_ROWS = 1000
    size_requested = Signal(str)   # "closed" | "open" | "full"

    COLORS = {"ok": theme.OK, "warn": theme.WARN, "error": theme.ERROR, "": theme.TEXT}

    def __init__(self, on_save):
        super().__init__()
        self.setProperty("surface", "panel")
        self.setMinimumHeight(self.HEADER_H)
        self.mode = "closed"
        self.entries: list[tuple[str, str, str]] = []   # (saat, metin, tür)
        self._last = None

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        head = QWidget()
        head.setFixedHeight(self.HEADER_H)
        row = QHBoxLayout(head)
        row.setContentsMargins(12, 0, 6, 0)
        row.setSpacing(6)
        self.message = QLabel("Henüz komut gönderilmedi")
        self.message.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.message.setStyleSheet(f"color: {theme.MUTED}; font-size: 17px; font-weight: 600;")
        row.addWidget(self.message, 1)
        self._count = QLabel("")
        self._count.setProperty("role", "muted")
        row.addWidget(self._count)
        self._only = button("Yalnızca uyarılar", self._filter, "ghost", height=30)
        self._only.setCheckable(True)
        self._save = button("Kaydet", on_save, "ghost", "save", 30)
        self._toggle = button("Olaylar", self._toggle_open, "normal", "chevron-up", 32)
        self._full = button("", self._toggle_full, "normal", "maximize-2", 32, "Olay listesini büyüt")
        self._full.setProperty("tool", "true")
        for w in (self._only, self._save, self._toggle, self._full):
            row.addWidget(w)
        box.addWidget(head)

        self.table = QTableWidget(0, 2)
        self.table.horizontalHeader().hide()
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 92)
        self.table.verticalHeader().setDefaultSectionSize(27)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setMinimumHeight(0)
        box.addWidget(self.table, 1)
        self.set_mode("closed")

    def add(self, text: str, kind: str = ""):
        if text == self._last:   # aynı uyarı arka arkaya gelince listeyi doldurmasın
            return
        self._last = text
        stamp = time.strftime("%H:%M:%S")
        self.entries.append((stamp, text, kind))
        at_end = self.table.verticalScrollBar().value() >= self.table.verticalScrollBar().maximum() - 2
        r = self.table.rowCount()
        self.table.insertRow(r)
        when = QTableWidgetItem(stamp)
        when.setFont(num(12))
        when.setForeground(QColor(theme.MUTED))
        what = QTableWidgetItem(text)
        what.setForeground(QColor(self.COLORS[kind]))
        what.setToolTip(text)
        self.table.setItem(r, 0, when)
        self.table.setItem(r, 1, what)
        self.table.setRowHidden(r, self._only.isChecked() and kind not in ("warn", "error"))
        if r >= self.MAX_ROWS:
            self.table.removeRow(0)
            self.entries.pop(0)
        if at_end:   # kullanıcı eski kayıtlara bakıyorsa yerinden oynatma
            self.table.scrollToBottom()
        self._count.setText(f"{self.table.rowCount()} olay")

    def show_message(self, text: str, color: str):
        self.message.setText(text)
        self.message.setToolTip(text)
        self.message.setStyleSheet(f"color: {color}; font-size: 17px; font-weight: 600;")

    def _filter(self):
        for r, (_, _, kind) in enumerate(self.entries):
            self.table.setRowHidden(r, self._only.isChecked() and kind not in ("warn", "error"))

    def _toggle_open(self):
        self.size_requested.emit("open" if self.mode == "closed" else "closed")

    def _toggle_full(self):
        self.size_requested.emit("open" if self.mode == "full" else "full")

    def set_mode(self, mode: str):
        self.mode = mode
        opened = mode != "closed"
        self.table.setVisible(opened)
        self._only.setVisible(opened)
        self._save.setVisible(opened)
        self._toggle.setText("Kapat" if opened else "Olaylar")
        self._toggle.setIcon(theme.icon("chevron-down" if opened else "chevron-up"))
        full = mode == "full"
        self._full.setIcon(theme.icon("minimize-2" if full else "maximize-2"))
        self._full.setToolTip("Olay listesini küçült" if full else "Olay listesini büyüt")
        if opened:
            self.table.scrollToBottom()

    def as_text(self) -> str:
        return "\n".join(f"{t}  {text}" for t, text, _ in self.entries) + "\n"


# ======================================================================
# Onay penceresi
# ======================================================================

class ConfirmDialog(QDialog):
    def __init__(self, parent, title, body, action, facts=(), danger=False, cancel="Vazgeç"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        color = theme.DANGER_HI if danger else theme.ACCENT

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("card")
        card.setStyleSheet(f"#card {{ background: {theme.PANEL}; border: 1px solid {theme.LINE};"
                           f" border-radius: 10px; }}")
        card.setFixedWidth(460)
        outer.addWidget(card)
        box = QVBoxLayout(card)
        box.setContentsMargins(24, 22, 24, 20)
        box.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(12)
        mark = QLabel()
        mark.setPixmap(icon_pixmap("octagon-alert" if danger else "info", color, 28))
        head.addWidget(mark)
        name = QLabel(title)
        name.setStyleSheet("font-size: 22px; font-weight: 700;")
        head.addWidget(name, 1)
        box.addLayout(head)
        text = QLabel(body)
        text.setWordWrap(True)
        text.setStyleSheet("font-size: 16px;")
        box.addSpacing(12)
        box.addWidget(text)

        if facts:
            box.addSpacing(16)
            table = QFrame()
            table.setProperty("surface", "glass")
            table.setStyleSheet(f"background: {theme.GLASS}; border-radius: 6px;")
            grid = QGridLayout(table)
            grid.setContentsMargins(14, 10, 14, 10)
            grid.setVerticalSpacing(6)
            for r, (label, value, tone) in enumerate(facts):
                left, right = QLabel(label), QLabel(value)
                left.setProperty("role", "muted")
                right.setStyleSheet(f"color: {tone or theme.TEXT}; font-size: 16px; font-weight: 700;")
                right.setAlignment(Qt.AlignmentFlag.AlignRight)
                grid.addWidget(left, r, 0)
                grid.addWidget(right, r, 1)
            box.addWidget(table)

        box.addSpacing(22)
        row = QHBoxLayout()
        row.setSpacing(8)
        no  = button(cancel, self.reject, height=44)
        yes = button(action, self.accept, "danger" if danger else "primary", height=44)
        row.addWidget(no, 1)
        row.addWidget(yes, 1)
        box.addLayout(row)
        self.yes, self.no = yes, no
        no.setAutoDefault(False)
        yes.setDefault(True)
        yes.setFocus()


class _Shade(QWidget):
    """Pencere açıkken arkadaki ekranı karartır."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setGeometry(parent.rect())
        self.show()

    def paintEvent(self, _event):
        QPainter(self).fillRect(self.rect(), QColor(4, 10, 15, 165))


def ask(parent, title: str, body: str, action: str, facts=(), danger: bool = False) -> bool:
    """facts: [(etiket, değer, renk | None)]. Enter onaylar, Esc vazgeçer."""
    window = parent.window()
    shade  = _Shade(window)
    dialog = ConfirmDialog(window, title, body, action, facts, danger)
    dialog.adjustSize()
    center = window.mapToGlobal(window.rect().center())
    dialog.move(center.x() - dialog.width() // 2, center.y() - dialog.height() // 2)
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        shade.hide()
        shade.deleteLater()
        dialog.deleteLater()


# ======================================================================
# Bildirimler
# ======================================================================

class Toasts(QWidget):
    """Üst ortada beliren, tıklayınca veya süre dolunca kapanan bildirimler."""
    ICONS = {"ok": ("circle-check", theme.OK), "warn": ("triangle-alert", theme.WARN),
             "error": ("octagon-alert", theme.ERROR), "": ("info", theme.SKY)}

    def __init__(self, host: QWidget):
        super().__init__(host)
        self._host = host
        self._box = QVBoxLayout(self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(8)
        host.installEventFilter(self)
        self.hide()

    def eventFilter(self, obj, event):
        if obj is self._host and event.type() == QEvent.Type.Resize:
            self._place()
        return False

    def show_message(self, text: str, kind: str = "", seconds: float = 6.0):
        for i in range(self._box.count()):   # aynı bildirim ekrandaysa çoğaltma
            if self._box.itemAt(i).widget().property("text") == text:
                return
        while self._box.count() >= 3:
            self._close(self._box.itemAt(0).widget())
        name, color = self.ICONS[kind]
        card = QFrame()
        card.setObjectName("toast")
        card.setProperty("text", text)
        card.setStyleSheet(f"#toast {{ background: {theme.RAISED}; border: 1px solid {color};"
                           f" border-radius: 8px; }}")
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 10, 8, 10)
        row.setSpacing(10)
        mark = QLabel()
        mark.setPixmap(icon_pixmap(name, color, 22))
        row.addWidget(mark)
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet("font-size: 16px; font-weight: 600;")
        label.setMinimumWidth(min(400, label.fontMetrics().horizontalAdvance(text) + 40))
        row.addWidget(label, 1)
        close = button("", lambda: self._close(card), "ghost", "x", 28, "Kapat")
        close.setProperty("tool", "true")
        row.addWidget(close)
        self._box.addWidget(card)
        QTimer.singleShot(int(seconds * 1000), lambda: self._close(card))
        self.show()
        self.raise_()
        self._place()

    def _close(self, card):
        try:
            if self._box.indexOf(card) < 0:
                return
            self._box.removeWidget(card)
            card.deleteLater()
        except RuntimeError:
            return
        if self._box.count():
            self._place()
        else:
            self.hide()

    def _place(self):
        self.setFixedWidth(min(520, self._host.width() - 24))
        height = sum(self._box.itemAt(i).widget().sizeHint().height() for i in range(self._box.count()))
        self.setFixedHeight(height + 8 * max(0, self._box.count() - 1))
        self.move((self._host.width() - self.width()) // 2, 56)

    def texts(self) -> list[str]:
        return [self._box.itemAt(i).widget().property("text") for i in range(self._box.count())]


# ======================================================================
# Başlıklı bölme (kamera, harita)
# ======================================================================

class Pane(QFrame):
    maximize_requested = Signal(object)

    def __init__(self, title: str, content: QWidget):
        super().__init__()
        self.setProperty("surface", "glass")
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        head = QFrame()
        head.setProperty("surface", "panel")
        head.setFixedHeight(42)
        self.header = QHBoxLayout(head)
        self.header.setContentsMargins(12, 0, 6, 0)
        self.header.setSpacing(8)
        name = QLabel(title)
        name.setStyleSheet("font-size: 16px; font-weight: 700;")
        self.header.addWidget(name)
        self.state = QLabel("")
        self.state.setProperty("role", "muted")
        self.header.addWidget(self.state)
        self.header.addStretch(1)
        self.max_btn = button("", lambda: self.maximize_requested.emit(self), "ghost", "maximize-2",
                              30, f"{title} bölümünü büyüt")
        self.max_btn.setProperty("tool", "true")
        self.header.addWidget(self.max_btn)
        box.addWidget(head)
        box.addWidget(content, 1)
        self.footer = None

    def set_state(self, text: str, color: str = theme.MUTED):
        self.state.setText(text)
        self.state.setStyleSheet(f"color: {color};")

    def set_maximized(self, on: bool):
        self.max_btn.setIcon(theme.icon("minimize-2" if on else "maximize-2"))
        self.max_btn.setToolTip("Eski boyuta dön" if on else "Büyüt")



"""
main.py — YTÜ Maçka GCS  (v4)
Tüm bileşenleri bir araya getirir, mesaj yönlendirmesi ve görev kararları burada.
"""

import json
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QPushButton, QSizePolicy, QSplitter, QStackedWidget, QVBoxLayout, QWidget,
)

import theme
from communication import SiKLink
from config import (
    ARDU_MODE_DISPLAY, ARM_BY_PILOT, DEFAULT_ALT_M, DEFAULT_RADIUS_M, DEFAULT_SCAN_SPEED,
    DEFAULT_SPACING_M, DEFAULT_SPEED, MAX_ALT_M, MAX_RADIUS_M, MAX_SPACING_M, MAX_SPEED,
    MAX_WP_DISTANCE_M, MIN_ALT_M, MIN_RADIUS_M, MIN_SPACING_M, MIN_SPEED, TASK_LIMIT_MIN,
)
from map_view import LAYERS, MapView
from mission_logic import Plan, PlanParams, parse_number
from settings_view import SettingsView
from theme import button
from widgets import CameraView, EventLog, HorizonWidget, MagnetPanel, Pane, TelemetryCell, Toasts, ask

# RPi yüklemeyi aldıktan sonra sonucu en geç bu sürede bildirmeli (bridge sınırı 40 sn)
UPLOAD_RESULT_TIMEOUT_S = 50.0
# Bu süre mod bilgisi gelmezse ekrandaki ARM/mod artık güvenilir değildir
MODE_STALE_S = 5.0
BAT_LOW, BAT_CRITICAL = 35, 20   # yüzde

# Bulunan hedeflerin kamera görüntüsü buraya kaydedilir (hakeme kanıt)
EVIDENCE_DIR = Path(__file__).resolve().parent / "kanit"
TARGET_NAMES = {"kare": "Mavi kare", "ucgen": "Kırmızı üçgen"}

CMD_LABELS = {
    "hold": "HOLD", "rtl": "RTL", "land": "LAND", "kill": "ACİL DURDUR",
    "wp_clear": "WP RESET", "task1": "GÖREV 1", "task2": "GÖREV 2",
    "fc_reboot": "Pixhawk yeniden başlatma", "magnet_on": "Mıknatıs", "magnet_off": "Mıknatıs",
}

# RPi durum kodlarının operatöre gösterilen karşılığı (önek → metin, tür)
STATUS_TEXT = (
    ("sik_connected",        "RPi radyoya bağlandı", "ok"),
    ("pix_link_open",        "Pixhawk bağlandı", "ok"),
    ("pix_no_hb",            "Pixhawk yanıt vermiyor", "error"),
    ("pix_hb_lost",          "Pixhawk sinyali kesildi", "error"),
    ("wp_upload_start",      "Görev Pixhawk'a yükleniyor", ""),
    ("vision:target_found",  "Araç hedefin üstüne gidiyor", "ok"),
    ("vision:target_lost",   "Hedef gözden kayboldu, taramaya dönülüyor", "warn"),
    ("vision:hold_timeout",  "Hedefe süresinde ortalanamadı, taramaya dönülüyor", "warn"),
    ("vision:guided_failed", "Hedefte durulamadı, taramaya devam", "error"),
    ("vision:released",      "Piste dönülüyor", "ok"),
    ("mission_ended:disarm", "Görev bitti, motorlar durdu", "ok"),
    ("mission_ended:pilot",  "Görev bitti: mod kumandadan veya failsafe ile değişti", "warn"),
    ("drop_err",             "Yük bırakılamadı, tekrar deneniyor", "error"),
)

LINK_TEXT = {
    "BAĞLI": ("Bağlı", theme.OK), "ZAYIF": ("Zayıf", theme.WARN), "KOPUK": ("Kopuk", theme.ERROR),
    "PORT": ("Port açılmadı", theme.ERROR), "BEKLENİYOR": ("Bekleniyor", theme.WARN),
    "ŞİFRE": ("Anahtar uymuyor", theme.ERROR),
}


class LinkSignals(QObject):
    """Radyo thread'lerinden arayüz thread'ine güvenli geçiş."""
    message  = Signal(object)
    status   = Signal(str)
    delivery = Signal(object, bool)


def segmented(options, current, on_pick, height=30) -> tuple[QWidget, dict]:
    """Yan yana, biri seçili düğmeler. options: [(anahtar, metin)]"""
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(2)
    group, buttons = QButtonGroup(box), {}
    for key, text in options:
        b = button(text, lambda k=key: on_pick(k), height=height)
        b.setCheckable(True)
        b.setChecked(key == current)
        group.addButton(b)
        row.addWidget(b)
        buttons[key] = b
    return box, buttons


class GcsWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Ground Control Station — YTÜ Maçka Aerospace")
        self.setMinimumSize(1180, 700)

        # Süren yükleme: {"id", "mission", "start", "delivered", "deadline", "plan"} veya None
        self._upload: dict | None = None
        self._uploaded = None      # Pixhawk'takiyle haritayı karşılaştırmak için
        self._arm_text: str | None = None
        self._mode_t = 0.0
        self._last_target  = None
        self._running_task = ""    # son başlatılan görev (süre sınırı için)

        self._signals = LinkSignals()
        self._signals.message.connect(self._handle_msg)
        self._signals.status.connect(self._show_link)
        self._signals.delivery.connect(self._handle_delivery)
        self._sik = SiKLink(on_message=self._signals.message.emit,
                            on_link_status=self._signals.status.emit,
                            on_delivery=self._signals.delivery.emit)

        self._build_ui()
        self._sik.start()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(100)

    # ==================================================================
    # Arayüz kurulumu
    # ==================================================================
    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        grid = QGridLayout(root)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        grid.setColumnStretch(0, 1)
        grid.setRowStretch(1, 1)
        grid.addWidget(self._build_top_bar(), 0, 0, 1, 2)

        self.camera = CameraView()
        self.camera_pane = Pane("Kamera", self.camera)
        self.camera_pane.set_state("Bağlanıyor")
        self.camera.state_changed.connect(self.camera_pane.set_state)
        self.map = MapView()
        self.map_pane = self._build_map_pane()
        self.toasts = Toasts(self.map)

        self.flight = QSplitter(Qt.Orientation.Horizontal)
        self.flight.setHandleWidth(5)
        self.flight.setChildrenCollapsible(False)
        self.flight.addWidget(self.camera_pane)
        self.flight.addWidget(self.map_pane)
        self.flight.setStretchFactor(0, 38)
        self.flight.setStretchFactor(1, 62)
        self.flight.setSizes([380, 620])
        for pane in (self.camera_pane, self.map_pane):
            pane.maximize_requested.connect(self._toggle_pane)

        self.settings = SettingsView(
            send=lambda obj: self._sik.send_reliable(obj, channel="param", timeout_s=8.0),
            is_armed=lambda: self._arm_text == "ARM",
            on_connection_saved=self._sik.reopen,
            on_reboot=self.cmd_reboot,
        )
        self.main = QStackedWidget()
        self.main.addWidget(self.flight)
        self.main.addWidget(self.settings)

        self.log = EventLog(on_save=self._save_log)
        self.log.size_requested.connect(self._resize_log)
        self.work = QSplitter(Qt.Orientation.Vertical)
        self.work.setHandleWidth(5)
        self.work.setChildrenCollapsible(False)
        self.work.addWidget(self.main)
        self.work.addWidget(self.log)
        self.work.setStretchFactor(0, 1)
        self.work.setStretchFactor(1, 0)
        grid.addWidget(self.work, 1, 0)
        grid.addWidget(self._build_side_panel(), 1, 1)
        self._resize_log("closed")

    def _build_top_bar(self) -> QWidget:
        bar = QFrame()
        bar.setProperty("surface", "panel")
        bar.setFixedHeight(82)
        row = QHBoxLayout(bar)
        row.setContentsMargins(14, 8, 14, 4)
        row.setSpacing(14)

        logo = QLabel()
        logo.setPixmap(self._emblem())
        row.addWidget(logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addStretch(1)
        team, sub = QLabel("YTÜ Maçka"), QLabel("Aerospace GCS v4")
        team.setStyleSheet(f"font-size: 20px; font-weight: 700; color: {theme.ACCENT};")
        sub.setProperty("role", "muted")
        names.addWidget(team)
        names.addWidget(sub)
        names.addStretch(1)
        row.addLayout(names)
        row.addSpacing(10)

        for name, title, weight, numeric in (
            ("cell_mode",  "Mod",          6, False), ("cell_arm",   "Motorlar", 4, False),
            ("cell_alt",   "İrtifa (m)",   3, True),  ("cell_speed", "Hız (m/s)", 3, True),
            ("cell_bat",   "Batarya",      5, True),  ("cell_gps",   "GPS",       4, False),
            ("cell_timer", "Görev süresi", 4, True),  ("cell_link",  "Radyo",     5, False),
        ):
            cell = TelemetryCell(title, numeric)
            setattr(self, name, cell)
            row.addWidget(cell, weight)
        self._show_link("BEKLENİYOR")
        return bar

    @staticmethod
    def _emblem() -> QPixmap:
        """Logonun yalnızca turuncu amblemi; koyu gri yazısı koyu zeminde okunmuyor."""
        img = QImage(str(theme.ASSETS / "logo.png")).convertToFormat(QImage.Format.Format_ARGB32)
        if img.isNull():
            return QPixmap()
        img = img.copy(0, 0, 200, 185)
        for y in range(img.height()):
            for x in range(img.width()):
                c = img.pixelColor(x, y)
                c.setAlpha(min(c.alpha(), max(0, min(255, (c.red() - c.blue()) * 3))))
                img.setPixelColor(x, y, c)
        pm = QPixmap.fromImage(img.scaledToHeight(96, Qt.TransformationMode.SmoothTransformation))
        pm.setDevicePixelRatio(2.0)
        return pm

    def _build_map_pane(self) -> Pane:
        pane = Pane("Harita", self.map)
        head = pane.header
        layers, _ = segmented([(k, v.name) for k, v in LAYERS.items()], self.map.layer.key,
                              self.map.set_layer)
        tasks, self._task_btns = segmented([("task1", "Görev 1"), ("task2", "Görev 2")], "task1",
                                           self._set_task)
        at = head.count() - 1   # büyütme düğmesinden önce
        head.insertWidget(at, layers)
        head.insertSpacing(at + 1, 6)
        head.insertWidget(at + 2, tasks)

        # Harita üstü yakınlaştırma düğmeleri
        tools = QWidget(self.map)
        col = QVBoxLayout(tools)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        self._follow_btn = button("", lambda: self.map.set_follow(self._follow_btn.isChecked()),
                                  icon_name="locate-fixed", tip="Aracı ortada tut")
        self._follow_btn.setCheckable(True)
        self._follow_btn.setChecked(True)
        self.map.follow_changed.connect(self._follow_btn.setChecked)
        self._flip_btn = button("", lambda: self.map.set_flip(self._flip_btn.isChecked()),
                                icon_name="flip-vertical-2",
                                tip="Sonsuz turunu aynala: gidiş yolu direklerin diğer yanından geçer")
        self._flip_btn.setCheckable(True)
        for b in (button("", lambda: self.map.zoom_by(1), icon_name="plus", tip="Yakınlaş"),
                  button("", lambda: self.map.zoom_by(-1), icon_name="minus", tip="Uzaklaş"),
                  button("", self.map.fit, icon_name="scan", tip="Tüm noktaları sığdır"),
                  self._follow_btn, self._flip_btn):
            b.setProperty("tool", "true")
            col.addWidget(b)
        size = tools.sizeHint()
        tools.setGeometry(10, 12, size.width(), size.height())
        col.addStretch(1)

        # Alt şerit
        foot = QFrame()
        foot.setProperty("surface", "panel")
        foot.setFixedHeight(50)
        row = QHBoxLayout(foot)
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(5)
        self._add_btn = button("Nokta ekle", lambda: self.map.set_adding(self._add_btn.isChecked()),
                               icon_name="map-pin-plus", tip="Direkleri ve tarama alanının köşelerini haritaya tıklayarak koy")
        self._add_btn.setFixedWidth(116)
        self._add_btn.setCheckable(True)
        self.map.adding_changed.connect(self._add_btn.setChecked)
        self._here_btn = button("", self._add_here, icon_name="map-pin", tip="Sıradaki noktayı aracın olduğu yere koy")
        undo  = button("", self.map.undo_point, "ghost", "undo-2", tip="Son noktayı geri al")
        clear = button("", self.map.clear_points, "ghost", "trash-2", tip="Haritadaki tüm noktaları sil")
        trail = button("", self.map.clear_trail, "ghost", "eraser", tip="Uçuş izini ve bulunan hedefleri sil")
        for b in (self._here_btn, undo, clear, trail):
            b.setProperty("tool", "true")
        for b in (self._add_btn, self._here_btn, undo, clear, trail):
            row.addWidget(b)
        row.addStretch(1)

        def field(text, default, tip):
            lab, box = QLabel(text), QLineEdit()
            lab.setProperty("role", "muted")
            box.setProperty("num", "true")
            box.setPlaceholderText(f"{default:g}")
            box.setFixedWidth(44)
            box.setToolTip(tip)
            box.textChanged.connect(self._plan_changed)
            row.addWidget(lab)
            row.addWidget(box)
            return lab, box
        _, self.alt_edit = field("İrtifa", DEFAULT_ALT_M, f"Metre, {MIN_ALT_M:g} ile {MAX_ALT_M:g} arası")
        speeds = f"m/s, {MIN_SPEED:g} ile {MAX_SPEED:g} arası"
        radius = field("Yarıçap", DEFAULT_RADIUS_M,
                       f"Direklerin etrafında dönüş, metre, {MIN_RADIUS_M:g} ile {MAX_RADIUS_M:g} arası")
        speed  = field("Hız", DEFAULT_SPEED, speeds)
        lanes  = field("Şerit", DEFAULT_SPACING_M,
                       f"Tarama şeritlerinin aralığı, metre, {MIN_SPACING_M:g} ile {MAX_SPACING_M:g} arası")
        scan   = field("Hız", DEFAULT_SCAN_SPEED, "Hedef ararken, " + speeds)
        self._task_fields = {"task1": (*radius, *speed), "task2": (*lanes, *scan)}
        self.radius_edit, self.speed_edit = radius[1], speed[1]
        self.spacing_edit, self.scan_edit = lanes[1], scan[1]
        row.addSpacing(3)
        row.addWidget(button("Gönder", self.cmd_upload, "primary", "upload",
                             tip="Görevi Pixhawk'a yükler, başlatmaz"))
        pane.layout().addWidget(foot)

        self.map.points_changed.connect(self._plan_changed)
        self.map.point_refused.connect(lambda text: self.toasts.show_message(text, "warn"))
        self.map.layer_status.connect(self._map_status)
        self._map_pane_ref = pane
        self._map_note = ""
        self._set_task("task1")
        return pane

    def _build_side_panel(self) -> QWidget:
        side = QFrame()
        side.setProperty("surface", "panel")
        side.setFixedWidth(238)
        col = QVBoxLayout(side)
        col.setContentsMargins(12, 12, 12, 12)
        col.setSpacing(0)

        self.horizon = HorizonWidget()
        self.horizon.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.horizon.setMinimumHeight(160)
        self.horizon.setMaximumHeight(204)
        col.addWidget(self.horizon, 10)
        self.attitude = QLabel("Pitch --     Roll --")
        self.attitude.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.attitude.setStyleSheet(f"color: {theme.MUTED}; font-size: 14px;")
        col.addSpacing(4)
        col.addWidget(self.attitude)

        def section(text, gap):
            col.addSpacing(gap)
            lab = QLabel(text)
            lab.setProperty("role", "muted")
            col.addWidget(lab)
            col.addSpacing(4)

        def pair(a: QPushButton, b: QPushButton):
            row = QHBoxLayout()
            row.setSpacing(6)
            row.addWidget(a, 1)
            row.addWidget(b, 1)
            col.addLayout(row)

        col.addSpacing(10)
        col.addWidget(button("HOLD", self.cmd_hold, "hold", height=48, tip="Olduğu yerde bekle (LOITER)"))
        col.addSpacing(6)
        pair(button("RTL", self.cmd_rtl, height=42, tip="Eve dön"),
             button("LAND", self.cmd_land, height=42, tip="Olduğu yere in"))
        section("Görev", 12)
        pair(button("GÖREV 1", self.cmd_task1, "mission", height=44, tip="Manevra: yükle ve kalk"),
             button("GÖREV 2", self.cmd_task2, "mission", height=44, tip="Yük taşıma: yükle ve kalk"))
        col.addSpacing(4)
        col.addWidget(button("WP RESET", self.cmd_wp_clear, "ghost", height=28,
                             tip="Pixhawk'taki görevi siler"))
        section("Yük mıknatısı", 6)
        self.magnet = MagnetPanel(self.cmd_magnet)
        col.addWidget(self.magnet)
        col.addSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(6)
        name = QLabel("Hedef")
        name.setProperty("role", "muted")
        self.target = QComboBox()
        for cls, text in TARGET_NAMES.items():
            self.target.addItem(text, cls)
        self.target.setToolTip("Görev 2'de yükün bırakılacağı hedef; yalnızca bu aranır")
        row.addWidget(name)
        row.addWidget(self.target, 1)
        col.addLayout(row)
        col.addSpacing(12)
        col.addStretch(1)
        self._settings_btn = button("Ayarlar", self.toggle_settings, icon_name="settings", height=38)
        col.addWidget(self._settings_btn)
        col.addSpacing(8)
        kill = button("ACİL DURDUR", self.cmd_kill, "danger", height=56,
                      tip="Onay sormadan motorları keser")
        # Onay sorulmadığı için yalnızca fareyle basılabilir; odaktayken boşluk/Enter tetiklemesin
        kill.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.kill_btn = kill
        kill.setStyleSheet("font-size: 20px;")
        col.addWidget(kill)
        return side

    # ==================================================================
    # Görünüm
    # ==================================================================
    def toggle_settings(self):
        opening = self.main.currentWidget() is not self.settings
        self.main.setCurrentWidget(self.settings if opening else self.flight)
        if self.log.mode == "full":
            self._resize_log("open")
        self._settings_btn.setText("Haritaya dön" if opening else "Ayarlar")
        self._settings_btn.setIcon(theme.icon("map" if opening else "settings"))
        if opening:
            self.settings.on_open()

    def _toggle_pane(self, pane: Pane):
        other = self.map_pane if pane is self.camera_pane else self.camera_pane
        enlarge = other.isVisible()
        other.setVisible(not enlarge)
        pane.set_maximized(enlarge)

    def _resize_log(self, mode: str):
        self.log.set_mode(mode)
        self.main.setVisible(mode != "full")
        self.log.setMaximumHeight(EventLog.HEADER_H if mode == "closed" else 16777215)
        total = max(self.work.height(), 400)
        size = {"open": 260, "closed": EventLog.HEADER_H}.get(mode)
        if size:
            self.work.setSizes([total - size, size])

    def _save_log(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Olayları kaydet", f"olaylar_{time.strftime('%Y%m%d_%H%M')}.txt", "Metin (*.txt)")
        if path:
            try:
                Path(path).write_text(self.log.as_text(), encoding="utf-8")
                self.toasts.show_message(f"Kaydedildi: {Path(path).name}", "ok")
            except OSError as e:
                self.toasts.show_message(f"Kaydedilemedi: {e.strerror}", "error")

    def _show_link(self, status: str):
        text, color = LINK_TEXT.get(status, ("Bağlanıyor", theme.WARN))
        self.cell_link.set(text, color)

    def _show_cmd(self, text: str, kind: str = ""):
        """Son komutun durumu: alt şerit + olay listesi; hatalar ayrıca bildirim olur."""
        self.log.show_message(text, EventLog.COLORS[kind])
        self.log.add(text, kind)
        if kind == "error":
            self.toasts.show_message(text, "error", 10)

    def closeEvent(self, event):
        if self._arm_text == "ARM" and not ask(
                self, "Araç ARM durumda", "Program kapanırsa aracı buradan yönetemezsin. "
                "Süren görev Pixhawk'ta devam eder.", "Yine de kapat", danger=True):
            return event.ignore()
        self.map.save_view()
        event.accept()

    # ==================================================================
    # Zamanlayıcı
    # ==================================================================
    def _tick(self):
        now = time.monotonic()
        if self._upload and now > self._upload["deadline"]:
            self._upload = None
            self._show_cmd("Yükleme sonucu gelmedi, görev başlatılmadı", "error")
        if self._arm_text and now - self._mode_t > MODE_STALE_S:
            self.cell_mode.set("Bilinmiyor", theme.ERROR)
            self.cell_arm.set("?", theme.ERROR, detail=f"son: {self._arm_text}")
            self._arm_text = None
            self.horizon.set_stale()
            self.attitude.setText("Pitch --     Roll --")
            self.settings.armed_changed()
        self.settings.client.tick()

    # ==================================================================
    # Komut gönderimi
    # ==================================================================
    def _send_command(self, obj: dict, label: str, **kwargs) -> str:
        """RPi onaylayana kadar tekrarlanan gönderim."""
        msg_id = self._sik.send_reliable(obj, **kwargs)
        if self._sik.is_open:
            self._show_cmd(f"{label} gönderiliyor")
        else:
            self._show_cmd(f"{label}: radyo bağlı değil, deneniyor", "warn")
        return msg_id

    def _cancel_pending_start(self):
        """Yükleme bitince otomatik başlayacak görev varsa iptal et."""
        if not self._upload:
            return
        self._upload["start"] = False
        if not self._upload["delivered"]:
            self._upload = None   # yeni komut, gönderilmemiş yüklemenin yerini alıyor

    def _handle_delivery(self, msg: dict, ok: bool):
        t = msg.get("type")
        if t.startswith("param_"):
            return self.settings.client.handle_delivery(msg, ok)
        if t == "wp_upload":
            if not self._upload or self._upload["id"] != msg["id"]:
                return
            if ok:
                self._upload["delivered"] = True
                self._upload["deadline"]  = time.monotonic() + UPLOAD_RESULT_TIMEOUT_S
                self._show_cmd("Görev RPi'de, Pixhawk'a yükleniyor")
            else:
                self._upload = None
                self._show_cmd("Görev RPi'ye ULAŞMADI", "error")
            return
        label = CMD_LABELS.get(msg.get("name", t), t)
        if ok:
            self._show_cmd(f"{label} RPi'ye ulaştı, Pixhawk bekleniyor")
        else:
            self._show_cmd(f"{label} ULAŞMADI, bağlantı yok", "error")

    # ==================================================================
    # Gelen mesajlar
    # ==================================================================
    def _handle_msg(self, msg: dict):
        try:
            if not self.settings.client.handle(msg):
                self._dispatch(msg)
        except Exception as e:
            print(f"[UI] mesaj işlenemedi: {e!r} | {msg}")

    def _dispatch(self, msg: dict):
        t = msg["type"]
        if t == "att":
            pitch, roll, yaw = (float(msg.get(k, 0.0)) for k in ("pitch", "roll", "yaw"))
            self.horizon.set_attitude(pitch, roll, yaw)
            self.attitude.setText(f"Pitch {pitch:.1f}°     Roll {roll:.1f}°")
            self.map.set_yaw(yaw)

        elif t == "pos":
            if msg.get("lat") is not None and msg.get("lon") is not None:
                self.map.set_drone(float(msg["lat"]), float(msg["lon"]))

        elif t == "alt":
            self.cell_alt.set(f"{float(msg.get('rel_m', 0)):.1f}")

        elif t == "speed":
            self.cell_speed.set(f"{float(msg.get('mps', 0)):.1f}")

        elif t == "battery":
            rem   = int(msg.get("rem", -1))
            color = (theme.ERROR if 0 <= rem <= BAT_CRITICAL else
                     theme.WARN if 0 <= rem <= BAT_LOW else theme.TEXT)
            self.cell_bat.set(f"%{rem}" if rem >= 0 else "--", color,
                              detail=f"{msg.get('voltage_v', 0):.1f} V   {msg.get('current_a', 0):.1f} A")

        elif t == "mode":
            armed = bool(msg.get("armed", False))
            raw   = msg.get("mode", "")
            self._mode_t = time.monotonic()
            self.cell_mode.set(ARDU_MODE_DISPLAY.get(raw, raw))
            text = "ARM" if armed else "DISARM"
            self.map.armed = armed
            if text != self._arm_text:
                self._arm_text = text
                self.cell_arm.set(text, "white" if armed else theme.TEXT, detail="",
                                  badge=theme.DANGER if armed else None)
                self.settings.armed_changed()

        elif t == "gps":
            fix  = bool(msg.get("fix", False))
            kind = {4: "DGPS", 5: "RTK float", 6: "RTK fix"}.get(msg.get("fix_type", 0), "3D")
            self.cell_gps.set(kind if fix else "Yok", theme.TEXT if fix else theme.ERROR,
                              detail=f"{msg.get('sats', 0)} uydu")

        elif t == "magnet":
            on = msg.get("on")
            self.magnet.set_state(None if on is None else bool(on))

        elif t == "target":
            self._target_found(msg)

        elif t == "timer":
            sec   = int(msg.get("sec", 0))
            limit = TASK_LIMIT_MIN.get(self._running_task, 0) * 60
            color = (theme.TEXT if not limit or sec < limit * 0.8 else
                     theme.WARN if sec <= limit else theme.ERROR)
            self.cell_timer.set(f"{sec // 60:02d}:{sec % 60:02d}", color,
                                detail=f"sınır {limit // 60} dk" if limit else "")

        elif t == "pc_link":
            self._show_link(msg.get("status", "KOPUK"))

        elif t == "status":
            raw = msg.get("msg", "")
            if raw == "wait_pilot_arm":
                self._show_cmd("Kumandadan ARM et. Araç ARM olunca kendisi kalkar", "warn")
                return self.toasts.show_message("Kumandadan ARM et. Araç ARM olunca kendisi kalkar.",
                                                "warn", 30)
            if raw.startswith("released:"):
                _, cls, dist = raw.split(":")
                self.map.set_target(cls, state="bırakıldı")
                return self._show_cmd(f"Yük bırakıldı, hedefin merkezine "
                                      f"{float(dist):.2f} m", "ok")
            text, kind = next(((txt, k) for prefix, txt, k in STATUS_TEXT if raw.startswith(prefix)),
                              (raw, ""))
            if raw.startswith("PIX: "):
                text, kind = "Pixhawk: " + raw[5:], "warn"
            self.log.add(text, kind)

        elif t == "upload_result":
            self._upload_finished(msg)

        elif t == "cmd_result":
            name, ok = msg.get("name", ""), bool(msg.get("ok", False))
            if name == "fc_reboot":
                self.settings.reboot_done(ok, msg.get("msg", ""))
            if name in TASK_LIMIT_MIN and ok:
                self._running_task = name
                self.map.targets.clear()   # önceki uçuşun hedefleri
                if ARM_BY_PILOT:
                    self.toasts.show_message("Kumandada gazı ortaya al. Gaz dipteyken HOLD'a geçilirse "
                                             "araç alçalır.", "warn", 15)
            if name == "wp_clear" and ok:
                self._uploaded = None
                self._plan_changed()
            self._show_cmd(f"{CMD_LABELS.get(name, name)}: {msg.get('msg', '')}", "ok" if ok else "error")

    def _upload_finished(self, msg: dict):
        up = self._upload
        if not up or up["id"] != msg.get("id"):
            return   # tekrar gelen veya eski sonuç
        self._upload = None
        if not msg.get("ok"):
            self._uploaded = None
            self._plan_changed()
            return self._show_cmd(f"Görev yüklenemedi: {msg.get('msg', '')}", "error")
        self._uploaded = up["plan"]
        self._plan_changed()
        if up["start"]:
            self._send_command({"type": "mission", "name": up["mission"], "upload_id": up["id"],
                                "target": up["target"], "pilot_arm": ARM_BY_PILOT}, CMD_LABELS[up["mission"]])
        else:
            self._show_cmd("Görev Pixhawk'a yüklendi, başlatılmadı", "ok")

    # ==================================================================
    # Görev planı
    # ==================================================================
    def _set_task(self, task: str):
        self._task_btns[task].setChecked(True)
        for key, widgets in self._task_fields.items():
            for w in widgets:
                w.setVisible(key == task)
        self._flip_btn.setVisible(task == "task1")   # Görev 2'de yanı tarama alanı belirler
        self.map.set_task(task)
        self._plan_changed()

    def _add_here(self):
        if not self.map.drone:
            self.toasts.show_message("Araç konumu yok. GPS gelince tekrar dene ya da Nokta ekle ile "
                                     "haritadan seç.", "warn")
        else:
            self.map.add_point(*self.map.drone)

    def _read_params(self) -> PlanParams:
        """Kutulardaki değerler; geçersiz girişte ValueError. Gizli kutular da denetlenir."""
        return PlanParams(
            alt=parse_number(self.alt_edit.text(), DEFAULT_ALT_M, MIN_ALT_M, MAX_ALT_M, "İrtifa"),
            radius=parse_number(self.radius_edit.text(), DEFAULT_RADIUS_M, MIN_RADIUS_M, MAX_RADIUS_M,
                                "Yarıçap"),
            speed=parse_number(self.speed_edit.text(), DEFAULT_SPEED, MIN_SPEED, MAX_SPEED,
                               "Görev 1 hızı", "m/s"),
            spacing=parse_number(self.spacing_edit.text(), DEFAULT_SPACING_M, MIN_SPACING_M,
                                 MAX_SPACING_M, "Şerit aralığı"),
            scan_speed=parse_number(self.scan_edit.text(), DEFAULT_SCAN_SPEED, MIN_SPEED, MAX_SPEED,
                                    "Tarama hızı", "m/s"))

    def _snapshot(self):
        """Yüklenenle haritayı karşılaştırmak için; kalkış yeri her yüklemede yeniden alınır."""
        return self.map.task, tuple(self.map.points), self.map.params, self.map.flip

    def _plan_changed(self, *_):
        for box, name, lo, hi in ((self.alt_edit, "", MIN_ALT_M, MAX_ALT_M),
                                  (self.radius_edit, "", MIN_RADIUS_M, MAX_RADIUS_M),
                                  (self.speed_edit, "", MIN_SPEED, MAX_SPEED),
                                  (self.spacing_edit, "", MIN_SPACING_M, MAX_SPACING_M),
                                  (self.scan_edit, "", MIN_SPEED, MAX_SPEED)):
            try:
                parse_number(box.text(), lo, lo, hi, name)
                theme.set_prop(box, "state", "")
            except ValueError:
                theme.set_prop(box, "state", "error")
        try:
            self.map.params = self._read_params()
        except ValueError:
            self.map.params = None
        self.map.update()
        self._refresh_map_state()

    def _map_status(self, note: str):
        if note != self._map_note:
            self._map_note = note
            self._refresh_map_state()

    def _refresh_map_state(self):
        plan, _, assumed = self.map.preview()
        if plan and assumed:
            self._map_pane_ref.set_state(f"yaklaşık {plan.length_m:.0f} m, önizleme", theme.MUTED)
        elif plan:
            loaded = self._uploaded is not None and self._uploaded == self._snapshot()
            self._map_pane_ref.set_state(f"{plan.length_m:.0f} m, " +
                                         ("Pixhawk'ta" if loaded else "yüklenmedi"),
                                         theme.OK if loaded else theme.WARN)
        else:
            self._map_pane_ref.set_state("çevrimdışı" if self._map_note else "")
        self._map_pane_ref.state.setToolTip(self._map_note)

    def _build_mission(self) -> Plan | None:
        """Haritadaki göreve ait plan; sorun varsa bildirir ve None döner."""
        def refuse(text):
            self.toasts.show_message(text, "warn")

        if self._upload:
            return refuse("Önceki yükleme henüz bitmedi.")
        if self._arm_text == "ARM":
            return refuse("Araç ARM durumda. Yeni görev araç yerdeyken yüklenir.")
        try:
            self._read_params()
        except ValueError as e:
            return refuse(str(e))
        plan, why = self.map.plan()
        if not plan:
            return refuse(why)
        far = self.map.farthest_m()
        if far > MAX_WP_DISTANCE_M:
            return refuse(f"En uzak nokta araca {far / 1000:.1f} km. Sınır {MAX_WP_DISTANCE_M / 1000:g} km "
                          "(config.py, MAX_WP_DISTANCE_M).")
        return plan

    def _start_upload(self, plan: Plan, start: bool):
        task = self.map.task
        origin, items = plan.packed()
        obj  = {"type": "wp_upload", "mission": task, "origin": origin, "items": items,
                "alt": self.map.params.alt, "scan": plan.scan}
        # Uzun görevlerin radyodan geçmesi zaman alır; tekrar aralığını boyuta göre aç
        interval = 3.0 + len(json.dumps(obj)) / 1500.0
        timeout  = interval * 6
        msg_id   = self._send_command(obj, "Rota", interval_s=interval, timeout_s=timeout)
        self._upload = {
            "id": msg_id, "mission": task, "start": start, "delivered": False,
            "deadline": time.monotonic() + timeout + 5.0, "plan": self._snapshot(),
            "target": self.target.currentData(),
        }
        self.map.set_adding(False)

    # ==================================================================
    # Hedefler
    # ==================================================================
    def _target_found(self, msg: dict):
        """Kamera hedefi tanıdı: haritada işaretle, ekrandaki etiketli kareyi kanıt olarak sakla."""
        cls = msg.get("cls")
        key = (cls, msg.get("lat"), msg.get("lon"))
        if cls not in TARGET_NAMES or key == self._last_target:
            return   # sonuç mesajları üç kez gelir
        self._last_target = key
        if self.map.targets.get(cls, {}).get("state") != "bırakıldı":
            self.map.set_target(cls, lat=float(msg["lat"]), lon=float(msg["lon"]), state="bulundu")
        self.log.add(f"{TARGET_NAMES[cls]} bulundu: {msg['lat']:.6f}, {msg['lon']:.6f}", "ok")
        QTimer.singleShot(600, lambda: self._save_evidence(cls))

    def _save_evidence(self, cls: str):
        EVIDENCE_DIR.mkdir(exist_ok=True)
        path = EVIDENCE_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}_{cls}.jpg"
        if self.camera.save_frame(path):
            self.log.add(f"Hedef görüntüsü kaydedildi: kanit/{path.name}")
        else:
            self.log.add("Hedef görüntüsü kaydedilemedi, kamera yayını yok", "warn")

    # ==================================================================
    # Komutlar
    # ==================================================================
    def cmd_upload(self):
        """Gönder: yalnızca yükler, görevi BAŞLATMAZ."""
        plan = self._build_mission()
        if plan:
            self._start_upload(plan, start=False)

    def _launch(self, task: str):
        """Yükle + başlat. Buton hangi görevse o görev gider; harita ona uydurulur."""
        self._set_task(task)
        plan = self._build_mission()
        if not plan:
            return
        if task == "task2" and self.magnet.on is False:
            return self.toasts.show_message("Görev 2 yükle başlar. Yükü mıknatısa tak ve Yükü tut'a bas.",
                                            "warn")
        far   = self.map.farthest_m()
        limit = TASK_LIMIT_MIN[task] * 60
        sec   = round(plan.flight_time(self.map.params.alt))
        facts = [("Rota", f"{plan.length_m:.0f} m", None),
                 ("Tahmini süre", f"{sec // 60}:{sec % 60:02d}" +
                  (" + bırakma" if task == "task2" else "") + f" (sınır {limit // 60} dk)",
                  theme.WARN if sec > limit * 0.8 else None),
                 ("İrtifa", f"{self.map.params.alt:g} m", None),
                 ("En uzak nokta", f"{far:.0f} m", theme.WARN if far > 300 else None)]
        if task == "task2":
            held = self.magnet.on
            facts += [("Hedef", self.target.currentText(), None),
                      ("Mıknatıs", "yükü tutuyor" if held else "durumu bilinmiyor",
                       None if held else theme.WARN)]
        body = ("Yükleme bitince kumandadan ARM etmen istenir. Araç ARM olunca kendisi kalkar. "
                if ARM_BY_PILOT else "Yükleme bitince motorlar çalışacak ve araç kalkacak. ")
        if ask(self, CMD_LABELS[task], body + "Çevre boş mu?",
               "Görevi başlat" if ARM_BY_PILOT else "Yükle ve kalk", facts):
            self._start_upload(plan, start=True)

    def cmd_task1(self):
        self._launch("task1")

    def cmd_task2(self):
        self._launch("task2")

    def _flight_command(self, name: str):
        self._cancel_pending_start()
        self._send_command({"type": "cmd", "name": name}, CMD_LABELS[name])

    def cmd_hold(self):
        self._flight_command("hold")

    def cmd_rtl(self):
        self._flight_command("rtl")

    def cmd_land(self):
        self._flight_command("land")

    def cmd_kill(self):
        self._flight_command("kill")   # bilerek onaysız: acil durumda saniye kaybettirmemeli

    def cmd_magnet(self):
        name = "magnet_off" if self.magnet.on else "magnet_on"
        if name == "magnet_off" and self._arm_text != "DISARM" and not ask(
                self, "Yükü bırak", "Araç uçuyor olabilir. Yük olduğu yerden düşer.",
                "Yükü bırak", danger=True):
            return
        # Ayrı kanal: bekleyen bir uçuş komutunun yerine geçmesin
        self._sik.send_reliable({"type": "cmd", "name": name}, channel="magnet")

    def cmd_wp_clear(self):
        if self._upload:
            return self.toasts.show_message("Yükleme sürüyor, bitmesini bekle.", "warn")
        if ask(self, "Pixhawk'taki görevi sil", "Pixhawk'a yüklenmiş görev silinir. "
               "Haritadaki noktalar kalır.", "Görevi sil", danger=True):
            self._send_command({"type": "wp_clear"}, CMD_LABELS["wp_clear"])

    def cmd_reboot(self):
        if ask(self, "Pixhawk'ı yeniden başlat", "Bağlantı birkaç saniye kesilir. Araç yerde olmalı.",
               "Yeniden başlat", danger=True):
            self._sik.send_reliable({"type": "fc_reboot"}, channel="param")


def main():
    # Wayland oturumunda XWayland'a düşme: bazı sürücülerde pencere büyütülünce bozuluyor
    if sys.platform.startswith("linux") and os.environ.get("WAYLAND_DISPLAY"):
        os.environ.setdefault("QT_QPA_PLATFORM", "wayland;xcb")
    app = QApplication(sys.argv)
    app.setApplicationName("YTÜ Maçka GCS")
    app.setDesktopFileName("ytu-macka-gcs")
    app.setStyle("Fusion")
    icon = QIcon()
    icon.addFile(str(theme.ASSETS / "logo.ico"), QSize(32, 32))
    icon.addFile(str(theme.ASSETS / "logo.png"))
    app.setWindowIcon(icon)
    theme.load_fonts()
    app.setStyleSheet(theme.stylesheet())
    window = GcsWindow()
    window.resize(1440, 860)
    window.showMaximized()
    window.centralWidget().setFocus()   # ilk düğme seçili görünmesin
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

"""
map_view.py
~~~~~~~~~~~
Gerçek dünya haritası: uydu veya sokak görüntüsü, nokta düzenleme, görev önizlemesi.

Görülen harita parçaları diske kaydedilir; aynı yer internetsizken de açılır. Uçuş
alanına gitmeden önce o bölgeyi internet varken bir kez açıp yakınlaşmak yeterlidir.
"""

import hashlib
import math
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor, QPainter, QPainterPath, QPen, QPixmap, QPolygonF,
)
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QWidget

import config
import theme
from mission_logic import NEEDED, POINT_NAMES, Plan, PlanParams, assumed_home, build_plan, scan_area
from theme import num, ui

TILE       = 256
CACHE_DIR  = Path(__file__).resolve().parent / "cache" / "tiles"
CACHE_DAYS = 14        # bundan eski parça internet varsa tazelenir
CACHE_MB   = 500
MAX_LAT    = 85.05
MIN_POINT_GAP_M = 3.0  # iki nokta bundan yakın konamaz
# Esri'nin o yakınlıkta görüntü yokken gönderdiği "Map data not yet available" parçası
NO_DATA_MD5 = "f27d9de7f80c13501f470595e327aa6d"


@dataclass(frozen=True)
class Layer:
    key: str
    name: str
    url: str
    max_zoom: int      # sunucunun verdiği en yüksek yakınlık; ötesi büyütülerek gösterilir
    credit: str
    parallel: int


LAYERS = {
    "uydu": Layer(
        "uydu", "Uydu",
        "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        19, "Esri, Maxar, Earthstar Geographics, GIS User Community", 4),
    "sokak": Layer(
        "sokak", "Sokak", "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        19, "© OpenStreetMap contributors", 2),
}


# ----------------------------------------------------------------------
# Web Mercator
# ----------------------------------------------------------------------

def to_world(lat: float, lon: float) -> tuple[float, float]:
    """(enlem, boylam) → 0..1 dünya koordinatı."""
    s = math.sin(math.radians(max(-MAX_LAT, min(MAX_LAT, lat))))
    return (lon + 180.0) / 360.0, 0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)


def to_latlon(x: float, y: float) -> tuple[float, float]:
    return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y)))), x * 360.0 - 180.0


def distance_m(a, b) -> float:
    """İki (enlem, boylam) arası metre."""
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2)
    return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(h)))


# ----------------------------------------------------------------------
# Harita parçaları
# ----------------------------------------------------------------------

class TileStore:
    """Bellek → disk → internet. İstekler sınırlıdır; ekrandan çıkanlar iptal edilir."""

    def __init__(self, parent, on_ready):
        self._net      = QNetworkAccessManager(parent)
        self._on_ready = on_ready
        self._memory: OrderedDict = OrderedDict()
        self._active: dict = {}
        self._queue: list  = []
        self._retry_at: dict = {}
        self.online: bool | None = None
        self._prune()

    @staticmethod
    def _path(key) -> Path:
        layer, z, x, y = key
        return CACHE_DIR / layer / str(z) / str(x) / str(y)

    def get(self, key) -> QPixmap | None:
        """Hazır parçayı döner; yoksa None. İndirme gerekiyorsa want() ister."""
        pm = self._memory.get(key)
        if pm is not None:
            self._memory.move_to_end(key)
            return pm
        path = self._path(key)
        if path.is_file():
            if path.stat().st_size == 0:
                return None   # sunucuda bu yakınlık yok; uzak yakınlıktaki parça büyütülür
            pm = QPixmap()
            if pm.loadFromData(path.read_bytes()):
                self._remember(key, pm)
                return pm
        return None

    def _remember(self, key, pm):
        self._memory[key] = pm
        while len(self._memory) > 500:
            self._memory.popitem(last=False)

    def want(self, keys: list):
        """Ekranda gereken parçalar, önem sırasıyla. Eski bekleyenlerin yerine geçer."""
        now, queue = time.time(), []
        for key in keys:
            if key in self._active or self._retry_at.get(key, 0) > now:
                continue
            try:
                if now - self._path(key).stat().st_mtime < CACHE_DAYS * 86400:
                    continue
            except OSError:
                pass
            queue.append(key)
        self._queue = queue
        wanted = set(keys)
        for key, reply in list(self._active.items()):
            if key not in wanted:
                reply.abort()
        self._pump()

    def _pump(self):
        while self._queue:
            layer = LAYERS[self._queue[0][0]]
            if len(self._active) >= layer.parallel:
                return
            key = self._queue.pop(0)
            _, z, x, y = key
            req = QNetworkRequest(QUrl(layer.url.format(z=z, x=x, y=y)))
            req.setRawHeader(b"User-Agent", config.MAP_USER_AGENT.encode("utf-8"))
            req.setTransferTimeout(12000)
            reply = self._net.get(req)
            self._active[key] = reply
            reply.finished.connect(lambda k=key, r=reply: self._finished(k, r))

    def _finished(self, key, reply):
        if self._active.get(key) is reply:
            del self._active[key]
        error = reply.error()
        data  = bytes(reply.readAll()) if error == QNetworkReply.NetworkError.NoError else b""
        reply.deleteLater()
        if error == QNetworkReply.NetworkError.OperationCanceledError:
            return self._pump()
        pm = QPixmap()
        no_data = data and hashlib.md5(data).hexdigest() == NO_DATA_MD5
        if no_data or (data and pm.loadFromData(data)):
            self.online = True
            if no_data:
                data = b""   # boş dosya: "bu parça yok, tekrar sorma"
            else:
                self._remember(key, pm)
            path = self._path(key)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            except OSError as e:
                print(f"[Harita] önbelleğe yazılamadı: {e}")
        else:
            self._retry_at[key] = time.time() + 20
            if error != QNetworkReply.NetworkError.ContentNotFoundError:
                self.online = False
        self._on_ready()
        self._pump()

    @staticmethod
    def _prune():
        """Önbellek sınırı aşarsa en eski parçaları siler."""
        try:
            files = [(f.stat().st_mtime, f.stat().st_size, f) for f in CACHE_DIR.rglob("*") if f.is_file()]
            total = sum(size for _, size, _ in files)
            for _, size, f in sorted(files, key=lambda t: t[0]):
                if total <= CACHE_MB * 1e6:
                    break
                f.unlink()
                total -= size
        except OSError:
            pass


# ----------------------------------------------------------------------
# Harita
# ----------------------------------------------------------------------

class MapView(QWidget):
    MIN_ZOOM, MAX_ZOOM = 3.0, 21.0
    points_changed    = Signal()
    point_refused     = Signal(str)     # nokta neden konmadı
    layer_status      = Signal(str)      # boş değilse gösterilecek uyarı
    adding_changed    = Signal(bool)
    follow_changed    = Signal(bool)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(320, 200)
        self.setMouseTracking(True)
        # Direk 1, Direk 2, tarama alanının iki köşesi; konmamış olan None
        self.points: list[tuple[float, float] | None] = [None] * len(POINT_NAMES)
        self.trail: list[tuple[float, float]] = []
        self.drone: tuple[float, float] | None = None
        self.yaw    = 0.0
        self.home: tuple[float, float] | None = None   # kalkış yeri: DISARM iken aracın konumu
        self.armed  = False
        self.task   = "task1"
        self.params: PlanParams | None = None
        self.flip   = False      # Görev 1: gidiş yolu direk hattının sağından
        self.targets: dict[str, dict] = {}   # kameranın bulduğu hedefler
        self.follow = True
        self.adding = False

        view = config.load_view()
        self.layer  = LAYERS.get(view["layer"], LAYERS["uydu"])
        self._cx, self._cy = to_world(view["lat"], view["lon"])
        self._zoom  = view["zoom"]
        self._had_fix = False

        self._press = None        # (başlangıç, son konum, sürüklenen nokta | None, hareket etti mi)
        self._hover = None
        self._plan_key, self._plan = None, (None, "")
        self._wanted = None
        self._tiles  = TileStore(self, self._tile_ready)
        self._retry  = QTimer(self)   # internet gelince eksikleri tamamla
        self._retry.setInterval(21000)
        self._retry.timeout.connect(self._refetch)
        self._retry.start()

    # ---------------- durum
    def set_drone(self, lat: float, lon: float):
        if abs(lat) < 1e-4 and abs(lon) < 1e-4:
            return   # GPS fix yokken gelen 0,0 konumu
        self.drone = (lat, lon)
        # Yarım metreden küçük GPS oynamasında rotayı yeniden hesaplama
        if not self.armed and (self.home is None or distance_m(self.home, self.drone) > 0.5):
            self.home = self.drone
        if not self.trail or self.trail[-1] != self.drone:
            self.trail.append(self.drone)
            del self.trail[:-2000]
        if not self._had_fix:
            self._had_fix = True
            self._zoom = max(self._zoom, 18.0)
            self._cx, self._cy = to_world(lat, lon)
        elif self.follow and self._press is None:
            self._cx, self._cy = to_world(lat, lon)
        self.update()

    def set_yaw(self, yaw: float):
        if abs(yaw - self.yaw) >= 1.0:
            self.yaw = yaw
            self.update()

    def set_layer(self, key: str):
        self.layer = LAYERS[key]
        self._wanted = None
        self.update()

    def set_task(self, task: str):
        self.task = task
        if self._next_point() is None:
            self.set_adding(False)
        self.update()

    def set_flip(self, on: bool):
        self.flip = on
        self._changed()

    def set_target(self, cls: str, **info):
        self.targets.setdefault(cls, {}).update(info)
        self.update()

    def set_follow(self, on: bool):
        if on != self.follow:
            self.follow = on
            self.follow_changed.emit(on)
        if on and self.drone:
            self._cx, self._cy = to_world(*self.drone)
            self.update()

    def set_adding(self, on: bool):
        if on != self.adding:
            self.adding = on
            self.setCursor(Qt.CursorShape.CrossCursor if on else Qt.CursorShape.ArrowCursor)
            self.adding_changed.emit(on)
            self.update()

    def save_view(self):
        lat, lon = to_latlon(self._cx, self._cy)
        config.save_view(lat, lon, self._zoom, self.layer.key)

    # ---------------- noktalar
    def _changed(self):
        self.points_changed.emit()
        self.update()

    def _next_point(self) -> int | None:
        """Bu görev için sıradaki boş nokta."""
        return next((i for i in range(NEEDED[self.task]) if self.points[i] is None), None)

    def add_point(self, lat: float, lon: float) -> bool:
        i = self._next_point()
        if i is None:
            self.point_refused.emit("Bu görevin tüm noktaları kondu. Taşımak için sürükle, silmek için "
                                    "sağ tıkla.")
            return False
        near = next((k for k, q in enumerate(self.points)
                     if q and distance_m(q, (lat, lon)) < MIN_POINT_GAP_M), None)
        if near is not None:
            self.point_refused.emit(f"{POINT_NAMES[i]}, {POINT_NAMES[near]} noktasına çok yakın. "
                                    f"En az {MIN_POINT_GAP_M:g} m uzağa koy.")
            return False
        self.points[i] = (round(lat, 7), round(lon, 7))
        if self._next_point() is None:
            self.set_adding(False)
        self._changed()
        return True

    def undo_point(self):
        last = next((i for i in reversed(range(len(self.points))) if self.points[i]), None)
        if last is not None:
            self.points[last] = None
            self._changed()

    def clear_points(self):
        self.points = [None] * len(POINT_NAMES)
        self._changed()

    def clear_trail(self):
        self.trail.clear()
        self.targets.clear()
        self.update()

    def plan(self) -> tuple[Plan | None, str]:
        """Uçulacak görev: (görev, "") ya da (None, neden çizilemediği). Araç konumu şart."""
        return self._compute(self.home)

    def preview(self) -> tuple[Plan | None, str, bool]:
        """Çizim için. Araç konumu yoksa varsayılan kalkış yeriyle hesaplar: (görev, neden, varsayım mı)."""
        if self.home or not (self.points[0] and self.points[1]):
            return *self.plan(), False
        try:
            home = assumed_home(self.points[0], self.points[1])
        except ValueError as e:
            return None, str(e), True
        return *self._compute(home), True

    def _compute(self, home) -> tuple[Plan | None, str]:
        key = (self.task, tuple(self.points), home, self.params, self.flip)
        if key != self._plan_key:
            self._plan_key = key
            try:
                if self.params is None:
                    raise ValueError("Görev değerlerinden biri geçersiz.")
                self._plan = (build_plan(self.task, self.points, home, self.params, self.flip), "")
            except ValueError as e:
                self._plan = (None, str(e))
        return self._plan

    def farthest_m(self) -> float | None:
        """Rotanın kalkış yerine en uzak noktası."""
        plan, _ = self.plan()
        return max(distance_m(self.home, q) for q in plan.path) if plan else None

    # ---------------- görünüm
    def _scale(self) -> float:
        return TILE * 2.0 ** self._zoom

    def to_px(self, lat: float, lon: float) -> QPointF:
        x, y = to_world(lat, lon)
        s = self._scale()
        return QPointF((x - self._cx) * s + self.width() / 2, (y - self._cy) * s + self.height() / 2)

    def from_px(self, pos: QPointF) -> tuple[float, float]:
        s = self._scale()
        return to_latlon(self._cx + (pos.x() - self.width() / 2) / s,
                         self._cy + (pos.y() - self.height() / 2) / s)

    def meters_per_px(self) -> float:
        lat, _ = to_latlon(self._cx, self._cy)
        return 40075016.686 * math.cos(math.radians(lat)) / self._scale()

    def zoom_by(self, steps: float, anchor: QPointF | None = None):
        anchor = anchor or QPointF(self.width() / 2, self.height() / 2)
        if self.follow and self.drone:
            anchor = QPointF(self.width() / 2, self.height() / 2)
        before = self.from_px(anchor)
        self._zoom = max(self.MIN_ZOOM, min(self.MAX_ZOOM, self._zoom + steps))
        wx, wy = to_world(*before)
        s = self._scale()
        self._cx = wx - (anchor.x() - self.width() / 2) / s
        self._cy = wy - (anchor.y() - self.height() / 2) / s
        self._clamp()
        self.update()

    def _clamp(self):
        self._cx, self._cy = self._cx % 1.0, max(0.0, min(1.0, self._cy))

    def fit(self):
        """Tüm noktaları, rotayı ve aracı kadraja sığdırır."""
        plan = self.preview()[0]
        pts = [*filter(None, self.points), *(plan.path if plan else ())]
        if self.drone:
            pts.append(self.drone)
        if not pts:
            return
        self.set_follow(False)
        world = [to_world(*p) for p in pts]
        xs, ys = [w[0] for w in world], [w[1] for w in world]
        self._cx, self._cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        span = max((max(xs) - min(xs)) / max(1, self.width() - 140),
                   (max(ys) - min(ys)) / max(1, self.height() - 140), 1e-12)
        self._zoom = max(self.MIN_ZOOM, min(19.5, math.log2(1 / span / TILE)))
        self.update()

    # ---------------- fare
    def _point_at(self, pos: QPointF) -> int | None:
        for i in reversed(range(len(self.points))):
            if self.points[i] is None:
                continue
            d = self.to_px(*self.points[i]) - pos
            if math.hypot(d.x(), d.y()) <= 16:
                return i
        return None

    def mousePressEvent(self, e):
        pos = e.position()
        hit = self._point_at(pos)
        if e.button() == Qt.MouseButton.RightButton:
            if hit is not None:
                self.points[hit] = None
                self._changed()
        elif e.button() == Qt.MouseButton.LeftButton:
            self._press = [pos, pos, hit, False]

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self._press is None:
            hover = self._point_at(pos)
            if hover != self._hover:
                self._hover = hover
                self.setCursor(Qt.CursorShape.SizeAllCursor if hover is not None else
                               Qt.CursorShape.CrossCursor if self.adding else Qt.CursorShape.ArrowCursor)
                self.update()
            return
        start, last, wp, moved = self._press
        if not moved and (pos - start).manhattanLength() < 5:
            return
        self._press[1], self._press[3] = pos, True
        if wp is not None:
            lat, lon = self.from_px(pos)
            self.points[wp] = (round(lat, 7), round(lon, 7))
            self._changed()
        else:
            self.set_follow(False)
            s = self._scale()
            self._cx -= (pos.x() - last.x()) / s
            self._cy -= (pos.y() - last.y()) / s
            self._clamp()
            self.update()

    def mouseReleaseEvent(self, e):
        if self._press is None or e.button() != Qt.MouseButton.LeftButton:
            return
        _, _, wp, moved = self._press
        self._press = None
        if not moved and wp is None and self.adding:
            self.add_point(*self.from_px(e.position()))

    def mouseDoubleClickEvent(self, e):
        if self.adding:
            return   # çift tıklama aynı yere iki nokta koymasın
        if e.button() == Qt.MouseButton.LeftButton:
            self.zoom_by(1.0, e.position())

    def wheelEvent(self, e):
        self.zoom_by(e.angleDelta().y() / 120.0 * 0.5, e.position())

    def leaveEvent(self, _e):
        self._hover = None
        self.update()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape and self.adding:
            self.set_adding(False)
        else:
            super().keyPressEvent(e)

    # ---------------- parçalar
    def _tile_ready(self):
        self.update()
        self.layer_status.emit("" if self._tiles.online is not False else
                               "Harita sunucusuna ulaşılamıyor, kayıtlı parçalar gösteriliyor")

    def _refetch(self):
        self._wanted = None
        self.update()

    def _draw_tiles(self, p: QPainter):
        ratio = self.devicePixelRatioF()
        z = max(0, min(self.layer.max_zoom, round(self._zoom + (0.4 if ratio > 1.3 else 0.0))))
        n = 2 ** z
        size = self._scale() / n
        left = self._cx * n - self.width() / 2 / size
        top  = self._cy * n - self.height() / 2 / size
        x0, x1 = math.floor(left), math.floor(left + self.width() / size)
        y0, y1 = max(0, math.floor(top)), min(n - 1, math.floor(top + self.height() / size))
        missing, mx, my = [], (x0 + x1) / 2, (y0 + y1) / 2
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        any_drawn = False
        for ty in range(y0, y1 + 1):
            for tx in range(x0, x1 + 1):
                # Komşu parçalar arasında ince çizgi kalmasın diye tam piksele oturt
                ax, ay = round((tx - left) * size), round((ty - top) * size)
                bx, by = round((tx + 1 - left) * size), round((ty + 1 - top) * size)
                target = QRectF(ax, ay, bx - ax, by - ay)
                key = (self.layer.key, z, tx % n, ty)
                pm  = self._tiles.get(key)
                missing.append((math.hypot(tx - mx, ty - my), key))
                if pm is not None:
                    p.drawPixmap(target, pm, QRectF(pm.rect()))
                    any_drawn = True
                else:
                    any_drawn |= self._draw_parent(p, target, z, tx % n, ty)
        keys = [k for _, k in sorted(missing)]
        if keys != self._wanted:
            self._wanted = keys
            QTimer.singleShot(0, lambda: self._tiles.want(self._wanted or []))
        return any_drawn

    def _draw_parent(self, p, target, z, x, y) -> bool:
        """Parça inene kadar daha uzak yakınlıktaki parçanın ilgili köşesini büyüt."""
        for up in range(1, 6):
            if z - up < 0:
                return False
            pm = self._tiles.get((self.layer.key, z - up, x >> up, y >> up))
            if pm is not None:
                part = pm.width() / 2 ** up
                p.drawPixmap(target, pm, QRectF((x % 2 ** up) * part, (y % 2 ** up) * part, part, part))
                return True
        return False

    # ---------------- çizim
    @theme.safe_paint
    def paintEvent(self, p):
        p.fillRect(self.rect(), QColor(theme.GLASS))
        has_map = self._draw_tiles(p)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not has_map:
            self._draw_grid(p)
        elif self.layer.key == "uydu":
            p.fillRect(self.rect(), QColor(6, 16, 24, 45))   # çizimler parlak zeminde seçilsin

        self._draw_mission(p)
        if len(self.trail) > 1:
            self._line(p, self.trail, theme.SKY, 3)
        self._draw_points(p)
        self._draw_targets(p)
        if self.drone:
            self._draw_drone(p)
        self._draw_furniture(p)

    def _line(self, p, points, color, width, dashed=False):
        poly = QPolygonF([self.to_px(*q) for q in points])
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(0, 0, 0, 130), width + 2.5, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolyline(poly)
        pen = QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap,
                   Qt.PenJoinStyle.RoundJoin)
        if dashed:
            pen.setDashPattern([5, 3])
        p.setPen(pen)
        p.drawPolyline(poly)

    def _draw_grid(self, p):
        p.setPen(QPen(QColor(theme.PANEL), 1))
        for x in range(self.width() // 2 % 64, self.width(), 64):
            p.drawLine(x, 0, x, self.height())
        for y in range(self.height() // 2 % 64, self.height(), 64):
            p.drawLine(0, y, self.width(), y)

    def _draw_mission(self, p):
        corners = None
        if self.task == "task2" and all(self.points):
            try:
                corners = scan_area(*self.points)
            except ValueError:
                pass   # direkler üst üste; nedeni haritanın üstünde yazar
        if corners:
            area = QPolygonF([self.to_px(*q) for q in corners])
            p.setPen(QPen(QColor(theme.ACCENT), 2))
            p.setBrush(theme.rgba(theme.ACCENT, 0.13))
            p.drawPolygon(area)
            w, h = distance_m(corners[0], corners[1]), distance_m(corners[1], corners[2])
            box = area.boundingRect()
            self._tag(p, QPointF(box.center().x(), box.bottom() + 16), f"{w:.0f} × {h:.0f} m")
        plan, _, assumed = self.preview()
        if plan:
            self._line(p, plan.path, theme.ACCENT, 2.2)
            self._arrows(p, plan.path)
            start = self.to_px(*plan.path[0])
            p.setPen(QPen(QColor(0, 0, 0, 160), 2))
            p.setBrush(QColor(theme.MUTED if assumed else theme.OK))
            p.drawEllipse(start, 6, 6)
            if assumed:
                self._tag(p, start + QPointF(0, 20), "varsayılan kalkış")
        elif self.points[0] and self.points[1]:
            self._line(p, self.points[:2], theme.ACCENT, 1.6, dashed=True)

    def _arrows(self, p, path):
        """Rota üzerinde uçuş yönü; ekranda yaklaşık 90 pikselde bir."""
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("white"))
        pts  = [self.to_px(*q) for q in path]
        step = max(90.0, sum(math.hypot(b.x() - a.x(), b.y() - a.y())
                             for a, b in zip(pts, pts[1:])) / 400)   # yakınlaşınca ok sayısı patlamasın
        walked = step / 2
        for a, b in zip(pts, pts[1:]):
            d = b - a
            length = math.hypot(d.x(), d.y())
            if length < 1e-6:
                continue
            while walked < length:
                p.save()
                p.translate(a + d * (walked / length))
                p.rotate(math.degrees(math.atan2(d.y(), d.x())))
                p.drawPolygon(QPolygonF([QPointF(6, 0), QPointF(-4, -4.5), QPointF(-4, 4.5)]))
                p.restore()
                walked += step
            walked -= length

    def _tag(self, p, center: QPointF, text: str):
        p.setFont(ui(14, 600))
        w = p.fontMetrics().horizontalAdvance(text) + 14
        box = QRectF(center.x() - w / 2, center.y() - 11, w, 22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.rgba(theme.GLASS, 0.82))
        p.drawRoundedRect(box, 4, 4)
        p.setPen(QColor(theme.TEXT))
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    def _draw_points(self, p):
        for i, point in enumerate(self.points):
            if point is None:
                continue
            used = i < NEEDED[self.task]
            c = self.to_px(*point)
            r = 15 if i == self._hover else 13
            p.setPen(QPen(QColor(0, 0, 0, 170), 2.5))
            p.setBrush(QColor(theme.ACCENT if used else theme.MUTED))
            p.drawEllipse(c, r, r)
            p.setPen(QColor(theme.ON_ACCENT))
            p.setFont(num(13, bold=True))
            p.drawText(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), Qt.AlignmentFlag.AlignCenter, str(i + 1))
            if used and (i < 2 or i == self._hover):
                self._tag(p, c + QPointF(0, -28), POINT_NAMES[i])

    def _draw_targets(self, p):
        """Kameranın bulduğu hedefler, gerçek boyutunda (uzaktan bakarken en az 8 piksel)."""
        for cls, t in self.targets.items():
            if "lat" not in t:
                continue
            sides, size, color, name = {"kare": (4, 2.83, "#2f7bff", "Kare"),
                                        "ucgen": (3, 0.58, "#ff3b3b", "Üçgen")}[cls]
            c = self.to_px(t["lat"], t["lon"])
            r = max(8.0, size / self.meters_per_px())
            p.setPen(QPen(QColor("white"), 2))
            p.setBrush(QColor(color))
            p.drawPolygon(QPolygonF([c + QPointF(r * math.sin(a), -r * math.cos(a))
                                     for a in (2 * math.pi * (k + (sides == 4) / 2) / sides for k in range(sides))]))
            self._tag(p, c + QPointF(0, r + 16), f"{name}: {t['state']}")

    def _draw_drone(self, p):
        p.save()
        p.translate(self.to_px(*self.drone))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.rgba(theme.SKY, 0.25))
        p.drawEllipse(QPointF(0, 0), 24, 24)
        p.rotate(self.yaw)
        arrow = QPainterPath(QPointF(0, -17))
        for x, y in ((12, 13), (0, 7), (-12, 13)):
            arrow.lineTo(x, y)
        arrow.closeSubpath()
        p.setPen(QPen(QColor("#04202f"), 2.5))
        p.setBrush(QColor("white"))
        p.drawPath(arrow)
        p.restore()

    def _draw_furniture(self, p):
        # Ölçek
        mpp  = self.meters_per_px()
        step = next((s * 10 ** e for e in range(0, 7) for s in (1, 2, 5) if s * 10 ** e / mpp >= 70), 10 ** 7)
        w, x, y = step / mpp, 14, self.height() - 14
        for color, width in ((QColor(0, 0, 0, 170), 5), (QColor(theme.TEXT), 2)):
            p.setPen(QPen(color, width))
            p.drawPolyline([QPointF(x, y - 6), QPointF(x, y), QPointF(x + w, y), QPointF(x + w, y - 6)])
        self._tag(p, QPointF(x + w / 2, y - 18), f"{step} m" if step < 1000 else f"{step // 1000} km")

        # Kaynak bilgisi (harita sağlayıcılarının koşulu)
        p.setFont(ui(12))
        credit = self.layer.credit
        tw = p.fontMetrics().horizontalAdvance(credit) + 10
        box = QRectF(self.width() - tw, self.height() - 18, tw, 18)
        p.fillRect(box, theme.rgba(theme.GLASS, 0.75))
        p.setPen(QColor(theme.MUTED))
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, credit)

        n = self._next_point() if self.adding else None
        plan, why, assumed = self.preview()
        if n is not None:
            hint = f"{POINT_NAMES[n]} için haritaya tıkla" + (" (piste yakın olan)" if n == 0 else "")
        elif self._next_point() is None and plan is None:
            hint = why   # rota neden çizilemedi
        elif plan and assumed:
            hint = "Önizleme. Araç konumu gelince rota gerçek kalkış yerinden çizilir"
        else:
            hint = "" if self.drone else "GPS konumu bekleniyor"
        if hint:
            self._tag(p, QPointF(self.width() / 2, 24), hint)



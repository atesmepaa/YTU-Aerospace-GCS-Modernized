"""
mission_logic.py
~~~~~~~~~~~~~~~~
Yarışma görevlerinin rotaları (Uluslararası İHA Yarışması, Döner Kanat, 2026 şartnamesi).
Arayüz bağımlılığı yoktur — bağımsız test edilebilir.

Noktalar (haritadaki sıra):
  1 Direk 1 (piste yakın)   2 Direk 2   3-4 Tarama alanının karşılıklı iki köşesi
Kalkış ve iniş yeri aracın yükleme anındaki konumudur; pist başlangıç/bitiş çizgisinin
pist tarafında durduğu için dönüşte çizgi kendiliğinden geçilir.
"""

import math
from dataclasses import dataclass, field

M_PER_DEG = 111320.0
ARC_STEP_DEG = 45.0      # direk etrafında ardışık noktaların açısı
MAX_LANES    = 60        # taramada en çok şerit (görev Pixhawk'a sığsın)
MIN_HOME_GAP_M = 2.0     # kalkış yeri direğe bundan yakın olamaz
MAX_REACH_M  = 5000.0    # bundan uzaktaki noktalara rota hesaplanmaz
TURN_ACCEL   = 2.0       # dönüşte beklenen yanal ivme (m/s²), yalnızca süre tahmini için


# ------------------------------------------------------------------
# Yerel düzlem: x = Direk 1 → Direk 2, s = gidiş yolunun geçtiği yan
# ------------------------------------------------------------------

class Field:
    """Direk 1 merkezli, direk hattına hizalı metre ekseni."""

    def __init__(self, pole1, pole2, flip: bool = False):
        self.lat0, self.lon0 = pole1
        self._k = M_PER_DEG * max(0.01, math.cos(math.radians(pole1[0])))
        e, n = (pole2[1] - self.lon0) * self._k, (pole2[0] - self.lat0) * M_PER_DEG
        self.length = math.hypot(e, n)
        if self.length < 1.0:
            raise ValueError("Direk 1 ile Direk 2 aynı yerde olamaz.")
        self._x = (e / self.length, n / self.length)
        # Direk 1'den 2'ye giderken sol yan; flip ile sağ yan
        sign = -1.0 if flip else 1.0
        self._s = (-self._x[1] * sign, self._x[0] * sign)

    def to_local(self, point) -> tuple[float, float]:
        e, n = (point[1] - self.lon0) * self._k, (point[0] - self.lat0) * M_PER_DEG
        return e * self._x[0] + n * self._x[1], e * self._s[0] + n * self._s[1]

    def to_latlon(self, x: float, s: float) -> tuple[float, float]:
        e = x * self._x[0] + s * self._s[0]
        n = x * self._x[1] + s * self._s[1]
        return self.lat0 + n / M_PER_DEG, self.lon0 + e / self._k


@dataclass
class Plan:
    """Pixhawk'a gidecek görev: noktalar ve aralarındaki hız komutları."""
    # {"lat","lon"}, eğri çizilerek varılacak {"lat","lon","curve":1} veya {"speed"}
    items: list = field(default_factory=list)
    scan: tuple[int, int] | None = None           # taramanın items içindeki ilk/son sırası
    length_m: float = 0.0
    duration_s: float = 0.0                       # noktalar arası, sabit hızla

    @property
    def path(self) -> list[tuple[float, float]]:
        return [(i["lat"], i["lon"]) for i in self.items if "lat" in i]

    def packed(self) -> tuple[list, list]:
        """
        Radyodan küçük geçsin diye: (başlangıç, öğeler). Nokta [Δenlem, Δboylam] (1e-7 derece,
        başlangıca göre), eğri nokta [.., .., 1], hız komutu düz sayı.
        """
        lat0, lon0 = (round(v * 1e7) for v in self.path[0])
        return [lat0, lon0], [
            i["speed"] if "speed" in i else
            [round(i["lat"] * 1e7) - lat0, round(i["lon"] * 1e7) - lon0] + [1] * ("curve" in i)
            for i in self.items]

    def flight_time(self, alt: float) -> float:
        """Kalkıştan inişe kaba süre tahmini (s); hızlanma payı simülatörden, bırakma hariç."""
        climb, land = alt / 2.5, min(alt, 10.0) / 0.5 + max(0.0, alt - 10.0) / 1.5
        return 1.15 * self.duration_s + climb + land


# ------------------------------------------------------------------
# Yardımcılar
# ------------------------------------------------------------------

def _arc(cx: float, r: float, outward: int, start: float, end: float) -> list:
    """
    Direğin dışından dönen yay. Açı gidiş yanından (s) dışa doğru ölçülür:
    0 = gidiş yanı, 90 = direğin dışı, 180 = karşı yan. outward: Direk 2 için +1, Direk 1 için -1.
    """
    n = max(1, math.ceil((end - start) / ARC_STEP_DEG))
    pts = []
    for i in range(n + 1):
        a = math.radians(start + (end - start) * i / n)
        pts.append((cx + outward * r * math.sin(a), r * math.cos(a), i > 0))
    return pts


def _exit_angle(cx: float, r: float, target) -> float:
    """Direk 2'yi dolanırken hedefe teğet çıkılacak açı (180° civarı)."""
    best = None
    for tenth in range(900, 2700):
        a = math.radians(tenth / 10)
        px, ps = cx + r * math.sin(a), r * math.cos(a)
        tx, ts = math.cos(a), -math.sin(a)          # hareket yönü
        dx, ds = target[0] - px, target[1] - ps
        if tx * dx + ts * ds <= 0:
            continue
        off = abs(tx * ds - ts * dx) / math.hypot(dx, ds)
        if best is None or off < best[0]:
            best = (off, tenth / 10)
    return best[1] if best else 180.0


def _finish(field_: Field, legs: list, scan=None) -> Plan:
    """legs: [(hız, [(x, s) veya (x, s, eğri mi), ...])] → Plan"""
    plan, last = Plan(), None
    for k, (speed, pts) in enumerate(legs):
        plan.items.append({"speed": round(speed, 2)})
        first = len(plan.items)
        for x, s, *curve in pts:
            p, curve = (x, s), bool(curve and curve[0])
            if last is not None:
                d = math.dist(p, last)
                if d < 0.3:
                    continue
                plan.length_m += d
                v = speed
                if curve:   # kiriş d, açı ARC_STEP_DEG → yarıçap; dönüşte hız ivmeyle sınırlı
                    v = min(speed, math.sqrt(TURN_ACCEL * d / math.radians(ARC_STEP_DEG)))
                plan.duration_s += d / v
            last = p
            lat, lon = field_.to_latlon(*p)
            plan.items.append({"lat": round(lat, 7), "lon": round(lon, 7), **({"curve": 1} if curve else {})})
        if k == scan:
            plan.scan = (first, len(plan.items) - 1)
    return plan


# ------------------------------------------------------------------
# Görev 1 — iki direk arasında 2 tur sonsuz (∞), Şekil 6
# ------------------------------------------------------------------

def _clearance(a, b, c) -> float:
    """c noktasının a-b doğru parçasına uzaklığı."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    sq = dx * dx + dy * dy
    t  = 0.0 if sq < 1e-9 else min(1.0, max(0.0, ((c[0] - a[0]) * dx + (c[1] - a[1]) * dy) / sq))
    return math.dist((a[0] + t * dx, a[1] + t * dy), c)


def _from_home(h, side: float, d: float, r: float) -> list[tuple[float, float]]:
    """
    Kalkış yerinden (h) Direk 1'in yanındaki (0, side) noktasına, direklerin üstünden geçmeyen
    ara noktalar. Gerekirse Direk 1'in arkasından (pist tarafından) dolanır; direklerin
    arasından geçmez. Dönüşte aynı yol tersten uçulur.
    """
    poles = ((0.0, 0.0), (d, 0.0))
    if min(math.dist(h, p) for p in poles) < MIN_HOME_GAP_M:
        raise ValueError(f"Araç bir direğin {MIN_HOME_GAP_M:g} m'den yakınında. Kalkış için uzaklaştır.")
    k = math.copysign(r, h[1])
    for via in ([], [(-r, 0.0)], [(-r, side)], [(-r, k), (-r, side)]):
        path = [h, *via, (0.0, side)]
        if all(_clearance(a, b, p) >= min(0.7 * r, 0.9 * math.dist(h, p))
               for a, b in zip(path, path[1:]) for p in poles):
            return via
    raise ValueError("Kalkış yerinden rota direğin üstünden geçiyor. Aracı Direk 1'in arkasına, "
                     "pist tarafına al.")


def plan_task1(pole1, pole2, home, radius_m: float, speed: float, laps: int = 2,
               flip: bool = False) -> Plan:
    """
    Kalkış → Direk 1'in yanından Direk 2'ye → laps tur ∞ → Direk 2'nin arkasından son
    dönüş → pist. Direkler her dönüşte içeride kalır.
    """
    f = Field(pole1, pole2, flip)
    if f.length < 4 * radius_m:
        raise ValueError(f"Direkler arası {f.length:.0f} m; {radius_m:g} m yarıçap için çok yakın.")
    h, d, r = f.to_local(home), f.length, radius_m
    a = math.degrees(math.asin(2 * r / d))           # çapraz geçişlerin teğet açısı
    via = _from_home(h, r, d, r)
    pts = [h, *via, (0.0, r)]
    for lap in range(laps):
        pts += _arc(d, r, +1, 0.0 if lap == 0 else -a, 180.0 + a)
        pts += _arc(0.0, r, -1, -a, 180.0 + a)
    # Dönüş: kalkıştaki gibi Direk 1'in gidiş yanından (üstünden geçmeden) piste
    pts += _arc(d, r, +1, -a, _exit_angle(d, r, (0.0, r)))
    pts += [(0.0, r), *via[::-1], h]
    return _finish(f, [(speed, pts)])


# ------------------------------------------------------------------
# Görev 2 — Direk 2'yi dolan, alanı tara, piste dön, Şekil 7
# ------------------------------------------------------------------

def scan_flip(pole1, pole2, corner_a, corner_b) -> bool:
    """Gidiş yolu tarama alanının karşı yanından geçmeli."""
    f = Field(pole1, pole2)
    return (f.to_local(corner_a)[1] + f.to_local(corner_b)[1]) > 0


def scan_area(pole1, pole2, corner_a, corner_b) -> list[tuple[float, float]]:
    """Direk hattına paralel tarama dikdörtgeninin dört köşesi (çizim için)."""
    f = Field(pole1, pole2)
    (x1, s1), (x2, s2) = f.to_local(corner_a), f.to_local(corner_b)
    return [f.to_latlon(*p) for p in ((x1, s1), (x2, s1), (x2, s2), (x1, s2))]


def plan_task2(pole1, pole2, corner_a, corner_b, home, spacing_m: float, scan_speed: float,
               transit_speed: float, radius_m: float) -> Plan:
    f = Field(pole1, pole2, scan_flip(pole1, pole2, corner_a, corner_b))
    h, d, r = f.to_local(home), f.length, radius_m
    (x1, s1), (x2, s2) = f.to_local(corner_a), f.to_local(corner_b)
    x1, x2, s1, s2 = min(x1, x2), max(x1, x2), min(s1, s2), max(s1, s2)
    if min(x2 - x1, s2 - s1) < 2.0:
        raise ValueError("Tarama alanı çok dar. 3 ve 4 alanın karşılıklı köşeleri olmalı.")

    # Şeritler uzun kenara paralel ve kenarlardan yarım şerit içeride: kamera alanın
    # dışını değil içini görsün
    along_x = (x2 - x1) >= (s2 - s1)
    lo, hi  = (s1, s2) if along_x else (x1, x2)
    n       = max(1, math.ceil((hi - lo) / spacing_m - 1e-6))
    if n > MAX_LANES:
        raise ValueError(f"Tarama alanı {hi - lo:.0f} m genişliğinde, {n} şerit çıkıyor (en çok {MAX_LANES}). "
                         "Köşeleri veya şerit aralığını düzelt.")
    levels  = [lo + (hi - lo) * (i + 0.5) / n for i in range(n)]
    ends    = (x2, x1) if along_x else (s2, s1)
    lanes   = []
    for i, level in enumerate(levels):
        a, b = ends if i % 2 == 0 else ends[::-1]
        lanes += [(a, level), (b, level)] if along_x else [(level, a), (level, b)]

    # Direk 2'nin arkasından çıkışa en yakın köşeden başla
    options = []
    for flip_order in (False, True):
        for flip_dir in (False, True):
            pts = list(lanes)
            if flip_order:
                pts = [((x, lo + hi - s) if along_x else (lo + hi - x, s)) for x, s in pts]
            if flip_dir:
                pts = [((x1 + x2 - x, s) if along_x else (x, s1 + s2 - s)) for x, s in pts]
            options.append((math.dist((d, -r), pts[0]) + math.dist(pts[-1], h), pts))
    lanes = min(options, key=lambda o: o[0])[1]

    out = [h, *_from_home(h, r, d, r), (0.0, r)] + _arc(d, r, +1, 0.0, max(180.0, _exit_angle(d, r, lanes[0])))
    # Dönüşte Direk 1'in alan tarafından geçilir. Yükler erken biterse araç alanın neresinde
    # olursa olsun bu noktaya gider; yolu direklerin üstünden geçmez.
    return _finish(f, [(transit_speed, out), (scan_speed, lanes),
                       (transit_speed, [(0.0, -r), *_from_home(h, -r, d, r)[::-1], h])],
                   scan=1)


# ------------------------------------------------------------------
# Arayüzün kullandığı tek giriş
# ------------------------------------------------------------------

POINT_NAMES = ("Direk 1", "Direk 2", "Alan köşesi", "Alan karşı köşesi")
NEEDED      = {"task1": 2, "task2": 4}      # görevin kullandığı nokta sayısı


@dataclass(frozen=True)
class PlanParams:
    alt: float
    radius: float         # direk dönüş yarıçapı
    speed: float          # Görev 1 ve geçiş hızı
    spacing: float        # Görev 2 şerit aralığı
    scan_speed: float     # Görev 2 tarama hızı


def assumed_home(pole1, pole2) -> tuple[float, float]:
    """Araç konumu yokken önizleme için varsayılan kalkış yeri: Direk 1'in 15 m gerisi."""
    return Field(pole1, pole2).to_latlon(-15.0, 0.0)


def build_plan(task: str, points, home, p: PlanParams, flip: bool = False) -> Plan:
    """Uçulacak görev. Eksik veya anlamsız girdide operatöre gösterilecek ValueError."""
    missing = [POINT_NAMES[i] for i in range(NEEDED[task]) if points[i] is None]
    if missing:
        raise ValueError(f"Haritada eksik nokta: {', '.join(missing)}.")
    if home is None:
        raise ValueError("Araç konumu yok. Kalkış yeri bilinmeden rota çizilemez, GPS'i bekle.")
    far = max(math.dist((0, 0), ((q[0] - home[0]) * M_PER_DEG,
                                 (q[1] - home[1]) * M_PER_DEG * math.cos(math.radians(home[0]))))
              for q in points[:NEEDED[task]])
    if far > MAX_REACH_M:
        raise ValueError(f"Noktalardan biri araca {far / 1000:.0f} km uzakta.")
    if task == "task1":
        return plan_task1(points[0], points[1], home, p.radius, p.speed, flip=flip)
    return plan_task2(*points[:4], home, p.spacing, p.scan_speed, p.speed, p.radius)


# ------------------------------------------------------------------
# Kullanıcı girdisi
# ------------------------------------------------------------------

def parse_number(text: str, default: float, lo: float, hi: float, name: str, unit: str = "m") -> float:
    """
    Kutudaki metni sayıya çevirir; ondalık virgül kabul edilir, boşsa default.
    Geçersiz veya aralık dışıysa ValueError — sessizce varsayılana dönülmez.
    """
    text = text.strip().replace(",", ".")
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{name} sayı olmalı: '{text}'") from None
    if not (lo <= value <= hi):   # nan da buraya düşer
        raise ValueError(f"{name} {lo:g} ile {hi:g} {unit} arasında olmalı: '{text}'")
    return value

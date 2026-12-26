"""
ui_components.py
~~~~~~~~~~~~~~~~
Uygulamanın özel widget'larını içerir:
  - TelemetryCell   : Tek telemetri değeri (başlık + değer + ayrıntı)
  - EventLog        : Zaman damgalı olay listesi
  - IMUWidget       : Pitch/Roll görsel göstergesi
  - PayloadWidget   : Yük durumu (yeşil/kırmızı)
  - CameraWidget    : MJPEG canlı akışı
  - MapWidget       : GPS haritası, WP yönetimi, TASK1/TASK2 önizleme
"""

import io
import math
import threading
import time
import urllib.request

import customtkinter as ctk
from PIL import Image, ImageOps

import config
import theme
from config import (
    DEFAULT_ALT_M, MIN_ALT_M, MAX_ALT_M,
    DEFAULT_SPACING_M, MIN_SPACING_M, MAX_SPACING_M,
)
from mission_logic import generate_task1_figure8_waypoints, parse_number
from theme import button, entry, mono, set_enabled, ui


# ======================================================================
# Telemetri hücresi
# ======================================================================

class TelemetryCell(ctk.CTkFrame):
    def __init__(self, parent, title: str, value: str = "--"):
        super().__init__(parent, fg_color="transparent")
        ctk.CTkLabel(self, text=title, text_color=theme.MUTED, font=ui(12),
                     height=16, anchor="w").pack(fill="x")
        self._value = ctk.CTkLabel(self, text=value, text_color=theme.TEXT, corner_radius=0,
                                   font=mono(22, bold=True), height=30, anchor="w", padx=0)
        self._value.pack(fill="x")
        self._detail = ctk.CTkLabel(self, text="", text_color=theme.MUTED, font=mono(12),
                                    height=16, anchor="w")
        self._detail.pack(fill="x")

    def set(self, text: str, color: str = theme.TEXT, detail: str | None = None):
        # Uzun mod adları hücreye sığsın
        size = 22 if len(text) <= 8 else 17 if len(text) <= 11 else 14
        self._value.configure(text=text, text_color=color, font=mono(size, bold=True))
        if detail is not None:
            self._detail.configure(text=detail)

    def badge(self, color: str):
        """Değeri dolu zeminle vurgular (ör. ARM); "transparent" kaldırır."""
        plain = color == "transparent"
        self._value.configure(fg_color=color, anchor="w" if plain else "center",
                              corner_radius=0 if plain else 4)

    def get(self) -> str:
        return self._value.cget("text")


# ======================================================================
# Olay kaydı
# ======================================================================

class EventLog(ctk.CTkTextbox):
    MAX_LINES = 200

    def __init__(self, parent, **kwargs):
        super().__init__(parent, fg_color=theme.BG, text_color=theme.TEXT, font=ui(12),
                         wrap="word", corner_radius=6, border_width=0,
                         scrollbar_button_color=theme.CARD_HI, **kwargs)
        self.tag_config("row", lmargin2=round(42 * self._get_widget_scaling()), spacing3=4)
        self.tag_config("time", foreground=theme.MUTED)
        for tag, color in (("ok", theme.OK), ("warn", theme.WARN), ("error", theme.ERROR)):
            self.tag_config(tag, foreground=color)
        self.configure(state="disabled")
        self._last = None

    def add(self, text: str, tag: str = ""):
        if text == self._last:   # aynı uyarı arka arkaya gelince listeyi doldurmasın
            return
        self._last = text
        self.configure(state="normal")
        self.insert("end", time.strftime("%H:%M  "), ("row", "time"))
        self.insert("end", text + "\n", ("row", tag))
        extra = int(self.index("end-1c").split(".")[0]) - self.MAX_LINES
        if extra > 0:
            self.delete("1.0", f"{extra + 1}.0")
        self.configure(state="disabled")
        self.see("end")


# ======================================================================
# IMU Widget
# ======================================================================

class IMUWidget(ctk.CTkFrame):
    _SIZE      = (72, 72)
    _FPS_LIMIT = 0.04  # ~25 FPS

    def __init__(self, parent, **kwargs):
        super().__init__(parent, fg_color="transparent", **kwargs)
        try:
            # Yüksek DPI ekranlarda net kalsın diye iki kat çözünürlükte tutulur
            size = (self._SIZE[0] * 2, self._SIZE[1] * 2)
            base = Image.open(theme.ASSET_DIR / "imu.png").convert("RGBA").resize(size, Image.LANCZOS)
        except FileNotFoundError:
            base = Image.new("RGBA", self._SIZE, (80, 80, 80, 255))
        self._base_img    = base
        self._last_update = 0.0

        self._ctk_img = ctk.CTkImage(
            light_image=self._base_img, dark_image=self._base_img, size=self._SIZE
        )
        self._img_label = ctk.CTkLabel(self, image=self._ctk_img, text="")
        self._img_label.pack(side="left")

        self._text_label = ctk.CTkLabel(
            self, text="P   0.0°\nR   0.0°", text_color=theme.TEXT,
            font=mono(13), justify="right", width=74,
        )
        self._text_label.pack(side="left", padx=(8, 0))

    def update(self, pitch_deg: float, roll_deg: float):
        now = time.time()
        if now - self._last_update < self._FPS_LIMIT:
            return
        self._last_update = now
        rotated = self._base_img.rotate(-roll_deg, resample=Image.BICUBIC, expand=False)
        self._ctk_img = ctk.CTkImage(light_image=rotated, dark_image=rotated, size=self._SIZE)
        self._img_label.configure(image=self._ctk_img)
        self._text_label.configure(text=f"P {pitch_deg:5.1f}°\nR {roll_deg:5.1f}°")


# ======================================================================
# Payload Widget
# ======================================================================

class PayloadWidget(ctk.CTkFrame):
    """
    Yük mandallarının durumu. Yük sensörü yok; servo konumundan çıkarılır:
    KİLİTLİ = mandal kapalı ve bu uçuşta açılmadı, BIRAKILDI = bu uçuşta açıldı.
    """

    def __init__(self, parent, **kwargs):
        super().__init__(parent, fg_color="transparent", **kwargs)
        self.grid_columnconfigure((0, 1), weight=1, uniform="p")
        self._boxes = []
        for i in range(2):
            box = ctk.CTkFrame(self, fg_color=theme.CARD, corner_radius=6)
            box.grid(row=0, column=i, sticky="ew", padx=(0, 4) if i == 0 else (4, 0))
            name = ctk.CTkLabel(box, text=f"Yük {i + 1}", text_color=theme.MUTED, font=ui(12), height=16)
            name.pack(pady=(6, 0))
            state = ctk.CTkLabel(box, text="--", text_color=theme.MUTED, font=ui(13, bold=True), height=18)
            state.pack(pady=(0, 6))
            self._boxes.append((box, name, state))

    def set_state(self, index: int, pwm: int, dropped: bool):
        text, bg, fg = (("BIRAKILDI", "#4a3410", theme.WARN) if dropped else
                        ("KİLİTLİ", "#1b4d30", theme.TEXT) if pwm > 0 else
                        ("--", theme.CARD, theme.MUTED))
        box, name, state = self._boxes[index]
        box.configure(fg_color=bg)
        name.configure(text_color=theme.MUTED if bg == theme.CARD else theme.TEXT)
        state.configure(text=text, text_color=fg)


# ======================================================================
# Başlık şeritli panel (kamera ve harita için)
# ======================================================================

class HeaderPanel(ctk.CTkFrame):
    def __init__(self, parent, title: str, bg: str, **kwargs):
        super().__init__(parent, fg_color=bg, corner_radius=0, **kwargs)
        self.header = ctk.CTkFrame(self, fg_color=theme.PANEL, corner_radius=0, height=36)
        self.header.pack(fill="x")
        self.header.pack_propagate(False)
        ctk.CTkLabel(self.header, text=title, text_color=theme.TEXT,
                     font=ui(13, bold=True)).pack(side="left", padx=(12, 10))
        self.state = ctk.CTkLabel(self.header, text="", text_color=theme.MUTED, font=ui(13))
        self.state.pack(side="left")


# ======================================================================
# Camera Widget
# ======================================================================

class CameraWidget(HeaderPanel):
    def __init__(self, parent, **kwargs):
        super().__init__(parent, "Kamera", "#050607", **kwargs)
        self.state.configure(text="Bağlanıyor...")
        self._img_lbl = ctk.CTkLabel(self, text="", text_color=theme.MUTED, font=ui(14), justify="center")
        self._img_lbl.place(relx=0.5, rely=0.5, y=18, anchor="center")

        # Yayın thread'i Tkinter'a dokunmaz; son kareyi/durumu buraya yazar
        self._lock   = threading.Lock()
        self._frame  = None
        self._live   = None
        self._shown_live = None
        threading.Thread(target=self._stream_loop, daemon=True).start()
        self._poll()

    def _stream_loop(self):
        while True:
            url = config.RPI_STREAM_URL
            try:
                with urllib.request.urlopen(url, timeout=5) as stream:
                    buf = b""
                    while url == config.RPI_STREAM_URL:   # AYARLAR'dan değişirse yeniden bağlan
                        chunk = stream.read1(65536)
                        if not chunk:
                            raise ConnectionError("yayın kapandı")
                        buf += chunk
                        e = buf.rfind(b"\xff\xd9")
                        s = buf.rfind(b"\xff\xd8", 0, e) if e != -1 else -1
                        if s == -1:
                            continue
                        img = Image.open(io.BytesIO(buf[s:e + 2]))
                        img.load()
                        buf = buf[e + 2:]
                        with self._lock:
                            self._frame, self._live = img, True
            except Exception:
                with self._lock:
                    self._frame, self._live = None, False
                time.sleep(2.0)

    def _poll(self):
        with self._lock:
            img, live  = self._frame, self._live
            self._frame = None
        if live != self._shown_live:
            self._shown_live = live
            if live:
                self.state.configure(text="Canlı", text_color=theme.OK)
                self._img_lbl.configure(text="")
            else:
                self.state.configure(text="Bağlantı yok", text_color=theme.ERROR)
                # Eski kare canlı sanılmasın
                self._img_lbl.configure(image=None, text=(
                    f"{config.RPI_STREAM_URL} yanıt vermiyor\nAdresi Ayarlar > Bağlantı'dan değiştirebilirsin"))
        if img is not None and self.winfo_ismapped():
            scale = self._get_widget_scaling()
            box   = (max(1, self.winfo_width()), max(1, self.winfo_height() - round(36 * scale)))
            img   = ImageOps.contain(img, box, Image.BILINEAR)
            size  = (img.width / scale, img.height / scale)
            self._img_lbl.configure(image=ctk.CTkImage(light_image=img, dark_image=img, size=size))
        self.after(50, self._poll)


# ======================================================================
# Map Widget
# ======================================================================

class MapWidget(HeaderPanel):
    MARGIN     = 48      # px
    MIN_SPAN_M = 60.0    # çok küçük alanlarda aşırı yakınlaşma
    NICE_STEPS = (5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000)

    def __init__(self, parent, on_upload_request, **kwargs):
        """
        "Gönder" basılınca on_upload_request() çağrılır;
        asıl gönderme mantığı main.py'de kalır.
        """
        super().__init__(parent, "Harita", theme.MAP_BG, **kwargs)
        self._on_upload_request = on_upload_request

        self.waypoints   = []
        self.drone_trail = []
        self.drone_lat   = None
        self.drone_lon   = None
        self.drone_yaw   = 0.0

        self._map_mode = ctk.StringVar(value="TASK1")
        self._view     = None    # (merkez enlem, merkez boylam, px/metre)
        self._view_key = None

        self._build_ui()
        self._draw_map()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def update_drone_pos(self, lat: float, lon: float):
        if abs(lat) < 1e-4 and abs(lon) < 1e-4:
            return   # GPS fix yokken gelen 0,0 konumu
        self.drone_lat = lat
        self.drone_lon = lon
        if not self.drone_trail or (lat, lon) != self.drone_trail[-1]:
            self.drone_trail.append((lat, lon))
            if len(self.drone_trail) > 500:
                self.drone_trail.pop(0)
        self._draw_map()

    def redraw(self):
        self._draw_map()

    def get_mode(self) -> str:
        return self._map_mode.get()

    def set_mode(self, mode: str):
        self._map_mode.set(mode)
        self._on_mode_change(mode)

    def get_params(self) -> tuple[float, float]:
        """(irtifa, şerit aralığı) — geçersiz girişte ValueError. Şerit yalnızca TASK2'de okunur."""
        alt = parse_number(self._alt_entry.get(), DEFAULT_ALT_M,
                           MIN_ALT_M, MAX_ALT_M, "İrtifa")
        spacing = DEFAULT_SPACING_M
        if self.get_mode() == "TASK2":
            spacing = parse_number(self._spacing_entry.get(), DEFAULT_SPACING_M,
                                   MIN_SPACING_M, MAX_SPACING_M, "Şerit aralığı")
        return alt, spacing

    # ------------------------------------------------------------------
    # UI build
    # ------------------------------------------------------------------
    def _build_ui(self):
        # Mod seçimi — başlık şeridinin sağında
        ctk.CTkSegmentedButton(
            self.header, values=["TASK1", "TASK2"], variable=self._map_mode,
            command=self._on_mode_change, height=26, corner_radius=6, border_width=2,
            font=ui(12, bold=True), text_color=theme.TEXT, fg_color=theme.CARD,
            selected_color=theme.ACCENT, selected_hover_color=theme.ACCENT_HI,
            unselected_color=theme.CARD, unselected_hover_color=theme.CARD_HI,
        ).pack(side="right", padx=8)

        # Alt şerit (haritadan önce yerleşir ki pencere küçülünce kaybolmasın)
        bar = ctk.CTkFrame(self, fg_color=theme.PANEL, corner_radius=0, height=48)
        bar.pack(side="bottom", fill="x")
        bar.pack_propagate(False)
        button(bar, "Gönder", self._on_upload_request, kind="primary",
               width=88, height=32).pack(side="right", padx=8)

        def field(title, default):
            row = ctk.CTkFrame(bar, fg_color="transparent")
            ctk.CTkLabel(row, text=title, text_color=theme.MUTED, font=ui(12)).pack(
                side="left", padx=(8, 4))
            box = entry(row, width=40, placeholder_text=f"{default:g}")
            box.pack(side="left")
            return row, box

        self._add_btn = button(bar, "+ WP", self._add_wp, width=54, height=32)
        self._add_btn.pack(side="left", padx=(8, 4))
        button(bar, "Geri al", self._undo_wp, width=58, height=32, kind="ghost").pack(side="left")
        button(bar, "WP sil", self._clear_wps, width=56, height=32, kind="ghost").pack(side="left")
        button(bar, "İz sil", self._clear_trail, width=50, height=32, kind="ghost").pack(side="left")
        self._alt_row, self._alt_entry         = field("İrtifa (m)", DEFAULT_ALT_M)
        self._spacing_row, self._spacing_entry = field("Şerit (m)", DEFAULT_SPACING_M)
        self._alt_row.pack(side="left")   # şerit kutusu yalnızca TASK2'de görünür

        self._canvas = ctk.CTkCanvas(self, bg=theme.MAP_BG, highlightthickness=0)
        self._canvas.pack(expand=True, fill="both")
        self._canvas.bind("<Configure>", lambda e: self._draw_map())
        # Pencere ilk açılırken Configure, kanvas görünür olmadan gelir
        self._canvas.bind("<Visibility>", lambda e: self._draw_map())
        self._px_scale = self._get_widget_scaling()

    # ------------------------------------------------------------------
    # GPS → piksel
    # ------------------------------------------------------------------
    @staticmethod
    def _to_m(lat, lon, clat, clon):
        """Merkeze göre (doğu, kuzey) metre."""
        return ((lon - clon) * 111320.0 * max(0.01, math.cos(math.radians(clat))),
                (lat - clat) * 111320.0)

    def _update_view(self, points, w, h):
        """
        Her iki eksende aynı ölçek. Görünüm, noktalar kadraja sığdığı sürece sabit
        kalır; araç kıpırdadıkça harita kaymaz.
        """
        usable = min(w, h) - 2 * self.MARGIN
        key    = (w, h, tuple(self.waypoints), self.get_mode())
        if usable <= 0 or not points:
            return
        if self._view and key == self._view_key:
            clat, clon, ppm = self._view
            m = self.MARGIN / 2
            if all(m <= w / 2 + e * ppm <= w - m and m <= h / 2 - n * ppm <= h - m
                   for e, n in (self._to_m(*p, clat, clon) for p in points)):
                return
        lats, lons = [p[0] for p in points], [p[1] for p in points]
        clat, clon = (min(lats) + max(lats)) / 2, (min(lons) + max(lons)) / 2
        e, n = self._to_m(max(lats), max(lons), clat, clon)
        ppm  = min((w - 2 * self.MARGIN) / max(self.MIN_SPAN_M, 2 * e),
                   (h - 2 * self.MARGIN) / max(self.MIN_SPAN_M, 2 * n))
        self._view, self._view_key = (clat, clon, ppm), key

    def _gps_to_px(self, lat, lon):
        clat, clon, ppm = self._view
        e, n = self._to_m(lat, lon, clat, clon)
        return (self._canvas.winfo_width() / 2 + e * ppm,
                self._canvas.winfo_height() / 2 - n * ppm)

    # ------------------------------------------------------------------
    # Çizim
    # ------------------------------------------------------------------
    def _font(self, size, bold=False):
        return (ui(size).cget("family"), -round(size * self._px_scale), "bold" if bold else "normal")

    def _draw_map(self):
        c = self._canvas
        w, h = c.winfo_width(), c.winfo_height()
        self.state.configure(text=f"{len(self.waypoints)} WP" if self.waypoints else "")
        if w < 50 or not c.winfo_viewable():
            return   # ayarlar ekranı açıkken boşuna çizme
        c.delete("all")

        preview = (generate_task1_figure8_waypoints(self.waypoints, n_per_circle=8)
                   if self.get_mode() == "TASK1" and len(self.waypoints) == 2 else [])
        points = [wp[:2] for wp in self.waypoints] + self.drone_trail + preview
        if self.drone_lat is not None:
            points.append((self.drone_lat, self.drone_lon))
        if not points:
            set_enabled(self._add_btn, False)
            c.create_text(w / 2, h / 2, text="GPS konumu bekleniyor", fill=theme.TEXT,
                          font=self._font(16, True))
            c.create_text(w / 2, h / 2 + 26 * self._px_scale, fill=theme.MUTED, font=self._font(13),
                          text="Konum gelince aracı istediğin noktaya götürüp + WP ile işaretle")
            return
        set_enabled(self._add_btn, self.drone_lat is not None)
        self._update_view(points, w, h)
        if not self._view:
            return
        self._draw_grid(c, w, h)

        if len(self.drone_trail) >= 2:
            c.create_line(*[v for p in self.drone_trail for v in self._gps_to_px(*p)],
                          fill="#3d8bfd", width=2)

        if self.get_mode() == "TASK2" and len(self.waypoints) == 2:
            self._draw_task2_rect(c)
        elif preview:
            self._draw_task1_figure8(c, preview)
        elif self.get_mode() == "TASK1" and len(self.waypoints) > 2:
            c.create_line(*[v for wp in self.waypoints for v in self._gps_to_px(*wp[:2])],
                          fill=theme.ACCENT, width=2, dash=(6, 4))

        for i, wp in enumerate(self.waypoints, 1):
            x, y = self._gps_to_px(*wp[:2])
            r = 11 * self._px_scale
            c.create_oval(x - r, y - r, x + r, y + r, fill=theme.ACCENT, outline=theme.MAP_BG, width=2)
            c.create_text(x, y, text=str(i), fill="#1a0a00", font=self._font(12, True))

        if self.drone_lat is not None:
            self._draw_drone(c)

    def _draw_grid(self, c, w, h):
        ppm  = self._view[2]
        step = next((s for s in self.NICE_STEPS if s * ppm >= 60), self.NICE_STEPS[-1])
        px   = step * ppm
        x0, y0 = (w / 2) % px, (h / 2) % px
        for i in range(int(w / px) + 1):
            c.create_line(x0 + i * px, 0, x0 + i * px, h, fill=theme.MAP_GRID)
        for i in range(int(h / px) + 1):
            c.create_line(0, y0 + i * px, w, y0 + i * px, fill=theme.MAP_GRID)
        # Ölçek çubuğu ve kuzey
        x, y = 16, h - 16
        c.create_line(x, y - 5, x, y, x + px, y, x + px, y - 5, fill=theme.MUTED, width=2)
        c.create_text(x + px / 2, y - 11 * self._px_scale, text=f"{step} m", fill=theme.TEXT,
                      font=self._font(12))
        c.create_line(24, 44, 24, 18, fill=theme.MUTED, width=2, arrow="last")
        c.create_text(24, 54, text="K", fill=theme.TEXT, font=self._font(12, True))

    def _draw_drone(self, c):
        x, y = self._gps_to_px(self.drone_lat, self.drone_lon)
        a, k = math.radians(self.drone_yaw), self._px_scale
        pts  = []
        for dx, dy in ((0, -13), (9, 10), (0, 5), (-9, 10)):
            pts += [x + (dx * math.cos(a) - dy * math.sin(a)) * k,
                    y + (dx * math.sin(a) + dy * math.cos(a)) * k]
        c.create_polygon(*pts, fill=theme.TEXT, outline=theme.MAP_BG, width=2)
        c.create_text(c.winfo_width() - 12, c.winfo_height() - 14, anchor="e", fill=theme.MUTED,
                      text=f"{self.drone_lat:.6f}, {self.drone_lon:.6f}", font=self._font(12))

    def _draw_task2_rect(self, c):
        (lat1, lon1, _), (lat2, lon2, _) = self.waypoints
        x1, y1 = self._gps_to_px(max(lat1, lat2), min(lon1, lon2))
        x2, y2 = self._gps_to_px(min(lat1, lat2), max(lon1, lon2))
        c.create_rectangle(x1, y1, x2, y2, outline=theme.ACCENT, width=2, dash=(6, 4))
        e, n = self._to_m(max(lat1, lat2), max(lon1, lon2), min(lat1, lat2), min(lon1, lon2))
        c.create_text((x1 + x2) / 2, y2 + 24 * self._px_scale, fill=theme.TEXT, font=self._font(12),
                      text=f"Tarama alanı {e:.0f} × {n:.0f} m")

    def _draw_task1_figure8(self, c, pts):
        c.create_line(*[v for p in pts for v in self._gps_to_px(*p)],
                      fill=theme.ACCENT, width=2, dash=(6, 4))
        x, y = self._gps_to_px(*pts[0])
        c.create_oval(x - 5, y - 5, x + 5, y + 5, fill=theme.OK, outline=theme.MAP_BG, width=2)
        e, n = self._to_m(*self.waypoints[0][:2], *self.waypoints[1][:2])
        c.create_text(x, y + 20 * self._px_scale, fill=theme.TEXT, font=self._font(12),
                      text=f"Başlangıç, yarıçap {math.hypot(e, n) / 2:.0f} m")

    # ------------------------------------------------------------------
    # WP aksiyonları
    # ------------------------------------------------------------------
    def _add_wp(self):
        if self.drone_lat is None:
            return
        self.waypoints.append((self.drone_lat, self.drone_lon, str(len(self.waypoints) + 1)))
        self._draw_map()

    def _undo_wp(self):
        if self.waypoints:
            self.waypoints.pop()
            self._draw_map()

    def _clear_trail(self):
        self.drone_trail.clear()
        self._draw_map()

    def _clear_wps(self):
        self.waypoints.clear()
        self._draw_map()

    def _on_mode_change(self, mode: str):
        if mode == "TASK2":
            self._spacing_row.pack(side="left", after=self._alt_row)
        else:
            self._spacing_row.pack_forget()
        self._draw_map()

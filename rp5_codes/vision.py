import cv2
import numpy as np
import threading
import time
import json
import math
import socket
from http.server import BaseHTTPRequestHandler, HTTPServer

from picamera2 import Picamera2

# =======================
# AYARLAR
# =======================
FRAME_W = 1280
FRAME_H = 720

STREAM_HOST = "0.0.0.0"
STREAM_PORT = 5005
STREAM_FPS  = 15

# Vision → Bridge olayları, Bridge → Vision durum yayını (aynı RPi üzerinde)
BRIDGE_UDP_HOST = "127.0.0.1"
BRIDGE_UDP_PORT = 14555
CTL_UDP_PORT    = 14556
CTL_TIMEOUT_S   = 1.0    # bridge susarsa görev yok sayılır

RED_LOWER1 = np.array([0,   120, 70])
RED_UPPER1 = np.array([10,  255, 255])
RED_LOWER2 = np.array([170, 120, 70])
RED_UPPER2 = np.array([180, 255, 255])

BLUE_LOWER = np.array([100, 120, 70])
BLUE_UPPER = np.array([130, 255, 255])

MIN_AREA = 700    # px — bundan küçük lekeler gürültü sayılır

# Lensin yatay görüş açısı (derece); hedefin gerçek boyutunu hesaplamak için.
# bridge.py'deki CAM_HFOV_DEG ile aynı olmalı.
CAM_HFOV_DEG = 62.0

# Alandaki dört şekil. Kareler sabit kanat hedefleridir ve algılanmamalıdır (şartname 8.3.3).
# doluluk: şeklin alanı / çevrel dairesinin alanı (dönmeye ve uzaklığa bağlı değildir)
#   üçgen 0,41   kare 0,64   altıgen 0,83
# alan_m2: gerçek alan; irtifa ve lens hatasına karşı geniş tutulur
SHAPES = {
    "altigen": {"color": "blue", "name": "MAVI ALTIGEN",   "fill": (0.74, 0.93), "corners": (5, 8), "area_m2": 10.39},
    "ucgen":   {"color": "red",  "name": "KIRMIZI UCGEN",  "fill": (0.33, 0.52), "corners": (3, 4), "area_m2": 0.433},
}
AREA_TOLERANCE = 2.6     # gerçek alanın en az 1/2,6'sı, en çok 2,6 katı

# Tek karelik algı hataları mod değiştirmesin
FOUND_CONFIRM_FRAMES = 3     # bu kadar kare üst üste görülünce "hedef bulundu"
LOST_TIMEOUT_S       = 1.5   # bu kadar süre görülmeyen hedef yeni sayılır
LOST_HOLD_S          = 6.0   # üstüne giderken bu kadar süre görülmezse "hedef kayboldu"
GUIDED_TIMEOUT_S     = 4.0   # bridge bu sürede GUIDED onayı vermezse vazgeç
GUIDED_RETRY_S       = 0.5


class TargetTracker:
    """
    Kare kare algıdan bridge'e gönderilecek mesajları üretir. Kamera/OpenCV bağımlılığı
    yoktur — bağımsız test edilebilir. Aracı hareket ettiren ve yükü bırakan bridge'dir.
    """

    def __init__(self):
        self._ended_hold = 0
        self._reset()

    def _reset(self):
        self.engaged      = False   # bridge'den GUIDED istendi
        self.skip         = False   # bu hedeften vazgeçildi; kadrajdan çıkana kadar yok say
        self._seen_frames = 0
        self._last_seen   = float("-inf")
        self._held        = False

    def _disengage(self, hold: int, skip: bool):
        self.engaged     = False
        self.skip        = skip
        self._held       = False
        self._ended_hold = hold or self._ended_hold

    def update(self, now: float, active: bool, hold: int, seen: bool) -> str | None:
        """
        active : bridge şu an vision'a izin veriyor mu
        hold   : GUIDED doğrulandıysa >0 (her beklemede farklı numara)
        Dönen  : "vision_guided" | "vision_target" | "vision_lost" | None
        """
        if not active:
            self._reset()
            return None
        if seen:
            self._last_seen    = now
            self._seen_frames += 1
        else:
            self._seen_frames = 0
        lost = now - self._last_seen > (LOST_HOLD_S if self.engaged else LOST_TIMEOUT_S)

        if self.skip:
            self.skip = not lost
            return None

        if not self.engaged:
            if self._seen_frames < FOUND_CONFIRM_FRAMES:
                return None
            self.engaged    = True
            self._engaged_t = self._request_t = now
            return "vision_guided"

        if lost:
            self._disengage(hold, skip=False)
            return "vision_lost"

        if not hold or hold == self._ended_hold:
            if self._held or now - self._engaged_t > GUIDED_TIMEOUT_S:
                self._disengage(hold, skip=True)   # beklemeyi bridge bitirdi / hiç vermedi
            elif seen and now - self._request_t > GUIDED_RETRY_S:
                self._request_t = now
                return "vision_guided"
            return None

        self._held = True
        return "vision_target" if seen else None


class VisionSystem:
    def __init__(self):
        # HQ Camera (libcamera) handle
        self.picam2 = None

        self.frame_lock  = threading.Lock()
        self.frame_bgr   = None

        self.jpeg_lock   = threading.Lock()
        self.latest_jpeg = None

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        # Bridge'in son durum yayını; gelene kadar hiçbir olay gönderilmez
        self.ctl_lock = threading.Lock()
        self._ctl     = {"active": False, "want": "altigen", "hold": 0, "alt": 0.0}
        self._ctl_t   = float("-inf")

        self.tracker = TargetTracker()

        self._stop = False

    # =======================
    # Bridge'e UDP gönder
    # =======================
    def _send_udp(self, msg: dict):
        try:
            self.sock.sendto(
                json.dumps(msg).encode("utf-8"),
                (BRIDGE_UDP_HOST, BRIDGE_UDP_PORT)
            )
        except Exception as e:
            print(f"[Vision] UDP send err: {e}")

    # =======================
    # Bridge'den durum al
    # =======================
    def _ctl_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((BRIDGE_UDP_HOST, CTL_UDP_PORT))
        while not self._stop:
            try:
                msg = json.loads(sock.recv(1024).decode("utf-8"))
                if msg.get("type") == "vision_ctl":
                    with self.ctl_lock:
                        self._ctl   = msg
                        self._ctl_t = time.monotonic()
            except Exception as e:
                print(f"[Vision] ctl err: {e!r}")

    def _get_ctl(self) -> dict:
        with self.ctl_lock:
            fresh = time.monotonic() - self._ctl_t < CTL_TIMEOUT_S
            return dict(self._ctl, active=fresh and self._ctl["active"])

    # =======================
    # Başlat
    # =======================
    def start(self):
        self._open_camera()
        threading.Thread(target=self._ctl_loop,     daemon=True).start()
        threading.Thread(target=self._capture_loop, daemon=True).start()
        threading.Thread(target=self._detect_loop,  daemon=True).start()
        threading.Thread(target=self._mjpeg_server, daemon=True).start()
        print("[Vision] started (HQ Camera).")
        while not self._stop:
            time.sleep(1)

    # =======================
    # HQ Kamera (Picamera2)
    # =======================
    def _open_camera(self):
        self.picam2 = Picamera2()

        # Video config: düşük gecikme için main stream
        cfg = self.picam2.create_video_configuration(
            main={"size": (FRAME_W, FRAME_H), "format": "RGB888"},
            controls={
                # İstersen stabilize etmek için aç/kapat:
                # "AeEnable": True,
                # "AwbEnable": True,
            }
        )
        self.picam2.configure(cfg)

        # Bazı sistemlerde kamera oturması için kısa bekleme iyi gelir
        self.picam2.start()
        time.sleep(0.2)

        print(f"[Vision] HQ camera open {FRAME_W}x{FRAME_H}")

    def _capture_loop(self):
        """
        HQ kameradan frame oku.
        Picamera2'nin "RGB888" formatı bellekte B,G,R sırasındadır (OpenCV'nin
        beklediği sıra). Burada renk dönüşümü YAPILMAZ; yapılırsa kırmızı/mavi yer değişir.
        """
        while not self._stop:
            try:
                frame = self.picam2.capture_array()
                with self.frame_lock:
                    self.frame_bgr = frame
            except Exception as e:
                print(f"[Vision] capture err: {e}")
                time.sleep(0.05)

    # =======================
    # Tespit (~25 Hz)
    # =======================
    def _detect_loop(self):
        while not self._stop:
            with self.frame_lock:
                frame = None if self.frame_bgr is None else self.frame_bgr.copy()

            if frame is None:
                time.sleep(0.02)
                continue

            h, w = frame.shape[:2]
            cx0, cy0 = w // 2, h // 2
            hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)

            ctl    = self._get_ctl()
            active, hold = ctl["active"], ctl["hold"]
            want   = ctl["want"]   # yükün bırakılacağı hedef
            target = self._find_target(hsv, frame, want, ctl["alt"], relaxed=bool(hold))

            # HUD
            cv2.line(frame,   (cx0 - 20, cy0), (cx0 + 20, cy0), (0, 255, 0), 1)
            cv2.line(frame,   (cx0, cy0 - 20), (cx0, cy0 + 20), (0, 255, 0), 1)

            now   = time.monotonic()
            event = self.tracker.update(now, active, hold, target is not None)
            if event:
                msg = {"type": event, "t": now}
                if target:   # u, v kare genişliğine oranlı
                    msg.update(cls=target["cls"], u=target["dx"] / w, v=target["dy"] / w)
                if event != "vision_target":
                    print(f"[Vision] {event} {msg.get('cls', '')}")
                self._send_udp(msg)

            state = "ORTALANIYOR" if active and hold else "ARANIYOR" if active else "IZLEME"
            cv2.putText(frame, f"{state}: {SHAPES[want]['name']}", (10, 30), cv2.FONT_HERSHEY_SIMPLEX,
                        0.8, (255, 255, 255), 2)

            ok, jpg = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            if ok:
                with self.jpeg_lock:
                    self.latest_jpeg = jpg.tobytes()

            time.sleep(0.04)  # ~25 Hz

    @staticmethod
    def _color_mask(hsv, color: str):
        if color == "red":
            mask = cv2.bitwise_or(cv2.inRange(hsv, RED_LOWER1, RED_UPPER1),
                                  cv2.inRange(hsv, RED_LOWER2, RED_UPPER2))
        else:
            mask = cv2.inRange(hsv, BLUE_LOWER, BLUE_UPPER)
        kernel = np.ones((5, 5), np.uint8)
        mask   = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

    @staticmethod
    def classify(contour, color: str, m2_per_px: float, relaxed: bool = False) -> str | None:
        """
        Kontur aranan hedeflerden biri mi? Kare ve tanınmayan şekillerde None.
        relaxed: hedefe kilitliyken köşe sayısı ve boyut aranmaz (üstünde yük olabilir).
        """
        hull   = cv2.convexHull(contour)
        area   = cv2.contourArea(hull)
        radius = cv2.minEnclosingCircle(hull)[1]
        if area < MIN_AREA or cv2.contourArea(contour) < 0.8 * area:   # girintili leke
            return None
        fill    = area / (math.pi * radius * radius)
        corners = len(cv2.approxPolyDP(hull, 0.035 * cv2.arcLength(hull, True), True))
        for cls, s in SHAPES.items():
            if s["color"] != color or not s["fill"][0] <= fill <= s["fill"][1]:
                continue
            if relaxed:
                return cls
            size_ok = (m2_per_px <= 0 or
                       1 / AREA_TOLERANCE <= area * m2_per_px / s["area_m2"] <= AREA_TOLERANCE)
            if s["corners"][0] <= corners <= s["corners"][1] and size_ok:
                return cls
        return None

    def _find_target(self, hsv, frame, want: str, alt: float, relaxed: bool) -> dict | None:
        """Aranan en büyük hedefi döner; bulunan her şekli yayına etiketler (hakeme kanıt)."""
        h, w   = frame.shape[:2]
        m_px   = 2 * alt * math.tan(math.radians(CAM_HFOV_DEG) / 2) / w if alt > 1.0 else 0.0
        best   = None
        for color, draw in (("blue", (255, 120, 0)), ("red", (0, 0, 255))):
            contours, _ = cv2.findContours(self._color_mask(hsv, color), cv2.RETR_EXTERNAL,
                                           cv2.CHAIN_APPROX_SIMPLE)
            for c in contours:
                if cv2.contourArea(c) < MIN_AREA:
                    continue
                x, y, bw, bh = cv2.boundingRect(c)
                if x <= 2 or y <= 2 or x + bw >= w - 2 or y + bh >= h - 2:
                    continue   # kadrajda yarım; şekli belli olmaz
                cls = self.classify(c, color, m_px * m_px, relaxed)
                if cls is None:
                    cv2.drawContours(frame, [c], -1, (160, 160, 160), 2)
                    cv2.putText(frame, "HEDEF DEGIL", (x, y - 8), cv2.FONT_HERSHEY_SIMPLEX,
                                0.6, (200, 200, 200), 2)
                    continue
                m = cv2.moments(cv2.convexHull(c))
                cx, cy = m["m10"] / m["m00"], m["m01"] / m["m00"]
                wanted = cls == want
                cv2.drawContours(frame, [c], -1, (0, 255, 0) if wanted else draw, 4 if wanted else 2)
                cv2.circle(frame, (int(cx), int(cy)), 6, (0, 255, 0), -1)
                cv2.putText(frame, SHAPES[cls]["name"] + ("" if wanted else " (secilmedi)"), (x, y - 10),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0) if wanted else draw, 2)
                if wanted and (best is None or m["m00"] > best["area"]):
                    best = {"cls": cls, "dx": cx - w / 2, "dy": cy - h / 2, "area": m["m00"]}
        return best

    # =======================
    # MJPEG stream
    # =======================
    def _mjpeg_server(self):
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Age", "0")
                self.send_header("Cache-Control", "no-cache, private")
                self.send_header("Pragma", "no-cache")
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.end_headers()

                while not parent._stop:
                    with parent.jpeg_lock:
                        jpg = parent.latest_jpeg
                    if jpg is None:
                        time.sleep(0.03)
                        continue
                    try:
                        self.wfile.write(b"--frame\r\n")
                        self.wfile.write(b"Content-Type: image/jpeg\r\n")
                        self.wfile.write(f"Content-Length: {len(jpg)}\r\n\r\n".encode("utf-8"))
                        self.wfile.write(jpg)
                        self.wfile.write(b"\r\n")
                        time.sleep(1.0 / max(1, STREAM_FPS))
                    except Exception:
                        break

            def log_message(self, fmt, *args):
                return

        httpd = HTTPServer((STREAM_HOST, STREAM_PORT), Handler)
        print(f"[Vision] MJPEG → http://0.0.0.0:{STREAM_PORT}/")
        httpd.serve_forever()


if __name__ == "__main__":
    VisionSystem().start()
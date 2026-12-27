"""
ps5_camera.py
~~~~~~~~~~~~~
PlayStation 5 HD Camera (CFI-ZEY1, OmniVision OV580) — USB 3.

Kameranın kalıcı belleği yoktur: her enerjilendiğinde "USB Boot" (05a9:0580) olarak açılır,
firmware yüklenince normal bir USB kameraya (05a9:058c) dönüşür. Yüklemeyi bu dosya yapar.
Firmware Sony'ye ait olduğu için projeye eklenmedi; README'deki adresten indirip bu klasöre
firmware.bin adıyla koy.

Yükleme protokolü psxdev/OrbisEyeCam ve raleighlittles/PS5-Camera-Firmware-Loader
projelerinden alınmıştır.

    python ps5_camera.py      → kamerayı hazırlar, durumunu ve bir test karesini (test.jpg) yazar
"""

import time
from pathlib import Path

# =======================
# AYARLAR
# =======================
# Yatay görüş açısı (derece). Sony yalnızca "83,2°" yazıyor, yatay mı çapraz mı belirtmiyor
# (çaprazsa yatayı 75,5° olur). 80 ikisinin arasıdır; README'deki gibi ölçüp yaz.
CAM_HFOV_DEG  = 80.0
# Kamera ters takılıysa (görüntünün üstü aracın kuyruğuna bakıyorsa) True yap
ROTATE_180    = False
# None: otomatik pozlama. Görüntü hep karanlıksa 100-1000 arası dene (birim 0,1 ms)
EXPOSURE      = None

FRAME_W, FRAME_H = 1280, 720          # algılamada kullanılan boyut
# Kameranın tek lens modu. 3840x1080 ve 2560x800 iki lensi yan yana verir, kullanılmaz.
SENSOR_W, SENSOR_H, SENSOR_FPS = 1920, 1080, 30

FIRMWARE   = Path(__file__).resolve().parent / "firmware.bin"
VENDOR_ID  = 0x05A9
BOOT_ID    = 0x0580
CAMERA_ID  = 0x058C


def _find_device() -> tuple[str, float] | None:
    """Hazır kameranın (/dev/videoN, USB hızı Mbit/s) bilgisi; yoksa None."""
    for node in sorted(Path("/sys/class/video4linux").glob("video*"),
                       key=lambda p: int(p.name[5:])):
        try:
            usb = (node / "device").resolve().parent
            ids = [(usb / f).read_text().strip() for f in ("idVendor", "idProduct")]
            if ids == [f"{VENDOR_ID:04x}", f"{CAMERA_ID:04x}"] and (node / "index").read_text().strip() == "0":
                return f"/dev/{node.name}", float((usb / "speed").read_text())
        except (OSError, ValueError):
            continue   # USB kamera değil (Pi'nin kendi video birimleri)
    return None


def _upload_firmware():
    import usb.core
    import usb.util
    dev = usb.core.find(idVendor=VENDOR_ID, idProduct=BOOT_ID)
    if dev is None:
        if usb.core.find(idVendor=VENDOR_ID, idProduct=CAMERA_ID) is not None:
            return   # firmware yüklü, video birimi birazdan belirir
        raise RuntimeError("PS5 kamerası USB'de görünmüyor. Kablosunu ve gücünü kontrol et")
    if not FIRMWARE.is_file():
        raise RuntimeError("firmware.bin yok. README'deki 'PS5 kamerası' adımına bak")
    data = FIRMWARE.read_bytes()
    if len(data) < 65535:
        raise RuntimeError("firmware.bin eksik inmiş, yeniden indir")
    print("[Kamera] firmware yükleniyor")
    try:
        try:
            if dev.is_kernel_driver_active(0):
                dev.detach_kernel_driver(0)
        except NotImplementedError:
            pass
        usb.util.claim_interface(dev, 0)
        for pos in range(0, len(data), 512):
            dev.ctrl_transfer(0x40, 0, pos & 0xFFFF, 0x14 if pos < 0xFFFF else 0x15,
                              data[pos:pos + 512], 2000)
        try:
            dev.ctrl_transfer(0x40, 0, 0x2200, 0x8018, b"\x5b", 2000)
        except usb.core.USBError:
            pass   # beklenen: kamera yeniden başlarken yanıt vermez
    except usb.core.USBError as e:
        raise RuntimeError(f"firmware yüklenemedi ({e}). USB izni için README'deki udev adımını yap, "
                           "kamerayı mavi USB 3 girişine tak") from None
    finally:
        usb.util.dispose_resources(dev)


class Ps5Camera:
    """Hatalar açıklamalı RuntimeError olarak bildirilir; close() sonrası yeniden open() edilebilir."""

    def __init__(self):
        self._cap = None

    def open(self):
        import cv2
        device = _find_device()
        if device is None:
            _upload_firmware()
            deadline = time.monotonic() + 8.0
            while (device := _find_device()) is None:
                if time.monotonic() > deadline:
                    raise RuntimeError("firmware sonrası kamera açılmadı, kablosunu çıkarıp tak")
                time.sleep(0.2)
            time.sleep(0.5)   # udev izinleri otursun
        path, speed = device
        if speed < 5000:
            raise RuntimeError("Kamera USB 2 hızında bağlı. Mavi USB 3 girişine tak")

        cap = cv2.VideoCapture(path, cv2.CAP_V4L2)
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"YUYV"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH,  SENSOR_W)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, SENSOR_H)
        cap.set(cv2.CAP_PROP_FPS,          SENSOR_FPS)
        if EXPOSURE is not None:
            cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)   # V4L2: 1 = elle
            cap.set(cv2.CAP_PROP_EXPOSURE, EXPOSURE)
        size = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        if not cap.isOpened() or size != (SENSOR_W, SENSOR_H):
            cap.release()
            raise RuntimeError(f"{path} açılamadı veya {SENSOR_W}x{SENSOR_H} vermiyor ({size[0]}x{size[1]})")
        self._cap = cap
        print(f"[Kamera] PS5 kamerası hazır: {path}, {SENSOR_W}x{SENSOR_H}@{SENSOR_FPS}")

    def read(self):
        """Sıradaki kare: BGR, FRAME_W x FRAME_H."""
        import cv2
        ok, frame = self._cap.read()
        if not ok:
            raise RuntimeError("kamera kare vermiyor")
        frame = cv2.resize(frame, (FRAME_W, FRAME_H), interpolation=cv2.INTER_AREA)
        return cv2.rotate(frame, cv2.ROTATE_180) if ROTATE_180 else frame

    def close(self):
        if self._cap is not None:
            self._cap.release()
            self._cap = None


if __name__ == "__main__":
    import cv2
    cam = Ps5Camera()
    try:
        cam.open()
        t0 = time.monotonic()
        for _ in range(60):   # otomatik pozlama otursun
            image = cam.read()
        print(f"[Kamera] {60 / (time.monotonic() - t0):.0f} kare/sn, ortalama parlaklık {image.mean():.0f}/255")
        cv2.imwrite("test.jpg", image)
        print("[Kamera] test.jpg yazıldı")
    except RuntimeError as err:
        raise SystemExit(f"[Kamera] {err}")
    finally:
        cam.close()

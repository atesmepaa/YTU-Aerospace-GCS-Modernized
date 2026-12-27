# =======================
# AYARLAR
# =======================

import json
import sys
from pathlib import Path

# Bu üçü arayüzdeki AYARLAR penceresinden de değiştirilebilir. Oradan kaydedilen
# değerler settings.json'a yazılır ve aşağıdakilerin yerine geçer.
SIK_PORT = "COM6" if sys.platform == "win32" else "/dev/ttyUSB0"
SIK_BAUD = 57600

RPI_STREAM_URL = "http://192.168.1.232:5005"

# Görev parametreleri (metre, m/s). Kutular boşsa varsayılan kullanılır.
DEFAULT_ALT_M     = 12.0     # 4 m'lik karenin tamamı kadraja rahat sığar
MIN_ALT_M         = 3.0
MAX_ALT_M         = 120.0
DEFAULT_SPACING_M = 6.0
MIN_SPACING_M     = 2.0
MAX_SPACING_M     = 100.0
DEFAULT_RADIUS_M  = 8.0      # direklerin etrafında dönüş yarıçapı
MIN_RADIUS_M      = 3.0
MAX_RADIUS_M      = 40.0
DEFAULT_SPEED     = 8.0      # Görev 1 hızı ve Görev 2'de alana gidiş/dönüş hızı
DEFAULT_SCAN_SPEED = 4.0     # Görev 2'de hedef ararken
MIN_SPEED         = 1.0
MAX_SPEED         = 15.0
# Araca bundan uzak WP yüklenmez (haritada yanlış yere tıklamaya karşı)
MAX_WP_DISTANCE_M = 1000.0

# True: yükleme bitince motorları pilot kumandanın çubuğuyla çalıştırır (yarışma kuralı),
# araç ARM olunca kendisi kalkar. False: ARM'ı yer istasyonu verir.
ARM_BY_PILOT = True

# Görev için izin verilen süre (dakika); aşılmaya yaklaşınca sayaç renk değiştirir
TASK_LIMIT_MIN = {"task1": 5, "task2": 10}

# Harita sunucularına kendini tanıtma. OpenStreetMap bunu zorunlu tutar; ekibinizin
# web adresini veya e-postasını parantez içine eklemeniz önerilir.
MAP_USER_AGENT = "YTU-Macka-GCS/4.0 (student UAV ground station)"

# MOUSE IMU SİMÜLATÖRÜ — gerçek donanımda False yap
MOUSE_IMU_ENABLED = False

# Debug ayarları
DEBUG_SIK_RX   = False   # True yaparsan çok log basar
DEBUG_JSON_FAIL = True

ARDU_MODE_DISPLAY = {
    "STABILIZE": "STABİLİZE",
    "ACRO":      "ACRO",
    "ALT_HOLD":  "İRTİFA TUT",
    "AUTO":      "OTO GÖREV",
    "GUIDED":    "GUIDED",
    "LOITER":    "LOITER (BEKLE)",
    "RTL":       "BAŞA DÖN (RTL)",
    "CIRCLE":    "DAİRE",
    "LAND":      "İNİŞ",
    "DRIFT":     "DRIFT",
    "SPORT":     "SPOR",
    "AUTOTUNE":  "OTO AYAR",
    "POSHOLD":   "POZİSYON TUT",
    "BRAKE":     "FREN",
    "THROW":     "FIRLATMA",
    "SMART_RTL": "SMART RTL",
    "FOLLOW":    "TAKİP",
    "AUTO_RTL":  "OTO RTL",
}

# =======================
# settings.json
# =======================
_SETTINGS_FILE = Path(__file__).resolve().parent / "settings.json"
_VIEW_FILE     = Path(__file__).resolve().parent / "cache" / "view.json"


def save_settings(port: str, baud: int, stream_url: str):
    """Bağlantı ayarlarını hemen uygular ve kalıcı olarak kaydeder."""
    global SIK_PORT, SIK_BAUD, RPI_STREAM_URL
    SIK_PORT, SIK_BAUD, RPI_STREAM_URL = port, baud, stream_url
    _SETTINGS_FILE.write_text(json.dumps(
        {"sik_port": port, "sik_baud": baud, "rpi_stream_url": stream_url}, indent=2),
        encoding="utf-8")


def _load_settings():
    global SIK_PORT, SIK_BAUD, RPI_STREAM_URL
    try:
        data = json.loads(_SETTINGS_FILE.read_text(encoding="utf-8"))
        SIK_PORT, SIK_BAUD, RPI_STREAM_URL = (
            str(data["sik_port"]), int(data["sik_baud"]), str(data["rpi_stream_url"]))
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"[config] settings.json okunamadı, varsayılanlar kullanılıyor: {e!r}")


_load_settings()


def load_view() -> dict:
    """Haritanın son açık olduğu yer; ilk açılışta YTÜ Davutpaşa."""
    view = {"lat": 41.0264, "lon": 28.8897, "zoom": 15.0, "layer": "uydu"}
    try:
        saved = json.loads(_VIEW_FILE.read_text(encoding="utf-8"))
        view.update(lat=float(saved["lat"]), lon=float(saved["lon"]),
                    zoom=min(21.0, max(3.0, float(saved["zoom"]))), layer=str(saved["layer"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return view


def save_view(lat: float, lon: float, zoom: float, layer: str):
    try:
        _VIEW_FILE.parent.mkdir(parents=True, exist_ok=True)
        _VIEW_FILE.write_text(json.dumps({"lat": lat, "lon": lon, "zoom": zoom, "layer": layer}),
                              encoding="utf-8")
    except OSError:
        pass

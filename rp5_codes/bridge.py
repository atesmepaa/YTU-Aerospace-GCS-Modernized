import base64
import json
import math
import os
import time
import threading
import socket
import struct
import queue
import zlib
from collections import OrderedDict

# mission_type ve RELAY_STATUS yalnızca MAVLink2'de var; pymavlink'ten önce ayarlanmalı
os.environ.setdefault("MAVLINK20", "1")

import serial
from pymavlink import mavutil

from link_crypto import LineCodec
from ps5_camera import CAM_HFOV_DEG
from targets import TARGETS, drop_alt_m

# =======================
# AYARLAR
# =======================
SIK_PORT = "/dev/ttyUSB0"
SIK_BAUD = 115200

PIX_PORT = "/dev/serial0"
PIX_BAUD = 115200

# Telemetry rate limit (Hz)
ATT_HZ     = 10
ALT_HZ     = 5
BAT_HZ     = 2
GPS_HZ     = 2
MODE_HZ    = 2

# =======================
# Yük mıknatısı
# =======================
# Röle: 1 = tutar, 0 = bırakır. 0 numaralı röle Pixhawk'ta RELAY1_* parametreleridir.
MAGNET_RELAY = 0
# Yükün kameraya göre yeri (m). Yük kameranın arkasındaysa ileri eksi, sağındaysa sağ artı.
LOAD_FWD_M   = -0.15
LOAD_RIGHT_M = 0.0
# Hedefler, boyutları ve bırakma irtifaları targets.py içindedir.

# =======================
# Hedefe ortalama
# =======================
# Kameranın düşeyden öne yatıklığı (derece). 0 = tam aşağı bakıyor (önerilen).
CAM_TILT_DEG  = 0.0

AIM_RADIUS_M     = 0.20   # hedefe bu kadar yaklaşınca...
AIM_RADIUS_LATE  = 0.45   # ...(sürenin yarısı geçtiyse bu kadar)...
AIM_MAX_SPEED    = 0.35   # ...bu hızın altındayken (m/s)...
AIM_STEADY_S     = 1.0    # ...bu süre boyunca kalınca yük bırakılır
AIM_GAIN         = 0.5    # 1 m hata → 0.5 m/s düzeltme
AIM_SPEED_LIMIT  = 1.5    # ortalarken en yüksek hız (m/s)
AIM_DESCENT      = 0.8    # alçalma hızı (m/s); yalnızca hedefin üstündeyken
AIM_MIN_ALT_M    = 2.5    # bunun altında ortalama yapılmaz

# Heartbeat timeout (saniye)
HB_TIMEOUT  = 5.0
# Pixhawk bağlantısında heartbeat bekleme süresi (saniye)
PIX_HB_WAIT = 10
# Vision → Bridge olayları ve Bridge → Vision durum yayını (aynı RPi üzerinde)
VISION_UDP_PORT      = 14555
VISION_CTL_UDP_PORT  = 14556
VISION_CTL_PERIOD_S  = 0.2
# Bundan eski vision olayları işlenmez (kuyrukta beklemiş olabilir)
VISION_EVENT_MAX_AGE = 0.5
# Ortalama ve bırakma için en uzun süre; dolarsa taramaya dönülür. Vision çökse de geçerlidir.
VISION_HOLD_MAX_S    = 40.0
# Bundan eski ölçümle alçalınmaz ve yük bırakılmaz (araç hedefin son yerine gitmeyi sürdürür)
TARGET_FRESH_S       = 0.4
# Taramaya dönmeden önce uçuş irtifasına tırmanma: hız (m/s) ve en uzun süre (s)
CLIMB_SPEED          = 2.0
CLIMB_MAX_S          = 12.0

# Kumandadan ARM beklenirken en uzun süre
PILOT_ARM_WAIT_S     = 90.0

# Kabul edilen irtifa aralığı (m) — PC tarafındaki config.py ile uyumlu
MIN_ALT_M = 3.0
MAX_ALT_M = 120.0

# Onaylı komut/yükleme süreleri (saniye)
MODE_CONFIRM_TRIES   = 5
MODE_CONFIRM_WAIT_S  = 0.6
ARM_CONFIRM_S        = 5.0
MISSION_IDLE_S       = 8.0    # Pixhawk bu kadar susarsa yükleme başarısız
MISSION_TOTAL_S      = 40.0

# Parametre listesi radyodan sıkıştırılıp parça parça gider. Aralık, telemetri ve
# komutlara bant genişliği bırakacak kadar geniş tutulur (~3 KB/sn).
PARAM_CHUNK_CHARS  = 240
PARAM_CHUNK_GAP_S  = 0.1
PARAM_BATCH_MAX    = 8

# =======================
# ArduCopter uçuş modları
# https://ardupilot.org/copter/docs/flight-modes.html
# =======================
ARDUCOPTER_MODES = {
    "STABILIZE":    0,
    "ACRO":         1,
    "ALT_HOLD":     2,
    "AUTO":         3,
    "GUIDED":       4,
    "LOITER":       5,
    "RTL":          6,
    "CIRCLE":       7,
    "LAND":         9,
    "DRIFT":        11,
    "SPORT":        13,
    "FLIP":         14,
    "AUTOTUNE":     15,
    "POSHOLD":      16,
    "BRAKE":        17,
    "THROW":        18,
    "AVOID_ADSB":   19,
    "GUIDED_NOGPS": 20,
    "SMART_RTL":    21,
    "FLOWHOLD":     22,
    "FOLLOW":       23,
    "ZIGZAG":       24,
    "SYSTEMID":     25,
    "AUTOROTATE":   26,
    "AUTO_RTL":     27,
}

ARDUCOPTER_MODE_NAMES = {v: k for k, v in ARDUCOPTER_MODES.items()}

MODE_AUTO   = ARDUCOPTER_MODES["AUTO"]
MODE_GUIDED = ARDUCOPTER_MODES["GUIDED"]


def message_crc(msg: dict) -> int:
    """PC tarafındaki communication.message_crc ile aynı kalmalı."""
    body = {k: v for k, v in msg.items() if k != "crc"}
    return zlib.crc32(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def target_offset(u: float, v: float, alt: float, pitch: float, roll: float) -> tuple | None:
    """
    Görüntüdeki hedefin yerdeki konumu: (ileri, sağ) metre, kameraya göre.
    u, v  : kare merkezine göre konum / kare genişliği; u sağa, v aşağı pozitif
            (görüntünün üst kenarı aracın burnu yönündedir)
    pitch, roll: radyan (burun yukarı +, sağa yatış +)
    """
    k = 2.0 * math.tan(math.radians(CAM_HFOV_DEG) / 2.0)
    t = math.radians(CAM_TILT_DEG)
    # Kamera ışını → gövde ekseni (ileri, sağ, aşağı)
    cf, right = -v * k, u * k
    fwd, down = cf * math.cos(t) + math.sin(t), math.cos(t) - cf * math.sin(t)
    # Gövde → yatay düzlem: aracın o anki yatışını geri al
    y  = right * math.cos(roll) - down * math.sin(roll)
    z1 = right * math.sin(roll) + down * math.cos(roll)
    x  = fwd * math.cos(pitch) + z1 * math.sin(pitch)
    z  = -fwd * math.sin(pitch) + z1 * math.cos(pitch)
    if z < 0.2:
        return None   # ufka yakın bakıyor, yere kesişimi güvenilir değil
    return x / z * alt, y / z * alt


def f32(value: float) -> float:
    return struct.unpack("<f", struct.pack("<f", value))[0]


def param_text(value: float, ptype: int) -> str:
    """float32'yi bozmayan en kısa yazım: 0.135000005 yerine 0.135."""
    if ptype not in (mavutil.mavlink.MAV_PARAM_TYPE_REAL32, mavutil.mavlink.MAV_PARAM_TYPE_REAL64):
        return str(int(value))
    for digits in range(6, 9):
        text = f"{value:.{digits}g}"
        if f32(float(text)) == value:
            return text
    return f"{value:.9g}"


def unpack_items(origin, items) -> list | None:
    """mission_logic.Plan.packed() biçimini açar; bozuksa None."""
    try:
        lat0, lon0 = origin
        return [{"speed": float(i)} if not isinstance(i, list) else
                {"lat": (lat0 + i[0]) / 1e7, "lon": (lon0 + i[1]) / 1e7, "curve": len(i) > 2}
                for i in items]
    except (TypeError, ValueError, IndexError):
        return None


def plan_error(items, alt, scan) -> str | None:
    """Görevde uçulmaması gereken bir şey varsa açıklamasını döner."""
    if not isinstance(items, list) or sum("lat" in i for i in items) < 2:
        return "en az 2 nokta gerekli"
    try:
        alt = float(alt)
        for n, it in enumerate(items, 1):
            if "speed" in it:
                if not 0.5 <= float(it["speed"]) <= 20.0:
                    return f"{n}. öğe: hız {it['speed']} m/s sınır dışı"
                continue
            lat, lon = float(it["lat"]), float(it["lon"])
            if not (math.isfinite(lat) and math.isfinite(lon)) or abs(lat) > 90 or abs(lon) > 180 \
                    or (abs(lat) < 1e-4 and abs(lon) < 1e-4):
                return f"{n}. noktanın konumu geçersiz"
        if scan is not None and not 0 <= int(scan[0]) <= int(scan[1]) < len(items):
            return "tarama aralığı bozuk"
    except (KeyError, TypeError, ValueError, IndexError):
        return "görev listesi bozuk"
    if not MIN_ALT_M <= alt <= MAX_ALT_M:   # nan da buraya düşer
        return f"irtifa {alt:g} m, sınır {MIN_ALT_M:g}-{MAX_ALT_M:g} m"
    return None


class RPiBridge:
    def __init__(self):
        self.ser      = None
        self.ser_lock = threading.Lock()
        self.codec    = LineCodec()   # link.key varsa şifreli
        print(f"[Bridge] Telemetri {'şifreli' if self.codec.encrypted else 'ŞİFRESİZ (link.key yok)'}")
        self.last_pc_ping = time.time()

        self.master   = None
        self.pix_lock = threading.Lock()

        # Pixhawk'a birden çok thread yazar; satırların iç içe geçmemesi için
        self._tx_lock = threading.Lock()

        # Son heartbeat. hb_cond'u dinleyenler mod/ARM değişimini bekleyebilir.
        self.hb_cond   = threading.Condition()
        self.hb_ok     = False
        self.last_hb_t = 0.0
        self._current_mode_id = -1
        self._armed           = False
        self._arm_reason      = ""   # Pixhawk'ın son ARM reddi açıklaması

        # COMMAND_ACK bekleyenler: komut no → sonuç
        self._ack_cond = threading.Condition()
        self._acks     = {}

        # Görev durumu — hepsi state_lock altında
        self.state_lock     = threading.RLock()
        self.mission_active = False
        self.mission_name   = None
        self.mission_start  = None
        # Her yeni operatör komutunda artar. Süren işler (görev başlatma, mod
        # tekrarı, vision) kendi token'ı eskidiyse durur.
        self._op_token      = 0
        self._mode_req_t    = 0.0    # görev içinde bizim istediğimiz son mod değişimi
        self._mission_seq   = -1     # MISSION_CURRENT
        self._ready_mission = None   # {"name","id","count"}: Pixhawk'a doğrulanarak yüklenen

        # Vision durumu — state_lock altında
        self.target        = next(iter(TARGETS))   # yükün bırakılacağı hedef (targets.py)
        self.released      = False   # yük bu görevde bırakıldı
        self._aim_since    = None    # hedef ne zamandır mıknatısın altında
        self._target_t     = 0.0     # son hedef ölçümü
        self._target_pos   = None    # hedefin yerdeki konumu (enlem, boylam)
        self._hold_wanted  = False   # hedef için GUIDED istendi
        self._hold_id      = 0       # GUIDED doğrulandıysa >0
        self._hold_counter = 0
        self._hold_start_t = 0.0

        # Parametreler — param_cond altında
        self._param_cond  = threading.Condition()
        self._params      = {}       # ad → (değer, tip)
        self._param_index = {}       # sıra no → ad
        self._param_count = 0
        self._param_rx_t  = 0.0
        self._params_ok   = False    # liste eksiksiz okundu
        self._param_job   = threading.Lock()   # aynı anda tek okuma/yazma
        self._param_snap  = None     # (id, parçalar)
        self._param_send_token = 0

        # Ortalama için son uçuş verileri
        self._att = (0.0, 0.0, 0.0)  # pitch, roll, yaw (radyan)
        self._pos = None             # (enlem, boylam)
        self._alt = 0.0
        self._ground_speed = 0.0

        # Pixhawk'ın bildirdiği röle durumu; None: röle ayarlı değil
        self._magnet_on: bool | None = None

        # Daha önce işlenen onaylı mesaj id'leri (PC tekrar gönderirse iki kez uygulanmasın)
        self._seen_ids = OrderedDict()

        self._last        = {}
        self._last_sent_t = {}
        self._stop        = False

        # MISSION mesajlarını upload/clear thread'ine yönlendirmek için queue
        self._mission_q       = queue.Queue()
        self._mission_op_lock = threading.Lock()   # aynı anda tek yükleme/silme
        self._upload_active   = False

        # Vision UDP socket
        self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp_sock.bind(("127.0.0.1", VISION_UDP_PORT))
        self._udp_sock.settimeout(0.2)

    # =======================
    # UI send helpers
    # =======================
    def send_ui(self, obj: dict):
        line = self.codec.encode(obj)
        with self.ser_lock:
            if not self.ser:
                return
            try:
                self.ser.write(line)
            except Exception:
                self.ser = None

    def _send_if_changed(self, key: str, payload: dict, min_interval_s: float = 0.0,
                         refresh_s: float = 5.0):
        """
        Değişince gönderir; değişmese de refresh_s'de bir tekrarlar. Radyoda kaybolan
        tek satır ekranda kalıcı yanlış bilgi (ör. DISARM) bırakmamalı.
        """
        now    = time.time()
        last_t = self._last_sent_t.get(key, 0.0)
        if min_interval_s > 0 and (now - last_t) < min_interval_s:
            return
        if self._last.get(key) == payload and (now - last_t) < refresh_s:
            return
        self._last[key]        = payload
        self._last_sent_t[key] = now
        self.send_ui(payload)

    def _send_result(self, payload: dict):
        """Sonuç mesajları onaysız; kayba karşı aralıklı üç kez gönderilir (UI tekrarı eler)."""
        def run():
            for _ in range(3):
                self.send_ui(payload)
                time.sleep(0.4)
        threading.Thread(target=run, daemon=True).start()

    def _cmd_result(self, name: str, ok: bool, msg: str):
        print(f"[Bridge] {name}: {'OK' if ok else 'HATA'} {msg}")
        self.send_ui({"type": "cmd_result", "name": name, "ok": ok, "msg": msg})

    # =======================
    # Start
    # =======================
    def start(self):
        threading.Thread(target=self._ui_open_loop,    daemon=True).start()
        threading.Thread(target=self._pix_open_loop,   daemon=True).start()
        threading.Thread(target=self.ui_rx_loop,       daemon=True).start()
        threading.Thread(target=self.ui_watchdog_loop, daemon=True).start()
        threading.Thread(target=self.hb_watchdog_loop, daemon=True).start()
        threading.Thread(target=self.timer_loop,       daemon=True).start()
        threading.Thread(target=self.pix_rx_loop,      daemon=True).start()
        threading.Thread(target=self.vision_udp_loop,  daemon=True).start()
        threading.Thread(target=self.vision_ctl_loop,  daemon=True).start()

        while not self._stop:
            time.sleep(1)

    # =======================
    # Open loops (reconnect)
    # =======================
    def _ui_open_loop(self):
        while not self._stop:
            with self.ser_lock:
                ser_none = self.ser is None
            if ser_none:
                try:
                    new_ser = serial.Serial(SIK_PORT, SIK_BAUD, timeout=0.1)
                    with self.ser_lock:
                        self.ser = new_ser
                    self.send_ui({"type": "status", "msg": "sik_connected"})
                except Exception:
                    time.sleep(1.0)
            else:
                time.sleep(2.0)

    def _pix_open_loop(self):
        """
        Bağlantı açıldıktan sonra heartbeat beklenir; gelmezse master=None kalır.
        wait_heartbeat() zaman aşımında exception fırlatmaz, None döner.
        """
        while not self._stop:
            with self.pix_lock:
                master_none = self.master is None
            if master_none:
                new_master = None
                try:
                    new_master = mavutil.mavlink_connection(PIX_PORT, baud=PIX_BAUD)

                    if new_master.wait_heartbeat(timeout=PIX_HB_WAIT) is None:
                        raise TimeoutError("heartbeat timeout")

                    self._request_streams(new_master)

                    with self.pix_lock:
                        self.master = new_master

                    self.send_ui({
                        "type":   "status",
                        "msg":    "pix_link_open",
                        "sysid":  new_master.target_system,
                        "compid": new_master.target_component,
                    })

                except Exception as e:
                    msg_key = "pix_no_hb" if isinstance(e, TimeoutError) else f"pix_open_err:{e}"
                    self.send_ui({"type": "status", "msg": msg_key})
                    try:
                        if new_master is not None:
                            new_master.close()
                    except Exception:
                        pass
                    time.sleep(2.0)
            else:
                time.sleep(2.0)

    def _request_streams(self, master):
        with self._tx_lock:
            master.mav.request_data_stream_send(
                master.target_system,
                master.target_component,
                mavutil.mavlink.MAV_DATA_STREAM_ALL,
                4,  # 4 Hz
                1,  # start
            )
            # Heartbeat varsayılan 1 Hz. Pilotun kumandadan mod değiştirdiğini
            # çabuk görmek için 5 Hz istenir.
            master.mav.command_long_send(
                master.target_system, master.target_component,
                mavutil.mavlink.MAV_CMD_SET_MESSAGE_INTERVAL, 0,
                mavutil.mavlink.MAVLINK_MSG_ID_HEARTBEAT, 200000, 0, 0, 0, 0, 0,
            )
            # Ortalama için sık tutum/konum, arayüz için röle durumu (mikrosaniye)
            for msg_id, interval in ((mavutil.mavlink.MAVLINK_MSG_ID_ATTITUDE, 50000),
                                     (mavutil.mavlink.MAVLINK_MSG_ID_GLOBAL_POSITION_INT, 100000),
                                     (mavutil.mavlink.MAVLINK_MSG_ID_RELAY_STATUS, 500000)):
                master.mav.command_long_send(
                    master.target_system, master.target_component,
                    mavutil.mavlink.MAV_CMD_SET_MESSAGE_INTERVAL, 0,
                    msg_id, interval, 0, 0, 0, 0, 0,
                )

    # =======================
    # UI RX
    # ser_lock ile lokal referans alınıyor
    # =======================
    def ui_rx_loop(self):
        buf = b""
        while not self._stop:
            with self.ser_lock:
                ser = self.ser
            if not ser:
                time.sleep(0.2)
                continue
            try:
                chunk = ser.read(256)
            except Exception:
                with self.ser_lock:
                    if self.ser is ser:
                        self.ser = None
                time.sleep(0.5)
                continue

            if not chunk:
                continue
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = self.codec.decode(line)
                    self.handle_ui_msg(msg)
                except Exception:
                    pass

    def handle_ui_msg(self, msg: dict):
        t = msg.get("type")

        if t == "ping":
            self.last_pc_ping = time.time()
            return

        # Onaylı mesaj: bozuksa sessizce at (PC tekrar gönderir), sağlamsa onayla,
        # daha önce işlendiyse yalnızca onayı tekrarla.
        msg_id = msg.get("id")
        if msg_id is not None:
            if msg.get("crc") != message_crc(msg):
                print(f"[Bridge] bozuk mesaj atıldı: {t}")
                return
            self.send_ui({"type": "cmd_ack", "id": msg_id})
            if msg_id in self._seen_ids:
                return
            self._seen_ids[msg_id] = True
            if len(self._seen_ids) > 100:
                self._seen_ids.popitem(last=False)
        elif t != "cmd":
            return   # görev/yükleme/silme yalnızca doğrulanabilir mesajla kabul edilir

        # Uzun süren işler ayrı thread'de: bu döngü RTL/ACİL'i her an alabilmeli.
        def spawn(fn, *args):
            threading.Thread(target=fn, args=args, daemon=True).start()

        if t == "cmd":
            name = msg.get("name", "")
            mode = {"hold": "LOITER", "rtl": "RTL", "land": "LAND"}.get(name)
            if mode:
                spawn(self._operator_mode, name, mode, self._end_mission())
            elif name == "disarm":
                self._end_mission()
                self.disarm()
            elif name == "kill":
                spawn(self.kill_motors, self._end_mission())
            elif name in ("magnet_on", "magnet_off"):   # görevi iptal etmez
                spawn(self._operator_magnet, name)
            return

        if t == "set_mode":
            mode_name = str(msg.get("mode", "")).upper()
            if mode_name in ARDUCOPTER_MODES:
                spawn(self._operator_mode, mode_name, mode_name, self._end_mission())
            else:
                self.send_ui({"type": "status", "msg": f"unknown_mode:{mode_name}"})
            return

        if t == "mission":
            name = msg.get("name")
            if name in ("task1", "task2"):
                spawn(self._start_mission, name, msg.get("upload_id"),
                      msg.get("target"), bool(msg.get("pilot_arm", True)), self._end_mission())
            return

        if t == "wp_upload":
            spawn(self._upload_plan, unpack_items(msg.get("origin"), msg.get("items")), msg.get("alt"), msg.get("scan"),
                  msg.get("mission"), msg_id)
            return

        if t == "wp_clear":
            spawn(self._clear_waypoints)
            return

        if t == "param_get":
            spawn(self._send_params, bool(msg.get("refresh")))
        elif t == "param_need":
            spawn(self._resend_param_chunks, msg.get("snap"), msg.get("i", []))
        elif t == "param_set":
            spawn(self._set_params, msg.get("items", []), bool(msg.get("armed_ok")), msg_id)
        elif t == "fc_reboot":
            spawn(self._reboot_fc)

    # =======================
    # Görev durumu
    # =======================
    def _end_mission(self) -> int:
        """Süren görevi/başlatmayı/vision'ı durdurur, yeni işlem token'ı döner."""
        with self.state_lock:
            self._op_token     += 1
            self.mission_active = False
            self._hold_wanted   = False
            self._hold_id       = 0
            return self._op_token

    def _token_ok(self, token: int) -> bool:
        with self.state_lock:
            return self._op_token == token

    def _track_mission(self, mode_id: int, armed: bool):
        """
        Her heartbeat'te çağrılır. Pilot kumandadan mod değiştirirse veya failsafe
        devreye girerse görev biter; bridge bir daha kendiliğinden mod değiştirmez.
        """
        with self.state_lock:
            if not self.mission_active:
                return
            if not armed:
                self._end_mission()
                reason = "mission_ended:disarm"
            else:
                expected = MODE_GUIDED if self._hold_wanted else MODE_AUTO
                if mode_id == expected:
                    return
                in_transition = (mode_id in (MODE_AUTO, MODE_GUIDED)
                                 and time.monotonic() - self._mode_req_t < 4.0)
                if in_transition:
                    return
                self._end_mission()
                name   = ARDUCOPTER_MODE_NAMES.get(mode_id, str(mode_id))
                reason = f"mission_ended:pilot/failsafe→{name}"
        print(f"[Bridge] {reason}")
        self.send_ui({"type": "status", "msg": reason})

    def _start_mission(self, name: str, upload_id, target, pilot_arm: bool, token: int):
        """
        ARM → AUTO → MISSION_START; her adım Pixhawk'tan doğrulanır.
        pilot_arm: ARM'ı pilot kumandadan verir (şartname 9.1), araç ARM olunca kalkar.
        """
        def fail(msg):
            if self._token_ok(token):
                self._cmd_result(name, False, msg)

        ready = self._ready_mission
        if not ready or ready["name"] != name or ready["id"] != upload_id:
            return fail("yüklü görev bu değil, tekrar yükle")
        if not self._hb_fresh():
            return fail("Pixhawk bağlı değil")
        if name == "task2":
            if target not in TARGETS:
                return fail("hedef seçilmedi")
            if self._magnet_on is None:
                return fail(f"röle ayarlı değil (RELAY{MAGNET_RELAY + 1}_FUNCTION, RELAY{MAGNET_RELAY + 1}_PIN)")
            if not self._magnet_on:
                return fail("mıknatıs kapalı, yükü tut")

        armed_here = False
        if not self._armed:
            # RTL/LAND/AUTO'da ARM reddedilir. Kumandadan ARM için LOITER, yer istasyonundan
            # ARM için GUIDED uygundur.
            mode = "LOITER" if pilot_arm else "GUIDED"
            if not self._set_mode_confirmed(mode, token):
                return fail(f"{mode} moda geçilemedi (GPS/EKF hazır mı?)")
            if pilot_arm:
                self.send_ui({"type": "status", "msg": "wait_pilot_arm"})
                deadline = time.monotonic() + PILOT_ARM_WAIT_S
                while not self._armed:
                    if not self._token_ok(token):
                        return
                    if time.monotonic() > deadline:
                        return fail("kumandadan ARM edilmedi, görev iptal")
                    self._wait_heartbeat(lambda: self._armed, 0.5)
            else:
                ok, why = self._arm_confirmed(token)
                if not ok:
                    return fail(f"ARM reddedildi: {why}")
            armed_here = True

        started = self._set_mode_confirmed("AUTO", token)
        if started and self._token_ok(token):
            # Yerdeyken AUTO, gaz kaldırılana kadar beklemesin
            res = self._command(mavutil.mavlink.MAV_CMD_MISSION_START, token=token)
            started = res == mavutil.mavlink.MAV_RESULT_ACCEPTED

        with self.state_lock:
            if self._op_token != token:
                return   # bu arada RTL/HOLD/ACİL geldi, onlar yönetiyor
            if started:
                self._mode_req_t    = time.monotonic()
                self.released       = False
                self.target         = target
                self.mission_name   = name
                self.mission_start  = time.time()
                self.mission_active = True
        if started:
            self._cmd_result(name, True, "başladı (AUTO)")
        else:
            if armed_here:
                self.disarm()   # zorlamasız: havadaysa Pixhawk reddeder
            fail("AUTO görev başlatılamadı")

    # =======================
    # UI watchdog
    # =======================
    def ui_watchdog_loop(self):
        while not self._stop:
            diff   = time.time() - self.last_pc_ping
            status = "BAĞLI" if diff < 2 else ("ZAYIF" if diff < 5 else "KOPUK")
            self._send_if_changed(
                "pc_link",
                {"type": "pc_link", "status": status},
                min_interval_s=0.5,
            )
            time.sleep(0.5)

    # =======================
    # Heartbeat watchdog
    # =======================
    def hb_watchdog_loop(self):
        while not self._stop:
            with self.hb_cond:
                lost = self.hb_ok and (time.monotonic() - self.last_hb_t) > HB_TIMEOUT
                if lost:
                    self.hb_ok = False
            if lost:
                self.send_ui({"type": "status", "msg": "pix_hb_lost"})
            time.sleep(1.0)

    # =======================
    # Timer loop
    # =======================
    def timer_loop(self):
        while not self._stop:
            if self.mission_active and self.mission_start:
                sec = int(time.time() - self.mission_start)
                self._send_if_changed(
                    "timer", {"type": "timer", "sec": sec}, min_interval_s=0.2
                )
            time.sleep(0.2)

    # =======================
    # Vision
    # Vision'dan gelen mesajlar ("t" = time.monotonic()):
    #   {"type":"vision_guided","cls":,...}   → hedef görüldü, GUIDED (dur) iste
    #   {"type":"vision_target","cls":,"u":,"v":} → hedefin karedeki yeri; bridge üstüne götürür
    #   {"type":"vision_lost"}                → hedef kayboldu, AUTO'ya dön
    # Hiçbiri _vision_allowed() dışında uygulanmaz. Hareket ve bırakma kararı bridge'dedir.
    # =======================
    def _vision_allowed(self) -> bool:
        """
        Yalnızca Görev 2'nin tarama bölümünde (Direk 2 dışarıdan dönüldükten sonra),
        yük henüz bırakılmamışken, taze heartbeat ve ARM ile.
        """
        if not self._hb_fresh(2.0):
            return False
        with self.state_lock:
            ready = self._ready_mission
            if not (self.mission_active and self.mission_name == "task2" and ready and ready["scan"]):
                return False
            first, last = ready["scan"]
            return bool(self._armed and not self.released and first < self._mission_seq <= last)

    def vision_ctl_loop(self):
        """Vision'a ne arayacağını ve ne yapabileceğini bildirir."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        while not self._stop:
            active = self._vision_allowed()
            with self.state_lock:
                msg = {"type": "vision_ctl", "active": active, "want": self.target,
                       "hold": self._hold_id if active else 0, "alt": round(self._alt, 1)}
            try:
                sock.sendto(json.dumps(msg).encode("utf-8"), ("127.0.0.1", VISION_CTL_UDP_PORT))
            except OSError as e:
                print(f"[UDP] ctl hata: {e}")
            time.sleep(VISION_CTL_PERIOD_S)

    def vision_udp_loop(self):
        next_step = 0.0
        while not self._stop:
            try:
                with self.state_lock:
                    token = self._op_token
                    hold  = self._hold_id
                now = time.monotonic()
                if hold and now - self._hold_start_t > VISION_HOLD_MAX_S:
                    self._release_hold(token, "vision:hold_timeout→AUTO")
                    continue
                if hold and now >= next_step:   # 10 Hz
                    next_step = now + 0.1
                    self._aim_step(token, now)
                    continue

                self._udp_sock.settimeout(0.05 if hold else 0.2)
                try:
                    data, _ = self._udp_sock.recvfrom(1024)
                except socket.timeout:
                    continue
                msg = json.loads(data.decode("utf-8"))
                sent_t = float(msg.get("t", 0))
                if abs(time.monotonic() - sent_t) > VISION_EVENT_MAX_AGE or not self._vision_allowed():
                    continue

                t = msg.get("type")
                ours = msg.get("cls") == self.target
                if t == "vision_guided" and not hold and ours:
                    self._report_target(msg)
                    # Fren yaparken hedef kadrajdan çıkabilir: ilk görüldüğü yeri şimdiden sakla
                    self._acquire_hold(token, self._ground_point(msg), sent_t)
                elif t == "vision_target" and hold and ours:
                    seen = self._ground_point(msg)
                    if seen:
                        old = self._target_pos or seen   # ölçüm gürültüsünü yumuşat
                        self._target_pos = tuple(o + 0.25 * (s - o) for o, s in zip(old, seen))
                        self._target_t   = sent_t
                elif t == "vision_lost" and hold:
                    self._release_hold(token, "vision:target_lost→AUTO")

            except Exception as e:
                print(f"[UDP] hata: {e!r}")

    def _ground_point(self, msg: dict) -> tuple | None:
        """Karedeki hedefin yerdeki konumu (enlem, boylam)."""
        err = target_offset(float(msg["u"]), float(msg["v"]), self._alt, *self._att[:2])
        if err is None or self._pos is None:
            return None
        yaw = self._att[2]
        n = err[0] * math.cos(yaw) - err[1] * math.sin(yaw)
        e = err[0] * math.sin(yaw) + err[1] * math.cos(yaw)
        lat, lon = self._pos
        return lat + n / 111320.0, lon + e / (111320.0 * math.cos(math.radians(lat)))

    def _report_target(self, msg: dict):
        """Bulunan hedefi arayüze bildirir: haritada işaretlenir, olaylara yazılır."""
        point = self._ground_point(msg)
        if point:
            self._send_result({"type": "target", "cls": self.target,
                               "lat": round(point[0], 7), "lon": round(point[1], 7)})

    def _aim_step(self, token: int, now: float):
        """
        Hedefi yükün altına getirir, üstündeyken bırakma irtifasına alçalır; yeterince
        uzun süre ortadaysa yükü bırakır. Fren yaparken hedef kadrajdan çıkabilir; araç
        bu sırada hedefin son hesaplanan yerine gider.
        """
        if self._target_pos is None or self._alt < AIM_MIN_ALT_M:
            self._aim_since = None
            self._send_velocity(token, 0.0, 0.0)
            return
        lat, lon = self._pos
        n = (self._target_pos[0] - lat) * 111320.0
        e = (self._target_pos[1] - lon) * 111320.0 * math.cos(math.radians(lat))
        yaw   = self._att[2]
        fwd   = n * math.cos(yaw) + e * math.sin(yaw) - LOAD_FWD_M
        right = -n * math.sin(yaw) + e * math.cos(yaw) - LOAD_RIGHT_M
        dist  = math.hypot(fwd, right)
        speed = min(AIM_SPEED_LIMIT, AIM_GAIN * dist)
        unseen = now - self._target_t
        excess = self._alt - max(drop_alt_m(self.target), AIM_MIN_ALT_M)
        down   = 0.0
        if unseen < TARGET_FRESH_S:
            if excess > 0.2 and dist < 1.0:
                down = min(AIM_DESCENT, 0.6 * excess)
        elif unseen > 1.0 and self._alt < self._ready_mission["alt"]:
            down = -0.6   # hedefi yeniden görmek için yüksel
        k = speed / dist if dist > 1e-3 else 0.0
        self._send_velocity(token, fwd * k, right * k, down)

        late   = now - self._hold_start_t > VISION_HOLD_MAX_S / 2
        radius = AIM_RADIUS_LATE if late else AIM_RADIUS_M
        if (unseen > TARGET_FRESH_S or dist > radius or self._ground_speed > AIM_MAX_SPEED
                or excess > 0.5):
            self._aim_since = None
        elif self._aim_since is None:
            self._aim_since = now
        elif now - self._aim_since >= AIM_STEADY_S:
            self._aim_since = None
            self._release_payload(token, dist)

    def _send_velocity(self, token: int, fwd: float, right: float, down: float = 0.0):
        """GUIDED'da gövdeye göre hız (m/s). Yön sabit kalır."""
        master = self._get_master()
        if not master or not self._token_ok(token) or self._current_mode_id != MODE_GUIDED:
            return
        mav  = mavutil.mavlink
        mask = 0b0000010111000111   # yalnızca hız ve yaw hızı kullanılır
        with self._tx_lock:
            master.mav.set_position_target_local_ned_send(
                0, master.target_system, master.target_component,
                mav.MAV_FRAME_BODY_OFFSET_NED, mask,
                0, 0, 0, fwd, right, down, 0, 0, 0, 0, 0)

    def _release_payload(self, token: int, dist: float):
        """Yükü bırakır, kalan şeritleri atlayıp piste döner."""
        self._send_velocity(token, 0.0, 0.0)
        ok, why = self._set_magnet(False, token)
        if not self._token_ok(token):
            return
        if not ok:   # yük hâlâ takılı; süre dolana kadar tekrar denenir
            self.send_ui({"type": "status", "msg": f"drop_err:{why}"})
            return
        with self.state_lock:
            self.released = True
            next_seq = self._ready_mission["scan"][1] + 1   # taramadan sonraki öğe (dönüş yolu)
        print(f"[Bridge] yük bırakıldı, hedefe uzaklık {dist:.2f} m")
        self.send_ui({"type": "status", "msg": f"released:{self.target}:{dist:.2f}"})
        time.sleep(0.7)   # yük ayrılsın
        self._command(mavutil.mavlink.MAV_CMD_DO_SET_MISSION_CURRENT, next_seq, token=token)
        self._release_hold(token, "vision:released→AUTO")

    def _acquire_hold(self, token: int, target_pos: tuple | None, seen_t: float):
        with self.state_lock:
            if self._op_token != token or self._current_mode_id != MODE_AUTO:
                return
            self._hold_wanted = True
            self._mode_req_t  = time.monotonic()
        ok = self._set_mode_confirmed("GUIDED", token, tries=3)
        with self.state_lock:
            if self._op_token != token:
                return
            self._mode_req_t = time.monotonic()
            if ok:
                self._hold_counter += 1
                self._hold_id       = self._hold_counter
                self._hold_start_t  = time.monotonic()
                self._aim_since     = None
                self._target_pos    = target_pos
                self._target_t      = seen_t
            else:
                self._hold_wanted = False
        if ok:
            self.send_ui({"type": "status", "msg": "vision:target_found→GUIDED"})
        else:
            self._resume_auto(token, "vision:guided_failed→AUTO")

    def _climb_back(self, token: int):
        """AUTO bulunduğu irtifadan sıradaki noktaya eğik uçar; önce tarama irtifasına çık."""
        deadline = time.monotonic() + CLIMB_MAX_S
        while (self._alt < self._ready_mission["alt"] - 0.4 and time.monotonic() < deadline
               and self._token_ok(token) and self._current_mode_id == MODE_GUIDED and self._hb_fresh()):
            self._send_velocity(token, 0.0, 0.0, -CLIMB_SPEED)
            time.sleep(0.1)
        self._send_velocity(token, 0.0, 0.0)

    def _release_hold(self, token: int, status: str):
        self._climb_back(token)
        # Pilot tam bu sırada modu değiştirmiş olabilir: AUTO istemeden önce yeni bir
        # heartbeat bekle. Mod GUIDED değilse dokunma; _track_mission görevi bitirir.
        if (not self._wait_heartbeat(lambda: True, 2.0)
                or self._current_mode_id != MODE_GUIDED or not self._token_ok(token)):
            return
        with self.state_lock:
            self._hold_wanted = False
            self._hold_id     = 0
            self._mode_req_t  = time.monotonic()
        self._resume_auto(token, status)

    def _resume_auto(self, token: int, status: str):
        if self._set_mode_confirmed("AUTO", token):
            with self.state_lock:
                self._mode_req_t = time.monotonic()
                speeds, seq = self._ready_mission["speeds"], self._mission_seq
            # ArduCopter mod değişince görevin hız komutunu unutup WPNAV_SPEED'e döner
            speed = next((v for s, v in reversed(speeds) if s <= seq), None)
            if speed:
                self._command(mavutil.mavlink.MAV_CMD_DO_CHANGE_SPEED, 1, speed, token=token)
            self.send_ui({"type": "status", "msg": status})
        elif self._token_ok(token):
            self._end_mission()
            self._cmd_result("task2", False, "AUTO'ya DÖNÜLEMEDİ — araç bekliyor, RTL/LAND ver")

    # =======================
    # Elektromıknatıs
    # =======================
    def _set_magnet(self, on: bool, token: int | None = None) -> tuple[bool, str]:
        res = self._command(mavutil.mavlink.MAV_CMD_DO_SET_RELAY, MAGNET_RELAY, int(on), token=token)
        if res == mavutil.mavlink.MAV_RESULT_ACCEPTED:
            return True, ""
        n = MAGNET_RELAY + 1
        return False, ("Pixhawk yanıt vermedi" if res is None else
                       f"röle çıkışı ayarlı değil (RELAY{n}_FUNCTION, RELAY{n}_PIN)")

    def _operator_magnet(self, name: str):
        on = name == "magnet_on"
        if not self._get_master():
            return self._cmd_result(name, False, "Pixhawk bağlı değil!")
        ok, why = self._set_magnet(on)
        self._cmd_result(name, ok, why or ("yük tutuluyor" if on else "yük bırakıldı"))

    # =======================
    # Pixhawk kontrol
    # =======================
    def _get_master(self):
        with self.pix_lock:
            return self.master

    def _hb_fresh(self, max_age_s: float = 3.0) -> bool:
        with self.hb_cond:
            return self.hb_ok and (time.monotonic() - self.last_hb_t) < max_age_s

    def _wait_heartbeat(self, predicate, timeout_s: float) -> bool:
        """Çağrıdan SONRA gelen bir heartbeat predicate'i sağlayana kadar bekler."""
        with self.hb_cond:
            t0 = self.last_hb_t
            return self.hb_cond.wait_for(
                lambda: self.last_hb_t > t0 and predicate(), timeout_s)

    def _command(self, command: int, *params, token=None, tries: int = 3,
                 wait_s: float = 1.0) -> int | None:
        """
        COMMAND_LONG gönderir, COMMAND_ACK bekler. Dönen: MAV_RESULT veya
        None (yanıt yok / bağlantı yok / token eskidi).
        """
        params = (list(params) + [0] * 7)[:7]
        with self._ack_cond:
            self._acks.pop(command, None)
        for attempt in range(tries):
            master = self._get_master()
            if not master or (token is not None and not self._token_ok(token)):
                return None
            with self._tx_lock:
                master.mav.command_long_send(
                    master.target_system, master.target_component,
                    command, attempt, *params)
            with self._ack_cond:
                if self._ack_cond.wait_for(lambda: command in self._acks, wait_s):
                    return self._acks.pop(command)
        return None

    def _set_mode_confirmed(self, mode_name: str, token: int,
                            tries: int = MODE_CONFIRM_TRIES) -> bool:
        """Heartbeat istenen modu gösterene kadar tekrarlar; token eskirse bırakır."""
        mode_id = ARDUCOPTER_MODES[mode_name]
        for _ in range(tries):
            master = self._get_master()
            if not master or not self._token_ok(token):
                return False
            try:
                with self._tx_lock:
                    master.mav.set_mode_send(
                        master.target_system,
                        mavutil.mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED,
                        mode_id,
                    )
            except Exception as e:
                self.send_ui({"type": "status", "msg": f"set_mode_err:{e}"})
                return False
            if self._wait_heartbeat(lambda: self._current_mode_id == mode_id,
                                    MODE_CONFIRM_WAIT_S):
                return True
        return False

    def _operator_mode(self, name: str, mode_name: str, token: int):
        """HOLD / RTL / LAND: Pixhawk modu gösterene kadar dener, sonucu bildirir."""
        if not self._get_master():
            self._cmd_result(name, False, "Pixhawk bağlı değil!")
        elif self._set_mode_confirmed(mode_name, token):
            self._cmd_result(name, True, f"{mode_name} aktif")
        elif self._token_ok(token):
            self._cmd_result(name, False, f"Pixhawk {mode_name} moduna GEÇMEDİ!")

    def _arm_confirmed(self, token: int) -> tuple[bool, str]:
        self._arm_reason = ""
        res = self._command(mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 1, token=token)
        if res != mavutil.mavlink.MAV_RESULT_ACCEPTED:
            if res is None:
                return False, "yanıt yok"
            time.sleep(0.3)   # nedeni anlatan STATUSTEXT hemen ardından gelir
            return False, self._arm_reason or "ön kontrol"
        if self._armed or self._wait_heartbeat(lambda: self._armed, ARM_CONFIRM_S):
            return True, ""
        return False, "ARM görünmedi"

    def disarm(self):
        with self.pix_lock:
            master = self.master
        if not master:
            self.send_ui({"type": "status", "msg": "pix_not_connected"})
            return
        try:
            with self._tx_lock:
                master.arducopter_disarm()
            self.send_ui({"type": "status", "msg": "disarmed"})
        except Exception as e:
            self.send_ui({"type": "status", "msg": f"disarm_err:{e}"})

    def kill_motors(self, token: int):
        """
        ACİL DURDURMA — MAV_CMD_COMPONENT_ARM_DISARM force (magic: 21196)
        Heartbeat DISARM gösterene kadar tekrarlanır.
        """
        if not self._get_master():
            self._cmd_result("kill", False, "Pixhawk bağlı değil!")
            return
        for _ in range(10):
            master = self._get_master()
            if not master or not self._token_ok(token):
                return
            try:
                with self._tx_lock:
                    master.mav.command_long_send(
                        master.target_system,
                        master.target_component,
                        mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM,
                        0,
                        0,      # disarm
                        21196,  # force magic
                        0, 0, 0, 0, 0,
                    )
            except Exception as e:
                self.send_ui({"type": "status", "msg": f"kill_err:{e}"})
            if self._wait_heartbeat(lambda: not self._armed, 0.5):
                self._cmd_result("kill", True, "motorlar DISARM")
                return
        self._cmd_result("kill", False, "DISARM DOĞRULANAMADI!")

    # =======================
    # Mission protokolü
    # =======================
    def _mission_op_begin(self) -> str | None:
        """Yükleme/silme için hazırlık. Hata metni döner; None ise kilit alınmıştır."""
        if not self._hb_fresh():
            return "Pixhawk bağlı değil"
        with self.state_lock:
            if self.mission_active:
                return "görev sürüyor; önce HOLD veya RTL"
        if not self._mission_op_lock.acquire(blocking=False):
            return "başka bir yükleme sürüyor"
        while True:
            try:
                self._mission_q.get_nowait()
            except queue.Empty:
                break
        self._ready_mission = None
        self._upload_active = True
        return None

    def _mission_op_end(self):
        self._upload_active = False
        self._mission_op_lock.release()

    def _clear_waypoints(self):
        err = self._mission_op_begin()
        if err:
            self._cmd_result("wp_clear", False, err)
            return
        try:
            for _ in range(3):
                master = self._get_master()
                if not master:
                    break
                with self._tx_lock:
                    master.mav.mission_clear_all_send(
                        master.target_system, master.target_component,
                        mavutil.mavlink.MAV_MISSION_TYPE_MISSION)
                try:
                    while True:
                        msg = self._mission_q.get(timeout=1.5)
                        if msg.get_type() == "MISSION_ACK":
                            break
                except queue.Empty:
                    continue
                ok = msg.type == mavutil.mavlink.MAV_MISSION_ACCEPTED
                self._cmd_result("wp_clear", ok,
                                 "Pixhawk WP'leri silindi" if ok else f"reddedildi ({msg.type})")
                return
            self._cmd_result("wp_clear", False, "Pixhawk yanıt vermedi")
        except Exception as e:
            self._cmd_result("wp_clear", False, str(e))
        finally:
            self._mission_op_end()

    def _upload_plan(self, items, alt, scan, mission, upload_id):
        """
        MAVLink mission upload protokolü.
        pix_rx_loop MISSION mesajlarını _mission_q'ya koyar,
        biz buradan okuruz — telemetri akmaya devam eder.
        """
        def result(ok, msg):
            print(f"[Bridge] upload {mission}: {'OK' if ok else 'HATA'} {msg}")
            self._send_result({"type": "upload_result", "id": upload_id, "ok": ok, "msg": msg})

        if mission not in ("task1", "task2"):
            return result(False, f"bilinmeyen görev: {mission}")
        err = plan_error(items, alt, scan) or self._mission_op_begin()
        if err:
            return result(False, err)

        try:
            count = len(items) + 3  # +3: home, kalkış, iniş
            self.send_ui({"type": "status", "msg": f"wp_upload_start:{len(items)}"})

            start       = time.monotonic()
            last_rx     = start
            count_sent  = 0.0
            sent        = set()

            while True:
                now = time.monotonic()
                if now - last_rx > MISSION_IDLE_S or now - start > MISSION_TOTAL_S:
                    return result(False, "Pixhawk yanıt vermedi (zaman aşımı)")
                master = self._get_master()
                if not master:
                    return result(False, "Pixhawk bağlantısı koptu")

                # Pixhawk hiç istek göndermediyse COUNT kaybolmuş olabilir
                if not sent and now - count_sent > 1.5:
                    count_sent = now
                    with self._tx_lock:
                        master.mav.mission_count_send(
                            master.target_system, master.target_component, count,
                            mavutil.mavlink.MAV_MISSION_TYPE_MISSION)
                try:
                    req = self._mission_q.get(timeout=0.5)
                except queue.Empty:
                    continue
                last_rx = time.monotonic()

                if req.get_type() == "MISSION_ACK":
                    if req.type != mavutil.mavlink.MAV_MISSION_ACCEPTED:
                        return result(False, f"Pixhawk reddetti (kod {req.type})")
                    if len(sent) < count:
                        continue   # önceki bir işlemden kalan ACK
                    # items[k] görevde k+2. sıradadır (0 home, 1 kalkış)
                    self._ready_mission = {
                        "name": mission, "id": upload_id, "count": count,
                        "scan": (int(scan[0]) + 2, int(scan[1]) + 2) if scan else None,
                        "alt": float(alt),
                        "speeds": [(k + 2, float(i["speed"])) for k, i in enumerate(items) if "speed" in i]}
                    return result(True, f"{len(items)} öğe")

                # Aynı öğe tekrar istenirse (radyo/seri kayıp) tekrar gönderilir
                if 0 <= req.seq < count:
                    self._send_mission_item(master, req.seq, count, items, float(alt))
                    sent.add(req.seq)

        except Exception as e:
            result(False, f"hata: {e}")
        finally:
            self._mission_op_end()

    def _send_mission_item(self, master, seq: int, count: int, items: list, cruise_alt: float):
        mav   = mavutil.mavlink
        frame = mav.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT
        p1 = p2 = yaw = 0
        lat = lon = 0
        alt = 0.0

        if seq == 0:
            # HOME placeholder (ArduPilot standard)
            frame, command = mav.MAV_FRAME_GLOBAL, mav.MAV_CMD_NAV_WAYPOINT
        elif seq == 1:
            # lat/lon 0: bulunduğu yerden kalk
            command, alt = mav.MAV_CMD_NAV_TAKEOFF, cruise_alt
        elif seq == count - 1:
            # lat/lon 0: son noktanın (kalkış yeri) üstünden dik in
            command = mav.MAV_CMD_NAV_LAND
        elif "speed" in items[seq - 2]:
            command, p1, p2 = mav.MAV_CMD_DO_CHANGE_SPEED, 1, float(items[seq - 2]["speed"])
        else:
            wp = items[seq - 2]
            if wp.get("curve"):
                command = mav.MAV_CMD_NAV_SPLINE_WAYPOINT
            else:
                command, yaw = mav.MAV_CMD_NAV_WAYPOINT, float("nan")   # nan: yönü araç seçsin
            lat, lon, alt = round(wp["lat"] * 1e7), round(wp["lon"] * 1e7), cruise_alt

        with self._tx_lock:
            master.mav.mission_item_int_send(
                master.target_system, master.target_component,
                seq, frame, command,
                0, 1,
                p1, p2, 0, yaw,
                lat, lon, alt,
                mav.MAV_MISSION_TYPE_MISSION,
            )

    # =======================
    # Parametreler
    # =======================
    def _on_param_value(self, msg):
        with self._param_cond:
            self._params[msg.param_id] = (msg.param_value, msg.param_type)
            if msg.param_index != 65535:   # 65535: tekil yanıt, liste sırası yok
                self._param_index[msg.param_index] = msg.param_id
                self._param_count = msg.param_count
            self._param_rx_t = time.monotonic()
            self._param_cond.notify_all()

    def _param_block_reason(self) -> str | None:
        if not self._hb_fresh():
            return "Pixhawk bağlı değil"
        with self.state_lock:
            if self.mission_active:
                return "görev sürerken parametrelere dokunulmaz"
        return None

    def _load_params(self) -> str | None:
        """Tüm listeyi Pixhawk'tan okur; eksik kalanları tek tek ister. Hata metni döner."""
        with self._param_cond:
            self._params, self._param_index, self._param_count = {}, {}, 0
            self._params_ok  = False
            self._param_rx_t = time.monotonic()
        master = self._get_master()
        if not master:
            return "Pixhawk bağlı değil"
        with self._tx_lock:
            master.mav.param_request_list_send(master.target_system, master.target_component)

        last_progress, best, best_t = 0.0, 0, time.monotonic()
        while True:
            reason = self._param_block_reason()
            if reason:
                return reason
            with self._param_cond:
                self._param_cond.wait(0.3)
                done, total = len(self._param_index), self._param_count
                quiet   = time.monotonic() - self._param_rx_t
                missing = ([i for i in range(total) if i not in self._param_index][:20]
                           if quiet > 1.0 else [])
                if total and done >= total:
                    self._params_ok = True
                    return None
            now = time.monotonic()
            if done > best:
                best, best_t = done, now
            elif now - best_t > 12.0:
                return f"Pixhawk listeyi tamamlamadı ({done}/{total or '?'})"
            if now - last_progress > 0.7:
                last_progress = now
                self.send_ui({"type": "param_progress", "done": done, "total": total})
            if quiet > 1.0:
                master = self._get_master()
                if not master:
                    return "Pixhawk bağlantısı koptu"
                with self._tx_lock:
                    if not total:
                        master.mav.param_request_list_send(
                            master.target_system, master.target_component)
                    for i in missing:
                        master.mav.param_request_read_send(
                            master.target_system, master.target_component, b"", i)
                with self._param_cond:
                    self._param_rx_t = now

    def _send_params(self, refresh: bool):
        if not self._param_job.acquire(blocking=False):
            self.send_ui({"type": "param_error", "msg": "başka bir parametre işlemi sürüyor"})
            return
        try:
            if refresh or not self._params_ok:
                err = self._param_block_reason() or self._load_params()
                if err:
                    self.send_ui({"type": "param_error", "msg": err})
                    return
            with self._param_cond:
                text = "\n".join(f"{name}\t{param_text(v, pt)}\t{pt}"
                                 for name, (v, pt) in sorted(self._params.items()))
            data   = base64.b64encode(zlib.compress(text.encode("ascii"), 9)).decode("ascii")
            chunks = [data[i:i + PARAM_CHUNK_CHARS] for i in range(0, len(data), PARAM_CHUNK_CHARS)]
            snap   = f"{zlib.crc32(data.encode()):08x}"
            self._param_snap = (snap, chunks)
        finally:
            self._param_job.release()
        self._send_param_chunks(snap, range(len(chunks)))

    def _resend_param_chunks(self, snap, wanted):
        if not self._param_snap or self._param_snap[0] != snap:
            self.send_ui({"type": "param_error", "msg": "liste değişti, yeniden oku"})
            return
        self._send_param_chunks(snap, wanted)

    def _send_param_chunks(self, snap: str, indices):
        with self.state_lock:
            self._param_send_token += 1
            token = self._param_send_token
        chunks = self._param_snap[1]
        for i in indices:
            if token != self._param_send_token:
                return   # yeni istek geldi
            if isinstance(i, int) and 0 <= i < len(chunks):
                self.send_ui({"type": "param_chunk", "snap": snap, "i": i, "n": len(chunks),
                              "c": zlib.crc32(chunks[i].encode()), "d": chunks[i]})
                time.sleep(PARAM_CHUNK_GAP_S * (1.4 if self.codec.encrypted else 1.0))

    def _set_params(self, items: list, armed_ok: bool, msg_id: str):
        """Her değeri yazar, Pixhawk'ın geri bildirdiği değerle karşılaştırır."""
        def result(rows):
            self._send_result({"type": "param_result", "id": msg_id, "items": rows})

        err = self._param_block_reason()
        if not err and self._armed and not armed_ok:
            err = "araç ARM durumda"
        if not err and not (isinstance(items, list) and 0 < len(items) <= PARAM_BATCH_MAX):
            err = "geçersiz istek"
        if not err and not self._param_job.acquire(timeout=3.0):
            err = "başka bir parametre işlemi sürüyor"
        if err:
            return result([[it[0], False, None, err] for it in items if isinstance(it, list) and it])
        try:
            result([[name, *self._set_param(str(name), value)] for name, value in items])
        except Exception as e:
            result([[it[0], False, None, f"hata: {e}"] for it in items])
        finally:
            self._param_job.release()

    def _set_param(self, name: str, value) -> tuple:
        """(başarılı, Pixhawk'taki değer, açıklama)"""
        with self._param_cond:
            known = self._params.get(name)
        if known is None:
            return False, None, "Pixhawk'ta böyle bir parametre yok"
        value = float(value)
        if not math.isfinite(value):
            return False, None, "geçersiz sayı"
        target, echo = f32(value), None
        for _ in range(3):
            master = self._get_master()
            if not master:
                return False, None, "Pixhawk bağlantısı koptu"
            with self._param_cond:
                self._params.pop(name, None)
            with self._tx_lock:
                master.mav.param_set_send(master.target_system, master.target_component,
                                          name.encode("ascii"), target, known[1])
            with self._param_cond:
                if self._param_cond.wait_for(lambda: name in self._params, 0.8):
                    echo = self._params[name]
                    if f32(echo[0]) == target:
                        return True, param_text(*echo), ""
                else:
                    self._params[name] = known
        if echo is None:
            return False, None, "Pixhawk yanıt vermedi"
        return False, param_text(*echo), "Pixhawk bu değeri kabul etmedi"

    def _reboot_fc(self):
        if self._armed or not self._hb_fresh():
            self._cmd_result("fc_reboot", False,
                             "araç ARM durumda" if self._armed else "Pixhawk bağlı değil")
            return
        self._end_mission()
        self._ready_mission = None
        res = self._command(mavutil.mavlink.MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN, 1, tries=2)
        ok  = res == mavutil.mavlink.MAV_RESULT_ACCEPTED
        with self._param_cond:
            self._params_ok = False
        self._cmd_result("fc_reboot", ok, "yeniden başlıyor..." if ok else "reddedildi / yanıt yok")

    # =======================
    # Pixhawk RX -> UI telemetri
    # =======================
    def pix_rx_loop(self):
        last_att     = 0.0
        last_spd     = 0.0
        last_alt     = 0.0
        last_bat     = 0.0
        last_gps     = 0.0
        last_mode    = 0.0

        while not self._stop:
            with self.pix_lock:
                master = self.master
            if not master:
                time.sleep(0.2)
                continue

            try:
                msg = master.recv_match(blocking=True, timeout=1.0)
            except Exception:
                # close() garantili çağrılıyor, sonra None'a set et
                with self.pix_lock:
                    if self.master is master:
                        try:
                            master.close()
                        except Exception:
                            pass
                        self.master = None
                time.sleep(0.2)
                continue

            if not msg:
                continue

            mtype = msg.get_type()
            now   = time.time()

            # Upload aktifse MISSION mesajlarını queue'ya yönlendir, normal işleme yapma
            if self._upload_active and mtype in (
                "MISSION_REQUEST_INT", "MISSION_REQUEST", "MISSION_ACK"
            ):
                self._mission_q.put(msg)
                continue

            # ---------- HEARTBEAT (yalnızca otopilot; gimbal/GCS heartbeat'leri değil) ----------
            if mtype == "HEARTBEAT":
                if (msg.get_srcSystem() != master.target_system
                        or msg.autopilot == mavutil.mavlink.MAV_AUTOPILOT_INVALID):
                    continue
                mode_id = getattr(msg, "custom_mode", -1)
                armed   = bool(msg.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)

                with self.hb_cond:
                    regained       = not self.hb_ok and self.last_hb_t > 0
                    self.hb_ok     = True
                    self.last_hb_t = time.monotonic()
                    self._current_mode_id = mode_id
                    self._armed           = armed
                    self.hb_cond.notify_all()
                self._track_mission(mode_id, armed)
                if regained:
                    self._request_streams(master)   # Pixhawk yeniden başlamış olabilir
                    with self._param_cond:
                        self._params_ok = False

                if (now - last_mode) >= (1.0 / MODE_HZ):
                    self._send_if_changed(
                        "mode",
                        {
                            "type":    "mode",
                            "mode":    ARDUCOPTER_MODE_NAMES.get(mode_id, f"MODE_{mode_id}"),
                            "mode_id": mode_id,
                            "armed":   armed,
                        },
                        min_interval_s=1.0 / MODE_HZ,
                        refresh_s=1.0,
                    )
                    last_mode = now
                continue

            if mtype == "PARAM_VALUE":
                self._on_param_value(msg)
                continue

            if mtype == "COMMAND_ACK":
                if msg.result != mavutil.mavlink.MAV_RESULT_IN_PROGRESS:
                    with self._ack_cond:
                        self._acks[msg.command] = msg.result
                        self._ack_cond.notify_all()
                continue

            if mtype == "MISSION_CURRENT":
                with self.state_lock:
                    self._mission_seq = msg.seq
                continue

            # ARM neden reddedildi, failsafe vb. — uyarı ve üstü
            if mtype == "STATUSTEXT":
                if msg.text.startswith(("Arm: ", "PreArm: ")):
                    self._arm_reason = msg.text.split(": ", 1)[1]
                if msg.severity <= mavutil.mavlink.MAV_SEVERITY_WARNING:
                    self._send_if_changed(
                        "statustext", {"type": "status", "msg": f"PIX: {msg.text}"},
                        refresh_s=2.0)
                continue

            # Ortalama için ham veriler (arayüze giden seyrek kopyalardan bağımsız)
            if mtype == "ATTITUDE":
                self._att = (msg.pitch, msg.roll, msg.yaw)
            elif mtype == "GLOBAL_POSITION_INT":
                self._alt = msg.relative_alt / 1000.0
                self._pos = (msg.lat / 1e7, msg.lon / 1e7)
                self._ground_speed = math.hypot(msg.vx, msg.vy) / 100.0

            if mtype == "RELAY_STATUS":
                bit = 1 << MAGNET_RELAY
                self._magnet_on = bool(msg.on & bit) if msg.present & bit else None
                self._send_if_changed("magnet", {"type": "magnet", "on": self._magnet_on}, refresh_s=2.0)
                continue

            # ---------- BATTERY ----------
            if mtype == "SYS_STATUS" and (now - last_bat) >= (1.0 / BAT_HZ):
                voltage_v = round(getattr(msg, "voltage_battery", 0) / 1000.0, 2)
                current_a = round(getattr(msg, "current_battery", 0) / 100.0,  2)
                rem       = int(getattr(msg, "battery_remaining", -1))
                self._send_if_changed(
                    "battery",
                    {
                        "type":      "battery",
                        "rem":       rem,
                        "current_a": current_a,
                        "voltage_v": voltage_v,
                    },
                    min_interval_s=1.0 / BAT_HZ,
                )
                last_bat = now
                continue

            # ---------- VFR_HUD — hız ----------
            if mtype == "VFR_HUD" and (now - last_spd) >= (1.0 / ALT_HZ):
                spd = round(getattr(msg, "groundspeed", 0.0), 2)
                self._send_if_changed(
                    "speed",
                    {"type": "speed", "mps": spd},
                    min_interval_s=1.0 / ALT_HZ,
                )
                last_spd = now
                continue

            # ---------- GLOBAL_POSITION_INT — irtifa + konum ----------
            if mtype == "GLOBAL_POSITION_INT" and (now - last_alt) >= (1.0 / ALT_HZ):
                rel_m = round(getattr(msg, "relative_alt", 0) / 1000.0, 2)
                lat   = round(getattr(msg, "lat", 0) / 1e7, 7)
                lon   = round(getattr(msg, "lon", 0) / 1e7, 7)
                self._send_if_changed(
                    "alt",
                    {"type": "alt", "rel_m": rel_m},
                    min_interval_s=1.0 / ALT_HZ,
                )
                self._send_if_changed(
                    "pos",
                    {"type": "pos", "lat": lat, "lon": lon, "rel_m": rel_m},
                    min_interval_s=1.0 / GPS_HZ,
                )
                last_alt = now
                continue

            if mtype == "ATTITUDE" and (now - last_att) >= (1.0 / ATT_HZ):
                pitch = round(getattr(msg, "pitch", 0.0) * 57.2958, 1)
                roll = round(getattr(msg, "roll", 0.0) * 57.2958, 1)
                yaw = round(getattr(msg, "yaw", 0.0) * 57.2958, 1)

                # -180..+180 → 0..360 (heading gibi göstermek için)
                if yaw < 0:
                    yaw += 360.0

                self._send_if_changed(
                    "att",
                    {"type": "att", "pitch": pitch, "roll": roll, "yaw": yaw},
                    min_interval_s=1.0 / ATT_HZ,
                )
                last_att = now
                continue

            # ---------- GPS ----------
            if mtype == "GPS_RAW_INT" and (now - last_gps) >= (1.0 / GPS_HZ):
                fix_type = int(getattr(msg, "fix_type", 0))
                sats     = int(getattr(msg, "satellites_visible", 0))
                self._send_if_changed(
                    "gps",
                    {
                        "type":     "gps",
                        "fix":      fix_type >= 3,
                        "fix_type": fix_type,
                        "sats":     sats,
                    },
                    min_interval_s=1.0 / GPS_HZ,
                )
                last_gps = now
                continue


if __name__ == "__main__":
    RPiBridge().start()

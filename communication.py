"""
communication.py
~~~~~~~~~~~~~~~~
SiK telemetri radyosu üzerinden JSON haberleşmesini yönetir.
  - Otomatik yeniden bağlanma (reconnect_loop)
  - Ping (ping_loop)
  - Telemetri sağlığı izleme (ui_link_indicator_loop)
  - Gelen mesajlar on_message / on_link_status callback'leriyle iletilir
  - Komutlar send_reliable() ile gider: RPi "cmd_ack" dönene kadar tekrarlanır,
    onay gelmezse on_delivery(..., ok=False) ile UI'a bildirilir

Callback'ler arka plan thread'lerinden çağrılır; UI'a doğrudan dokunmamalıdır.
"""

import json
import threading
import time
import uuid
import zlib

import serial

import config
from config import DEBUG_SIK_RX, DEBUG_JSON_FAIL
from link_crypto import LineCodec


def message_crc(msg: dict) -> int:
    """
    "crc" alanı hariç mesajın CRC32'si. Radyo paket kaybında satır ortasından
    bayt eksilip yine de geçerli JSON kalabilir; bunu yakalar.
    rp5_codes/bridge.py içindeki kopyasıyla aynı kalmalı.
    """
    body = {k: v for k, v in msg.items() if k != "crc"}
    return zlib.crc32(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8"))


class SiKLink:
    def __init__(self, on_message, on_link_status, on_delivery):
        """
        on_message(msg: dict)      — RPi'den gelen her mesaj
        on_link_status(s: str)     — "PORT" (açılamadı) | "BEKLENİYOR" | "BAĞLI" | "ZAYIF" | "KOPUK"
                                     | "ŞİFRE" (anahtar uymuyor)
        on_delivery(msg, ok: bool) — send_reliable sonucu (RPi aldı / alamadı)
        """
        self._on_message     = on_message
        self._on_link_status = on_link_status
        self._on_delivery    = on_delivery

        self.codec      = LineCodec()
        self._bad_lines = 0      # son çözülen satırdan beri çözülemeyenler
        self._sik: serial.Serial | None = None
        self._open_error: str | None = None
        self._lock = threading.Lock()

        # Kanal başına onay bekleyen tek mesaj. Aynı kanalda yeni mesaj eskisinin yerine
        # geçer: RTL'ye basıldıysa bekleyen "görev başlat" artık gönderilmemeli.
        # Parametre trafiği ayrı kanaldadır, uçuş komutunun yerine geçemez.
        self._pending: dict[str, dict] = {}
        self._pending_cond = threading.Condition()

        self.last_rx_time    = 0.0
        self.rx_count        = 0
        self._last_ui_status = "BEKLENİYOR"

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def start(self):
        self._try_open()
        threading.Thread(target=self._rx_loop,             daemon=True).start()
        threading.Thread(target=self._ping_loop,           daemon=True).start()
        threading.Thread(target=self._reconnect_loop,      daemon=True).start()
        threading.Thread(target=self._link_indicator_loop, daemon=True).start()
        threading.Thread(target=self._reliable_loop,       daemon=True).start()

    @property
    def is_open(self) -> bool:
        with self._lock:
            return self._sik is not None and self._sik.is_open

    def reopen(self):
        """Port ayarı veya anahtar değişince: kapat; _reconnect_loop yeni ayarla açar."""
        self.codec, self._bad_lines = LineCodec(), 0
        with self._lock:
            if self._sik:
                self._close_sik_locked()

    def send(self, obj: dict) -> bool:
        """Tek seferlik, onaysız gönderim. Porta yazılamadıysa False döner."""
        data = self.codec.encode(obj)
        with self._lock:
            if not self._sik or not self._sik.is_open:
                return False
            try:
                self._sik.write(data)
                return True
            except Exception:
                self._close_sik_locked()
                return False

    def send_reliable(self, obj: dict, interval_s: float = 0.6, timeout_s: float = 5.0,
                      channel: str = "flight") -> str:
        """
        RPi onaylayana kadar tekrar gönderir; mesajın id'sini döner.
        Süre dolunca vazgeçer: çok geç ulaşan bir komut, hiç ulaşmayandan tehlikelidir.
        """
        msg = dict(obj, id=uuid.uuid4().hex[:12])
        msg["crc"] = message_crc(msg)
        now = time.monotonic()
        with self._pending_cond:
            self._pending[channel] = {
                "msg": msg, "interval": interval_s,
                "next": now, "deadline": now + timeout_s,
            }
            self._pending_cond.notify_all()
        return msg["id"]

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------
    def _reliable_loop(self):
        while True:
            expired = None
            to_send = None
            with self._pending_cond:
                if not self._pending:
                    self._pending_cond.wait()
                    continue
                now = time.monotonic()
                # Sırası gelenler arasında uçuş kanalı önce
                channel, p = min(self._pending.items(),
                                 key=lambda kv: (kv[1]["next"] > now, kv[0] != "flight",
                                                 kv[1]["next"]))
                if now >= p["deadline"]:
                    del self._pending[channel]
                    expired = p["msg"]
                elif now >= p["next"]:
                    p["next"] = min(now + p["interval"], p["deadline"])
                    to_send = p["msg"]
                else:
                    self._pending_cond.wait(p["next"] - now)
                    continue
            if expired is not None:
                self._on_delivery(expired, False)
            elif to_send is not None:
                self.send(to_send)

    def _handle_ack(self, msg_id):
        with self._pending_cond:
            channel = next((c for c, p in self._pending.items() if p["msg"]["id"] == msg_id), None)
            if channel is None:
                return
            p = self._pending.pop(channel)
        self._on_delivery(p["msg"], True)

    def _try_open(self):
        try:
            port, baud = config.SIK_PORT, config.SIK_BAUD
            new_sik = serial.Serial(port, baud, timeout=0.1, write_timeout=2.0)
            with self._lock:
                self._sik = new_sik
            self._last_ui_status = None   # durum etiketi yeniden yazılsın
            self._open_error = None
            print(f"[SiK] {port}@{baud} açıldı")
        except Exception as e:
            if str(e) != self._open_error:   # her denemede aynı satırı yazma
                self._open_error = str(e)
                print(f"[SiK] {port} açılamadı, radyo takılınca kendiliğinden bağlanır: {e}")

    def _close_sik_locked(self):
        """Lock zaten alınmışken portu kapat."""
        try:
            self._sik.close()
        except Exception:
            pass
        self._sik = None

    def _rx_loop(self):
        buf = b""
        while True:
            with self._lock:
                sik = self._sik
            if not sik:
                time.sleep(0.2)
                continue
            try:
                chunk = sik.read(256)
                if chunk:
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        line = line.strip()
                        if not line:
                            continue
                        if DEBUG_SIK_RX:
                            print(f"[SiK RX] {line[:120]}")
                        try:
                            msg = self.codec.decode(line)
                            if not isinstance(msg, dict) or not isinstance(msg.get("type"), str):
                                continue   # radyo kaybında birleşmiş satır
                            self._bad_lines   = 0
                            self.last_rx_time = time.time()
                            self.rx_count += 1
                            if msg.get("type") == "cmd_ack":
                                self._handle_ack(msg.get("id"))
                            else:
                                self._on_message(msg)
                        except Exception as e:
                            self._bad_lines += 1
                            if DEBUG_JSON_FAIL:
                                print(f"[SiK] satır okunamadı: {e} | {line[:60]}")
            except Exception:
                with self._lock:
                    if self._sik is sik:
                        self._close_sik_locked()
                time.sleep(0.2)

    def _ping_loop(self):
        while True:
            self.send({"type": "ping", "t": time.time()})
            time.sleep(0.5)

    def _reconnect_loop(self):
        while True:
            with self._lock:
                is_none = self._sik is None
            if is_none:
                self._try_open()
            time.sleep(2.0)

    def _link_indicator_loop(self):
        """pc_link gelmese bile telemetri akışından bağlantı durumu çıkar."""
        while True:
            now = time.time()
            if not self.is_open:
                status = "PORT"
            elif self._bad_lines >= 10:
                status = "ŞİFRE"
            elif self.last_rx_time == 0.0:
                status = "BEKLENİYOR"
            else:
                diff = now - self.last_rx_time
                if diff < 15:
                    status = "BAĞLI"
                elif diff <= 30:
                    status = "ZAYIF"
                else:
                    status = "KOPUK"

            if status != self._last_ui_status:
                self._last_ui_status = status
                self._on_link_status(status)

            time.sleep(0.5)

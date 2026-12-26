"""
params.py
~~~~~~~~~
Pixhawk parametreleri: değerler, bekleyen değişiklikler, resmi açıklamalar ve
RPi üzerinden okuma/yazma akışı. Tkinter bağımlılığı yoktur; her şey UI
thread'inden çağrılır.
"""

import base64
import gzip
import json
import math
import re
import struct
import time
import zlib
from datetime import datetime
from pathlib import Path

BASE_DIR   = Path(__file__).resolve().parent
META_FILE  = BASE_DIR / "param_meta.json.gz"
BACKUP_DIR = BASE_DIR / "yedekler"

REAL_TYPES = (9, 10)   # MAV_PARAM_TYPE_REAL32 / REAL64
INT_LIMITS = {1: (0, 255), 2: (-128, 127), 3: (0, 65535), 4: (-32768, 32767),
              5: (0, 2**32 - 1), 6: (-2**31, 2**31 - 1)}

# Yanlış değerde RPi–Pixhawk bağlantısını koparabilecekler
LINK_RISK = re.compile(r"^(SERIAL\d+_(BAUD|PROTOCOL|OPTIONS)|BRD_SER\d+_RTSCTS|"
                       r"SYSID_THISMAV|MAV_SYSID)$")


def same_f32(a: float, b: float) -> bool:
    return struct.pack("<f", a) == struct.pack("<f", b)


class ParamStore:
    def __init__(self):
        self._meta  = None
        self.clear()

    def clear(self):
        self.values: dict[str, float] = {}
        self.texts:  dict[str, str]   = {}   # Pixhawk'taki değerin kısa yazımı
        self.types:  dict[str, int]   = {}
        self.staged: dict[str, float] = {}   # yazılmayı bekleyen değişiklikler
        self.errors: dict[str, str]   = {}   # son yazmada reddedilenler
        self.reboot_needed: set[str]  = set()
        self.read_at: datetime | None = None

    # ---------------- açıklamalar
    def meta(self, name: str) -> dict:
        if self._meta is None:
            try:
                self._meta = json.loads(gzip.decompress(META_FILE.read_bytes()))
            except (OSError, ValueError) as e:
                print(f"[params] açıklamalar okunamadı: {e!r}")
                self._meta = {}
        return self._meta.get(name, {})

    # ---------------- değerler
    def load_snapshot(self, text: str):
        staged = self.staged
        self.clear()
        for line in text.splitlines():
            name, value, ptype = line.split("\t")
            self.values[name], self.texts[name] = float(value), value
            self.types[name] = int(ptype)
        self.read_at = datetime.now()
        for name, value in staged.items():   # yeniden okuma, yazılmamış değişiklikleri silmesin
            if name in self.values:
                self.stage(name, value)

    def current(self, name: str) -> float:
        return self.staged.get(name, self.values[name])

    def text(self, name: str) -> str:
        return self.fmt(self.staged[name]) if name in self.staged else self.texts[name]

    @staticmethod
    def fmt(value: float) -> str:
        return f"{value:.10g}"

    def parse(self, name: str, text: str) -> float:
        """Geçersizse ValueError. Ondalık virgül kabul edilir."""
        try:
            value = float(text.strip().replace(",", "."))
        except ValueError:
            raise ValueError("Sayı gir") from None
        if not math.isfinite(value):
            raise ValueError("Sayı gir")
        limits = INT_LIMITS.get(self.types.get(name))
        if limits:
            if value != int(value):
                raise ValueError("Tam sayı olmalı")
            if not limits[0] <= value <= limits[1]:
                raise ValueError(f"{limits[0]} ile {limits[1]} arasında olmalı")
        return value

    def stage(self, name: str, value: float):
        self.errors.pop(name, None)
        if same_f32(value, self.values[name]):
            self.staged.pop(name, None)
        else:
            self.staged[name] = value

    def revert(self, name: str | None = None):
        for n in ([name] if name else list(self.staged)):
            self.staged.pop(n, None)
            self.errors.pop(n, None)

    def warnings(self, name: str, value: float) -> list[str]:
        m, out = self.meta(name), []
        if "r" in m and not m["r"][0] <= value <= m["r"][1]:
            out.append(f"önerilen aralık {m['r'][0]:g} – {m['r'][1]:g} dışında")
        if LINK_RISK.match(name):
            out.append("yanlış değer RPi–Pixhawk bağlantısını koparabilir")
        return out

    def apply_written(self, name: str, text: str):
        self.values[name], self.texts[name] = float(text), text
        self.staged.pop(name, None)
        self.errors.pop(name, None)
        if self.meta(name).get("rb"):
            self.reboot_needed.add(name)

    # ---------------- dosya (Mission Planner .param biçimi: AD,DEĞER)
    def save_file(self, path: Path):
        lines = [f"#YTU GCS {datetime.now():%Y-%m-%d %H:%M:%S}"]
        lines += [f"{n},{self.texts[n]}" for n in sorted(self.texts)]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def backup(self) -> Path:
        BACKUP_DIR.mkdir(exist_ok=True)
        path = BACKUP_DIR / f"pixhawk_{datetime.now():%Y%m%d_%H%M%S}.param"
        self.save_file(path)
        return path

    def stage_file(self, path: Path) -> tuple[int, list[str]]:
        """Dosyadaki farklı değerleri bekleyenlere ekler: (değişen, atlanan satırlar)."""
        changed, skipped = 0, []
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.split("#")[0].strip()
            if not line:
                continue
            parts = re.split(r"[,\s]+", line)
            name  = parts[0]
            try:
                value = self.parse(name, parts[1])
                if name not in self.values or self.meta(name).get("ro"):
                    raise ValueError
            except (IndexError, ValueError):
                skipped.append(name)
                continue
            self.stage(name, value)
            changed += name in self.staged
        return changed, skipped


class ParamClient:
    """
    RPi ile parametre konuşması. on_change(olay): "state" | "loaded" | "written".
    status/busy/progress alanlarını arayüz gösterir.
    """
    BATCH       = 8      # bridge'deki PARAM_BATCH_MAX ile uyumlu
    QUIET_S     = 1.5    # bu kadar sessizlikte eksik parçaları iste
    READ_LIMIT  = 25.0   # bu kadar süre hiç ilerleme yoksa vazgeç
    WRITE_LIMIT = 30.0

    def __init__(self, store: ParamStore, send, on_change):
        """send(obj) → id: uçuş kanalından bağımsız onaylı gönderim."""
        self.store, self._send, self._on_change = store, send, on_change
        self.busy: str | None = None      # None | "read" | "write"
        self.progress: float | None = None
        self.status, self.ok = "Parametreler henüz okunmadı", True
        self._last_rx = self._last_need = 0.0
        self._snap, self._chunks, self._n = None, {}, 0
        self._queue: list[str] = []
        self._batch_id, self._armed_ok = None, False
        self._total = self._failed = 0

    def _set(self, status: str, ok: bool = True, busy: str | None = None,
             progress: float | None = None, event: str = "state"):
        self.status, self.ok, self.busy, self.progress = status, ok, busy, progress
        self._on_change(event)

    # ---------------- okuma
    def read(self, refresh: bool = True):
        if self.busy:
            return
        self._snap, self._chunks, self._n = None, {}, 0
        self._last_rx = time.monotonic()
        self._send({"type": "param_get", "refresh": refresh})
        self._set("Pixhawk'tan okunuyor...", busy="read", progress=0.0)

    def _assemble(self):
        data = "".join(self._chunks[i] for i in range(self._n))
        try:
            self.store.load_snapshot(zlib.decompress(base64.b64decode(data)).decode("ascii"))
        except (ValueError, zlib.error) as e:
            return self._set(f"Liste çözülemedi: {e}", ok=False)
        self._set(f"{len(self.store.values)} parametre okundu", event="loaded")

    # ---------------- yazma
    def write(self, names: list[str], armed_ok: bool):
        if self.busy or not names:
            return
        try:
            backup = self.store.backup()
        except OSError as e:
            return self._set(f"Yedek alınamadı, yazılmadı: {e.strerror}", ok=False)
        print(f"[params] yedek: {backup}")
        self._queue, self._armed_ok = list(names), armed_ok
        self._total, self._failed   = len(names), 0
        self._next_batch()

    def _next_batch(self):
        if not self._queue:
            done = self._total - self._failed
            if self._failed:
                return self._set(f"{done} yazıldı, {self._failed} yazılamadı", ok=False,
                                 event="written")
            return self._set(f"{done} parametre yazıldı ve doğrulandı", event="written")
        batch = self._queue[:self.BATCH]
        self._last_rx  = time.monotonic()
        self._batch_id = self._send({
            "type": "param_set", "armed_ok": self._armed_ok,
            "items": [[n, self.store.staged[n]] for n in batch],
        })
        self._set(f"Yazılıyor: {self._total - len(self._queue)}/{self._total}", busy="write",
                  progress=(self._total - len(self._queue)) / self._total)

    def _abort_write(self, reason: str):
        self._batch_id, self._queue = None, []
        self._set(f"Yazma durdu: {reason}. Emin olmak için yeniden oku.", ok=False, event="written")

    # ---------------- gelenler
    def handle(self, msg: dict) -> bool:
        """Parametre mesajıysa işler ve True döner."""
        t = msg.get("type", "")
        if not t.startswith("param_"):
            return False
        if t == "param_result":
            if self.busy == "write" and msg.get("id") == self._batch_id:
                self._batch_id = None
                rows = {r[0]: r[1:] for r in msg.get("items", [])}
                for name in self._queue[:self.BATCH]:
                    ok, text, why = rows.get(name, (False, None, "yanıt yok"))
                    if ok:
                        self.store.apply_written(name, text)
                    else:
                        self._failed += 1
                        self.store.errors[name] = why
                self._queue = self._queue[self.BATCH:]
                self._next_batch()
        elif self.busy == "read":
            self._last_rx = time.monotonic()
            if t == "param_error":
                self._set(f"Okunamadı: {msg.get('msg', '')}", ok=False)
            elif t == "param_progress":
                done, total = msg.get("done", 0), msg.get("total", 0)
                self._set(f"RPi, Pixhawk'tan okuyor: {done}/{total or '?'}", busy="read",
                          progress=0.5 * done / total if total else 0.0)
            elif t == "param_chunk" and zlib.crc32(msg["d"].encode()) == msg.get("c"):
                if msg["snap"] != self._snap:
                    self._snap, self._chunks, self._n = msg["snap"], {}, msg["n"]
                self._chunks[msg["i"]] = msg["d"]
                if len(self._chunks) == self._n:
                    self._assemble()
                else:
                    self._set("Radyodan aktarılıyor...", busy="read",
                              progress=0.5 + 0.5 * len(self._chunks) / self._n)
        return True

    def handle_delivery(self, msg: dict, ok: bool):
        if ok:
            self._last_rx = time.monotonic()
        elif msg["type"] == "param_get" and self.busy == "read" and not self._chunks:
            self._set("RPi yanıt vermiyor — radyo bağlantısını kontrol et", ok=False)
        elif msg["type"] == "param_set" and msg["id"] == self._batch_id:
            self._abort_write("RPi'ye ulaşılamadı")

    def tick(self):
        now = time.monotonic()
        if self.busy == "write" and self._batch_id and now - self._last_rx > self.WRITE_LIMIT:
            self._abort_write("sonuç gelmedi")
        elif self.busy == "read":
            quiet = now - self._last_rx
            if quiet > self.READ_LIMIT:
                self._set("Okuma tamamlanamadı, tekrar dene", ok=False)
            elif self._snap and quiet > self.QUIET_S and now - self._last_need > 2.5:
                self._last_need = now
                missing = [i for i in range(self._n) if i not in self._chunks]
                self._send({"type": "param_need", "snap": self._snap, "i": missing[:40]})

"""
link_crypto.py
~~~~~~~~~~~~~~
Yer istasyonu ile RPi arasındaki telemetri satırlarının şifrelenmesi (AES-256-GCM).

Anahtar, bu dosyanın yanındaki link.key dosyasıdır; yer istasyonunda ve RPi'de AYNI dosya
bulunmalıdır. Dosya yoksa satırlar şifresiz gider. Anahtarı kimseyle paylaşma, git'e ekleme.

    python link_crypto.py      → yeni link.key üretir

Bu dosyanın iki kopyası vardır (ana klasör ve rp5_codes); ikisi aynı kalmalı.
"""

import base64
import json
import os
import sys
from pathlib import Path

KEY_FILE = Path(__file__).resolve().parent / "link.key"


class LineCodec:
    """Mesaj ↔ satır. Anahtar varsa şifreli, yoksa düz JSON."""

    def __init__(self):
        self._aes = None
        if KEY_FILE.is_file():
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            key = bytes.fromhex(KEY_FILE.read_text(encoding="ascii").strip())
            if len(key) != 32:
                raise ValueError(f"{KEY_FILE.name} bozuk: 64 haneli olmalı")
            self._aes = AESGCM(key)

    @property
    def encrypted(self) -> bool:
        return self._aes is not None

    def encode(self, obj: dict) -> bytes:
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if self._aes:
            nonce = os.urandom(12)
            data  = base64.b64encode(nonce + self._aes.encrypt(nonce, data, None))
        return data + b"\n"

    def decode(self, line: bytes):
        """Bozuk, yanlış anahtarlı veya (anahtar varken) şifresiz satırda ValueError."""
        if self._aes:
            from cryptography.exceptions import InvalidTag
            raw = base64.b64decode(line, validate=True)
            try:
                line = self._aes.decrypt(raw[:12], raw[12:], None)
            except InvalidTag:
                raise ValueError("şifre çözülemedi") from None
        return json.loads(line.decode("utf-8", errors="ignore"))


def create_key():
    KEY_FILE.write_text(os.urandom(32).hex() + "\n", encoding="ascii")
    try:
        KEY_FILE.chmod(0o600)
    except OSError:
        pass


if __name__ == "__main__":
    if KEY_FILE.exists():
        sys.exit(f"{KEY_FILE} zaten var. Yenisini istiyorsan önce onu sil.")
    create_key()
    print(f"{KEY_FILE} oluşturuldu. Aynı dosyayı RPi'de rp5_codes klasörüne kopyala.")

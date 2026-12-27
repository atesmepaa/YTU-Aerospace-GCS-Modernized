"""
targets.py
~~~~~~~~~~
Yükün bırakılabileceği hedefler. Yerdeki hedefin boyutu değişirse YALNIZCA side_m değiştirilir;
algılamadaki boyut denetimi ve bırakma irtifası buradan hesaplanır.
"""

import math

# side_m: kenar uzunluğu (metre)
TARGETS = {
    "kare":  {"name": "MAVI KARE",     "color": "blue", "corners": 4, "side_m": 4.0},
    "ucgen": {"name": "KIRMIZI UCGEN", "color": "red",  "corners": 3, "side_m": 1.0},
}

MIN_DROP_ALT_M = 4.0


def area_m2(cls: str) -> float:
    a = TARGETS[cls]["side_m"]
    return a * a if TARGETS[cls]["corners"] == 4 else math.sqrt(3) / 4 * a * a


def drop_alt_m(cls: str) -> float:
    """Yükün bırakılacağı irtifa: alçak ama hedefin tamamı, hangi açıyla dursa da kadrajda."""
    t = TARGETS[cls]
    widest = t["side_m"] * (math.sqrt(2) if t["corners"] == 4 else 1.0)
    return max(MIN_DROP_ALT_M, 1.5 * widest)

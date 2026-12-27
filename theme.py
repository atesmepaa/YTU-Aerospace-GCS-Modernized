"""
theme.py
~~~~~~~~
Renkler, yazı tipleri, ikonlar ve Qt stil sayfası — görünümü değiştirmek için tek yer.

Palet yapay ufuktan gelir: petrol mavisi gösterge paneli, gökyüzü mavisi (bilgi, iz),
turuncu (yalnızca eylem ve seçim), sıcak beyaz yazı. Yeşil/sarı/kırmızı yalnızca durumdur.

Sayılar ve parametre adları B612 ile yazılır (kokpit ekranları için tasarlanmış yazı tipi).
B612'de ğ, ş, ı yok; bu yüzden Türkçe metinler Barlow Semi Condensed ile yazılır.
"""

import traceback
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QPushButton

ASSETS = Path(__file__).resolve().parent / "assets"

BG      = "#0f1c26"   # pencere zemini, boşluklar
PANEL   = "#162836"   # üst şerit, yan panel, başlıklar
RAISED  = "#20384a"   # düğmeler, giriş kutuları
RAISED_HI = "#2a485e"
LINE    = "#2b465a"
GLASS   = "#09131a"   # ekran camı: kamera, olay listesi, tablo

TEXT    = "#f6f1e7"
MUTED   = "#a3b7c4"
ACCENT  = "#ff7a1f"
ACCENT_HI = "#ff9446"
ON_ACCENT = "#1d0d00"
SKY     = "#5db8f0"
OK      = "#4cd787"
WARN    = "#ffc93c"
ERROR   = "#ff6b6b"
DANGER  = "#c81e34"
DANGER_HI = "#e2354b"

UI_FAMILY  = "Barlow Semi Condensed"
NUM_FAMILY = "B612"


def load_fonts():
    for path in sorted((ASSETS / "fonts").glob("*.ttf")):
        if QFontDatabase.addApplicationFont(str(path)) < 0:
            print(f"[theme] yazı tipi yüklenemedi: {path.name}")


def ui(px: int = 15, weight: int = 500) -> QFont:
    f = QFont(UI_FAMILY)
    f.setPixelSize(px)
    f.setWeight(QFont.Weight(weight))
    return f


def num(px: int = 14, bold: bool = False) -> QFont:
    f = QFont(NUM_FAMILY)
    f.setPixelSize(px)
    f.setBold(bold)
    return f


@lru_cache(maxsize=256)
def icon_pixmap(name: str, color: str = TEXT, size: int = 18, ratio: float = 2.0) -> QPixmap:
    svg = (ASSETS / "icons" / f"{name}.svg").read_text(encoding="utf-8")
    renderer = QSvgRenderer(QByteArray(svg.replace("currentColor", color).encode("utf-8")))
    pm = QPixmap(round(size * ratio), round(size * ratio))
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    renderer.render(p, QRectF(pm.rect()))
    p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


def icon(name: str, color: str = TEXT, size: int = 18) -> QIcon:
    result = QIcon(icon_pixmap(name, color, size))
    result.addPixmap(icon_pixmap(name, "#5d7484", size), QIcon.Mode.Disabled)
    for mode in (QIcon.Mode.Normal, QIcon.Mode.Active):   # seçili düğmenin zemini turuncudur
        result.addPixmap(icon_pixmap(name, ON_ACCENT, size), mode, QIcon.State.On)
    return result


def button(text: str = "", on_click=None, kind: str = "normal", icon_name: str | None = None,
           height: int = 36, tip: str = "") -> QPushButton:
    """kind: normal | primary | hold | danger | mission | ghost"""
    b = QPushButton(text)
    b.setProperty("kind", kind)
    b.setFixedHeight(height)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon_name:
        b.setIcon(icon(icon_name, ON_ACCENT if kind == "primary" else TEXT))
    if tip:
        b.setToolTip(tip)
        if not text:
            b.setAccessibleName(tip)
            b.setFixedWidth(height)
    if on_click:
        b.clicked.connect(lambda _checked=False: on_click())
    return b


def set_prop(widget, name: str, value):
    """Stil sayfasının baktığı özelliği değiştirir ve görünümü tazeler."""
    if widget.property(name) != value:
        widget.setProperty(name, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def rgba(color: str, alpha: float) -> QColor:
    c = QColor(color)
    c.setAlphaF(alpha)
    return c


def stylesheet() -> str:
    chevron = (ASSETS / "icons" / "qss-chevron.svg").as_posix()
    check   = (ASSETS / "icons" / "qss-check.svg").as_posix()
    return f"""
    * {{ font-family: "{UI_FAMILY}"; font-size: 15px; font-weight: 500; color: {TEXT}; }}
    QMainWindow, QDialog {{ background: {BG}; }}
    QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid {LINE}; padding: 4px 6px; }}
    QLabel {{ background: transparent; }}
    QLabel[role="muted"] {{ color: {MUTED}; font-size: 14px; }}
    QLabel[role="heading"] {{ font-size: 18px; font-weight: 700; }}
    QLabel[role="code"] {{ font-family: "{NUM_FAMILY}"; font-size: 11px; color: {MUTED}; }}
    QFrame[surface="panel"] {{ background: {PANEL}; }}
    QFrame[surface="glass"] {{ background: {GLASS}; }}
    QFrame[surface="bg"] {{ background: {BG}; }}

    QPushButton {{ background: {RAISED}; border: 1px solid transparent; border-radius: 5px;
                   padding: 0 12px; font-weight: 600; }}
    QPushButton:hover {{ background: {RAISED_HI}; }}
    QPushButton:pressed {{ background: {LINE}; }}
    QPushButton:focus {{ border-color: {SKY}; }}
    QPushButton:disabled {{ background: {PANEL}; color: #6d8494; border-color: {LINE}; }}
    QPushButton[kind="primary"] {{ background: {ACCENT}; color: {ON_ACCENT}; font-weight: 700; }}
    QPushButton[kind="primary"]:hover {{ background: {ACCENT_HI}; }}
    QPushButton[kind="primary"]:disabled {{ background: {PANEL}; color: #6d8494; }}
    QPushButton[kind="hold"] {{ background: #1f6b46; font-size: 18px; font-weight: 700; }}
    QPushButton[kind="hold"]:hover {{ background: #278557; }}
    QPushButton[kind="danger"] {{ background: {DANGER}; color: white; font-weight: 700; }}
    QPushButton[kind="danger"]:hover {{ background: {DANGER_HI}; }}
    QPushButton[kind="danger"]:disabled {{ background: {PANEL}; color: #6d8494; }}
    QPushButton[kind="mission"] {{ background: transparent; border: 2px solid {ACCENT};
                                   font-size: 16px; font-weight: 700; }}
    QPushButton[kind="mission"]:hover {{ background: #4a2a14; }}
    QPushButton[kind="mission"]:focus {{ border-color: {TEXT}; }}
    QPushButton[kind="ghost"] {{ background: transparent; color: {MUTED}; padding: 0 8px; }}
    QPushButton[kind="ghost"]:hover {{ background: {RAISED}; color: {TEXT}; }}
    QPushButton[tool="true"] {{ padding: 0; }}
    QPushButton:checked {{ background: {ACCENT}; color: {ON_ACCENT}; }}
    QPushButton[kind="nav"] {{ background: transparent; color: {MUTED}; text-align: left;
                               padding: 0 14px; font-size: 16px; }}
    QPushButton[kind="nav"]:hover {{ background: {PANEL}; color: {TEXT}; }}
    QPushButton[kind="nav"]:checked {{ background: {RAISED}; color: {TEXT}; }}

    QLineEdit, QComboBox {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 4px;
        padding: 0 8px; min-height: 30px; selection-background-color: {ACCENT};
        selection-color: {ON_ACCENT}; }}
    QLineEdit[num="true"] {{ font-family: "{NUM_FAMILY}"; font-size: 13px; }}
    QLineEdit:focus, QComboBox:focus {{ border-color: {SKY}; }}
    QLineEdit:disabled {{ background: transparent; color: #6d8494; }}
    QLineEdit[state="changed"], QComboBox[state="changed"] {{ border: 1px solid {ACCENT}; background: #3a2c22; }}
    QLineEdit[state="warn"], QComboBox[state="warn"] {{ border: 1px solid {WARN}; background: #37331f; }}
    QLineEdit[state="error"], QComboBox[state="error"] {{ border: 1px solid {ERROR}; background: #3d2529; }}
    QComboBox::drop-down {{ border: none; width: 24px; }}
    QComboBox::down-arrow {{ image: url("{chevron}"); width: 14px; height: 14px; }}
    QComboBox QAbstractItemView {{ background: {RAISED}; border: 1px solid {LINE}; outline: none;
        selection-background-color: {RAISED_HI}; selection-color: {TEXT}; }}

    QCheckBox {{ spacing: 8px; background: transparent; }}
    QCheckBox::indicator {{ width: 17px; height: 17px; border: 2px solid {MUTED}; border-radius: 4px; }}
    QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT};
        image: url("{check}"); }}
    QCheckBox::indicator:focus {{ border-color: {SKY}; }}

    QScrollArea, QScrollArea > QWidget > QWidget {{ background: {PANEL}; border: none; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
    QScrollBar::handle:vertical {{ background: {LINE}; border-radius: 4px; min-height: 32px; margin: 1px; }}
    QScrollBar::handle:vertical:hover {{ background: {MUTED}; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; }}
    QScrollBar::handle:horizontal {{ background: {LINE}; border-radius: 4px; min-width: 32px; margin: 1px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

    QTableView {{ background: {GLASS}; border: none; gridline-color: transparent; outline: none;
        selection-background-color: #4a2f1c; selection-color: {TEXT}; }}
    QTableView::item {{ padding: 0 8px; border: none; }}
    QHeaderView {{ background: {PANEL}; }}
    QHeaderView::section {{ background: {PANEL}; color: {MUTED}; border: none; padding: 6px 8px;
        font-size: 14px; }}
    QTextBrowser, QTextEdit {{ background: transparent; border: none; color: {MUTED}; }}

    QSplitter::handle {{ background: {BG}; }}
    QSplitter::handle:hover {{ background: {SKY}; }}
    QProgressBar {{ background: {RAISED}; border: none; max-height: 3px; }}
    QProgressBar::chunk {{ background: {ACCENT}; }}
    """


# ======================================================================
# Güvenli çizim
# ======================================================================
_reported: set[str] = set()


def safe_paint(draw):
    """
    draw(self, p) → paintEvent. Çizimde hata olursa QPainter açık kalmaz (açık kalırsa Qt
    programı çökertir); hata bir kez yazılır, ekranın kalanı ve uçuş düğmeleri çalışır.
    """
    def paintEvent(self, _event):
        p = QPainter(self)
        try:
            draw(self, p)
        except Exception:
            text = traceback.format_exc()
            if text not in _reported:
                _reported.add(text)
                print(f"[Çizim] {type(self).__name__}:\n{text}")
        finally:
            p.end()
    return paintEvent

"""
param_pages.py
~~~~~~~~~~~~~~
Ayarlar ekranındaki hazır sayfaların içeriği. Yeni bir parametreyi sayfaya eklemek için
ilgili listeye (parametre adı, Türkçe ad) satırı eklemek yeterlidir.
"""

# ----------------------------------------------------------------------
# Hazır sayfalar: (bölüm, [(parametre, Türkçe ad), ...])
# Bu adlar ArduCopter 4.6 içindir. Pixhawk'ta olmayan parametre pasif görünür;
# TÜM PARAMETRELER sayfası her sürümde eksiksiz çalışır.
# ----------------------------------------------------------------------
FLIGHT_PAGE = [
    ("Görev hızı", [
        ("WPNAV_SPEED", "Yatay hız"), ("WPNAV_ACCEL", "Yatay ivme"),
        ("WPNAV_SPEED_UP", "Tırmanma hızı"), ("WPNAV_SPEED_DN", "Alçalma hızı"),
        ("WPNAV_RADIUS", "WP'ye varma yarıçapı"), ("MIS_RESTART", "AUTO'ya dönünce görev"),
        ("AUTO_OPTIONS", "AUTO seçenekleri"),
    ]),
    ("Eve dönüş ve iniş", [
        ("RTL_ALT", "Dönüş irtifası"), ("RTL_SPEED", "Dönüş hızı"),
        ("RTL_ALT_FINAL", "Dönüş sonu irtifa"), ("RTL_LOIT_TIME", "Ev üstünde bekleme"),
        ("LAND_SPEED", "Son iniş hızı"), ("LAND_ALT_LOW", "Yavaş iniş irtifası"),
    ]),
    ("Elle uçuş", [
        ("ANGLE_MAX", "En büyük yatış açısı"), ("LOIT_SPEED", "LOITER hızı"),
        ("LOIT_ACC_MAX", "LOITER ivmesi"), ("LOIT_BRK_ACCEL", "LOITER fren ivmesi"),
        ("PILOT_SPEED_UP", "Tırmanma hızı"), ("PILOT_SPEED_DN", "Alçalma hızı"),
        ("PILOT_Y_RATE", "Dönme hızı (yaw)"),
    ]),
]

SAFETY_PAGE = [
    ("Kumanda, yer istasyonu ve EKF", [
        ("FS_THR_ENABLE", "Kumanda kaybında"), ("FS_THR_VALUE", "Kumanda kaybı PWM eşiği"),
        ("FS_GCS_ENABLE", "Yer istasyonu kaybında"), ("FS_EKF_ACTION", "EKF hatasında"),
        ("FS_CRASH_CHECK", "Çarpma algılama"),
    ]),
    ("Batarya", [
        ("BATT_LOW_VOLT", "Düşük voltaj"), ("BATT_FS_LOW_ACT", "Düşükte ne yapsın"),
        ("BATT_CRT_VOLT", "Kritik voltaj"), ("BATT_FS_CRT_ACT", "Kritikte ne yapsın"),
        ("BATT_CAPACITY", "Batarya kapasitesi"), ("BATT_LOW_TIMER", "Düşük voltaj süresi"),
    ]),
    ("Sanal çit", [
        ("FENCE_ENABLE", "Çit"), ("FENCE_TYPE", "Çit türü"),
        ("FENCE_ALT_MAX", "En yüksek irtifa"), ("FENCE_RADIUS", "Yarıçap"),
        ("FENCE_ACTION", "Aşılınca ne yapsın"), ("FENCE_MARGIN", "Güvenlik payı"),
    ]),
    ("ARM", [
        ("ARMING_CHECK", "ARM öncesi kontroller"), ("DISARM_DELAY", "Yerde otomatik DISARM"),
    ]),
]

MOTOR_PAGE = [
    ("Motorlar", [
        ("MOT_SPIN_ARM", "ARM'da dönüş"), ("MOT_SPIN_MIN", "En düşük dönüş"),
        ("MOT_SPIN_MAX", "En yüksek dönüş"), ("MOT_THST_HOVER", "Askı gazı"),
        ("MOT_THST_EXPO", "İtki eğrisi"), ("MOT_HOVER_LEARN", "Askı gazını öğren"),
        ("MOT_PWM_TYPE", "ESC protokolü"),
        ("MOT_BAT_VOLT_MAX", "Voltaj telafisi üst"), ("MOT_BAT_VOLT_MIN", "Voltaj telafisi alt"),
    ]),
    ("Yük mıknatısı (röle)", [
        ("RELAY1_FUNCTION", "Röle 1 işlevi"), ("RELAY1_PIN", "Röle 1 çıkışı"),
        ("RELAY1_DEFAULT", "Röle 1 açılışta"), ("RELAY1_INVERTED", "Röle 1 ters mantık"),
        ("SERVO13_FUNCTION", "AUX5 çıkışı (GPIO olmalı)"), ("SERVO14_FUNCTION", "AUX6 çıkışı (GPIO olmalı)"),
    ]),
    ("Titreşim filtresi", [
        ("INS_GYRO_FILTER", "Jiroskop filtresi"), ("INS_ACCEL_FILTER", "İvmeölçer filtresi"),
        ("INS_HNTCH_ENABLE", "Harmonik notch"), ("INS_HNTCH_FREQ", "Notch frekansı"),
        ("INS_HNTCH_BW", "Notch genişliği"), ("INS_HNTCH_REF", "Notch referansı"),
    ]),
]


# Yarışma şartnamesinin (2026, Döner Kanat) veya görev yazılımının gerektirdiği değerler:
# (bölüm, [(parametre, Türkçe ad, olması gereken değer | None, neden)])
CONTEST_PAGE = [
    ("Teknik kontrol", [
        ("FS_THR_ENABLE", "Kumanda kaybında", 3, "Kumanda sinyali kesilince kontrollü iniş. RTL seçilemez."),
        ("FS_OPTIONS", "Failsafe seçenekleri", 16, "Görevdeyken de failsafe çalışsın."),
        ("ARMING_RUDDER", "Çubukla ARM/DISARM", 2, "Motorlar kumandanın çubuğuyla açılıp kapanır."),
    ]),
    ("Görev 2", [
        ("MIS_RESTART", "AUTO'ya dönünce görev", 0, "Hedef gözden kaybolursa tarama kaldığı yerden sürer."),
        ("RELAY1_FUNCTION", "Mıknatıs rölesi", 1, "Mıknatısı görev yazılımı açıp kapatır."),
        ("RELAY1_PIN", "Mıknatıs çıkışı", None, "Bağladığın AUX çıkışının GPIO numarası."),
    ]),
]


def _rate(axis):
    return [f"ATC_RAT_{axis}_{c}" for c in ("P", "I", "D", "FF", "IMAX", "FLTT", "FLTE", "FLTD")]


# PID sayfası: (bölüm, sütunlar, [(satır adı, [parametre | None])])
PID_TABLES = [
    ("Açısal hız (aracın sertliği ve tepkisi)",
     ["P", "I", "D", "FF", "IMAX", "FLTT", "FLTE", "FLTD"],
     [("Roll", _rate("RLL")), ("Pitch", _rate("PIT")), ("Yaw", _rate("YAW"))]),
    ("Açı",
     ["P", "En yüksek ivme"],
     [("Roll", ["ATC_ANG_RLL_P", "ATC_ACCEL_R_MAX"]),
      ("Pitch", ["ATC_ANG_PIT_P", "ATC_ACCEL_P_MAX"]),
      ("Yaw", ["ATC_ANG_YAW_P", "ATC_ACCEL_Y_MAX"])]),
    ("Konum ve irtifa",
     ["P", "I", "D", "FF", "IMAX"],
     [("Yatay konum", ["PSC_POSXY_P"]),
      ("Yatay hız", [f"PSC_VELXY_{c}" for c in ("P", "I", "D", "FF", "IMAX")]),
      ("İrtifa", ["PSC_POSZ_P"]),
      ("Dikey hız", [f"PSC_VELZ_{c}" for c in ("P", "I", "D", "FF", "IMAX")]),
      ("Dikey ivme", [f"PSC_ACCZ_{c}" for c in ("P", "I", "D", "FF", "IMAX")])]),
]

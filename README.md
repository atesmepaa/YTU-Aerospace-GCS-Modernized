# YTÜ Maçka GCS

ArduCopter tabanlı insansız hava aracı için yer istasyonu. PC'deki arayüz, SiK telemetri radyosu üzerinden araçtaki Raspberry Pi 5 ile konuşur; RPi de komutları MAVLink ile Pixhawk'a iletir.

```
 PC (main.py) ──SiK radyo, JSON──▶ RPi 5 (bridge.py) ──seri, MAVLink──▶ Pixhawk
      ▲                                  ▲  │ UDP 14555/14556 (yerel)
      └──────Wi-Fi, MJPEG :5005──── vision.py (PS5 kamerası, hedef algılama)
```

| Dosya | Çalıştığı yer | Görevi |
|---|---|---|
| `main.py` | PC | Ana pencere, görev kararları |
| `communication.py` | PC | Radyo bağlantısı, onaylı komut gönderimi |
| `mission_logic.py` | PC | Yarışma görevlerinin rotaları, giriş doğrulama |
| `link_crypto.py` | PC ve RPi | Telemetri şifrelemesi (iki kopya aynı kalmalı) |
| `map_view.py` | PC | Uydu/sokak haritası, noktalar, rota çizimi, harita önbelleği |
| `widgets.py` | PC | Yapay ufuk, telemetri, kamera, olay listesi, pencereler |
| `settings_view.py`, `param_pages.py` | PC | Ayarlar ekranı ve hazır sayfaların içeriği |
| `params.py` | PC | Pixhawk parametrelerini okuma, yazma, yedekleme |
| `theme.py`, `assets/` | PC | Renkler, yazı tipleri, ikonlar |
| `config.py` | PC | Port, IP, görev varsayılanları ve sınırları |
| `param_meta.json.gz` | PC | Parametre açıklamaları (ArduCopter 4.6.3 kaynağından, GPLv3) |
| `rp5_codes/bridge.py` | RPi | Radyo ↔ Pixhawk köprüsü, görev ve vision denetimi |
| `rp5_codes/ps5_camera.py` | RPi | PS5 kamerasına firmware yükleme ve görüntü alma |
| `rp5_codes/vision.py` | RPi | Kare ve üçgen hedefi algılama, canlı yayın |
| `rp5_codes/targets.py` | RPi | Hedeflerin rengi, şekli ve boyutu |

> PC ve RPi kodu birlikte güncellenmelidir. Eski arayüz yeni bridge ile görev yükleyemez.

## Kurulum

### PC

Windows:

```bash
pip install -r requirements.txt
python main.py
```

Linux (Ubuntu/Debian):

```bash
sudo apt install python3-venv libxcb-cursor0
python3 -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/python main.py
```

**Ayarlar > Bağlantı** sayfasından radyonun portunu, hızını ve RPi'nin kamera adresini gir. Kaydedince hemen uygulanır ve `settings.json` dosyasında saklanır. Varsayılanlar `config.py` içindedir.

Radyo takılı değilse **Radyo** göstergesi `Port açılmadı` yazar; takınca kendiliğinden bağlanır. Linux'ta port genellikle `/dev/ttyUSB0` olur. `Permission denied` hatası alırsan kullanıcını seri port grubuna ekle, sonra oturumu kapatıp aç: Ubuntu, Debian ve Fedora'da `sudo usermod -aG dialout $USER`, Arch'ta `sudo usermod -aG uucp $USER`.

Linux'ta radyo portu genellikle `/dev/ttyUSB0` olur. Erişim izni için `sudo usermod -aG dialout $USER` çalıştırıp oturumu yeniden aç.

### Raspberry Pi 5

```bash
sudo apt install python3-opencv python3-numpy libusb-1.0-0
cd rp5_codes
python3 -m venv --system-site-packages venv
venv/bin/pip install -r requirements.txt

venv/bin/python bridge.py     # 1. terminal
venv/bin/python vision.py     # 2. terminal
```

Önce aşağıdaki PS5 kamerası adımını yap.

`bridge.py` başında `SIK_PORT`, `SIK_BAUD`, `PIX_PORT` ve `PIX_BAUD` ayarlanır.

**Radyo hızı:** PC tarafı varsayılan olarak 57600, `bridge.py` 115200 kullanıyor. Bu, her modülün kendi seri hızıdır (`SERIAL_SPEED`) ve iki modül farklı ayarlanmış olabilir. Haberleşme yoksa önce bunu kontrol et.

### PS5 kamerası

Kamera (CFI-ZEY1) her enerjilendiğinde firmware ister; `vision.py` bunu kendisi yükler. Bir kez hazırlık gerekir:

1. Kamerayı RPi'nin **mavi (USB 3)** girişine tak.
2. Firmware'i indir. Dosya Sony'ye ait olduğu için projede yoktur; aşağıdaki adres prosperodev/hdcamera projesidir.

```bash
cd rp5_codes
wget -O firmware.bin https://raw.githubusercontent.com/prosperodev/hdcamera/main/firmware/21.01-03.20.00.04-00.00.00.bin
```

3. USB iznini ver, sonra kamerayı çıkarıp tak:

```bash
sudo cp 99-ps5-camera.rules /etc/udev/rules.d/
sudo usermod -aG plugdev,video $USER
sudo udevadm control --reload
```

4. Oturumu yeniden aç ve dene. `PS5 kamerası hazır` yazmalı ve `test.jpg` oluşmalı:

```bash
venv/bin/python ps5_camera.py
```

Görüntü hep karanlıksa `ps5_camera.py` içindeki `EXPOSURE` değerini 300 yap. Kamera ters takılıysa `ROTATE_180 = True` yap.

**Güç:** RPi 5, beslemesi 5 A verdiğini bildirmezse USB girişlerini toplam 600 mA ile sınırlar. Kamera 300 mA çeker, radyo da ekleniyor. RPi'yi en az 5 A veren bir BEC besliyorsa `/boot/firmware/config.txt` dosyasına `usb_max_current_enable=1` satırını ekle.

## Telemetri şifrelemesi

Şartname uçtan uca şifreli telemetri ister. PC ile RPi arasındaki satırlar AES-256-GCM ile şifrelenebilir:

1. **Ayarlar > Bağlantı > Anahtar oluştur**. Program klasöründe `link.key` oluşur.
2. Bu dosyayı RPi'de `rp5_codes` klasörüne kopyala ve `bridge.py`'yi yeniden başlat.

İki tarafta farklı anahtar varsa radyo göstergesi **Anahtar uymuyor** yazar. `link.key` dosyasını paylaşma ve git'e ekleme. Kamera yayını (Wi-Fi) bu şifrelemenin dışındadır; Wi-Fi ağında WPA2/WPA3 kullan. Kumandanın kendi bağlantısının şifreli olması ayrı bir kuraldır ve bu yazılımla ilgisi yoktur.

## Pixhawk parametreleri

**Ayarlar > Yarışma** sayfası aşağıdakilerin çoğunu denetler ve tek düğmeyle düzeltir; mıknatıs çıkışını kablona göre sen seçersin.

Adlar ve testler ArduCopter 4.6.3 içindir; başka sürümde adlar değişmiş olabilir.

| Parametre | Değer | Neden |
|---|---|---|
| RPi portunun `SERIALx_PROTOCOL` | 2 | MAVLink2; röle durumu yalnızca burada var |
| `FS_THR_ENABLE` | 3 (LAND) | Kumanda sinyali kesilince kontrollü iniş; şartname RTL'yi kabul etmez |
| `FS_OPTIONS` | 16 | Kumanda failsafe'i görev sırasında da çalışsın |
| `ARMING_RUDDER` | 2 | Çubukla ARM ve DISARM |
| `RELAY1_FUNCTION` | 1 | Yük mıknatısı |
| `RELAY1_PIN` | AUX5: 54, AUX6: 55 | Mıknatıs sürücüsünün takılı olduğu çıkış |
| O çıkışın `SERVOx_FUNCTION` | -1 (GPIO) | AUX5 = `SERVO13`, AUX6 = `SERVO14` |
| `RELAY1_DEFAULT` | 0 | Pixhawk açılırken mıknatıs kapalı |
| `MIS_RESTART` | 0 | Hedef gözden kaybolursa tarama kaldığı yerden sürsün |
| `RTL_ALT` | alana göre | RTL'ye basılırsa bu irtifadan döner |

Görev hızları arayüzden girilir, `WPNAV_SPEED` görevde kullanılmaz. Batarya failsafe'ini de ayarla. Bridge, PC bağlantısı kopunca kendiliğinden RTL vermez.

## Kullanım

1. **Mod** ve **GPS** dolana kadar bekle. Araç konumu gelince harita oraya gider.
2. Aracı kalkış yerine koy. Kalkış ve iniş yeri, görevi yüklediğin andaki araç konumudur. Direklere 2 m'den yakın olamaz; en iyisi Direk 1'in arkası, yani pist tarafıdır. Yükledikten sonra aracı taşıma: taşırsan bulunduğu yerden kalkar ama eski yere iner.
3. **Görev 1** veya **Görev 2** seç, **Nokta ekle**'ye bas ve haritanın istediği noktaları sırayla tıkla. Taşımak için sürükle, silmek için sağ tıkla. İğne düğmesi sıradaki noktayı aracın bulunduğu yere koyar; aracı direğin dibine götürüp basmak haritadan seçmekten daha doğrudur.

   | Sıra | Nokta | Görev |
   |---|---|---|
   | 1 | Direk 1 (piste yakın) | 1 ve 2 |
   | 2 | Direk 2 | 1 ve 2 |
   | 3, 4 | Tarama alanının karşılıklı iki köşesi | 2 |

4. Alttaki değerleri gir ya da boş bırak:

   | Kutu | Varsayılan | Anlamı |
   |---|---|---|
   | İrtifa | 12 m | Görev boyunca uçuş irtifası. Üçgen hedef için 13 m'nin üstüne çıkma, kamerada çok küçük kalır |
   | Yarıçap (Görev 1) | 8 m | Direklerin etrafında dönüş |
   | Hız (Görev 1) | 8 m/s | Görev 2'de alana gidiş ve dönüş hızı da budur |
   | Şerit (Görev 2) | 6 m | Tarama şeritlerinin aralığı |
   | Hız (Görev 2) | 4 m/s | Hedef ararken |

5. Rotayı ve okların yönünü kontrol et. Araç konumu gelmeden rota önizleme olarak, varsayılan bir kalkış yeriyle (Direk 1'in 15 m gerisi) çizilir; yüklemek için araç konumu şarttır. Sonsuz turu ters yandaysa haritanın solundaki aynalama düğmesine bas.
6. **GÖREV 1** veya **GÖREV 2**'ye bas, onayla. `Kumandadan ARM et` yazınca **kumandanın çubuğuyla ARM et; araç hemen kendisi kalkar.** Kalkınca gazı ortaya al: gaz dipteyken HOLD'a geçilirse araç alçalır.

| Düğme | Ne yapar |
|---|---|
| **Gönder** | Seçili görevi yalnızca yükler |
| **GÖREV 1 / GÖREV 2** | Yükler, kumandadan ARM bekler (90 sn), ARM olunca kalkar |
| **HOLD / RTL / LAND** | Görevi veya ARM beklemesini iptal eder, modu değiştirir |
| **WP RESET** | Pixhawk'taki görevi siler |
| **Yükü tut / Yükü bırak** | Mıknatısı açar / kapatır. Araç ARM iken bırakmak onay ister |
| **ACİL DURDUR** | **Onay sormadan** motorları keser; araç havadaysa düşer |

Görev süresi göstergesi şartname sınırına yaklaşınca sararır, aşınca kızarır (Görev 1: 5 dk, Görev 2: 10 dk). ARM'ı yer istasyonunun vermesi için `config.py` içinde `ARM_BY_PILOT = False` yap; yarışmada `True` kalmalı.

Harita başlığı planın durumunu yazar: `yüklenmedi` ise haritadaki plan Pixhawk'takinden farklıdır. Araca 1 km'den uzak nokta yüklenmez (`config.py`, `MAX_WP_DISTANCE_M`).

Alttaki şerit son komutun sonucunu gösterir. Yeşil: Pixhawk doğruladı. Kırmızı: komut ulaşmadı veya reddedildi. **Olaylar** listeyi açar; üst kenarından sürükleyerek veya sağdaki düğmeyle tam ekran büyütebilirsin. Kamera ve harita da aynı şekilde büyür.

Mod `Bilinmiyor` ise 5 saniyedir bilgi gelmiyordur; ekrandaki ARM bilgisine güvenme.

**Yük mıknatısı** Pixhawk'ın bildirdiği gerçek röle durumunu gösterir. `--`, röle çıkışının ayarlı olmadığı anlamına gelir. Mıknatısın açık olması yükün takılı olduğunu kanıtlamaz; yük sensörü yoktur.

## Harita

Görülen her yer `cache/` klasörüne kaydedilir ve internetsiz de açılır. **Uçuş alanına gitmeden önce** internet varken alanı bir kez aç ve kullanacağın yakınlıkta gez; sahada internet gerekmez.

Uydu görüntüsü birkaç yıllık ve birkaç metre kaymış olabilir. Hassas noktaları aracın GPS konumuyla karşılaştır.

Uydu görüntüsü Esri World Imagery, sokak haritası OpenStreetMap'tir; kaynak yazıları kaldırılmamalıdır. OpenStreetMap toplu indirmeye izin vermez, program da yalnızca baktığın yeri indirir. `config.py` içindeki `MAP_USER_AGENT` satırına ekibinizin adresini eklemeniz önerilir.

## Ayarlar ve PID

**Ayarlar** kamera ve haritanın yerine açılır; telemetri, yapay ufuk, HOLD/RTL/LAND ve ACİL DURDUR ekranda kalır. İlk açılışta Pixhawk'taki tüm parametreler okunur (radyo iyiyse yaklaşık 5 saniye).

- **Yarışma:** şartnamenin istediği değerler ve şu anki durumları.
- **PID, Uçuş ve iniş, Güvenlik, Motor, mıknatıs, filtre:** en çok kullanılanlar, Türkçe adlarıyla. Adlar ArduCopter 4.6 içindir; Pixhawk'ta olmayanlar pasif görünür.
- **Tüm parametreler:** hepsi. Ad veya açıklama ile aranır.
- **Değişiklikler:** girdiğin değerler hemen yazılmaz, burada birikir. Gözden geçirip **Pixhawk'a yaz** dersin.

Yazmadan önce mevcut değerler otomatik olarak `yedekler/` klasörüne kaydedilir. Geri dönmek için **Dosyadan yükle** ile yedeği seç, sonra yaz. Dosyalar Mission Planner'ın `.param` biçimindedir.

Kurallar:

- Görev sürerken parametre okunmaz ve yazılmaz.
- Araç ARM iken yazmak için ayrıca onay kutusunu işaretlemek gerekir.
- PID değiştirdikten sonra ilk uçuşu alçakta ve LOITER/STABILIZE'a hazır yap. Küçük adımlarla değiştir (%10-20).

Pusula, ivmeölçer, kumanda ve ESC **kalibrasyonları** buradan yapılmaz; Mission Planner kullan.

## Görevler nasıl çalışır

Görevler **TÜBİTAK/TEKNOFEST 2026 İHA Yarışmaları Şartnamesi, Uluslararası Döner Kanat** kategorisine göre yazıldı. İki fark vardır: Görev 2'de iki yerine tek yük taşınır ve mavi altıgen yerine **mavi kare** aranır. Şartnamede mavi kare sabit kanat hedefidir; döner kanatta oraya bırakılan yük puan getirmez. Yeni şartname çıkınca hedef boyutlarını, süreleri ve kuralları karşılaştır.

Kalkıştan sonra görevi Pixhawk uçurur; radyo kopsa da sürer. HOLD, RTL veya LAND görevi iptal eder. Pilot kumandadan mod değiştirirse RPi de bırakır, kontrolü geri almaz.

### Görev 1: manevra

1. Araç kalkar, Direk 1'in yanından geçip Direk 2'ye gider.
2. Direk 2'yi dışından, sonra Direk 1'i dışından dolanır; iki tur sonsuz (∞) çizer. İki direk de hep içeride kalır.
3. Direk 2'nin arkasından son kez döner, piste gelir ve kalktığı yere iner.

Kamera ve mıknatıs bu görevde kullanılmaz. Varsayılan değerlerle simülatörde yaklaşık 3,5 dakika sürdü. Süreyi en çok hız değiştirir.

### Görev 2: yük taşıma

1. Yerde yükü mıknatısa tak, **Yükü tut**'a bas. Mıknatıs kapalıysa görev başlamaz.
2. Mıknatısın altındaki **Hedef** listesinden mavi kareyi (4 × 4 m) veya kırmızı üçgeni (kenar 1 m) seç. Sahadaki hedef başka boydaysa `targets.py` içindeki `side_m` değerini değiştir; boyu tutmayan şekil hedef sayılmaz.
3. Araç kalkar, Direk 2'yi dışından dolanır ve tarama alanına girer. **Hedef araması ancak burada başlar.**
4. Alanı şeritler halinde tarar ve yalnızca seçilen hedefi arar. Diğer hedef, altıgen, kırmızı kare ve dikdörtgen cisimler yok sayılır.
5. Hedefi görünce durur, üstüne gider ve alçalır (karede 8,5 m, üçgende 4 m; hedefin tamamı kadrajda kalsın diye büyük hedefte daha yüksek). Yük hedefin merkezine 20 cm'den yakın ve araç neredeyse duruyorken 1 saniye geçince mıknatıs kapanır, yük düşer.
6. Kalan şeritleri atlar, piste döner ve iner.

Bulunan hedef haritada işaretlenir ve kameranın o anki etiketli görüntüsü `kanit/` klasörüne kaydedilir.

Hedef 6 saniye görülmezse veya 40 saniyede yük bırakılamazsa taramaya döner. Alan bitince hedef bulunamamış olsa da piste döner.

Ortalama ve bırakma ayarları `bridge.py` başındadır (`LOAD_...`, `CAM_...`, `AIM_...`); algılama ayarları `vision.py` başındadır.

## Donanım

### Kamera montajı

- Kamera **tam aşağı** baksın (yere dik, 0° yatık). Öne yatık kamera aracın altını göremez: 25°'lik yatıklık 10 m irtifada yaklaşık 4,7 m ıska demektir.
- Görüntünün **üst kenarı aracın burnu** yönünde olsun.
- Mıknatısın kameraya göre yerini ölç, `bridge.py` başındaki `LOAD_FWD_M` ve `LOAD_RIGHT_M` satırlarına metre olarak yaz. Mıknatıs kameranın arkasındaysa ileri eksidir, sağındaysa sağ artıdır.
- PS5 kamerasının iki lensi vardır, yazılım yalnızca birini kullanır. Hangisi olduğunu bir lensi elinle kapatıp yayına bakarak bul; yükün yerini ölçerken ve kamerayı ortalarken o lensi esas al.
- **Görüş açısını ölç:** kamerayı duvara dik olarak 2 m uzağa koy. Yayının sol ve sağ kenarında görünen noktalar arasını metreyle ölç (G). Açı = 2 × arctan(G / 4). Sonucu `ps5_camera.py` içindeki `CAM_HFOV_DEG` satırına yaz. Şu anki 80° tahmindir; araç bununla da ortalar.
- Kamerayı ayağından değil gövdesinden, titreşim emen bir parçayla sabitle ve USB fişini bağla ki uçuşta gevşemesin.
- USB 3 kablosunu GPS anteninden ve kumanda alıcısından uzak geçir. Kamera açıkken ve kapalıyken uydu sayısını karşılaştır.
- Mecburen birkaç derece yatık kalırsa açıyı `CAM_TILT_DEG` satırına yaz. 10°'ye kadar denendi.

### Elektromıknatıs

Araçta tek mıknatıs vardır ve tek yük taşınır (RELAY1). Şartname ise Görev 2 için iki yük ister; tek yükle uçmanın sonucunu hakeme veya düzenleyiciye sorun.

Pixhawk çıkışı yalnızca 3,3 V sinyal verir, mıknatısı **doğrudan besleyemez**. Araya lojik seviye MOSFET veya 3,3 V ile tetiklenen röle modülü koy, mıknatısı ayrı besle, uçlarına ters diyot (ör. 1N4007) bağla. Toprakları birleştir. Diyot olmazsa mıknatıs kapanırken oluşan gerilim Pixhawk'a zarar verebilir.

Güç kesilirse mıknatıs yükü bırakır.

## Uçuştan önce

1. Gerçek boyutta mavi kare ve kırmızı üçgen ser, aracı üstlerinde gezdir. Yayında hedeflerin adı, başka renkli cisimlerde `HEDEF DEGIL` yazmalı.
2. Pervaneler **sökükken** mıknatısı, GÖREV 1'i, kumandadan ARM'ı, HOLD, RTL ve ACİL DURDUR'u dene.
3. Aracı elinde 2-3 m yüksekte yatay tutup hedefin üstünde gezdir; yayındaki artı işareti hedefin ortasına gelince kamera hedefin tam üstünde olmalı.
4. Radyoyu çekip bir komut gönder; `ULAŞMADI` uyarısı çıkmalı.
5. Pervaneler sökükken ARM et ve kumandayı kapat; araç LAND moduna geçmeli (teknik kontrolde bakılır).
6. İlk uçuşta kumanda elinde ve mod anahtarı LOITER'a hazır olsun.

## Bilinen eksikler

- İkinci yük ve Görev 3 (yükü yerden geri alma) yoktur.
- Kamera sunucusu tek istemcilidir. Wi-Fi koparsa yayının dönmesi uzun sürebilir; `vision.py`'yi yeniden başlat.

## Lisanslar

Yazı tipleri B612 ve Barlow (SIL Open Font License), ikonlar Lucide (ISC). Lisans metinleri `assets/` içindedir.

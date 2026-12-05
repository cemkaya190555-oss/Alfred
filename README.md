# Kişisel Asistan — kurulum rehberi

Tek uygulamada: okul (ders programı, ödev, sınav), iş (haftalık program, yapılacaklar),
kişisel planlar, spor (program + antrenman takibi), bütçe, portföy, finans haberleri,
haftalık hisse analizi ve OKX trader takibi (Telegram bildirimiyle).

Cüzdan uygulamandaki gibi GitHub Pages'te çalışır, iPhone'da ana ekrana eklenir.
Kişisel verilerin (ders, iş, spor, bütçe, portföy) **sadece telefonunda** durur; GitHub'a gitmez.
GitHub'daki botlar yalnızca herkese açık verileri (haberler, fiyatlar, trader pozisyonları) toplar.

---

## 1. Depoyu oluştur (5 dk)

1. GitHub'da yeni depo: **Asistan** (Public).
2. **Add file › Upload files** ile şu dosyaları yükle:
   `index.html, sw.js, manifest.json, config.json, okx_takip.py, piyasa.py, icon-180.png, icon-192.png, icon-512.png, README.md`
3. `.github` klasörü gizli olduğu için yüklemede atlanabilir. Bu yüzden iki iş akışını elle oluştur:
   **Add file › Create new file** → ad kutusuna `.github/workflows/okx.yml` yaz, dosyanın içeriğini yapıştır, kaydet.
   Aynısını `.github/workflows/piyasa.yml` için yap.
4. **Settings › Pages** → Source: *Deploy from a branch*, Branch: `main` / `(root)` → Save.
5. **Settings › Actions › General** → *Workflow permissions*: **Read and write permissions** → Save.

## 2. config.json'u düzenle

- `app_url`: `https://KULLANICI-ADIN.github.io/Asistan/` (Cüzdan'daki kullanıcı adınla).
- `okx.trader`: `Efe`
- `okx.link`: Efe'nin paylaşım linki **hazır yazıldı** (`https://okx.com/ul/LoEShnj`). Bot bu linki açıp trader kodunu kendisi bulur; test mesajında bulduğu kodu gösterir.
- `okx.uniqueCode`: boş kalabilir. Bot linkten kodu bulamazsa test mesajı söyler; o zaman trader sayfasını tarayıcıda açıp adresteki `account/` sonrasındaki kodu buraya yaz.
- `izleme`: haftalık analizdeki hisseler. BIST hisselerinin sonuna `.IS` ekle (ör. `SISE.IS`).
- `portfoy`: portföyündeki ama `izleme` listesinde olmayan hisseler (ör. `"AAPL"`, `"SISE.IS"`). Kripto için gerek yok, Binance'ten canlı gelir. Miktarlar buraya yazılmaz, telefonda kalır.
- `haber_kaynaklari`: RSS adresleri. Çalışmayan kaynak atlanır, diğerleri gelir.

## 3. Telegram bildirimi (OKX işlem açınca telefona bildirim)

1. Telegram'da **@BotFather** › `/newbot` → isim ver → çıkan **token**'ı kopyala.
2. Yeni botuna bir mesaj at (ör. "merhaba").
3. Tarayıcıda `https://api.telegram.org/bot<TOKEN>/getUpdates` aç → `"chat":{"id":123456789` içindeki sayı **chat id**'dir.
4. GitHub › **Settings › Secrets and variables › Actions › New repository secret**:
   - `TELEGRAM_BOT_TOKEN` = token
   - `TELEGRAM_CHAT_ID` = chat id
5. **Bağlantı testi:** **Actions** › *OKX takip* › **Run workflow** (test kutusu işaretli) → Telegram'a bir mesaj gelir:
   - ✅ *Asistan testi başarılı* + Efe'nin şu anki açık pozisyonları → her şey çalışıyor.
   - ❌ *OKX'e ulaşılamadı* → Telegram çalışıyor ama OKX, GitHub'ın (ABD'deki) sunucularını engelliyor. Bu durumda B planına geç (aşağıda).
   - Hiç mesaj gelmezse → token / chat id yanlış.
6. Test başarılıysa bir kez de test kutusunu **kaldırarak** çalıştır. Bu ilk çalışma mevcut pozisyonları kaydeder, bildirim atmaz. Sonrasında her yeni açılan ve kapanan işlem Telegram'a düşer: "OKX'te aç" ve "Asistan" butonlarıyla.
7. Bot ileride OKX'e ulaşamazsa Telegram'a bir kez ⚠️ uyarısı gelir ve uygulamanın Finans › Trade bölümünde kırmızı uyarı çıkar. Veri 2 saatten eskiyse de uyarı görünür.

**B planı (OKX GitHub'ı engellerse):** aynı `okx_takip.py` dosyası Türkiye'deki bir bilgisayardan ya da küçük bir Avrupa/Türkiye sunucusundan 5 dakikada bir çalıştırılır. Kopya trade botu için zaten bir sunucu gerekecek; ikisi aynı yerde çalışabilir.
8. *Piyasa ve haberler* iş akışını da bir kez elle çalıştır.

> Not: GitHub zamanlanmış işleri her 5 dakikada bir çalıştırır ama yoğunlukta 5–15 dakika gecikebilir.
> Saniyelik bildirim istersen kopya trade botu bir sunucuda çalıştığında aynı Telegram mesajını oradan da atabiliriz.

## 4. iPhone'a kur

Safari'de `app_url` adresini aç → **Paylaş › Ana Ekrana Ekle**. Uygulama tam ekran açılır, internetsizken de çalışır.
Ayarlar ekranından Trader linkini yapıştır ve "Örnekleri temizle" ile kendi programını girmeye başla.

## Ekranlar

| Sekme | Ne var |
|---|---|
| Bugün | Günün metro hattı (okul mavi, iş kırmızı, spor yeşil, kişisel sarı), yaklaşan teslim/sınav geri sayımı, trader, bütçe, portföy, spor ve piyasa özetleri |
| Plan | Haftalık takvim, Okul (ders programı, ödevler, sınavlar), İş (haftalık program, görevler, kişisel planlar), iPhone Takvim'e aktarma |
| Spor | 12 haftalık antrenman haritası, program (3 hazır şablon), set set antrenman kaydı + dinlenme sayacı, gelişim grafiği, rekor bildirimi |
| Finans | Aylık gelir-gider tablosu (Bütçe: sabit ödemeler, kategori limitleri, 6 aylık karşılaştırma, CSV), Trade (Efe'nin açık pozisyonları, açılış/kapanış hareketleri, kapanan işlemler, OKX butonu), Portföyüm ve Aile portföyü (kripto, ABD/BIST hisse, altın, döviz, diğer; canlı değer, günlük değişim, K/Z, dağılım, değer grafiği, ₺/$) |
| Haber | Önemli/Türkiye/Dünya/Kripto haber filtreleri, piyasa şeridi; Haftalık analiz: öne çıkan hisseler (neden + dikkat + risk), zayıf görünenler, tüm hisseler |

## Bilmen gerekenler

- **Hatırlatmalar:** Ödev/sınav/derste "Takvime ekle" ya da Plan › "Takvime aktar" de. iPhone Takvim, sınavdan 1 gün ve 2 saat önce, ödevden 1 gün önce otomatik hatırlatır.
- **Hisse analizi** kural tabanlı teknik taramadır (50/200 günlük ortalama, RSI, aylık momentum, zirveye uzaklık, 30 günlük oynaklık). Şirket haberlerini ve bilançoyu bilmez; kişisel yatırım tavsiyesi değildir.
- **Yedek:** Ayarlar › Yedeği indir. Telefonu değiştirince Yedekten geri yükle.

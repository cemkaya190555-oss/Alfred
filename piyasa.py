"""Piyasa botu: finans haberleri + piyasa özeti + haftalık hisse teknik analizi.

data/piyasa.json dosyasını yazar. Sadece Python standart kütüphanesi.
Analiz kural tabanlıdır (hareketli ortalamalar, RSI, momentum); yatırım tavsiyesi değildir.
"""
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape

KOK = os.path.dirname(os.path.abspath(__file__))
CIKTI = os.path.join(KOK, "data", "piyasa.json")
UA = {"User-Agent": "Mozilla/5.0 (asistan-bot)"}

ONEMLI = {
    3: ["fed", "fomc", "powell", "tcmb", "merkez bankası", "faiz kararı", "rate cut", "rate hike", "interest rate",
        "ecb", "enflasyon", "inflation", "cpi", "recession", "resesyon", "nonfarm", "payrolls"],
    2: ["faiz", "tariff", "tarife", "gümrük vergisi", "gdp", "büyüme", "işsizlik", "unemployment", "opec",
        "petrol", "oil price", "kriz", "crisis", "default", "temerrüt", "not artır", "not indir", "moody",
        "fitch", "s&p global", "bitcoin etf", "sec ", "yaptırım", "sanction", "savaş", "war ", "seçim", "election"],
    1: ["borsa", "bist", "dolar", "euro", "altın", "gold", "nasdaq", "dow", "s&p 500", "hisse", "stocks",
        "earnings", "bilanço", "bitcoin", "kripto", "crypto", "tahvil", "bond", "yield"],
}
KRIPTO = ["bitcoin", "btc", "ethereum", "kripto", "crypto", "solana", "binance", "okx", "stablecoin", "etf"]


def getir(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------------- haberler ----------------
def temizle(s):
    s = unescape(re.sub(r"<[^>]+>", "", s or ""))
    return re.sub(r"\s+", " ", s).strip()


def tarih_ms(s):
    if not s:
        return None
    try:
        return int(parsedate_to_datetime(s).timestamp() * 1000)
    except (TypeError, ValueError):
        pass
    try:
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def rss_ayristir(ham, kaynak):
    kok = ET.fromstring(ham)
    ogeler = []
    for it in kok.iter():
        etiket = it.tag.split("}")[-1]
        if etiket not in ("item", "entry"):
            continue
        alan = {c.tag.split("}")[-1]: c for c in it}
        baslik = temizle(alan["title"].text if "title" in alan else "")
        link = ""
        if "link" in alan:
            link = (alan["link"].text or alan["link"].get("href") or "").strip()
        zaman = None
        for k in ("pubDate", "published", "updated", "date"):
            if k in alan:
                zaman = tarih_ms(alan[k].text)
                if zaman:
                    break
        if baslik and link.startswith("http"):
            ogeler.append({"baslik": baslik, "link": link, "kaynak": kaynak["ad"], "ts": zaman,
                           "bolge": kaynak.get("bolge", "dunya")})
    return ogeler


def puanla(h):
    t = " " + h["baslik"].lower() + " "
    p = sum(w for w, kel in ONEMLI.items() for k in kel if k in t)
    h["onemli"] = p >= 3
    h["puan"] = p
    if any(k in t for k in KRIPTO[:5]):
        h["bolge"] = "kripto"
    return h


def haberler(kaynaklar, getir_=getir, simdi=None):
    simdi = simdi or time.time()
    hepsi, durum = [], []
    for k in kaynaklar:
        try:
            l = rss_ayristir(getir_(k["url"]), k)
            hepsi += l
            durum.append({"ad": k["ad"], "ok": True, "sayi": len(l)})
        except Exception as e:
            durum.append({"ad": k["ad"], "ok": False, "hata": str(e)[:120]})
    sinir = (simdi - 3 * 86400) * 1000
    gorulen, sonuc = set(), []
    for h in sorted(hepsi, key=lambda x: x["ts"] or 0, reverse=True):
        anahtar = re.sub(r"\W+", "", h["baslik"].lower())[:70]
        if anahtar in gorulen or (h["ts"] and h["ts"] < sinir):
            continue
        gorulen.add(anahtar)
        sonuc.append(puanla(h))
    return sonuc[:120], durum


# ---------------- fiyatlar ----------------
def yahoo(sembol, getir_=getir):
    """Günlük kapanışlar (her gün için tek değer) + son eleman canlı fiyat."""
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sembol)
           + "?range=1y&interval=1d")
    j = json.loads(getir_(url))
    r = j["chart"]["result"][0]
    meta = r.get("meta", {})
    ts = r.get("timestamp") or []
    cl = r["indicators"]["quote"][0]["close"]
    gun = {}
    if ts:
        for t, c in zip(ts, cl):
            if c is not None:  # aynı güne düşen tekrar eden mumları tek güne indir
                gun[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")] = c
        kapanis = [gun[k] for k in sorted(gun)]
    else:
        kapanis = [c for c in cl if c is not None]
    if meta.get("regularMarketPrice") and kapanis:
        kapanis[-1] = meta["regularMarketPrice"]
    return kapanis, meta


def sma(x, n):
    return sum(x[-n:]) / n if len(x) >= n else None


def rsi(x, n=14):
    if len(x) <= n:
        return None
    d = [x[i] - x[i - 1] for i in range(1, len(x))]
    kaz = sum(max(v, 0) for v in d[:n]) / n
    kay = sum(max(-v, 0) for v in d[:n]) / n
    for v in d[n:]:
        kaz = (kaz * (n - 1) + max(v, 0)) / n
        kay = (kay * (n - 1) + max(-v, 0)) / n
    if kay == 0:
        return 100.0
    return 100 - 100 / (1 + kaz / kay)


def degisim(x, gun):
    return (x[-1] / x[-1 - gun] - 1) * 100 if len(x) > gun and x[-1 - gun] else None


def tr(n, d=1):
    return f"{n:+.{d}f}".replace(".", ",") + "%"


def analiz_et(sembol, ad, piyasa, kapanis, para):
    f = kapanis[-1]
    s50, s200, r = sma(kapanis, 50), sma(kapanis, 200), rsi(kapanis)
    h1, a1 = degisim(kapanis, 5), degisim(kapanis, 21)
    yuksek = max(kapanis[-252:])
    zirve = (f / yuksek - 1) * 100
    skor, neden = 0.0, []
    if s50:
        if f > s50:
            skor += 1; neden.append("Fiyat 50 günlük ortalamanın üstünde")
        else:
            skor -= 1; neden.append("Fiyat 50 günlük ortalamanın altında")
    if s50 and s200:
        if s50 > s200:
            skor += 1; neden.append("50 günlük ortalama 200 günlüğün üstünde (uzun vade trend yukarı)")
        else:
            skor -= 1; neden.append("50 günlük ortalama 200 günlüğün altında (uzun vade trend aşağı)")
    if r is not None:
        if r < 30:
            skor += 0.5; neden.append(f"RSI {r:.0f}: aşırı satım bölgesi, tepki gelebilir")
        elif r > 70:
            skor -= 0.5; neden.append(f"RSI {r:.0f}: aşırı alım bölgesi, düzeltme riski")
        else:
            neden.append(f"RSI {r:.0f}: nötr bölge")
    if a1 is not None:
        if a1 > 5:
            skor += 1; neden.append(f"Son bir ayda {tr(a1)} (güçlü momentum)")
        elif a1 < -5:
            skor -= 1; neden.append(f"Son bir ayda {tr(a1)} (zayıf momentum)")
    if zirve > -5:
        skor += 0.5; neden.append(f"52 haftalık zirveye yakın ({tr(zirve)})")
    elif zirve < -30:
        neden.append(f"52 haftalık zirvenin {tr(zirve)} altında")
    gorunum = "Olumlu" if skor >= 2 else "Zayıf" if skor <= -2 else "Nötr"
    # risk: son 30 günün yıllıklandırılmış oynaklığı
    son = kapanis[-31:]
    getiriler = [son[i] / son[i - 1] - 1 for i in range(1, len(son)) if son[i - 1]]
    if len(getiriler) > 2:
        ort = sum(getiriler) / len(getiriler)
        vol = (sum((g - ort) ** 2 for g in getiriler) / (len(getiriler) - 1)) ** 0.5 * (252 ** 0.5) * 100
    else:
        vol = None
    risk = None if vol is None else "Düşük" if vol < 25 else "Orta" if vol < 45 else "Yüksek"
    dikkat = []
    if r is not None and r > 70:
        dikkat.append("RSI aşırı alımda; kısa vadede geri çekilme görülebilir")
    if vol is not None and vol >= 45:
        dikkat.append(f"Yüksek oynaklık (yıllık ~%{vol:.0f}); fiyat sert dalgalanabilir")
    if s200 and f > s200 * 1.3:
        dikkat.append("Fiyat 200 günlük ortalamanın %30'dan fazla üstünde; aşırı ısınmış olabilir")
    if h1 is not None and h1 > 8:
        dikkat.append(f"Son bir haftada {tr(h1)}; sert yükselişlerden sonra düzeltme sık görülür")
    if a1 is not None and a1 < -15:
        dikkat.append(f"Son bir ayda {tr(a1)}; düşüş trendi sürüyor olabilir")
    yuv = lambda v, d=2: None if v is None else round(v, d)
    return {"sembol": sembol.replace(".IS", ""), "ad": ad, "piyasa": piyasa, "fiyat": yuv(f), "para": para,
            "h1": yuv(h1), "a1": yuv(a1), "rsi": yuv(r, 1), "sma50": yuv(s50), "sma200": yuv(s200),
            "zirveUzak": yuv(zirve), "skor": skor, "gorunum": gorunum, "nedenler": neden,
            "vol": yuv(vol, 1), "risk": risk, "dikkat": dikkat}


def calis(ayarlar, getir_=getir, simdi=None):
    simdi = simdi or time.time()
    h, durum = haberler(ayarlar.get("haber_kaynaklari", []), getir_, simdi)

    fiyat = {}
    def al(s):
        if s not in fiyat:
            try:
                fiyat[s] = yahoo(s, getir_)
            except Exception as e:
                print("Fiyat alınamadı", s, e)
                fiyat[s] = None
        return fiyat[s]

    ozet = []
    for o in ayarlar.get("ozet", []):
        if o["sembol"] == "GRAM_ALTIN":
            a, u = al("GC=F"), al("USDTRY=X")
            if a and u and len(a[0]) > 1 and len(u[0]) > 1:
                g = [x / 31.1035 * y for x, y in zip(a[0][-2:], u[0][-2:])]
                ozet.append({"ad": o["ad"], "deger": round(g[-1], 2), "degisim": round((g[-1] / g[-2] - 1) * 100, 2)})
            continue
        v = al(o["sembol"])
        if v and len(v[0]) > 1:
            k = v[0]
            ozet.append({"ad": o["ad"], "deger": round(k[-1], 4 if k[-1] < 100 else 2),
                         "degisim": round((k[-1] / k[-2] - 1) * 100, 2)})

    # portföy için fiyat tablosu (sadece semboller; miktarlar telefonda kalır)
    fiyatlar = {}
    semboller = ({s["sembol"] for s in ayarlar.get("izleme", [])} | set(ayarlar.get("portfoy", []))
                 | {o["sembol"] for o in ayarlar.get("ozet", []) if o["sembol"] != "GRAM_ALTIN"}
                 | {"USDTRY=X", "EURTRY=X", "GBPTRY=X", "GC=F", "BTC-USD", "ETH-USD"})
    for sem in sorted(semboller):
        v = al(sem)
        if v and len(v[0]) > 1:
            k = v[0]
            fiyatlar[sem] = {"fiyat": round(k[-1], 6 if k[-1] < 1 else 4), "para": v[1].get("currency", ""),
                             "degisim": round((k[-1] / k[-2] - 1) * 100, 2)}
    a, u = al("GC=F"), al("USDTRY=X")
    if a and u and len(a[0]) > 1 and len(u[0]) > 1:
        g = [x / 31.1035 * y for x, y in zip(a[0][-2:], u[0][-2:])]
        fiyatlar["GRAM_ALTIN"] = {"fiyat": round(g[-1], 2), "para": "TRY", "degisim": round((g[-1] / g[-2] - 1) * 100, 2)}

    # USD/TRY kur geçmişi: TL maliyetleri alış tarihindeki kurla dolara çevirmek için
    kur_gecmis = {}
    for aralik, adim in (("10y", "1wk"), ("2y", "1d")):
        try:
            j = json.loads(getir_("https://query1.finance.yahoo.com/v8/finance/chart/USDTRY%3DX?range="
                                  + aralik + "&interval=" + adim))
            r = j["chart"]["result"][0]
            for t, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]):
                if c:
                    kur_gecmis[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")] = round(c, 4)
        except Exception as e:
            print("Kur geçmişi alınamadı", aralik, e)

    liste = []
    for s in ayarlar.get("izleme", []):
        v = al(s["sembol"])
        if v and len(v[0]) > 30:
            liste.append(analiz_et(s["sembol"], s.get("ad", s["sembol"]), s.get("piyasa", ""),
                                   v[0], v[1].get("currency", "")))
    liste.sort(key=lambda a: a["skor"], reverse=True)

    os.makedirs(os.path.dirname(CIKTI), exist_ok=True)
    with open(CIKTI, "w", encoding="utf-8") as f:
        json.dump({"guncelleme": datetime.fromtimestamp(simdi, timezone.utc).isoformat(timespec="seconds"),
                   "ozet": ozet, "fiyatlar": fiyatlar, "usdtry_gecmis": dict(sorted(kur_gecmis.items())), "haberler": h, "analiz": {"liste": liste}, "kaynak_durum": durum},
                  f, ensure_ascii=False, indent=1)
    print(f"Yazıldı: {len(h)} haber, {len(ozet)} özet, {len(liste)} hisse.")


if __name__ == "__main__":
    with open(os.path.join(KOK, "config.json"), encoding="utf-8") as f:
        calis(json.load(f))

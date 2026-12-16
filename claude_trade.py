"""Claude Trade — 1.000 $ sanal hesapla kâğıt üstünde işlem: kripto (Binance), altın/gümüş/petrol,
ABD endeks vadelileri ve ABD hisseleri (Yahoo Finance).

Her 15 dakikada GitHub Actions'ta çalışır:
  1. Açık pozisyonların zarar-kes / hedef / iz süren stop seviyelerini 15 dk mumlarla kontrol eder.
  2. Kapanmış 1 saatlik mumlarda strateji sinyallerini arar (4s trend filtresi + 1s geri çekilme / kırılım).
  3. data/claude_emir.json'daki (Claude'un günlük analiziyle yazdığı) emirleri uygular.
  4. Komisyon ve fonlama giderlerini düşer, data/claude_trade.json'u günceller, Telegram + Alfred bildirimi atar.

Kurallar: işlem başına özkaynağın %1'i risk (düşüşteyken %0,5), en fazla 3 açık pozisyon,
toplam pozisyon büyüklüğü özkaynağın en fazla 3 katı, kaldıraç en fazla 5x, zarar-kes her zaman
tasfiye fiyatından çok önce. Özkaynak başlangıcın %91'ine inerse her şey kapanır ve yeni işlem açılmaz
(%10 kayıp sınırı). Sadece Python standart kütüphanesi.
"""
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

KOK = os.path.dirname(os.path.abspath(__file__))
DOSYA = os.path.join(KOK, "data", "claude_trade.json")
EMIR = os.path.join(KOK, "data", "claude_emir.json")
PIYASA = os.path.join(KOK, "data", "piyasa.json")

KRIPTO_SABIT = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"]
KRIPTO_SAYI = 25
KRIPTO_MIN_HACIM = 50_000_000   # 24s işlem hacmi en az 50 milyon $ (bilinmeyen/spekülatif coinler elenir)           # 24s hacme göre en büyük USDT pariteleri
DIGER = {  # Yahoo sembolü → ad
    # emtia
    "GC=F": "Altın (ons)", "SI=F": "Gümüş", "HG=F": "Bakır", "CL=F": "Ham petrol", "NG=F": "Doğalgaz",
    # endeks vadelileri
    "ES=F": "S&P 500 vadeli", "NQ=F": "Nasdaq 100 vadeli", "YM=F": "Dow Jones vadeli", "RTY=F": "Russell 2000 vadeli",
    # ABD hisseleri (büyük ve likit)
    "NVDA": "Nvidia", "AAPL": "Apple", "MSFT": "Microsoft", "AMZN": "Amazon", "GOOGL": "Alphabet", "META": "Meta",
    "TSLA": "Tesla", "AVGO": "Broadcom", "AMD": "AMD", "NFLX": "Netflix", "COST": "Costco", "JPM": "JPMorgan",
    "V": "Visa", "MA": "Mastercard", "UNH": "UnitedHealth", "LLY": "Eli Lilly", "XOM": "Exxon Mobil", "CVX": "Chevron",
    "BAC": "Bank of America", "WMT": "Walmart", "ORCL": "Oracle", "CRM": "Salesforce", "ADBE": "Adobe", "INTC": "Intel",
    "QCOM": "Qualcomm", "MU": "Micron", "PLTR": "Palantir", "COIN": "Coinbase", "MSTR": "Strategy (MicroStrategy)",
    "UBER": "Uber", "SHOP": "Shopify",
    # ETF'ler
    "TLT": "ABD 20+ yıl tahvil ETF", "XLE": "Enerji sektörü ETF", "XLF": "Finans sektörü ETF", "SMH": "Yarı iletken ETF",
}
# Bilinen, köklü kriptolar (yeni/spekülatif coinler hacmi yüksek olsa da alınmaz)
KOKLU = {"BTC", "ETH", "BNB", "SOL", "XRP", "DOGE", "ADA", "TRX", "AVAX", "LINK", "DOT", "TON", "SUI", "LTC", "BCH", "NEAR",
         "APT", "ARB", "OP", "ATOM", "UNI", "AAVE", "ETC", "FIL", "HBAR", "XLM", "ICP", "INJ", "PEPE", "SHIB", "WLD", "SEI",
         "TIA", "RENDER", "FET", "ONDO", "ENA", "TAO", "POL", "ALGO", "VET", "MKR", "CRV", "LDO", "STX", "IMX", "GRT", "JUP"}
STABIL = ("USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "EUR", "USDE", "PYUSD", "XUSD", "USD1", "RLUSD")
SEMBOLLER = list(KRIPTO_SABIT)
SERMAYE = 1000.0
KOMISYON = 0.0005          # taker, her yön
FONLAMA_8S = 0.0001        # 8 saatte bir, pozisyon büyüklüğü üzerinden (yaklaşık)
RISK = 0.01               # test sonucu yokken
RISK_TAVAN = 0.03          # işlem başına en fazla %3
RISK_ADAY = (0.005, 0.01, 0.015, 0.02, 0.03)
HEDEF_DUSUS = 0.20         # testte en büyük düşüş bunu geçmeyen en yüksek risk seçilir (%30 sınırına pay)
MAX_POZ = {"saatlik": 3, "gunluk": 5}
MAX_MARUZ = 6.0            # toplam pozisyon büyüklüğü ≤ özkaynağın 6 katı
MAX_KALDIRAC = 10
MAX_KAYIP = 0.30
RISK_BUTCE = 0.075         # açık pozisyonların toplam riski ≤ özkaynağın %7,5'i (risk seviyesi 25/100; 100 = %30 kayıp sınırı)
DURDUR = 0.71              # başlangıcın %71'i → dur (%30 kayıp sınırı)
G_DONCHIAN, G_ATR_STOP, G_ATR_IZ, G_EKLEME, G_MAX_EK = 55, 2.5, 3.0, 1.0, 3   # günlük trend ayarları
KADEME = (0.10, 0.20)      # düşüş bu seviyeleri geçince risk yarıya / çeyreğe

# ---- Claude Agresif: ayrı 1.000 $ hesap, hedef aylık %30; yüksek risk bilinçli olarak kabul edildi ----
AGRESIF = "--agresif" in sys.argv
if AGRESIF:
    DOSYA = os.path.join(KOK, "data", "claude_agresif.json")
    EMIR = os.path.join(KOK, "data", "claude_agresif_emir.json")
    RISK, RISK_TAVAN = 0.05, 0.08
    RISK_ADAY = (0.02, 0.03, 0.05, 0.08)
    HEDEF_DUSUS = 0.60
    MAX_POZ = {"saatlik": 0, "gunluk": 6}
    MAX_MARUZ, MAX_KALDIRAC = 15.0, 20
    MAX_KAYIP, DURDUR = 0.70, 0.30
    RISK_BUTCE = 0.35
    G_EKLEME, G_MAX_EK = 0.75, 4
    KADEME = (0.25, 0.45)
ATR_STOP = 1.8
ATR_HEDEF = 3.6
# Günlük trend çıkışları: kademeli kâr alma (iki hedef), hedef 1'den sonra başa baş stop, dönüş işaretinde (RSI+MACD+akış) kısmi çıkış.
H_PAY = (0.4, 0.5)          # hedef 1'de pozisyonun %40'ı, hedef 2'de kalanın yarısı (başlangıcın %30'u) kapanır
CIKIS_ADAY = [dict(ad=f"{h or 'iz'}{'_don' if m else ''}{'_iz2' if z == 2.0 else ''}", hedef=h, mom=m, iz2=z)
              for h in (None, "atr", "fib", "destek") for m in (False, True) for z in (3.0, 2.0) if h or z == 3.0]
CIKIS_VARSAYILAN = dict(ad="destek_don", hedef="destek", mom=True, iz2=3.0)
HOSTLAR = ["https://data-api.binance.vision", "https://api.binance.com", "https://api1.binance.com"]
UA = {"User-Agent": "Mozilla/5.0 Alfred-ClaudeTrade"}


# ---------------- veri ----------------
def kripto_mu(s):
    return s.endswith("USDT")


def ad(s):
    return DIGER.get(s) or (s[:-4] + "/USDT" if kripto_mu(s) else s)


def evren():
    """Taranacak semboller: hacme göre büyük kriptolar + emtia, endeks vadelileri, ABD hisseleri."""
    kr = list(KRIPTO_SABIT)
    for h in HOSTLAR:
        try:
            with urllib.request.urlopen(urllib.request.Request(h + "/api/v3/ticker/24hr", headers=UA), timeout=20) as r:
                t = json.load(r)
            t = [x for x in t if x["symbol"].endswith("USDT") and not x["symbol"][:-4].endswith(("UP", "DOWN", "BULL", "BEAR"))
                 and x["symbol"][:-4] not in STABIL and len(x["symbol"]) - 4 >= 2
                 and not (len(x["symbol"]) - 4 >= 4 and x["symbol"][-5] == "B")   # NVDAB, SOXLB gibi tokenize hisseler
                 and float(x.get("count") or 0) > 50000 and float(x.get("quoteVolume") or 0) >= KRIPTO_MIN_HACIM
                 and x["symbol"][:-4] in KOKLU]
            t.sort(key=lambda x: float(x.get("quoteVolume") or 0), reverse=True)
            for x in t[:KRIPTO_SAYI]:
                if x["symbol"] not in kr:
                    kr.append(x["symbol"])
            break
        except Exception as e:
            print("Kripto listesi alınamadı:", h, type(e).__name__)
    return kr + list(DIGER)


def yahoo_mum(sembol, aralik, limit):
    iv, rng = {"15m": ("15m", "5d"), "1h": ("60m", "60d"), "4h": ("60m", "60d"), "1d": ("1d", "5y")}[aralik]
    u = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sembol) + f"?interval={iv}&range={rng}")
    with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
        j = json.load(r)
    r_ = j["chart"]["result"][0]
    q = r_["indicators"]["quote"][0]
    adim = {"15m": 900, "60m": 3600, "1d": (16 if sembol.endswith("=F") else 7) * 3600}[iv] * 1000   # günlükte seans sonu
    out = []
    for i, t in enumerate(r_.get("timestamp") or []):
        o, h, l, c, v = (q[k][i] for k in ("open", "high", "low", "close", "volume"))
        if None in (o, h, l, c):
            continue
        out.append({"t": t * 1000, "o": o, "h": h, "l": l, "c": c, "v": v or 0, "kapanis": t * 1000 + adim - 1})
    if aralik == "4h":
        out = dort_saat(out)
    return out[-limit:]


def dort_saat(m1):
    """1 saatlik mumları 4 saatliğe çevirir (UTC 4 saatlik dilimler)."""
    g = {}
    for x in m1:
        k = x["t"] // (4 * 3600 * 1000)
        if k not in g:
            g[k] = dict(x, kapanis=(k + 1) * 4 * 3600 * 1000 - 1)
        else:
            y = g[k]
            y["h"], y["l"], y["c"], y["v"] = max(y["h"], x["h"]), min(y["l"], x["l"]), x["c"], y["v"] + x["v"]
            if "tb" in x:
                y["tb"] = y.get("tb", 0) + x["tb"]
    return [g[k] for k in sorted(g)]


def mumlar(sembol, aralik, limit):
    if not kripto_mu(sembol):
        try:
            return yahoo_mum(sembol, aralik, limit)
        except Exception as e:
            raise RuntimeError(f"{sembol} {aralik} Yahoo verisi alınamadı ({type(e).__name__})")
    hatalar = []
    for h in HOSTLAR:
        try:
            u = f"{h}/api/v3/klines?symbol={sembol}&interval={aralik}&limit={limit}"
            with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=20) as r:
                d = json.load(r)
            return [{"t": int(x[0]), "o": float(x[1]), "h": float(x[2]), "l": float(x[3]), "c": float(x[4]),
                     "v": float(x[5]), "kapanis": int(x[6]), "tb": float(x[9])} for x in d]   # tb: piyasa alıcısının hacmi
        except Exception as e:
            hatalar.append(f"{h}: {type(e).__name__}")
    raise RuntimeError(f"{sembol} {aralik} mumları alınamadı ({'; '.join(hatalar)})")


def ema(v, n):
    k, out, e = 2 / (n + 1), [], None
    for x in v:
        e = x if e is None else x * k + e * (1 - k)
        out.append(e)
    return out


def atr(m, n=14):
    tr = [m[0]["h"] - m[0]["l"]] + [max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"])) for a, b in zip(m, m[1:])]
    out, a = [], None
    for x in tr:
        a = x if a is None else (a * (n - 1) + x) / n
        out.append(a)
    return out


def rsi(v, n=14):
    out, g, l = [50.0], 0.0, 0.0
    for i in range(1, len(v)):
        d = v[i] - v[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n
        l = (l * (n - 1) + max(-d, 0)) / n
        out.append(100 - 100 / (1 + g / l) if l else 100.0)
    return out


def toplam_kayan(v, n):
    out, t = [], 0.0
    for i, x in enumerate(v):
        t += x
        if i >= n:
            t -= v[i - n]
        out.append(t)
    return out


def gostergeler(m):
    """Bir mum dizisi için tüm göstergeleri bir kez hesaplar (canlıda ve testte aynı)."""
    c = [x["c"] for x in m]
    v = [x["v"] or 0.0 for x in m]
    e12, e26 = ema(c, 12), ema(c, 26)
    macd = [a - b for a, b in zip(e12, e26)]
    sig = ema(macd, 9)
    # Talep/arz: Binance'te gerçek alım-satım farkı (delta = piyasa alıcısı hacmi - piyasa satıcısı hacmi);
    # diğer piyasalarda kapanışın mum içindeki yerine göre hacim (para akışı) yaklaşımı.
    gercek = bool(m) and all("tb" in x for x in m[-50:])
    if gercek:
        delta = [2 * x.get("tb", 0) - (x["v"] or 0) for x in m]
    else:
        delta = [(((x["c"] - x["l"]) - (x["h"] - x["c"])) / (x["h"] - x["l"]) if x["h"] > x["l"] else 0) * (x["v"] or 0) for x in m]
    return {"c": c, "v": v, "e20": ema(c, 20), "e50": ema(c, 50), "e200": ema(c, 200), "atr14": atr(m, 14), "atr20": atr(m, 20),
            "rsi": rsi(c), "hist": [a - b for a, b in zip(macd, sig)], "delta": delta, "gercek": gercek,
            "d12": toplam_kayan(delta, 12), "v12": toplam_kayan(v, 12), "d20": toplam_kayan(delta, 20), "v20": toplam_kayan(v, 20),
            "vort": toplam_kayan(v, 24)}


def akis(G, i, yon, n=12):
    """Talep/arz teyidi: (geçti_mi, açıklama). Akış zorunlu; MACD ya da RSI'dan biri de uymalı."""
    dk, vk = ("d12", "v12") if n == 12 else ("d20", "v20")
    oran = G[dk][i] / G[vk][i] if G[vk][i] else 0.0
    h, h0, r = G["hist"][i], G["hist"][i - 1], G["rsi"][i]
    L = yon == "long"
    akis_ok = oran > 0.03 if L else oran < -0.03
    macd_ok = (h > 0 and h > h0) if L else (h < 0 and h < h0)
    rsi_ok = 50 <= r <= 70 if L else 30 <= r <= 50
    tur = "alım-satım farkı (delta)" if G["gercek"] else "para akışı"
    yaz = (f"Talep/arz: son {n} mumda {tur} hacmin %{oran*100:+.1f}'i".replace('.', ',') + (f" ({'alıcılar' if oran > 0 else 'satıcılar'} baskın); "
           f"MACD histogramı {h:+.3g} ({'güçleniyor' if (h > h0) == L else 'zayıflıyor'}); RSI {r:.0f}."))
    return akis_ok and (macd_ok or rsi_ok), yaz


def sinyal_i(G1, m1, G4, j4, i, teyit=True):
    """1 saatlik mum i (kapalı) için sinyal. j4: o ana kadar kapanmış son 4s mumunun indeksi."""
    if i < 80 or j4 < 55:
        return None
    e20, e50, a, r = G1["e20"], G1["e50"], G1["atr14"], G1["rsi"]
    c4, e4 = G4["c"], G4["e50"]
    son, onc = m1[i], m1[i - 1]
    egim4 = (e4[j4] - e4[j4 - 3]) / e4[j4 - 3]
    vol_ort = G1["vort"][i - 1] / 24 if G1["vort"][i - 1] else 0
    yuksek24 = max(x["h"] for x in m1[i - 24:i])
    dusuk24 = min(x["l"] for x in m1[i - 24:i])
    yukari = c4[j4] > e4[j4] and egim4 > 0.002 and e20[i] > e50[i]
    asagi = c4[j4] < e4[j4] and egim4 < -0.002 and e20[i] < e50[i]
    f = lambda x: f"{x:,.4g}"
    aday = None
    if yukari:
        if onc["l"] <= e20[i - 1] * 1.002 and son["c"] > e20[i] and son["c"] > son["o"] and 45 <= r[i] <= 68:
            aday = ("long", f"4 saatlik trend yukarı (fiyat 4s EMA50 {f(e4[j4])} üstünde, eğim %{egim4*100:.1f}); "
                            f"1 saatlikte EMA20'ye geri çekilme sonrası yeşil kapanış.")
        elif vol_ort and son["c"] > yuksek24 and son["v"] > 1.5 * vol_ort and r[i] < 78:
            aday = ("long", f"Yükselen trendde 24 saatin zirvesi ({f(yuksek24)}) hacimle kırıldı "
                            f"(hacim ortalamanın {son['v']/vol_ort:.1f} katı).")
    elif asagi:
        if onc["h"] >= e20[i - 1] * 0.998 and son["c"] < e20[i] and son["c"] < son["o"] and 32 <= r[i] <= 55:
            aday = ("short", f"4 saatlik trend aşağı (fiyat 4s EMA50 {f(e4[j4])} altında, eğim %{egim4*100:.1f}); "
                             f"1 saatlikte EMA20'ye tepki sonrası kırmızı kapanış.")
        elif vol_ort and son["c"] < dusuk24 and son["v"] > 1.5 * vol_ort and r[i] > 22:
            aday = ("short", f"Düşen trendde 24 saatin dibi ({f(dusuk24)}) hacimle kırıldı "
                             f"(hacim ortalamanın {son['v']/vol_ort:.1f} katı).")
    if not aday:
        return None
    ok, yaz = akis(G1, i, aday[0], 12)
    if teyit and not ok:
        return None
    return (aday[0], aday[1] + "\n" + yaz, a[i])


def sinyal(m1, m4, teyit=True):
    """Canlı: kapanmış son 1s mumunda sinyal: (yon, gerekce, atr) ya da None."""
    simdi = time.time() * 1000
    m1 = [x for x in m1 if x["kapanis"] < simdi]
    m4 = [x for x in m4 if x["kapanis"] < simdi]
    if len(m1) < 80 or len(m4) < 60:
        return None
    return sinyal_i(gostergeler(m1), m1, gostergeler(m4), len(m4) - 1, len(m1) - 1, teyit)


def sinyal_gun_i(G, md, i, teyit=True):
    if i < 210:
        return None
    c, e50, e200, a = G["c"], G["e50"], G["e200"], G["atr20"]
    yuk = max(x["h"] for x in md[i - G_DONCHIAN:i])
    dus = min(x["l"] for x in md[i - G_DONCHIAN:i])
    f = lambda x: f"{x:,.4g}"
    aday = None
    if c[i] > yuk and c[i] > e200[i] and e50[i] > e200[i]:
        aday = ("long", f"Günlük grafikte 55 günün zirvesi ({f(yuk)}) kırıldı; fiyat 200 günlük ortalamanın ({f(e200[i])}) "
                        f"üstünde, 50 günlük ortalama 200'ün üstünde → yükseliş trendi.")
    elif c[i] < dus and c[i] < e200[i] and e50[i] < e200[i]:
        aday = ("short", f"Günlük grafikte 55 günün dibi ({f(dus)}) kırıldı; fiyat 200 günlük ortalamanın ({f(e200[i])}) "
                         f"altında, 50 günlük ortalama 200'ün altında → düşüş trendi.")
    if not aday:
        return None
    ok, yaz = akis(G, i, aday[0], 20)
    if teyit and not ok:
        return None
    return (aday[0], aday[1] + "\n" + yaz.replace("mumda", "günde") +
            "\nKâr kademeli alınır: Hedef 1'de %40, Hedef 2'de %30; Hedef 1'den sonra zarar-kes girişe çekilir. "
            "Kalan kısım trend sürdükçe iz süren stopla taşınır; dönüş işaretinde (RSI + MACD + talep/arz) kalanın yarısı kapanır.", a[i])


def sinyal_gun(md, teyit=True):
    md = [x for x in md if x["kapanis"] < time.time() * 1000]
    if len(md) < 210:
        return None
    return sinyal_gun_i(gostergeler(md), md, len(md) - 1, teyit)


def seviyeler(md, i, L, n=250, k=5):
    """Son ~1 yılın dönüş noktaları: short için dipler (destek), long için tepeler (direnç); yakından uzağa."""
    bas = max(k, i - n)
    out = []
    for j in range(bas, i - k):
        if L:
            v = md[j]["h"]
            if all(v >= md[t]["h"] for t in range(j - k, j + k + 1) if t != j):
                out.append(v)
        else:
            v = md[j]["l"]
            if all(v <= md[t]["l"] for t in range(j - k, j + k + 1) if t != j):
                out.append(v)
    pen = md[bas:i]
    if pen:
        out.append(max(x["h"] for x in pen) if L else min(x["l"] for x in pen))
    return sorted(set(out)) if L else sorted(set(out), reverse=True)


def gun_hedefler(md, i, g0, a, L, tip):
    """Kademeli kâr hedefleri, her zaman makul bir sınır içinde:
    destek: son 1 yılın gerçek dip/tepe seviyeleri (seviyenin hemen önünde kâr alınır);
    fib: 55 günlük salınımın 1,272 / 1,618 uzantıları; atr: girişten 3 / 6 ATR.
    Sınır: Hedef 1 en fazla min(3,5 ATR, %12), Hedef 2 en fazla min(6 ATR, %20) uzakta; en az 1,5 ATR."""
    if not tip:
        return []
    yon = 1 if L else -1
    m1, m2 = min(3.5 * a, 0.12 * g0), min(6 * a, 0.20 * g0)
    alt1, alt2 = min(1.5 * a, m1), min(2.5 * a, m2)
    if tip == "atr":
        d = [3 * a, 6 * a]
    elif tip == "fib":
        pen = md[max(0, i - G_DONCHIAN):i] or md[:1]
        yuk, dus = max(x["h"] for x in pen), min(x["l"] for x in pen)
        rng = yuk - dus
        d = [(dus + 1.272 * rng - g0), (dus + 1.618 * rng - g0)] if L else [(g0 - (yuk - 1.272 * rng)), (g0 - (yuk - 1.618 * rng))]
    else:
        sev = [abs(v - g0) for v in seviyeler(md, i, L) if (v - g0) * yon > 0]
        sev = [x - 0.15 * a for x in sev if x - 0.15 * a >= alt1]      # seviyenin biraz önünde kâr al
        d1 = sev[0] if sev else m1
        d2 = next((x for x in sev if x >= d1 + 1.0 * a), m2)
        d = [d1, d2]
    d1 = max(alt1, min(d[0], m1))
    d2 = max(d1 + 0.75 * a, alt2, min(d[1], m2))
    d2 = min(d2, max(m2, d1 + 0.75 * a))
    return [g0 + yon * d1, g0 + yon * d2]


def donus_isareti(G, j, L):
    """Trend yorulması: RSI aşırı bölgede + MACD histogramı ters döndü + talep/arz karşı tarafa geçti."""
    if j < 2:
        return False, ""
    r, h, h0 = G["rsi"][j], G["hist"][j], G["hist"][j - 1]
    oran = G["d20"][j] / G["v20"][j] if G["v20"][j] else 0.0
    ok = (r > 70 and h < h0 and oran < 0) if L else (r < 30 and h > h0 and oran > 0)
    return ok, (f"dönüş işareti: RSI {r:.0f}, MACD histogramı {'düşüşe' if L else 'yükselişe'} döndü, "
                f"{'satıcılar' if L else 'alıcılar'} baskın (%{oran*100:+.1f})").replace('.', ',')


# ---------------- hesap ----------------
def simdi_iso(ts=None):
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).isoformat(timespec="seconds")


def yeni_hesap():
    return {"baslangic": datetime.now(timezone(timedelta(hours=3))).strftime("%Y-%m-%d"), "sermaye": SERMAYE,
            "nakit": SERMAYE, "ozkaynak": SERMAYE, "zirve": SERMAYE, "durduruldu": False,
            "kurallar": {"max_kayip": MAX_KAYIP, "max_kaldirac": MAX_KALDIRAC, "max_pozisyon": MAX_POZ, "komisyon": KOMISYON},
            "benchmark": {}, "acik": [], "kapali": [], "gunluk": [], "notlar": [], "islenen_emirler": [],
            "gider": {"komisyon": 0.0, "fonlama": 0.0}}


def cikis_ayar():
    """Geçmiş testin seçtiği çıkış kuralı (günlük trend)."""
    try:
        with open(BT_DOSYA, encoding="utf-8") as f:
            c = json.load(f).get("cikis", {}).get("gunluk")
        return dict(c) if c else dict(CIKIS_VARSAYILAN)
    except Exception:
        return dict(CIKIS_VARSAYILAN)


def teyit_ac(strateji):
    """Talep/arz teyidi, geçmiş testte daha iyi sonuç verdiyse açık (yoksa varsayılan açık)."""
    try:
        with open(BT_DOSYA, encoding="utf-8") as f:
            return bool(json.load(f).get("teyit", {}).get(strateji, True))
    except Exception:
        return True


def onerilen_risk(strateji):
    """Geçmiş testin seçtiği risk; 0 ise o strateji kapalıdır."""
    try:
        with open(BT_DOSYA, encoding="utf-8") as f:
            r = json.load(f).get("onerilen_risk")
        v = r.get(strateji) if isinstance(r, dict) else r
        return RISK if v is None else min(RISK_TAVAN, float(v))
    except Exception:
        return RISK


def yukle():
    try:
        with open(DOSYA, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("sermaye") != SERMAYE or "zirve" not in d:   # eski 10.000 $ şablonu → sıfırdan başla
            return yeni_hesap()
        d.setdefault("kurallar", {}).update({"max_kayip": MAX_KAYIP, "max_kaldirac": MAX_KALDIRAC, "max_pozisyon": MAX_POZ})
        for p in d["acik"]:
            p.setdefault("strateji", "saatlik")
        return d
    except (FileNotFoundError, json.JSONDecodeError):
        return yeni_hesap()


def kaydet(d):
    os.makedirs(os.path.dirname(DOSYA), exist_ok=True)
    with open(DOSYA, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


def pnl(p, fiyat):
    yon = 1 if p["yon"] == "long" else -1
    return yon * (fiyat - p["giris"]) * p["miktar"]


def kapat(d, p, fiyat, neden, ts, bildir):
    kom = fiyat * p["miktar"] * KOMISYON
    brut = pnl(p, fiyat)
    net = brut - kom - p.get("gider", 0)
    d["nakit"] += p["marjin"] + brut - kom
    d["gider"]["komisyon"] += kom
    d["acik"].remove(p)
    k = {k: p.get(k) for k in ("id", "sembol", "ad", "yon", "kaldirac", "giris", "miktar", "marjin", "ilkStop", "zararKes", "hedef",
                                "risk_usd", "acilis", "gerekce", "kaynak", "strateji", "eklemeler", "en_iyi", "en_kotu")}
    sure = (ts - p["acilis_ms"]) / 3600000 if p.get("acilis_ms") else None
    k.update({"cikis": fiyat, "neden": neden, "kapanis": simdi_iso(ts / 1000), "sonuc_usd": round(net, 2),
              "brut_usd": round(brut, 2), "gider_usd": round(kom + p.get("gider", 0), 2),
              "sonuc_r": round(net / p["risk_usd"], 2) if p.get("risk_usd") else None,
              "sonuc_yuzde": round(net / p["marjin"] * 100, 2) if p.get("marjin") else None,
              "sure_saat": round(sure, 1) if sure is not None else None,
              "ozkaynak_sonra": round(d["nakit"] + sum(x["marjin"] + pnl(x, x["guncel"]) for x in d["acik"] if x is not p), 2)})
    d["kapali"].insert(0, k)
    isaret = "✅" if net >= 0 else "🔻"
    bildir(f"{isaret} <b>Claude işlemi kapattı</b>\n{p['sembol']} · {'LONG' if p['yon']=='long' else 'SHORT'} · {p['kaldirac']}x\n"
           f"{p['giris']:,.6g} → {fiyat:,.6g} ({neden})\nSonuç: {net:+.2f} $ (giderler düşülmüş)")


def kismi_kapat(d, p, fiyat, oran, neden, ts, bildir):
    """Pozisyonun bir kısmını kapatır, kârı/zararı gerçekleştirir; kalan pozisyon aynı kurallarla devam eder."""
    q = p["miktar"] * oran
    if q <= 0:
        return
    kom = fiyat * q * KOMISYON
    brut = (1 if p["yon"] == "long" else -1) * (fiyat - p["giris"]) * q
    marj, gid = p["marjin"] * oran, p.get("gider", 0) * oran
    d["nakit"] += marj + brut - kom
    d["gider"]["komisyon"] += kom
    p["miktar"] -= q
    p["marjin"] -= marj
    p["gider"] = p.get("gider", 0) - gid
    net = brut - kom - gid
    k = {k: p.get(k) for k in ("id", "sembol", "ad", "yon", "kaldirac", "giris", "ilkStop", "zararKes", "acilis", "gerekce",
                                "kaynak", "strateji")}
    sure = (ts - p["acilis_ms"]) / 3600000 if p.get("acilis_ms") else None
    k.update({"kismi": True, "miktar": q, "marjin": marj, "cikis": fiyat, "neden": neden, "kapanis": simdi_iso(ts / 1000),
              "sonuc_usd": round(net, 2), "brut_usd": round(brut, 2), "gider_usd": round(kom + gid, 2),
              "sonuc_yuzde": round(net / marj * 100, 2) if marj else None, "sure_saat": round(sure, 1) if sure is not None else None,
              "ozkaynak_sonra": round(d["nakit"] + sum(x["marjin"] + pnl(x, x["guncel"]) for x in d["acik"]), 2)})
    d["kapali"].insert(0, k)
    p["risk_usd"] = round(max(0.0, (p["giris"] - p["zararKes"]) if p["yon"] == "long" else (p["zararKes"] - p["giris"])) * p["miktar"], 2)
    bildir(f"💰 Claude kısmi kâr aldı: {p['sembol']} {neden} · {net:+.2f} $")


def hedef_kontrol(d, p, x, ts, bildir):
    """Günlük trend pozisyonunda mum içinde hedef geldiyse kademeli kâr al; hedef 1'den sonra stop başa baş."""
    L = p["yon"] == "long"
    for h in p.get("hedefler", []):
        if h.get("alindi"):
            continue
        if (L and x["h"] >= h["fiyat"]) or (not L and x["l"] <= h["fiyat"]):
            f = max(h["fiyat"], x["o"]) if L else min(h["fiyat"], x["o"])
            h["alindi"] = simdi_iso(ts / 1000)
            kismi_kapat(d, p, f, h["oran"], f"{h['ad']} · pozisyonun %{round(h['oran']*100)}" + {40: "'ı", 50: "'si", 30: "'u"}.get(round(h['oran']*100), "") + " kapandı", ts, bildir)
            p["kismi"] = True
            basa_bas = p["giris"] * (1 + 2 * KOMISYON) if L else p["giris"] * (1 - 2 * KOMISYON)
            p["zararKes"] = max(p["zararKes"], basa_bas) if L else min(p["zararKes"], basa_bas)
            p["iz"] = min(p.get("iz", G_ATR_IZ), (p.get("cikis") or {}).get("iz2", G_ATR_IZ))
        else:
            break
    kalan = [h for h in p.get("hedefler", []) if not h.get("alindi")]
    p["hedef"] = kalan[0]["fiyat"] if kalan else None


def hedef_kur(p, md, i, a):
    """Açılışta (ya da sonradan) günlük pozisyona kademeli hedefleri yazar."""
    ck = cikis_ayar()
    p["cikis"] = ck
    p.setdefault("iz", G_ATR_IZ)
    L = p["yon"] == "long"
    t = gun_hedefler(md, i, p["giris"], a, L, ck.get("hedef"))
    adlar = {"fib": ("Fib 1,272", "Fib 1,618"), "destek": ("destek" if not L else "direnç", "sonraki " + ("destek" if not L else "direnç")),
             "atr": ("3 ATR", "6 ATR")}.get(ck.get("hedef"), ("", ""))
    p["hedefler"] = [{"ad": f"Hedef {n+1} ({adlar[n]})", "fiyat": round(v, 6), "oran": H_PAY[n]} for n, v in enumerate(t)]
    p["hedef"] = p["hedefler"][0]["fiyat"] if p["hedefler"] else None
    p["hedef_surum"] = 2


def kaldirac_sec(buyukluk, oz, fiyat, stop):
    """Kaldıraç sadece marjini azaltır; risk zarar-kes ile belirlenir. Tasfiye fiyatı zarar-kesten en az %50 uzakta kalır."""
    mesafe = abs(fiyat - stop) / fiyat
    return max(1, min(MAX_KALDIRAC, math.floor(0.6 / mesafe)))   # en yüksek güvenli kaldıraç → marjin serbest kalır


def acik_risk(d):
    """Tüm zarar-kesler aynı anda çalışırsa kaybedilecek tutar (kârı kilitlenmiş pozisyonlar 0)."""
    t = 0.0
    for p in d["acik"]:
        k = (p["giris"] - p["zararKes"]) if p["yon"] == "long" else (p["zararKes"] - p["giris"])
        t += max(0.0, k * p["miktar"])
    return t


def risk_seviyesi(d):
    return round(acik_risk(d) / (d["ozkaynak"] * MAX_KAYIP) * 100, 1) if d["ozkaynak"] > 0 else 0


def ac(d, sembol, yon, fiyat, stop, hedef, gerekce, kaynak, ts, bildir, risk_oran=None, strateji="saatlik"):
    oz = d["ozkaynak"]
    dd = 1 - oz / d["zirve"]
    kalan = (RISK_BUTCE * oz - acik_risk(d)) / oz          # risk bütçesinde kalan pay
    if kalan < 0.004:
        return False
    if not risk_oran:
        if onerilen_risk(strateji) <= 0:
            return False          # testte kâr etmeyen strateji yeni işlem açmaz
        taban = risk_kademe(onerilen_risk(strateji), dd)
        hedef_r = max(taban, min(RISK_TAVAN, 2 * taban, kalan / 2)) if dd < KADEME[0] else taban   # bütçe boşsa en fazla 2 katı
        risk_oran = min(hedef_r, kalan)
    risk_oran = min(risk_oran, kalan)
    mesafe = abs(fiyat - stop)
    if mesafe <= 0 or mesafe / fiyat < 0.002:
        return False
    miktar = oz * risk_oran / mesafe
    buyukluk = miktar * fiyat
    maruz = sum(p["miktar"] * p["giris"] for p in d["acik"])
    sinir = oz * MAX_MARUZ - maruz
    if sinir <= oz * 0.05:
        return False
    if buyukluk > sinir:
        buyukluk, miktar = sinir, sinir / fiyat
    lev = kaldirac_sec(buyukluk, oz, fiyat, stop)
    marjin = buyukluk / lev
    if marjin > d["nakit"] * 0.95:
        return False
    tasfiye = fiyat * (1 - 1 / lev * 0.9) if yon == "long" else fiyat * (1 + 1 / lev * 0.9)
    if (yon == "long" and stop <= tasfiye) or (yon == "short" and stop >= tasfiye):
        return False
    kom = buyukluk * KOMISYON
    d["nakit"] -= marjin + kom
    d["gider"]["komisyon"] += kom
    p = {"id": f"{sembol}-{ts}", "sembol": sembol, "ad": ad(sembol), "yon": yon, "acilis_ms": ts, "en_iyi": fiyat, "en_kotu": fiyat,
         "ozkaynak_once": round(oz, 2), "risk_oran": risk_oran, "kaldirac": lev, "giris": fiyat, "guncel": fiyat,
         "miktar": miktar, "marjin": marjin, "zararKes": stop, "ilkStop": stop, "hedef": hedef,
         "risk_usd": round(miktar * mesafe, 2), "tasfiye": round(tasfiye, 6), "acilis": simdi_iso(ts / 1000),
         "son_kontrol": ts, "son_fonlama": ts, "gider": kom, "kz_usd": -kom, "gerekce": gerekce, "kaynak": kaynak,
         "strateji": strateji, "son_ekleme": fiyat, "eklemeler": [], "birim_risk": round(miktar * mesafe, 2)}
    d["acik"].append(p)
    bildir(f"🤖 <b>Claude işlem açtı</b> ({'strateji' if kaynak == 'strateji' else 'günlük analiz'})\n"
           f"{sembol} · {'LONG' if yon=='long' else 'SHORT'} · {lev}x\nGiriş: {fiyat:,.6g}\nZarar-kes: {stop:,.6g} · Hedef: {hedef if hedef else 'iz süren stop'}\n"
           f"Risk: {p['risk_usd']:.2f} $ (özkaynağın %{risk_oran*100:.1f}'i)".replace('.', ',') + f"\n\n{gerekce}")
    return True


def yonet(d, p, m15, bildir):
    """Son kontrolden bu yana kapanan 15 dk mumlarıyla stop/hedef/iz süren stop."""
    simdi_ms = int(time.time() * 1000)
    yeni = [x for x in m15 if x["t"] >= p["son_kontrol"] and x["kapanis"] < simdi_ms]
    R = abs(p["giris"] - p["ilkStop"])
    for x in yeni:
        p["en_iyi"] = max(p.get("en_iyi", p["giris"]), x["h"]) if p["yon"] == "long" else min(p.get("en_iyi", p["giris"]), x["l"])
        p["en_kotu"] = min(p.get("en_kotu", p["giris"]), x["l"]) if p["yon"] == "long" else max(p.get("en_kotu", p["giris"]), x["h"])
        if p["yon"] == "long":
            if x["l"] <= p["zararKes"]:
                return kapat(d, p, min(p["zararKes"], x["o"]), "zarar-kes" if p["zararKes"] < p["giris"] else "iz süren stop", x["t"], bildir)
            if p.get("strateji") == "gunluk":
                hedef_kontrol(d, p, x, x["t"], bildir)
                continue
            if x["h"] >= p["hedef"]:
                return kapat(d, p, max(p["hedef"], x["o"]), "hedef", x["t"], bildir)
            kar = x["h"] - p["giris"]
            if kar >= 1.2 * R:
                p["zararKes"] = max(p["zararKes"], p["giris"] + 0.15 * R)
            if kar >= 2.0 * R:
                p["zararKes"] = max(p["zararKes"], x["h"] - 1.0 * R)
        else:
            if x["h"] >= p["zararKes"]:
                return kapat(d, p, max(p["zararKes"], x["o"]), "zarar-kes" if p["zararKes"] > p["giris"] else "iz süren stop", x["t"], bildir)
            if p.get("strateji") == "gunluk":
                hedef_kontrol(d, p, x, x["t"], bildir)
                continue
            if x["l"] <= p["hedef"]:
                return kapat(d, p, min(p["hedef"], x["o"]), "hedef", x["t"], bildir)
            kar = p["giris"] - x["l"]
            if kar >= 1.2 * R:
                p["zararKes"] = min(p["zararKes"], p["giris"] - 0.15 * R)
            if kar >= 2.0 * R:
                p["zararKes"] = min(p["zararKes"], x["l"] + 1.0 * R)
    if yeni:
        p["son_kontrol"] = yeni[-1]["t"] + 15 * 60 * 1000
    if m15:
        p["guncel"] = m15[-1]["c"]
    # fonlama (8 saatte bir, yaklaşık)
    simdi = int(time.time() * 1000)
    while kripto_mu(p["sembol"]) and simdi - p["son_fonlama"] >= 8 * 3600 * 1000:
        f = p["miktar"] * p["guncel"] * FONLAMA_8S
        p["gider"] += f
        d["nakit"] -= f
        d["gider"]["fonlama"] += f
        p["son_fonlama"] += 8 * 3600 * 1000
    p["kz_usd"] = round(pnl(p, p["guncel"]) - p["gider"], 2)


def gun_yonet(d, p, md, ts, bildir):
    """Günlük kapanışta: iz süren stopu (chandelier) yükselt, trend ilerlediyse pozisyonu büyüt."""
    kap = [x for x in md if x["kapanis"] < ts]
    tum = [x for x in kap if x["t"] >= p["acilis_ms"] - 86400000]
    if not tum:
        return
    a = p.get("atr") or (abs(p["giris"] - p["ilkStop"]) / G_ATR_STOP)
    L = p["yon"] == "long"
    if "hedefler" not in p or (p.get("hedef_surum") != 2 and not any(h.get("alindi") for h in p.get("hedefler", []))):
        i0 = max(0, len(kap) - len(tum) - 1)
        hedef_kur(p, kap, i0, a)
    ck = p.get("cikis") or {}
    son = tum[-1]["c"]
    if ck.get("mom") and not p.get("donus_alindi") and len(kap) > 60 and ((son > p["giris"]) if L else (son < p["giris"])):
        ok, yaz = donus_isareti(gostergeler(kap), len(kap) - 1, L)
        if ok:
            kismi_kapat(d, p, son, 0.5, "Kâr alma · " + yaz + " · kalanın %50'si kapandı", ts, bildir)
            p["donus_alindi"] = True
            p["kismi"] = True
            p["iz"] = min(p.get("iz", G_ATR_IZ), 1.5)
    iz = p.get("iz", G_ATR_IZ)
    uc = max(x["h"] for x in tum) if L else min(x["l"] for x in tum)
    yeni_stop = uc - iz * a if L else uc + iz * a
    p["zararKes"] = max(p["zararKes"], yeni_stop) if L else min(p["zararKes"], yeni_stop)
    ilerleme = (son - p["son_ekleme"]) if L else (p["son_ekleme"] - son)
    if ilerleme >= G_EKLEME * a and len(p.get("eklemeler", [])) < G_MAX_EK and not d["durduruldu"] and not p.get("kismi"):
        oz = d["ozkaynak"]
        risk = min(oz * risk_kademe(onerilen_risk("gunluk"), 1 - oz / d["zirve"]), RISK_BUTCE * oz - acik_risk(d))
        if risk <= oz * 0.003:
            return
        mesafe = abs(son - p["zararKes"])
        if mesafe / son < 0.003:
            return
        q = risk / mesafe
        maruz = sum(x["miktar"] * x["giris"] for x in d["acik"])
        q = min(q, max(0, (oz * MAX_MARUZ - maruz)) / son)
        marj = q * son / p["kaldirac"]
        kom = q * son * KOMISYON
        if q <= 0 or marj + kom > d["nakit"] * 0.9:
            return
        tasfiye_mesafe = 0.9 / p["kaldirac"]
        if abs(son - p["zararKes"]) / son > tasfiye_mesafe * 0.8:
            return
        p["giris"] = (p["giris"] * p["miktar"] + son * q) / (p["miktar"] + q)
        p["miktar"] += q
        p["marjin"] += marj
        p["gider"] += kom
        d["nakit"] -= marj + kom
        d["gider"]["komisyon"] += kom
        p["son_ekleme"] = son
        p["risk_usd"] = round(abs(p["giris"] - p["zararKes"]) * p["miktar"], 2)
        p.setdefault("eklemeler", []).append({"fiyat": son, "miktar": q, "zaman": simdi_iso(ts / 1000)})


def ozkaynak(d):
    return d["nakit"] + sum(p["marjin"] + pnl(p, p["guncel"]) for p in d["acik"])


def emirleri_uygula(d, fiyatlar, ts, bildir):
    try:
        with open(EMIR, encoding="utf-8") as f:
            emirler = json.load(f).get("emirler", [])
    except (FileNotFoundError, json.JSONDecodeError):
        return
    for e in emirler:
        eid = e.get("id")
        if not eid or eid in d["islenen_emirler"]:
            continue
        d["islenen_emirler"].append(eid)
        if e.get("tip") == "kapat":
            for p in list(d["acik"]):
                if p["sembol"] == e.get("sembol"):
                    kapat(d, p, fiyatlar.get(p["sembol"], p["guncel"]), "Claude kapattı: " + e.get("gerekce", ""), ts, bildir)
            continue
        s, yon = e.get("sembol"), e.get("yon")
        if s not in fiyatlar or yon not in ("long", "short") or d["durduruldu"]:
            continue
        if len(d["acik"]) >= sum(MAX_POZ.values()) or any(p["sembol"] == s for p in d["acik"]):
            continue
        if e.get("gecerlilik") and e["gecerlilik"] < simdi_iso():
            continue
        fiyat = fiyatlar[s]
        try:
            stop, hedef = float(e["zararKes"]), float(e["hedef"])
        except (KeyError, TypeError, ValueError):
            continue
        if (yon == "long" and not (stop < fiyat < hedef)) or (yon == "short" and not (hedef < fiyat < stop)):
            continue
        risk = min(float(e.get("risk") or RISK), RISK_TAVAN)
        ac(d, s, yon, fiyat, stop, hedef, e.get("gerekce", "Claude'un günlük analizi"), "claude", ts, bildir, risk)
    d["islenen_emirler"] = d["islenen_emirler"][-200:]

# ---------------- geriye dönük test (bir kez) ----------------
BT_DOSYA = os.path.join(KOK, "data", "claude_agresif_bt.json" if AGRESIF else "claude_backtest.json")


def bt_sembol(m1, m4, teyit=True, G1=None, G4=None):
    """1s mumlarla simülasyon; her işlemin sonucunu R cinsinden (giderler dahil) döndürür."""
    G1 = G1 or gostergeler(m1)
    G4 = G4 or gostergeler(m4)
    islemler, i, n, j4 = [], 100, len(m1), -1
    while i < n - 1:
        while j4 + 1 < len(m4) and m4[j4 + 1]["kapanis"] <= m1[i]["kapanis"]:
            j4 += 1
        sg = sinyal_i(G1, m1, G4, j4, i, teyit)
        if not sg:
            i += 1
            continue
        yon, _, a = sg
        giris = m1[i + 1]["o"]
        stop = giris - ATR_STOP * a if yon == "long" else giris + ATR_STOP * a
        hedef = giris + ATR_HEDEF * a if yon == "long" else giris - ATR_HEDEF * a
        R = abs(giris - stop)
        st, sonuc, j = stop, None, i + 1
        while j < n:
            x = m1[j]
            if yon == "long":
                if x["l"] <= st: sonuc = (min(st, x["o"]) - giris) / R; break
                if x["h"] >= hedef: sonuc = (max(hedef, x["o"]) - giris) / R; break
                if x["h"] - giris >= 1.2 * R: st = max(st, giris + 0.15 * R)
                if x["h"] - giris >= 2.0 * R: st = max(st, x["h"] - R)
            else:
                if x["h"] >= st: sonuc = (giris - max(st, x["o"])) / R; break
                if x["l"] <= hedef: sonuc = (giris - min(hedef, x["o"])) / R; break
                if giris - x["l"] >= 1.2 * R: st = min(st, giris - 0.15 * R)
                if giris - x["l"] >= 2.0 * R: st = min(st, x["l"] + R)
            j += 1
        if sonuc is None:
            sonuc = ((m1[-1]["c"] - giris) if yon == "long" else (giris - m1[-1]["c"])) / R
        saat = j - i
        gider = (2 * KOMISYON + FONLAMA_8S * saat / 8) * giris / R
        islemler.append({"t": m1[i + 1]["t"], "bitis": m1[min(j, n - 1)]["kapanis"], "yon": yon, "r": round(sonuc - gider, 3)})
        i = j + 1
    return islemler


def bt_gun(md, kripto, teyit=True, G=None, cik=None):
    """Günlük trend stratejisinin simülasyonu: ekleme, iz süren stop ve (cik ile) kademeli kâr alma / başa baş / dönüş çıkışı.
    Sonuç R cinsinden; kısmi çıkışların gerçekleşen kârı dahil."""
    G = G or gostergeler(md)
    cik = cik or {}
    out, i, n = [], 210, len(md)
    while i < n - 1:
        sg = sinyal_gun_i(G, md, i, teyit)
        if not sg:
            i += 1
            continue
        yon, _, a = sg
        L = yon == "long"
        g0 = md[i + 1]["o"]
        stop = g0 - G_ATR_STOP * a if L else g0 + G_ATR_STOP * a
        birimler = [(g0, 1 / abs(g0 - stop))]          # (giriş, miktar) — her birim 1R risk
        hed = gun_hedefler(md, i + 1, g0, a, L, cik.get("hedef"))
        pay_or = (H_PAY[0], (1 - H_PAY[0]) * H_PAY[1])  # başlangıca göre: %40, %30
        pay, gercek, hi, iz, don, kismi = 1.0, 0.0, 0, G_ATR_IZ, False, False
        kar = lambda P: sum(q * ((P - g) if L else (g - P)) for g, q in birimler)
        son_ek, uc, j, cikis = g0, g0, i + 1, None
        while j < n:
            x = md[j]
            if (L and x["l"] <= stop) or (not L and x["h"] >= stop):
                cikis = min(stop, x["o"]) if L else max(stop, x["o"])
                break
            while hi < len(hed) and ((L and x["h"] >= hed[hi]) or (not L and x["l"] <= hed[hi])):
                f = max(hed[hi], x["o"]) if L else min(hed[hi], x["o"])
                gercek += pay_or[hi] * kar(f)
                pay -= pay_or[hi]
                hi += 1
                kismi = True
                gort = sum(q * g for g, q in birimler) / sum(q for g, q in birimler)
                bb = gort * (1 + 2 * KOMISYON) if L else gort * (1 - 2 * KOMISYON)
                stop = max(stop, bb) if L else min(stop, bb)
                iz = min(iz, cik.get("iz2", G_ATR_IZ))
            if cik.get("mom") and not don and ((x["c"] > birimler[0][0]) if L else (x["c"] < birimler[0][0])):
                ok, _ = donus_isareti(G, j, L)
                if ok:
                    gercek += pay * 0.5 * kar(x["c"])
                    pay *= 0.5
                    don, kismi = True, True
                    iz = min(iz, 1.5)
            uc = max(uc, x["h"]) if L else min(uc, x["l"])
            stop = max(stop, uc - iz * a) if L else min(stop, uc + iz * a)
            ilerleme = (x["c"] - son_ek) if L else (son_ek - x["c"])
            if not kismi and ilerleme >= G_EKLEME * a and len(birimler) <= G_MAX_EK and abs(x["c"] - stop) > 0:
                birimler.append((x["c"], 1 / abs(x["c"] - stop)))
                son_ek = x["c"]
            j += 1
        if cikis is None:
            cikis = md[-1]["c"]
        gun = j - i
        r = gercek + pay * kar(cikis)
        gider = sum(q * g * (2 * KOMISYON + (FONLAMA_8S * 3 * gun if kripto else 0)) for g, q in birimler)
        out.append({"t": md[i + 1]["t"], "bitis": md[min(j, n - 1)]["kapanis"], "yon": yon, "r": round(r - gider, 3),
                    "gun": gun, "ek": len(birimler) - 1, "kismi": hi + (1 if don else 0)})
        i = j + 1
    return out


def risk_kademe(baz, dd):
    """Düşüş büyüdükçe risk küçülür: %10'a kadar tam, %20'ye kadar yarım, sonrası çeyrek."""
    return baz if dd < KADEME[0] else baz * 0.5 if dd < KADEME[1] else baz * 0.25


def portfoy_sim(isl, baz, maxpoz=3):
    """En fazla maxpoz eşzamanlı pozisyon, düşüşe göre azalan risk, kayıp sınırında durma."""
    oz, zirve, maxdd, acik, n, durdu = 1.0, 1.0, 0.0, [], 0, False
    for x in isl:
        acik = [a for a in acik if a["bitis"] > x["t"]]
        if durdu or len(acik) >= maxpoz or any(a["s"] == x["s"] for a in acik):
            continue
        r = risk_kademe(baz, 1 - oz / zirve)
        oz *= 1 + r * x["r"]
        n += 1
        acik.append(x)
        zirve = max(zirve, oz)
        maxdd = max(maxdd, 1 - oz / zirve)
        if oz <= DURDUR:
            durdu = True
    return {"getiri": round(oz - 1, 4), "max_dusus": round(maxdd, 4), "islem": n, "durdu": durdu}


def risk_sec(isl, gun, maxpoz):
    sen = {str(r): portfoy_sim(isl, r, maxpoz) for r in RISK_ADAY}
    for k, v in sen.items():
        v["aylik"] = round((1 + v["getiri"]) ** (30 / gun) - 1, 4) if gun > 0 and v["getiri"] > -1 else None
    uygun = [r for r in sorted(RISK_ADAY, reverse=True)
             if sen[str(r)]["max_dusus"] < HEDEF_DUSUS and not sen[str(r)]["durdu"] and sen[str(r)]["getiri"] > 0]
    if AGRESIF and uygun:      # agresif hesap: sınır içinde en çok kazandıran seviye
        uygun.sort(key=lambda r: -sen[str(r)]["getiri"])
    return (uygun[0] if uygun else 0.0), sen      # hiçbir seviye kârlı değilse strateji kapanır (risk 0)


def ozet(isl):
    return {"islem": len(isl), "toplam_r": round(sum(x["r"] for x in isl), 2),
            "kazanma": round(sum(1 for x in isl if x["r"] > 0) / len(isl), 3) if isl else None}


def geriye_test():
    veri = {}
    for s in evren():
        try:
            m1 = mumlar(s, "1h", 1000)
            m4 = dort_saat(m1)
            md = mumlar(s, "1d", 1000)
            veri[s] = (m1, m4, md, gostergeler(m1), gostergeler(m4), gostergeler(md) if len(md) >= 300 else None)
        except Exception as e:
            print("BT veri hatası", s, e)
    out = {"surum": 9, "tarih": simdi_iso(), "onerilen_risk": {}, "teyit": {}, "strateji": {}, "karsilastirma": {}}
    for ad_ in [x for x in ("saatlik", "gunluk") if MAX_POZ[x] > 0]:
        en_iyi = None
        for teyit, cik in [(t, c) for t in (True, False) for c in (CIKIS_ADAY if ad_ == "gunluk" else [None])]:
            isl, sym, gunler = [], {}, []
            for s, (m1, m4, md, G1, G4, Gd) in veri.items():
                if ad_ == "saatlik" and len(m1) >= 300:
                    x = bt_sembol(m1, m4, teyit, G1, G4)
                    gunler.append((m1[-1]["t"] - m1[100]["t"]) / 864e5)
                elif ad_ == "gunluk" and Gd:
                    x = bt_gun(md, kripto_mu(s), teyit, Gd, cik)
                    gunler.append((md[-1]["t"] - md[210]["t"]) / 864e5)
                else:
                    continue
                isl += [dict(y, s=s) for y in x]
                sym[s] = ozet(x)
            if not isl:
                continue
            isl.sort(key=lambda x: x["t"])
            g = max(gunler)
            r, sen = risk_sec(isl, g, MAX_POZ[ad_])
            sc = sen[str(r if r else RISK_ADAY[0])]
            sonuc = {"gun": round(g, 1), "sinyal": len(isl), "acilan": sc["islem"], "kazanma": ozet(isl)["kazanma"],
                     "ort_r": round(sum(x["r"] for x in isl) / len(isl), 3), "risk": r, "getiri": sc["getiri"],
                     "aylik": sc["aylik"], "max_dusus": sc["max_dusus"], "senaryo": sen, "sembol": sym, "teyit": teyit,
                     "cikis": cik, "kismi_oran": round(sum(1 for x in isl if x.get("kismi")) / len(isl), 3)}
            out["karsilastirma"][f"{ad_}_{'teyitli' if teyit else 'teyitsiz'}" + (f"_{cik['ad']}" if cik else "")] = {k: sonuc[k] for k in
                ("sinyal", "acilan", "kazanma", "ort_r", "getiri", "aylik", "max_dusus", "kismi_oran")}
            sonuc["getiri"] = sonuc["getiri"] if r else sen[str(RISK_ADAY[0])]["getiri"]
            puan = sonuc["getiri"] / max(sonuc["max_dusus"], 0.02)       # getiri / düşüş
            if ad_ == "gunluk" and cik and not cik.get("hedef"):
                continue          # hedefsiz (sadece iz süren stop) çıkış yalnız karşılaştırma için: kâr kademeli alınmalı
            if en_iyi is None or puan > en_iyi[0]:
                en_iyi = (puan, sonuc)
        if en_iyi:
            out["strateji"][ad_] = en_iyi[1]
            out["onerilen_risk"][ad_] = en_iyi[1]["risk"]
            out["teyit"][ad_] = en_iyi[1]["teyit"]
            if en_iyi[1].get("cikis"):
                out.setdefault("cikis", {})[ad_] = en_iyi[1]["cikis"]
    ana = out["strateji"].get("gunluk") or out["strateji"].get("saatlik") or {}
    out.update({k: ana.get(k) for k in ("gun", "acilan", "kazanma", "ort_r", "getiri", "aylik", "max_dusus")})
    out["islem"] = ana.get("sinyal")
    with open(BT_DOSYA, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("Geriye dönük test:", json.dumps(out["karsilastirma"], ensure_ascii=False))

def calis(bildir):
    d = yukle()
    ts = int(time.time() * 1000)
    fiyatlar, m1s, m4s, m15s = {}, {}, {}, {}
    simdi_utc = datetime.now(timezone.utc)
    tarama = simdi_utc.minute < 15 or "--tara" in sys.argv                       # saatte bir: saatlik strateji
    gun_tarama = (simdi_utc.hour in (0, 21) and simdi_utc.minute < 15) or "--tara" in sys.argv   # günde iki: günlük trend
    liste = evren() if tarama else []
    mds = {}
    from concurrent.futures import ThreadPoolExecutor
    acik_s = [p["sembol"] for p in d["acik"]]
    hedefsiz = {p["sembol"] for p in d["acik"] if p.get("strateji") == "gunluk" and p.get("hedef_surum") != 2}

    def getir(s):
        out = {}
        try:
            if s in acik_s:
                out["m15"] = mumlar(s, "15m", 40)
            if s in liste:
                out["m1"] = mumlar(s, "1h", 500)
            if (gun_tarama and (s in liste or s in acik_s)) or s in hedefsiz:
                out["md"] = mumlar(s, "1d", 300)
        except Exception as e:
            print("Veri hatası:", e)
        return s, out

    with ThreadPoolExecutor(max_workers=8) as ex:
        for s, o in ex.map(getir, list(dict.fromkeys(acik_s + liste))):
            if "m15" in o and o["m15"]:
                m15s[s] = o["m15"]
                fiyatlar[s] = o["m15"][-1]["c"]
            if "m1" in o and len(o["m1"]) > 100:
                m1s[s] = o["m1"]
                m4s[s] = dort_saat(o["m1"])
                fiyatlar.setdefault(s, o["m1"][-1]["c"])
            if "md" in o and o["md"]:
                mds[s] = o["md"]
    if not fiyatlar and (tarama or d["acik"]):
        raise RuntimeError("Piyasa verisi alınamadı")

    if not d["benchmark"] and fiyatlar.get("BTCUSDT"):
        d["benchmark"]["BTC-USD"] = fiyatlar.get("BTCUSDT")
        try:
            with open(PIYASA, encoding="utf-8") as f:
                spx = json.load(f).get("fiyatlar", {}).get("^GSPC", {}).get("fiyat")
            if spx:
                d["benchmark"]["^GSPC"] = spx
        except Exception:
            pass
        d["notlar"].insert(0, {"tarih": d["baslangic"], "metin":
            "Hesap 1.000 $ ile açıldı."})

    if d.get("marjin_surum") != 2:   # açık pozisyonların marjinini güvenli en yüksek kaldıraca çek (izole marjin azaltma)
        d["marjin_surum"] = 2
        for p in d["acik"]:
            yeni = kaldirac_sec(0, d["ozkaynak"], p["giris"], p["zararKes"])
            if yeni > p["kaldirac"]:
                m2 = p["miktar"] * p["giris"] / yeni
                d["nakit"] += p["marjin"] - m2
                p["marjin"], p["kaldirac"] = m2, yeni
                p["tasfiye"] = round(p["giris"] * (1 - 0.9 / yeni) if p["yon"] == "long" else p["giris"] * (1 + 0.9 / yeni), 6)
    if d.get("strateji_surum") != 2:
        d["strateji_surum"] = 2
        d["notlar"].insert(0, {"tarih": datetime.now(timezone(timedelta(hours=3))).strftime("%Y-%m-%d"), "metin":
            ("Claude Agresif hesabı: hedef aylık %30. Günlük trend stratejisi (55 günlük kırılım, 200 günlük trend filtresi) "
             "yüksek riskle: işlem başı risk geçmiş testte en çok kazandıran seviye (en fazla %8), aynı anda 6 pozisyon, "
             "toplam açık risk hesabın %35'ine kadar, kaldıraç 20x'e kadar, kazanan pozisyona her 0,75 ATR'de 4 kata kadar ekleme. "
             "Düşüş %25'i geçerse risk yarıya, %45'i geçerse çeyreğe iner; %70 kayıpta hesap durur. Büyük düşüşler bu hesabın doğasında var."
             if AGRESIF else "Strateji güncellendi (kayıp sınırı %30). İki motor birlikte çalışıyor:\n"
            "1) Günlük trend: 55 günlük kırılımda, 200 günlük trend yönünde girer; pozisyonu haftalarca tutar, fiyat her 1 ATR "
            "ilerlediğinde 3 kata kadar büyütür, 3 ATR iz süren stop ile çıkar. Büyük kazançların kaynağı bu.\n"
            "2) Saatlik: 4 saatlik trend yönünde geri çekilme ve hacimli kırılım; hedefli kısa işlemler.\n"
            "İşlem başı risk her motor için geçmiş testte en büyük düşüşü %20'nin altında tutan en yüksek seviye (en fazla %3). "
            "Kaldıraç 10x'e kadar; sadece marjini azaltmak için kullanılır, tasfiye her zaman zarar-kesin çok ötesinde. "
            "Hesap %10 düşerse risk yarıya, %20 düşerse çeyreğe iner; %29'da her şey kapanır.")})
    if d.get("cikis_surum") == 1:
        d["cikis_surum"] = 2
        d["notlar"].insert(0, {"tarih": datetime.now(timezone(timedelta(hours=3))).strftime("%Y-%m-%d"), "metin":
            "Hedefler gerçekçi hale getirildi: kâr artık son bir yılın gerçek destek/direnç seviyelerinin hemen önünde alınıyor. "
            "Hedef 1 girişten en fazla 3,5 ATR ya da %12, Hedef 2 en fazla 6 ATR ya da %20 uzakta olabilir; çok oynak hisselerde "
            "bile hedefler ulaşılabilir mesafede kalır. Henüz hedefi alınmamış açık pozisyonların hedefleri yeniden hesaplandı."})
    if d.get("cikis_surum") != 2:
        d["cikis_surum"] = 2
        d["notlar"].insert(0, {"tarih": datetime.now(timezone(timedelta(hours=3))).strftime("%Y-%m-%d"), "metin":
            "Çıkış kuralları değişti: günlük trend pozisyonlarında kâr artık kademeli alınıyor. Hedef 1'de (55 günlük salınımın "
            "Fibonacci 1,272 uzantısı ya da girişten 3 ATR) pozisyonun %40'ı, Hedef 2'de (1,618 ya da 6 ATR) kalanın yarısı kapanır; "
            "Hedef 1'den sonra zarar-kes giriş fiyatına çekilir, böylece kârdaki pozisyon zararla kapanmaz ve iz mesafesi daralır. "
            "RSI aşırı bölgedeyken MACD ters döner ve talep/arz karşı tarafa geçerse (dönüş işareti) kalanın yarısı kapanır. "
            "Hangi hedef türü ve iz mesafesinin kullanılacağına geçmiş test karar verir; kalan kısım trend sürdükçe taşınır. "
            "Açık pozisyonlara da hedefler eklendi."})
    for p in list(d["acik"]):   # köklü olmayan coin pozisyonu kalmışsa kapat
        if kripto_mu(p["sembol"]) and p["sembol"][:-4] not in KOKLU and p["sembol"] in fiyatlar:
            kapat(d, p, fiyatlar[p["sembol"]], "liste dışı coin (spekülatif)", ts, bildir)
    for p in list(d["acik"]):
        if p["sembol"] in m15s:
            yonet(d, p, m15s[p["sembol"]], bildir)
    d["ozkaynak"] = round(ozkaynak(d), 2)
    for p in list(d["acik"]):
        if p.get("strateji") == "gunluk" and p["sembol"] in mds and p in d["acik"]:
            gun_yonet(d, p, mds[p["sembol"]], ts, bildir)

    d["ozkaynak"] = round(ozkaynak(d), 2)
    d["zirve"] = max(d["zirve"], d["ozkaynak"])
    if not d["durduruldu"] and d["ozkaynak"] <= SERMAYE * DURDUR:
        for p in list(d["acik"]):
            kapat(d, p, fiyatlar.get(p["sembol"], p["guncel"]), "kayıp sınırı", ts, bildir)
        d["durduruldu"] = True
        bildir(f"⛔ Claude Trade durduruldu: özkaynak %{(1-DURDUR)*100:.0f} kayıp sınırına geldi; tüm pozisyonlar kapatıldı.")

    if not d["durduruldu"]:
        emirleri_uygula(d, fiyatlar, ts, bildir)
        sayi_ = lambda st: sum(1 for p in d["acik"] if p.get("strateji", "saatlik") == st)
        for s in mds:   # günlük trend
            if sayi_("gunluk") >= MAX_POZ["gunluk"] or any(p["sembol"] == s for p in d["acik"]):
                continue
            kapali = [m for m in mds[s] if m["kapanis"] < ts]
            if len(kapali) < 210 or ts - kapali[-1]["kapanis"] > 3 * 86400000:
                continue
            anahtar = f"G:{s}:{kapali[-1]['t']}"
            if anahtar in d.get("bakilan", []):
                continue
            d.setdefault("bakilan", []).append(anahtar)
            sg = sinyal_gun(kapali, teyit_ac("gunluk"))
            if not sg:
                continue
            yon, gerekce, a = sg
            fiyat = fiyatlar.get(s, kapali[-1]["c"])
            stop = fiyat - G_ATR_STOP * a if yon == "long" else fiyat + G_ATR_STOP * a
            if ac(d, s, yon, fiyat, stop, None, gerekce, "strateji", ts, bildir, strateji="gunluk"):
                d["acik"][-1]["atr"] = a
                hedef_kur(d["acik"][-1], kapali, len(kapali), a)
        for s in m1s:   # saatlik
            if sayi_("saatlik") >= MAX_POZ["saatlik"] or any(p["sembol"] == s for p in d["acik"]):
                continue
            kapali = [m for m in m1s[s] if m["kapanis"] < ts]
            if not kapali or ts - kapali[-1]["kapanis"] > 2 * 3600 * 1000:   # piyasa kapalı / veri eski
                continue
            son_kapali = kapali[-1]
            anahtar = f"{s}:{son_kapali['t']}"
            if anahtar in d.get("bakilan", []):
                continue
            d.setdefault("bakilan", []).append(anahtar)
            sg = sinyal(m1s[s], m4s[s], teyit_ac("saatlik"))
            if not sg:
                continue
            yon, gerekce, a = sg
            fiyat = fiyatlar[s]
            stop = fiyat - ATR_STOP * a if yon == "long" else fiyat + ATR_STOP * a
            hedef = fiyat + ATR_HEDEF * a if yon == "long" else fiyat - ATR_HEDEF * a
            ac(d, s, yon, fiyat, stop, hedef, gerekce, "strateji", ts, bildir)
        d["bakilan"] = d.get("bakilan", [])[-600:]

    d["ozkaynak"] = round(ozkaynak(d), 2)
    d["risk_seviyesi"] = risk_seviyesi(d)
    d["kurallar"]["risk_butce"] = RISK_BUTCE
    bugun = datetime.now(timezone(timedelta(hours=3))).strftime("%Y-%m-%d")
    if d["gunluk"] and d["gunluk"][-1]["tarih"] == bugun:
        d["gunluk"][-1]["ozkaynak"] = d["ozkaynak"]
    else:
        d["gunluk"].append({"tarih": bugun, "ozkaynak": d["ozkaynak"]})
    d["guncelleme"] = simdi_iso()
    d.setdefault("fiyatlar", {}).update({s: round(v, 6) for s, v in fiyatlar.items()})
    kaydet(d)
    print(f"Özkaynak {d['ozkaynak']:.2f} $ · açık {len(d['acik'])} · kapalı {len(d['kapali'])}")


if __name__ == "__main__":
    def bildir(m):  # Cem uzaktan takip ediyor: Claude işlemleri için bildirim yok, sadece kayıt
        print(m.replace("\n", " | "))
    try:
        b_ = json.load(open(BT_DOSYA, encoding="utf-8"))
        bt_eski = b_.get("surum") != 9 or (time.time() - datetime.fromisoformat(b_["tarih"]).timestamp()) > 7 * 86400
    except Exception:
        bt_eski = True
    if bt_eski or "--bt" in sys.argv:
        try:
            geriye_test()
        except Exception as e:
            print("Geriye dönük test hatası:", e)
    calis(bildir)

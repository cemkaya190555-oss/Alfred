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
STABIL = ("USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "EUR", "USDE", "PYUSD", "XUSD", "USD1", "RLUSD")
SEMBOLLER = list(KRIPTO_SABIT)
SERMAYE = 1000.0
KOMISYON = 0.0005          # taker, her yön
FONLAMA_8S = 0.0001        # 8 saatte bir, pozisyon büyüklüğü üzerinden (yaklaşık)
RISK = 0.01
RISK_DUSUK = 0.005
MAX_POZ = 3
MAX_MARUZ = 3.0
MAX_KALDIRAC = 5
DURDUR = 0.91              # başlangıcın %91'i → dur (%10 sınırının içinde kalmak için)
ATR_STOP = 1.8
ATR_HEDEF = 3.6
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
                 and float(x.get("count") or 0) > 50000 and float(x.get("quoteVolume") or 0) >= KRIPTO_MIN_HACIM]
            t.sort(key=lambda x: float(x.get("quoteVolume") or 0), reverse=True)
            for x in t[:KRIPTO_SAYI]:
                if x["symbol"] not in kr:
                    kr.append(x["symbol"])
            break
        except Exception as e:
            print("Kripto listesi alınamadı:", h, type(e).__name__)
    return kr + list(DIGER)


def yahoo_mum(sembol, aralik, limit):
    iv, rng = {"15m": ("15m", "5d"), "1h": ("60m", "60d"), "4h": ("60m", "60d")}[aralik]
    u = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sembol) + f"?interval={iv}&range={rng}")
    with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
        j = json.load(r)
    r_ = j["chart"]["result"][0]
    q = r_["indicators"]["quote"][0]
    adim = {"15m": 900, "60m": 3600}[iv] * 1000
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
                     "v": float(x[5]), "kapanis": int(x[6])} for x in d]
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


# ---------------- strateji ----------------
def sinyal(m1, m4):
    """Kapanmış son 1s mumunda sinyal: (yon, gerekce, atr) ya da None."""
    m1 = [x for x in m1 if x["kapanis"] < time.time() * 1000]
    m4 = [x for x in m4 if x["kapanis"] < time.time() * 1000]
    if len(m1) < 80 or len(m4) < 60:
        return None
    c1 = [x["c"] for x in m1]
    c4 = [x["c"] for x in m4]
    e20, e50, e4 = ema(c1, 20), ema(c1, 50), ema(c4, 50)
    a, r = atr(m1), rsi(c1)
    son, onc = m1[-1], m1[-2]
    egim4 = (e4[-1] - e4[-4]) / e4[-4]
    vol_ort = sum(x["v"] for x in m1[-25:-1]) / 24
    yuksek24 = max(x["h"] for x in m1[-25:-1])
    dusuk24 = min(x["l"] for x in m1[-25:-1])
    yukari = c4[-1] > e4[-1] and egim4 > 0.002 and e20[-1] > e50[-1]
    asagi = c4[-1] < e4[-1] and egim4 < -0.002 and e20[-1] < e50[-1]
    f = lambda x: f"{x:,.4g}"
    if yukari:
        if onc["l"] <= e20[-2] * 1.002 and son["c"] > e20[-1] and son["c"] > son["o"] and 45 <= r[-1] <= 68:
            return ("long", f"4 saatlik trend yukarı (fiyat 4s EMA50 {f(e4[-1])} üstünde, eğim %{egim4*100:.1f}); 1 saatlikte EMA20'ye "
                    f"geri çekilme sonrası yeşil kapanış, RSI {r[-1]:.0f}. Trend yönünde geri çekilmeden giriş.", a[-1])
        if son["c"] > yuksek24 and son["v"] > 1.5 * vol_ort and r[-1] < 78:
            return ("long", f"Yükselen trendde son 24 saatin zirvesi ({f(yuksek24)}) hacimle kırıldı (hacim ortalamanın "
                    f"{son['v']/vol_ort:.1f} katı), RSI {r[-1]:.0f}.", a[-1])
    if asagi:
        if onc["h"] >= e20[-2] * 0.998 and son["c"] < e20[-1] and son["c"] < son["o"] and 32 <= r[-1] <= 55:
            return ("short", f"4 saatlik trend aşağı (fiyat 4s EMA50 {f(e4[-1])} altında, eğim %{egim4*100:.1f}); 1 saatlikte EMA20'ye "
                    f"tepki yükselişi sonrası kırmızı kapanış, RSI {r[-1]:.0f}. Trend yönünde tepki satışı.", a[-1])
        if son["c"] < dusuk24 and son["v"] > 1.5 * vol_ort and r[-1] > 22:
            return ("short", f"Düşen trendde son 24 saatin dibi ({f(dusuk24)}) hacimle kırıldı (hacim ortalamanın "
                    f"{son['v']/vol_ort:.1f} katı), RSI {r[-1]:.0f}.", a[-1])
    return None


# ---------------- hesap ----------------
def simdi_iso(ts=None):
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).isoformat(timespec="seconds")


def yeni_hesap():
    return {"baslangic": datetime.now(timezone(timedelta(hours=3))).strftime("%Y-%m-%d"), "sermaye": SERMAYE,
            "nakit": SERMAYE, "ozkaynak": SERMAYE, "zirve": SERMAYE, "durduruldu": False,
            "kurallar": {"max_kayip": 0.10, "islem_basi_risk": RISK, "haftalik_min_islem": 3, "max_kaldirac": MAX_KALDIRAC,
                         "max_pozisyon": MAX_POZ, "komisyon": KOMISYON},
            "benchmark": {}, "acik": [], "kapali": [], "gunluk": [], "notlar": [], "islenen_emirler": [],
            "gider": {"komisyon": 0.0, "fonlama": 0.0}}


def onerilen_risk():
    try:
        with open(BT_DOSYA, encoding="utf-8") as f:
            return min(RISK, float(json.load(f).get("onerilen_risk") or RISK))
    except Exception:
        return RISK_DUSUK


def yukle():
    try:
        with open(DOSYA, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("sermaye") != SERMAYE or "zirve" not in d:   # eski 10.000 $ şablonu → sıfırdan başla
            return yeni_hesap()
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
                                "risk_usd", "acilis", "gerekce", "kaynak", "en_iyi", "en_kotu")}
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


def ac(d, sembol, yon, fiyat, stop, hedef, gerekce, kaynak, ts, bildir, risk_oran=None):
    oz = d["ozkaynak"]
    dd = 1 - oz / d["zirve"]
    risk_oran = risk_oran or risk_kademe(onerilen_risk(), dd)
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
    lev = max(1, min(MAX_KALDIRAC, math.ceil(buyukluk / (oz * 0.3))))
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
         "son_kontrol": ts, "son_fonlama": ts, "gider": kom, "kz_usd": -kom, "gerekce": gerekce, "kaynak": kaynak}
    d["acik"].append(p)
    bildir(f"🤖 <b>Claude işlem açtı</b> ({'strateji' if kaynak == 'strateji' else 'günlük analiz'})\n"
           f"{sembol} · {'LONG' if yon=='long' else 'SHORT'} · {lev}x\nGiriş: {fiyat:,.6g}\nZarar-kes: {stop:,.6g} · Hedef: {hedef:,.6g}\n"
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
        if len(d["acik"]) >= MAX_POZ or any(p["sembol"] == s for p in d["acik"]):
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
        risk = min(float(e.get("risk") or RISK), 0.02)
        ac(d, s, yon, fiyat, stop, hedef, e.get("gerekce", "Claude'un günlük analizi"), "claude", ts, bildir, risk)
    d["islenen_emirler"] = d["islenen_emirler"][-200:]

# ---------------- geriye dönük test (bir kez) ----------------
BT_DOSYA = os.path.join(KOK, "data", "claude_backtest.json")


def bt_sembol(m1, m4):
    """1s mumlarla basit simülasyon; her işlemin sonucunu R cinsinden (giderler dahil) döndürür."""
    islemler, i, n = [], 100, len(m1)
    while i < n - 1:
        kesit1 = m1[max(0, i - 299):i + 1]
        kesit4 = [x for x in m4 if x["kapanis"] <= m1[i]["kapanis"]][-150:]
        sg = sinyal(kesit1, kesit4)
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


def risk_kademe(baz, dd):
    """Düşüş büyüdükçe risk küçülür."""
    return baz if dd < 0.03 else baz * 0.5 if dd < 0.06 else baz * 0.25


def portfoy_sim(isl, baz):
    """En fazla MAX_POZ eşzamanlı pozisyon, düşüşe göre azalan risk, %9'da durma."""
    oz, zirve, maxdd, acik, n, durdu = 1.0, 1.0, 0.0, [], 0, False
    for x in isl:
        acik = [a for a in acik if a["bitis"] > x["t"]]
        if durdu or len(acik) >= MAX_POZ or any(a["s"] == x["s"] for a in acik):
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


def geriye_test():
    sonuc, hepsi, gunler = {}, [], []
    for s in evren():
        try:
            m1 = mumlar(s, "1h", 1000)
            m4 = dort_saat(m1)
            if len(m1) < 300:
                continue
        except Exception as e:
            print("BT veri hatası", e)
            continue
        isl = bt_sembol(m1, m4)
        hepsi += [dict(x, s=s) for x in isl]
        sonuc[s] = {"islem": len(isl), "toplam_r": round(sum(x["r"] for x in isl), 2),
                    "kazanma": round(sum(1 for x in isl if x["r"] > 0) / len(isl), 3) if isl else None}
        gunler.append((m1[-1]["t"] - m1[100]["t"]) / 864e5)
    if not hepsi:
        return
    hepsi.sort(key=lambda x: x["t"])
    gun = max(gunler)
    senaryo = {str(r): portfoy_sim(hepsi, r) for r in (0.0025, 0.005, 0.0075, 0.01)}
    uygun = [r for r in (0.01, 0.0075, 0.005, 0.0025) if senaryo[str(r)]["max_dusus"] < 0.06 and not senaryo[str(r)]["durdu"]]
    uygun = [r for r in uygun if senaryo[str(r)]["getiri"] > 0]   # geçmişte para kaybettiren seviye seçilmez
    secilen = uygun[0] if uygun else 0.0025
    sc = senaryo[str(secilen)]
    oz, maxdd = 1 + sc["getiri"], sc["max_dusus"]
    aylik = (oz ** (30 / gun) - 1) if gun > 0 and oz > 0 else None
    out = {"surum": 3, "onerilen_risk": secilen, "senaryo": senaryo, "acilan": sc["islem"], "tarih": simdi_iso(), "gun": round(gun, 1), "islem": len(hepsi), "toplam_r": round(sum(x["r"] for x in hepsi), 2),
           "kazanma": round(sum(1 for x in hepsi if x["r"] > 0) / len(hepsi), 3), "ort_r": round(sum(x["r"] for x in hepsi) / len(hepsi), 3),
           "getiri": round(oz - 1, 4), "aylik": round(aylik, 4) if aylik is not None else None, "max_dusus": round(maxdd, 4),
           "haftalik_islem": round(len(hepsi) / gun * 7, 1), "sembol": sonuc}
    with open(BT_DOSYA, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("Geriye dönük test:", out)


def calis(bildir):
    d = yukle()
    ts = int(time.time() * 1000)
    fiyatlar, m1s, m4s, m15s = {}, {}, {}, {}
    tarama = datetime.now(timezone.utc).minute < 15 or "--tara" in sys.argv   # saatte bir tam tarama
    liste = evren() if tarama else []
    from concurrent.futures import ThreadPoolExecutor
    acik_s = [p["sembol"] for p in d["acik"]]

    def getir(s):
        out = {}
        try:
            if s in acik_s:
                out["m15"] = mumlar(s, "15m", 40)
            if s in liste:
                out["m1"] = mumlar(s, "1h", 500)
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
            "Hesap 1.000 $ ile açıldı. Evren: hacme göre en büyük kriptolar, altın, gümüş, petrol, S&P/Nasdaq vadelileri ve "
            "büyük ABD hisseleri. Strateji: 4 saatlik trend yönünde, 1 saatlik geri çekilme ve hacimli kırılımlarda "
            "işlem; her işlemde özkaynağın %1'i risk, zarar-kes 1,8 ATR, hedef 3,6 ATR, kâr 1,2R'yi geçince stop "
            "girişe çekilir. Özkaynak %9 düşerse her şey kapanır. Hedef: ayda yüksek tek haneli getiri; %30+ "
            "garanti edilemez, risk sınırı önce gelir."})

    for p in list(d["acik"]):
        if p["sembol"] in m15s:
            yonet(d, p, m15s[p["sembol"]], bildir)

    d["ozkaynak"] = round(ozkaynak(d), 2)
    d["zirve"] = max(d["zirve"], d["ozkaynak"])
    if not d["durduruldu"] and d["ozkaynak"] <= SERMAYE * DURDUR:
        for p in list(d["acik"]):
            kapat(d, p, fiyatlar.get(p["sembol"], p["guncel"]), "kayıp sınırı", ts, bildir)
        d["durduruldu"] = True
        bildir("⛔ <b>Claude Trade durduruldu</b>\nÖzkaynak %9 kayıp sınırına geldi; tüm pozisyonlar kapatıldı, yeni işlem açılmayacak.")

    if not d["durduruldu"]:
        emirleri_uygula(d, fiyatlar, ts, bildir)
        for s in m1s:
            if len(d["acik"]) >= MAX_POZ or any(p["sembol"] == s for p in d["acik"]):
                continue
            kapali = [m for m in m1s[s] if m["kapanis"] < ts]
            if not kapali or ts - kapali[-1]["kapanis"] > 2 * 3600 * 1000:   # piyasa kapalı / veri eski
                continue
            son_kapali = kapali[-1]
            anahtar = f"{s}:{son_kapali['t']}"
            if anahtar in d.get("bakilan", []):
                continue
            d.setdefault("bakilan", []).append(anahtar)
            sg = sinyal(m1s[s], m4s[s])
            if not sg:
                continue
            yon, gerekce, a = sg
            fiyat = fiyatlar[s]
            stop = fiyat - ATR_STOP * a if yon == "long" else fiyat + ATR_STOP * a
            hedef = fiyat + ATR_HEDEF * a if yon == "long" else fiyat - ATR_HEDEF * a
            ac(d, s, yon, fiyat, stop, hedef, gerekce, "strateji", ts, bildir)
        d["bakilan"] = d.get("bakilan", [])[-300:]

    d["ozkaynak"] = round(ozkaynak(d), 2)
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
        bt_eski = b_.get("surum") != 3 or (time.time() - datetime.fromisoformat(b_["tarih"]).timestamp()) > 7 * 86400
    except Exception:
        bt_eski = True
    if bt_eski or "--bt" in sys.argv:
        try:
            geriye_test()
        except Exception as e:
            print("Geriye dönük test hatası:", e)
    calis(bildir)

"""OKX lead trader takibi.

Her çalıştığında trader'ın açık pozisyonlarını OKX'in herkese açık API'sinden okur,
öncekiyle karşılaştırır, yeni açılan / kapanan işlemleri Telegram'a gönderir ve
uygulamanın okuduğu data/okx.json dosyasını günceller. Sadece Python standart kütüphanesi.
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.error
import urllib.request
from datetime import datetime, timezone

KOK = os.path.dirname(os.path.abspath(__file__))
CIKTI = os.path.join(KOK, "data", "okx.json")
HOSTLAR = ["https://www.okx.com", "https://my.okx.com", "https://okx.com"]
BASLIK = {  # tarayıcı gibi görün: OKX/Cloudflare "bot" imzalı istekleri engelleyebiliyor
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
}
YAZMA_ARALIGI = 30 * 60  # pozisyonlar değişmese de en az 30 dakikada bir dosyayı tazele


def ayar():
    with open(os.path.join(KOK, "config.json"), encoding="utf-8") as f:
        return json.load(f)


def okx_get(yol, params):
    hatalar = []
    for host in HOSTLAR:  # biri engellenirse diğerini dene
        url = host + yol + "?" + urllib.parse.urlencode(params)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=BASLIK), timeout=20) as r:
                veri = json.load(r)
        except urllib.error.HTTPError as e:
            hatalar.append(f"{host} HTTP {e.code}")
            continue
        except Exception as e:
            hatalar.append(f"{host} {type(e).__name__}")
            continue
        if str(veri.get("code")) != "0":
            raise RuntimeError(f"OKX hata kodu {veri.get('code')}: {veri.get('msg')}")
        return veri.get("data") or []
    raise RuntimeError("OKX'e ulaşılamadı (" + "; ".join(hatalar) + ")")


KOD_DESENI = re.compile(r"(?:copy-?trad\w*/account/|uniqueCode=|\"uniqueCode\"\s*:\s*\")([A-Za-z0-9]{10,24})")


def kod_bul(ayarlar, getir=None):
    """Trader kodunu bul: config'te kod varsa onu, yoksa paylaşım linkini (okx.com/ul/...) çözerek."""
    o = ayarlar.get("okx", {})
    kod = (os.environ.get("OKX_UNIQUE_CODE") or o.get("uniqueCode") or "").strip()
    if kod and not kod.startswith("BURAYA"):
        return kod
    link = (o.get("link") or "").strip()
    if not link:
        return ""
    m = KOD_DESENI.search(link)
    if m:
        return m.group(1)
    if getir is None:
        def getir(u):
            with urllib.request.urlopen(urllib.request.Request(u, headers=BASLIK), timeout=20) as r:
                return r.geturl(), r.read(400000).decode("utf-8", "ignore")
    son_url, govde = getir(link)  # yönlendirmeleri izler
    m = KOD_DESENI.search(urllib.parse.unquote(son_url)) or KOD_DESENI.search(govde)
    if not m:
        raise RuntimeError(f"Paylaşım linkinden trader kodu çıkarılamadı (son adres: {son_url[:120]}). "
                           "OKX'te trader sayfasını tarayıcıda açıp adres çubuğundaki tam linki config.json › okx.uniqueCode alanına yaz.")
    return m.group(1)


def parite(inst):
    return (inst or "").replace("-SWAP", "").replace("-", "/")


def yon(p):
    return {"long": "LONG", "short": "SHORT"}.get(p, "NET")


def telegram(metin, butonlar):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("Telegram ayarı yok, mesaj atlanıyor:", metin.replace("\n", " | "))
        return
    govde = {
        "chat_id": chat,
        "text": metin,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "reply_markup": {"inline_keyboard": [butonlar]} if butonlar else None,
    }
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({k: v for k, v in govde.items() if v is not None}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except Exception as e:  # bildirim gitmese bile veri dosyası yazılsın
        print("Telegram gönderilemedi:", e)


def sade_acik(p):
    alanlar = ["subPosId", "instId", "posSide", "lever", "openAvgPx", "markPx", "uplRatio",
               "upl", "margin", "openTime", "subPos", "tpTriggerPx", "slTriggerPx"]
    return {k: p.get(k) for k in alanlar}


def sade_gecmis(p):
    alanlar = ["subPosId", "instId", "posSide", "lever", "openAvgPx", "closeAvgPx", "pnl",
               "pnlRatio", "openTime", "closeTime", "subPos"]
    return {k: p.get(k) for k in alanlar}


def calis(ayarlar, okx=okx_get, simdi=None, bildir=telegram):
    simdi = simdi or time.time()
    o = ayarlar.get("okx", {})
    kod = kod_bul(ayarlar)
    if not kod:
        print("config.json içinde okx.link ya da okx.uniqueCode ayarlanmamış.")
        return False
    trader = o.get("trader", "Trader")
    sayfa = f"https://www.okx.com/copy-trading/account/{kod}"
    app = ayarlar.get("app_url", "")

    acik = [sade_acik(p) for p in okx("/api/v5/copytrading/public-current-subpositions",
                                       {"instType": "SWAP", "uniqueCode": kod, "limit": "100"})]
    gecmis = [sade_gecmis(p) for p in okx("/api/v5/copytrading/public-subpositions-history",
                                          {"instType": "SWAP", "uniqueCode": kod, "limit": "30"})]

    try:
        with open(CIKTI, encoding="utf-8") as f:
            onceki = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        onceki = None

    ilk = onceki is None or onceki.get("uniqueCode") != kod
    onceki_acik = {p["subPosId"]: p for p in (onceki or {}).get("acik", [])}
    simdi_ids = {p["subPosId"] for p in acik}
    olaylar = list((onceki or {}).get("olaylar", [])) if not ilk else []
    gecmis_map = {p["subPosId"]: p for p in gecmis}
    ms = int(simdi * 1000)
    butonlar = [{"text": "OKX'te aç", "url": sayfa}] + ([{"text": "Asistan", "url": app + "#trade"}] if app.startswith("http") else [])

    yeni, kapanan = [], []
    if not ilk:
        for p in acik:
            if p["subPosId"] not in onceki_acik:
                yeni.append(p)
                olaylar.append({"ts": int(p.get("openTime") or ms), "tip": "acti", "instId": p["instId"],
                                "posSide": p["posSide"], "lever": p["lever"], "fiyat": p["openAvgPx"],
                                "subPosId": p["subPosId"]})
        for sid, p in onceki_acik.items():
            if sid not in simdi_ids:
                h = gecmis_map.get(sid, {})
                kapanan.append((p, h))
                olaylar.append({"ts": int(h.get("closeTime") or ms), "tip": "kapatti", "instId": p["instId"],
                                "posSide": p["posSide"], "lever": p["lever"],
                                "fiyat": h.get("closeAvgPx") or p.get("markPx"),
                                "pnlRatio": h.get("pnlRatio"), "subPosId": sid})

    for p in yeni:
        bildir(f"🟢 <b>{trader} yeni işlem açtı</b>\n{parite(p['instId'])} · {yon(p['posSide'])} · {p['lever']}x\n"
               f"Giriş: {p['openAvgPx']}\nMarjin: {p.get('margin') or '-'} USDT", butonlar)
    for p, h in kapanan:
        oran = h.get("pnlRatio")
        oran_txt = f"{float(oran) * 100:+.2f}%".replace(".", ",") if oran not in (None, "") else "-"
        bildir(f"🔴 <b>{trader} işlemi kapattı</b>\n{parite(p['instId'])} · {yon(p['posSide'])} · {p['lever']}x\n"
               f"Giriş: {p['openAvgPx']} → Çıkış: {h.get('closeAvgPx') or '-'}\nK/Z: {oran_txt}", butonlar)

    degisti = ilk or bool(yeni or kapanan) or bool((onceki or {}).get("hata"))
    son_yazma = 0
    if onceki and onceki.get("guncelleme"):
        try:
            son_yazma = datetime.fromisoformat(onceki["guncelleme"]).timestamp()
        except ValueError:
            pass
    if not degisti and simdi - son_yazma < YAZMA_ARALIGI:
        print("Değişiklik yok.")
        return False

    olaylar.sort(key=lambda e: e["ts"], reverse=True)
    os.makedirs(os.path.dirname(CIKTI), exist_ok=True)
    with open(CIKTI, "w", encoding="utf-8") as f:
        json.dump({"guncelleme": datetime.fromtimestamp(simdi, timezone.utc).isoformat(timespec="seconds"),
                   "trader": trader, "uniqueCode": kod, "acik": acik, "gecmis": gecmis,
                   "olaylar": olaylar[:60]}, f, ensure_ascii=False, indent=1)
    print(f"Yazıldı: {len(acik)} açık, {len(yeni)} yeni, {len(kapanan)} kapanan.")
    return True


def hata_kaydet(ayarlar, mesaj, simdi=None, bildir=telegram):
    """Bot OKX'e ulaşamazsa: uygulamada uyarı göster, Telegram'a bir kez haber ver."""
    simdi = simdi or time.time()
    try:
        with open(CIKTI, encoding="utf-8") as f:
            d = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        d = {"trader": ayarlar.get("okx", {}).get("trader", "Trader"), "acik": [], "gecmis": [], "olaylar": []}
    ilk_hata = not d.get("hata")
    d["hata"] = {"mesaj": mesaj, "zaman": datetime.fromtimestamp(simdi, timezone.utc).isoformat(timespec="seconds")}
    if ilk_hata:
        bildir("⚠️ <b>Asistan botu OKX'e ulaşamıyor</b>\n" + mesaj + "\nGitHub › Actions sekmesinden kayda bak.", None)
        os.makedirs(os.path.dirname(CIKTI), exist_ok=True)
        with open(CIKTI, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)


def test(ayarlar, okx=okx_get, bildir=telegram):
    """Elle çalıştırılan uçtan uca test: OKX'ten oku + Telegram'a mesaj at."""
    o = ayarlar.get("okx", {})
    try:
        kod = kod_bul(ayarlar)
        acik = okx("/api/v5/copytrading/public-current-subpositions", {"instType": "SWAP", "uniqueCode": kod, "limit": "100"})
        satir = "\n".join(f"• {parite(p.get('instId'))} {yon(p.get('posSide'))} {p.get('lever')}x" for p in acik) or "• Şu an açık pozisyon yok"
        bildir(f"✅ <b>Asistan testi başarılı</b>\nOKX bağlantısı çalışıyor, bildirimler bu sohbete gelecek.\nTrader kodu: <code>{kod}</code>\n{o.get('trader', 'Trader')} açık pozisyonlar:\n{satir}",
              [{"text": "OKX'te aç", "url": f"https://www.okx.com/copy-trading/account/{kod}"}])
        print("TEST OK:", len(acik), "açık pozisyon")
        return True
    except Exception as e:
        bildir(f"❌ <b>Asistan testi başarısız</b>\nTelegram çalışıyor ama OKX'e ulaşılamadı:\n{e}", None)
        print("TEST HATA:", e)
        return False


if __name__ == "__main__":
    a = ayar()
    if "--test" in sys.argv:
        sys.exit(0 if test(a) else 1)
    try:
        calis(a)
    except Exception as e:
        print("Hata:", e)
        hata_kaydet(a, str(e))
        sys.exit(1)

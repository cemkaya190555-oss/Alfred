"""OKX trader takibi (Efe / Canlı Cüzdan).

Her çalıştığında trader'ın açık pozisyonlarını OKX'in herkese açık topluluk (copy-trading
hesap sayfası) verisinden okur,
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
HOSTLAR = ["https://www.okx.com", "https://tr.okx.com"]
YOL_ACIK = "/priapi/v5/ecotrade/public/community/user/position-current"
YOL_GECMIS = "/priapi/v5/ecotrade/public/community/user/position-history"
YOL_VARLIK = "/priapi/v5/ecotrade/public/community/user/asset"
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
            hatalar.append(f"{host} kod {veri.get('code')}: {veri.get('msg')}")
            continue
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
        print("Telegram ayarı yok (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID secret'ları), mesaj atlanıyor:", metin.replace("\n", " | "))
        return False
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
        print("Telegram mesajı gönderildi.")
        return True
    except urllib.error.HTTPError as e:  # bildirim gitmese bile veri dosyası yazılsın
        print("Telegram gönderilemedi:", e.code, e.read(300).decode("utf-8", "ignore"))
    except Exception as e:
        print("Telegram gönderilemedi:", e)
    return False


def sade_acik(p):
    """Topluluk verisini uygulamanın beklediği alan adlarına çevirir."""
    return {"subPosId": p.get("posId"), "instId": p.get("instId"), "posSide": p.get("posSide"),
            "lever": p.get("lever"), "openAvgPx": p.get("avgPx"), "markPx": p.get("markPx"),
            "uplRatio": p.get("uplRatio"), "upl": p.get("upl"), "margin": p.get("margin"),
            "openTime": p.get("cTime"), "subPos": p.get("pos"), "mgnMode": p.get("mgnMode"),
            "liqPx": p.get("liqPx"), "notionalUsd": p.get("notionalUsd"),
            "tpTriggerPx": "", "slTriggerPx": ""}


def sade_gecmis(p):
    return {"subPosId": p.get("posId"), "instId": p.get("instId"), "posSide": p.get("posSide"),
            "lever": p.get("lever"), "openAvgPx": p.get("openAvgPx"), "closeAvgPx": p.get("closeAvgPx"),
            "pnl": p.get("pnl"), "pnlRatio": p.get("pnlRatio"), "openTime": p.get("cTime"),
            "closeTime": p.get("uTime"), "subPos": p.get("closeAmount") or p.get("openMaxAmount"),
            "mgnMode": p.get("mgnMode")}


def acik_oku(okx, kod):
    d = okx(YOL_ACIK, {"uniqueName": kod, "instType": "SWAP", "t": str(int(time.time() * 1000))})
    ps = []
    for blok in d:
        if isinstance(blok, dict) and "posData" in blok:
            ps.extend(blok.get("posData") or [])
        elif isinstance(blok, dict):
            ps.append(blok)
    return [sade_acik(p) for p in ps if p.get("instId")]


def bakiye_oku(okx, kod):
    """Trader'ın toplam hesap büyüklüğü (USDT). Okunamazsa None."""
    try:
        d = okx(YOL_VARLIK, {"uniqueName": kod, "t": str(int(time.time() * 1000))})
        t = sum(float(x.get("amount") or 0) for x in d if isinstance(x, dict))
        return t if t > 0 else None
    except Exception as e:
        print("Bakiye okunamadı:", e)
        return None


def oran_txt(p, bakiye):
    try:
        m = float(p.get("margin") or 0)
    except ValueError:
        return ""
    if not (bakiye and m > 0):
        return ""
    return f"\nHesabının %{m / bakiye * 100:.1f}'i ile".replace(".", ",")


# ---------- Alfred uygulamasına anlık bildirim (Web Push) ----------
def _vapid_ozel():
    """VAPID anahtarı ayrı bir secret istemesin diye Telegram token'ından türetilir (deterministik, gizli)."""
    import hashlib
    tok = os.environ.get("TELEGRAM_BOT_TOKEN") or ""
    if not tok:
        return None
    return hashlib.sha256(("alfred-vapid:" + tok).encode()).digest()


def _b64u(b):
    import base64
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def push_anahtar_yaz():
    """Uygulamanın abone olurken kullanacağı genel anahtarı data/push.json'a yazar."""
    raw = _vapid_ozel()
    if not raw:
        return
    try:
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import serialization
        k = ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())
        pub = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    except Exception as e:
        print("Push anahtarı üretilemedi:", e)
        return
    yol = os.path.join(KOK, "data", "push.json")
    veri = {"publicKey": _b64u(pub)}
    try:
        with open(yol, encoding="utf-8") as f:
            if json.load(f) == veri:
                return
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    os.makedirs(os.path.dirname(yol), exist_ok=True)
    with open(yol, "w", encoding="utf-8") as f:
        json.dump(veri, f)


def push(baslik, govde):
    subs = [x.strip() for x in (os.environ.get("WEBPUSH_SUBS") or "").splitlines() if x.strip().startswith("{")]
    raw = _vapid_ozel()
    if not subs or not raw:
        return False
    try:
        from pywebpush import webpush, WebPushException
    except ImportError:
        print("pywebpush kurulu değil, uygulama bildirimi atlanıyor.")
        return False
    ok = False
    for s_ in subs:
        try:
            webpush(subscription_info=json.loads(s_), data=json.dumps({"title": baslik, "body": govde, "url": "./#trade"}),
                    vapid_private_key=_b64u(raw), vapid_claims={"sub": "mailto:alfred@example.com"}, ttl=3600)
            ok = True
        except Exception as e:
            print("Uygulama bildirimi gönderilemedi:", str(e)[:200])
    if ok:
        print("Uygulama bildirimi gönderildi.")
    return ok


def bildir_hepsi(metin, butonlar):
    """Telegram + Alfred uygulaması."""
    g = telegram(metin, butonlar)
    sade = re.sub(r"<[^>]+>", "", metin).strip().split("\n")
    push(sade[0], " · ".join(x for x in sade[1:] if x)[:180])
    return g


def gecmis_oku(okx, kod):
    d = okx(YOL_GECMIS, {"uniqueName": kod, "instType": "SWAP", "limit": "30", "t": str(int(time.time() * 1000))})
    return [sade_gecmis(p) for p in d if isinstance(p, dict) and p.get("instId")]


def calis(ayarlar, okx=okx_get, simdi=None, bildir=None):
    simdi = simdi or time.time()
    bildir = bildir or bildir_hepsi
    o = ayarlar.get("okx", {})
    kod = kod_bul(ayarlar)
    if not kod:
        print("config.json içinde okx.link ya da okx.uniqueCode ayarlanmamış.")
        return False
    trader = o.get("trader", "Trader")
    sayfa = f"https://www.okx.com/copy-trading/account/{kod}?tab=trade"
    app = ayarlar.get("app_url", "")

    acik = acik_oku(okx, kod)
    gecmis = gecmis_oku(okx, kod)
    bakiye = bakiye_oku(okx, kod)
    for p in acik:
        try:
            p["oran"] = round(float(p.get("margin") or 0) / bakiye, 6) if bakiye else None
        except ValueError:
            p["oran"] = None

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

    yeni, kapanan, degisen = [], [], []
    if not ilk:
        for p in acik:
            o2 = onceki_acik.get(p["subPosId"])
            try:
                a, b = (float(o2["subPos"]), float(p["subPos"])) if o2 else (0.0, 0.0)
            except (TypeError, ValueError, KeyError):
                a = b = 0.0
            if o2 and a > 0 and abs(b - a) / a > 0.05:
                degisen.append((p, a, b))
                olaylar.append({"ts": ms, "tip": "ekledi" if b > a else "azaltti", "instId": p["instId"],
                                "posSide": p["posSide"], "lever": p["lever"], "fiyat": p.get("markPx"),
                                "subPosId": p["subPosId"]})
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
               f"Giriş: {p['openAvgPx']}\nMarjin: {p.get('margin') or '-'} USDT" + oran_txt(p, bakiye), butonlar)
    for p, a, b in degisen:
        bildir(f"{'➕' if b > a else '➖'} <b>{trader} pozisyonu {'büyüttü' if b > a else 'küçülttü'}</b>\n"
               f"{parite(p['instId'])} · {yon(p['posSide'])} · {p['lever']}x\nMiktar: {a:g} → {b:g}\nOrt. giriş: {p['openAvgPx']}"
               + oran_txt(p, bakiye).replace(" ile", " (toplam)"), butonlar)
    for p, h in kapanan:
        oran = h.get("pnlRatio")
        kz_txt = f"{float(oran) * 100:+.2f}%".replace(".", ",") if oran not in (None, "") else "-"
        bildir(f"🔴 <b>{trader} işlemi kapattı</b>\n{parite(p['instId'])} · {yon(p['posSide'])} · {p['lever']}x\n"
               f"Giriş: {p['openAvgPx']} → Çıkış: {h.get('closeAvgPx') or '-'}\nK/Z: {kz_txt}", butonlar)

    degisti = ilk or bool(yeni or kapanan or degisen) or bool((onceki or {}).get("hata"))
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
                   "trader": trader, "uniqueCode": kod, "bakiye": bakiye, "acik": acik, "gecmis": gecmis,
                   "olaylar": olaylar[:60]}, f, ensure_ascii=False, indent=1)
    print(f"Yazıldı: {len(acik)} açık, {len(yeni)} yeni, {len(kapanan)} kapanan.")
    return True


def hata_kaydet(ayarlar, mesaj, simdi=None, bildir=None):
    """Bot OKX'e ulaşamazsa: uygulamada uyarı göster, Telegram'a bir kez haber ver."""
    simdi = simdi or time.time()
    bildir = bildir or telegram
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
    push_anahtar_yaz()
    push("Alfred testi", "Efe bildirimleri bu cihaza gelecek.")
    """Elle çalıştırılan uçtan uca test: OKX'ten oku + Telegram'a mesaj at."""
    o = ayarlar.get("okx", {})
    try:
        kod = kod_bul(ayarlar)
        acik = acik_oku(okx, kod)
        satir = "\n".join(f"• {parite(p.get('instId'))} {yon(p.get('posSide'))} {p.get('lever')}x · giriş {p.get('openAvgPx')}" for p in acik) or "• Şu an açık pozisyon yok"
        gitti = bildir(f"✅ <b>Alfred testi başarılı</b>\nOKX bağlantısı çalışıyor, bildirimler bu sohbete gelecek.\nTrader kodu: <code>{kod}</code>\n{o.get('trader', 'Trader')} açık pozisyonlar:\n{satir}",
              [{"text": "OKX'te aç", "url": f"https://www.okx.com/copy-trading/account/{kod}?tab=trade"}])
        print("OKX OK:", len(acik), "açık pozisyon")
        if gitti is False:
            print("TEST HATA: OKX çalışıyor ama Telegram mesajı gitmedi (yukarıdaki satıra bak).")
            return False
        return True
    except Exception as e:
        bildir(f"❌ <b>Alfred testi başarısız</b>\nTelegram çalışıyor ama OKX'e ulaşılamadı:\n{e}", None)
        print("TEST HATA:", e)
        return False


if __name__ == "__main__":
    a = ayar()
    push_anahtar_yaz()
    if "--test" in sys.argv:
        ok = test(a)
        try:
            calis(a, bildir=lambda *x: None)  # test sırasında da veriyi yaz; bildirim tekrarlanmasın
        except Exception as e:
            print("Veri yazılamadı:", e)
        sys.exit(0 if ok else 1)
    try:
        calis(a)
    except Exception as e:
        print("Hata:", e)
        hata_kaydet(a, str(e))
        sys.exit(1)

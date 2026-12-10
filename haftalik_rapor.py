"""Haftalık portföy raporu (her pazar ~22:00 TR).

1. Alfred'in şifreli bulut deposundan (Alfred-veri) uygulamanın yazdığı güncel bütçe/portföy özetini (ozet.json) okur.
2. Piyasa verisi ve haberlerle birlikte kurallara dayalı analiz yapar (ücretsiz; veri hiçbir yapay zekâ servisine gitmez).
3. Raporu aynı şifreyle şifreleyip Alfred-veri/rapor.json'a ekler (son 12 rapor) ve telefona bildirim atar.

Gerekli secret'lar: VERI_TOKEN (Alfred-veri'ye erişen anahtar), VERI_SIFRE (senkron şifresi),
TELEGRAM_BOT_TOKEN + WEBPUSH_SUBS (bildirim için, zaten var).
Analiz bilgi amaçlıdır; lisanslı yatırım danışmanlığı değildir, kararlar kullanıcıya aittir.
"""
import base64
import json
import os
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes

KOK = os.path.dirname(os.path.abspath(__file__))
REPO = os.environ.get("VERI_REPO") or "cemkaya190555-oss/Alfred-veri"
TR = timezone(timedelta(hours=3))


# ---------- şifreleme (uygulamayla aynı: PBKDF2-SHA256 150.000 tur + AES-GCM) ----------
def _anahtar(sifre, tuz):
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=tuz, iterations=150000).derive(sifre.encode())


def coz(f, sifre):
    k = _anahtar(sifre, base64.b64decode(f["tuz"]))
    return json.loads(AESGCM(k).decrypt(base64.b64decode(f["iv"]), base64.b64decode(f["ct"]), None).decode())


def sifrele(o, sifre):
    tuz, iv = os.urandom(16), os.urandom(12)
    ct = AESGCM(_anahtar(sifre, tuz)).encrypt(iv, json.dumps(o, ensure_ascii=False).encode(), None)
    b = lambda x: base64.b64encode(x).decode()
    return json.dumps({"v": 1, "ts": int(time.time() * 1000), "tuz": b(tuz), "iv": b(iv), "ct": b(ct)})


# ---------- GitHub (Alfred-veri) ----------
def gh(yol, metod="GET", govde=None):
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/contents/{yol}", method=metod,
                                 data=json.dumps(govde).encode() if govde else None,
                                 headers={"Authorization": "Bearer " + os.environ["VERI_TOKEN"],
                                          "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                                          "User-Agent": "alfred-rapor"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise RuntimeError(f"GitHub {yol}: HTTP {e.code} {e.read(200)}")


def oku(yol):
    j = gh(yol)
    if not j:
        return None, None
    return json.loads(base64.b64decode(j["content"]).decode()), j["sha"]


def yaz(yol, icerik, sha):
    g = {"message": "rapor " + datetime.now(TR).strftime("%Y-%m-%d"), "content": base64.b64encode(icerik.encode()).decode()}
    if sha:
        g["sha"] = sha
    gh(yol, "PUT", g)


# ---------- kural tabanlı analiz (ücretsiz, veri dışarı çıkmaz) ----------
OYNAKLIK = {"kripto": 85, "vadeli": 95, "abd": 55, "bist": 60, "altin": 30, "doviz": 12, "diger": 45}


def _n(x, k=0):
    s = f"{x:,.{k}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _y(x, k=1):
    return ("+" if x > 0 else "−" if x < 0 else "") + _n(abs(x), k) + "%"


def analiz(vr, piy, onceki):
    u = vr.get("usd") or 0
    para = vr.get("para") or "TRY"
    bsym = "$" if para == "USD" else "₺"
    usd = lambda tl: f"${_n(tl / u)}" if u else f"{_n(tl)} ₺"
    ben = vr.get("ben") or {}
    V = [x for x in ben.get("v", []) if x.get("deger")]
    top = ben.get("top") or 0
    oner, risk, izle, bol = [], [], [], []

    def o(eylem, gerekce, oncelik):
        oner.append({"eylem": eylem, "gerekce": gerekce, "oncelik": oncelik})

    # --- genel durum ---
    g = []
    if top:
        g.append(f"Portföyün {usd(top)} ({_n(top)} ₺).")
        if ben.get("km"):
            g.append(f"Toplam K/Z {_y(ben['kz'] / ben['km'] * 100)} ({usd(ben['kz'])}).")
        ok = (onceki or {}).get("metrik", {}).get("top_usd")
        if ok and u:
            d = (top / u / ok - 1) * 100
            g.append(f"Geçen haftaki rapora göre {_y(d)} ({'+' if d >= 0 else '−'}${_n(abs(top / u - ok))}).")
        if ben.get("eksik"):
            g.append(f"{ben['eksik']} varlığın fiyatı bulunamadı; bu varlıklar hesaba katılmadı.")
    else:
        g.append("Portföyünde fiyatı hesaplanabilen varlık yok.")
    aile = vr.get("aile") or {}
    if aile.get("top"):
        g.append(f"Aile portföyü {usd(aile['top'])}; ikisi birlikte {usd(top + aile['top'])}.")
    bol.append({"baslik": "Genel durum", "metin": " ".join(g)})

    # --- dağılım ---
    tur, rp = {}, 0
    for x in V:
        tur.setdefault(x["tur"], [x.get("turAd") or x["tur"], 0])[1] += x["deger"]
    if top:
        rp = sum(OYNAKLIK.get(k, 45) * v[1] for k, v in tur.items()) / top
        sira = sorted(tur.items(), key=lambda kv: -kv[1][1])
        bol.append({"baslik": "Dağılım", "metin": ", ".join(f"{v[0]} %{_n(v[1] / top * 100, 1)}" for k, v in sira)
                    + f". {len(V)} varlık, {len(tur)} varlık sınıfı."})
        kr = (tur.get("kripto", [0, 0])[1] + tur.get("vadeli", [0, 0])[1]) / top * 100
        if kr > 40:
            o(f"Kripto ağırlığını %{_n(kr, 0)}'den %30–35 bandına indirmeyi düşün",
              "Kripto en oynak varlık sınıfı; %40'ın üstünde tek bir sert düşüş toplam portföyü çok sarsar.", "yüksek")
            risk.append(f"Kripto ağırlığı yüksek (%{_n(kr, 0)}); %30'luk bir kripto düşüşü portföyü yaklaşık %{_n(kr * 0.3, 0)} geriletir.")
        elif kr > 25:
            risk.append(f"Kripto ağırlığı %{_n(kr, 0)}; dalgalanmaya hazırlıklı ol.")
        for k, v in sira:
            p_ = v[1] / top * 100
            if p_ > 60 and k not in ("doviz",):
                o(f"{v[0]} sınıfına yoğunlaşma var (%{_n(p_, 0)}); yeni alımları diğer sınıflara yönlendir",
                  "Tek bir varlık sınıfına bağlı kalmak, o piyasadaki düşüşü doğrudan sana yansıtır.", "orta")
        if "altin" not in tur and top:
            o("Portföye küçük bir altın payı (%5–10) eklemeyi değerlendir",
              "Altın hisse ve kriptoyla genelde ters/az ilişkili hareket eder; düşüşlerde dengeleyici olur.", "düşük")
    for x in sorted(V, key=lambda x: -x["deger"]):
        p_ = x["deger"] / top * 100 if top else 0
        if p_ > 25 and x["tur"] != "doviz":
            o(f"{x['ad']} tek başına portföyün %{_n(p_, 0)}'i; payını %20'nin altına çekmeyi düşün",
              "Tek varlıkta yoğunlaşma, o varlığa özgü kötü bir haberi tüm portföyün sorunu yapar.", "yüksek")

    # --- varlık varlık ---
    tek = {}
    for t in ((piy or {}).get("analiz") or {}).get("liste") or []:
        tek[str(t.get("sembol", "")).upper().replace(".IS", "")] = t
    satir = []
    for x in sorted(V, key=lambda x: -x["deger"]):
        kz = (x["deger"] / x["m"] - 1) * 100 if x.get("m") else None
        t = tek.get(str(x.get("sembol", "")).upper().replace(".IS", "").replace("USDT", ""))
        p_ = x["deger"] / top * 100 if top else 0
        s_ = f"• {x['ad']} — %{_n(p_, 1)} pay, {usd(x['deger'])}" + (f", K/Z {_y(kz)}" if kz is not None else "")
        if t:
            s_ += f". Teknik: {t.get('gorunum', '?')}" + (f", RSI {t['rsi']}" if t.get("rsi") is not None else "")
            if t.get("a1") is not None:
                s_ += f", 1 ay {_y(t['a1'])}"
            if t.get("rsi") and t["rsi"] >= 72:
                o(f"{x['ad']} aşırı alım bölgesinde (RSI {t['rsi']}); yeni alım için geri çekilme bekle",
                  "RSI 70 üstü kısa vadede yorulma işareti; kovalamak yerine kademeli alım daha güvenli.", "orta")
            if t.get("gorunum") == "Zayıf" and p_ > 5:
                o(f"{x['ad']} için teknik görünüm zayıf; zarar-kes seviyeni belirle",
                  "Fiyat ortalamalarının altında; düşüş trendinde pozisyonu planla yönetmek önemli.", "orta")
        satir.append(s_)
        if kz is not None and kz <= -25 and p_ > 3:
            o(f"{x['ad']} %{_n(abs(kz), 0)} zararda; neden aldığını yeniden değerlendir",
              "Büyük zararda 'geri gelir' diye beklemek yerine, alım gerekçen hâlâ geçerli mi bak.", "orta")
        if kz is not None and kz >= 60 and p_ > 8:
            o(f"{x['ad']} %{_n(kz, 0)} kârda; bir kısım kâr realize etmeyi düşün",
              "Büyük kâr ağırlığı da artırır; kademeli kâr almak riski dengeler.", "düşük")
    if satir:
        bol.append({"baslik": "Varlık varlık", "metin": "\n".join(satir)})

    # --- bütçe ---
    ay = [a for a in vr.get("ay", []) if not a.get("bos")]
    if ay:
        bu = vr["ay"][-1]
        gecmis = [a for a in ay if a["ay"] != bu["ay"]]
        ort = sum(a["c"] for a in gecmis) / len(gecmis) if gecmis else 0
        b = [f"{bu['ad']} (devam ediyor): gelir {bsym}{_n(bu['g'])}, gider {bsym}{_n(bu['c'])}, net {'+' if bu['g'] >= bu['c'] else '−'}{bsym}{_n(abs(bu['g'] - bu['c']))}."]
        if bu["g"]:
            tas = (bu["g"] - bu["c"]) / bu["g"] * 100
            b.append(f"Tasarruf oranı {'%' + _n(tas, 0) if tas >= 0 else '%−' + _n(-tas, 0)}.")
            if tas < 0:
                o("Bu ay gider gelirden fazla; ay sonuna kadar zorunlu olmayan harcamaları durdur",
                  f"Açık {bsym}{_n(bu['c'] - bu['g'])}; birikimden ya da yatırımdan çekmek zorunda kalabilirsin.", "yüksek")
            elif tas < 15:
                o("Tasarruf oranını %20'ye çıkarmayı hedefle", "Düzenli birikim, yatırımdan daha belirleyici bir servet etkenidir.", "orta")
        if ort:
            b.append(f"Son {len(gecmis)} ayın gider ortalaması {bsym}{_n(ort)}.")
            if bu["c"] > ort * 1.25:
                kat = sorted(bu["kat"].items(), key=lambda kv: -kv[1])[:3]
                b.append("En büyük gider kalemleri: " + ", ".join(f"{k} {bsym}{_n(v)}" for k, v in kat) + ".")
                risk.append(f"Bu ayki gider ortalamanın %{_n((bu['c'] / ort - 1) * 100, 0)} üstünde.")
            if ort and u:
                nakit = sum(x["deger"] for x in V if x["tur"] == "doviz")
                nakit_b = nakit / u if para == "USD" else nakit
                if ort:
                    kap = nakit_b / ort
                    b.append(f"Nakit (döviz) varlıkların aylık giderin yaklaşık %{_n(kap * 100, 0)}'ini karşılıyor." if kap < 1 else f"Nakit (döviz) varlıkların yaklaşık {_n(kap, 1)} aylık gideri karşılıyor.")
                    if kap < 3:
                        o("En az 3 aylık gider kadar acil durum nakdi tut",
                          f"Şu an nakit ≈ {_n(kap, 1)} aylık gider ediyor; beklenmedik bir masrafta yatırım satmak zorunda kalmamak için.", "orta")
        for k, lim in (vr.get("limit") or {}).items():
            h = bu["kat"].get(k, 0)
            if lim and h > lim:
                risk.append(f"{k} limiti aşıldı: {bsym}{_n(h)} / {bsym}{_n(lim)}.")
        bol.append({"baslik": "Bütçe ve nakit", "metin": " ".join(b)})

    # --- piyasa ---
    pz = (piy or {}).get("ozet") or []
    if pz:
        bol.append({"baslik": "Piyasa görünümü", "metin": ", ".join(
            f"{x.get('ad')} {x.get('deger')} ({_y(float(x.get('degisim') or 0), 2)})" for x in pz[:8]) + "."})
    hab = (piy or {}).get("haberler") or []
    for h in sorted(hab, key=lambda h: (not h.get("onemli"), -(h.get("ts") or 0)))[:5]:
        if h.get("baslik"):
            izle.append(h["baslik"] + (f" ({h['kaynak']})" if h.get("kaynak") else ""))

    rp = int(round(min(100, rp + (10 if any(r_.startswith("Kripto ağırlığı yüksek") for r_ in risk) else 0))))
    sira = {"yüksek": 0, "orta": 1, "düşük": 2}
    oner = sorted(oner, key=lambda x: sira[x["oncelik"]])[:7]
    yk = sum(1 for x in oner if x["oncelik"] == "yüksek")
    ozet = (bol[0]["metin"].split(". ")[0] + ". " +
            (f"Risk seviyesi {rp}/100 ({'yüksek' if rp > 60 else 'orta' if rp > 35 else 'düşük'}). ") +
            (f"{yk} öncelikli konu var." if yk else "Acil bir konu görünmüyor."))
    return {"baslik": f"Haftalık rapor · {datetime.now(TR).strftime('%d.%m.%Y')}", "ozet": ozet, "risk_puani": rp,
            "bolumler": bol, "oneriler": oner, "riskler": risk, "izlenecekler": izle,
            "not": "Bu rapor kurallara dayalı otomatik bir analizdir; yatırım danışmanlığı değildir, kararlar sana aittir.",
            "metrik": {"top_usd": top / u if u and top else None}}


def piyasa_oku():
    try:
        with open(os.path.join(KOK, "data", "piyasa.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def main():
    sifre = os.environ["VERI_SIFRE"]
    f, _ = oku("ozet.json")
    if not f:
        raise SystemExit("ozet.json yok: Alfred'i senkron açıkken bir kez aç (portföy özeti buluta yazılsın).")
    oz = coz(f, sifre)
    if not oz.get("veri"):
        raise SystemExit("Özet eski sürümden: Alfred'i aç, Portföy › Haftalık portföy raporu › Özeti şimdi gönder'e bas.")
    eski, sha = oku("rapor.json")
    liste = coz(eski, sifre) if eski else []
    rapor = analiz(oz["veri"], piyasa_oku(), liste[0] if liste else None)
    rapor["tarih"] = datetime.now(TR).isoformat(timespec="minutes")
    rapor["model"] = "kural"
    liste = ([rapor] + [r for r in liste if r.get("tarih") != rapor["tarih"]])[:12]
    yaz("rapor.json", sifrele(liste, sifre), sha)
    print("Rapor yazıldı:", rapor.get("baslik"))
    try:
        sys.path.insert(0, KOK)
        from okx_takip import _vapid_ozel, _b64u
        from pywebpush import webpush
        for s_ in [x.strip() for x in (os.environ.get("WEBPUSH_SUBS") or "").splitlines() if x.strip().startswith("{")]:
            try:
                webpush(subscription_info=json.loads(s_), vapid_private_key=_b64u(_vapid_ozel()),
                        vapid_claims={"sub": "mailto:alfred@example.com"}, ttl=86400,
                        data=json.dumps({"title": "📊 Haftalık portföy raporun hazır",
                                         "body": (rapor.get("ozet") or "")[:170], "url": "./#rapor"}))
            except Exception as e:
                print("Bildirim hatası:", str(e)[:150])
    except Exception as e:
        print("Bildirim gönderilemedi:", e)


if __name__ == "__main__":
    main()

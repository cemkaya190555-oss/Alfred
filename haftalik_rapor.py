"""Haftalık portföy raporu (her pazar ~22:00 TR).

1. Alfred'in şifreli bulut deposundan (Alfred-veri) uygulamanın yazdığı güncel bütçe/portföy özetini (ozet.json) okur.
2. Piyasa verisi ve haberlerle birlikte GitHub Models'e (ücretsiz) gönderir; ayrıntılı analiz ve öneri raporu alır.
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


# ---------- yapay zekâ ----------
SISTEM = """Sen Cem'in kişisel yatırım analistisin (Alfred uygulamasının içindesin). Türkçe, net, samimi ama profesyonel yaz.
Cem'in bütçe ve portföy verisini, güncel piyasa fiyatlarını ve haberleri inceleyip HAFTALIK RAPOR hazırlıyorsun.
Kurallar:
- Rakamlarla konuş: dağılım yüzdeleri, yoğunlaşma, K/Z, nakit oranı, kur etkisi (USD bazında).
- Somut, uygulanabilir öneriler ver (ör. "kripto ağırlığı %48; %30-35 bandına çekmek için X'ten kademeli kâr al"), her öneriye gerekçe ve öncelik yaz.
- Riskleri ve bu hafta izlenecek olayları belirt.
- Kesin getiri vaadi verme; bunun lisanslı yatırım danışmanlığı olmadığını, kararın Cem'e ait olduğunu tek cümleyle belirt.
- Veri eksikse (fiyat yok vb.) bunu söyle, uydurma.
Çıktın SADECE şu JSON olsun (başka metin yok):
{"baslik": str, "ozet": str (3-4 cümle), "risk_puani": int (0-100, portföyün genel risk seviyesi),
 "bolumler": [{"baslik": str, "metin": str}],   // Genel durum, Dağılım, Bütçe ve nakit, Varlık varlık değerlendirme, Piyasa görünümü
 "oneriler": [{"eylem": str, "gerekce": str, "oncelik": "yüksek"|"orta"|"düşük"}],
 "riskler": [str], "izlenecekler": [str], "not": str}"""


MODELLER = [m for m in (os.environ.get("RAPOR_MODEL") or "openai/gpt-4.1,openai/gpt-4o,openai/gpt-4.1-mini").split(",") if m]


UCLAR = [("https://models.github.ai/inference/chat/completions", lambda m: m),
         ("https://models.inference.ai.azure.com/chat/completions", lambda m: m.split("/")[-1])]


class _Yonlendirme(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError(f"HTTP {code} yönlendirme -> {newurl}")


_ac = urllib.request.build_opener(_Yonlendirme).open


def _istek(uc, m, mesaj, json_modu):
    g = {"model": m, "max_tokens": 3500, "temperature": 0.4,
         "messages": [{"role": "system", "content": SISTEM}, {"role": "user", "content": mesaj}]}
    if json_modu:
        g["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(uc, method="POST", data=json.dumps(g).encode(),
                                 headers={"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"],
                                          "Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": "alfred-rapor"})
    with _ac(req, timeout=180) as r:
        durum, son_url, ham = r.status, r.geturl(), r.read().decode("utf-8", "replace")
    try:
        j = json.loads(ham)
    except Exception:
        raise RuntimeError(f"yanıt JSON değil (HTTP {durum}, {son_url}): " + ham[:200])
    try:
        ch = j["choices"][0]
        icerik = ch["message"].get("content")
        if isinstance(icerik, list):
            icerik = "".join(x.get("text", "") for x in icerik if isinstance(x, dict))
        icerik = (icerik or "").strip()
    except Exception:
        raise RuntimeError("beklenmeyen yanıt: " + ham[:300])
    if "{" not in icerik:
        raise RuntimeError(f"boş/JSON'suz içerik (finish_reason={ch.get('finish_reason')}): " + ham[:300])
    return json.loads(icerik[icerik.find("{"):icerik.rfind("}") + 1])


def yz(mesaj):
    """GitHub Models (ücretsiz): Actions'ın kendi GITHUB_TOKEN'ı ile, ek anahtar/ücret yok."""
    mesaj = mesaj[:15000]  # ücretsiz katmanın istek başı ~8000 token sınırı
    son = None
    for uc, ad in UCLAR:
        for m in MODELLER:
            for json_modu in (True, False):
                try:
                    return _istek(uc, ad(m), mesaj, json_modu), m
                except urllib.error.HTTPError as e:
                    son = f"{uc} {m}: HTTP {e.code} {e.read(300)}"
                except Exception as e:
                    son = f"{uc} {m}: {e}"
                print("Denenemedi ->", son)
    raise RuntimeError("Yapay zekâ modeline ulaşılamadı: " + str(son))


def piyasa_metni():
    try:
        with open(os.path.join(KOK, "data", "piyasa.json"), encoding="utf-8") as f:
            p = json.load(f)
    except Exception:
        return ""
    L = ["GÜNCEL PİYASA:"]
    for x in p.get("ozet", [])[:12]:
        L.append(f"- {x.get('ad')}: {x.get('deger')} ({x.get('degisim')}%)")
    liste = (p.get("analiz") or {}).get("liste") or []
    if liste:
        L.append("TEKNİK GÖRÜNÜM (izlenen varlıklar):")
        for x in liste[:20]:
            L.append("- " + json.dumps({k: v for k, v in x.items() if k not in ("gerekce_uzun",)}, ensure_ascii=False)[:220])
    haber = p.get("haberler") or p.get("haber") or []
    if haber:
        L.append("SON HABERLER:")
        for h in haber[:12]:
            L.append(f"- {h.get('baslik') or h.get('title')} ({h.get('kaynak') or ''})")
    return "\n".join(L)


def main():
    sifre = os.environ["VERI_SIFRE"]
    f, _ = oku("ozet.json")
    if not f:
        raise SystemExit("ozet.json yok: Alfred'i senkron açıkken bir kez aç (portföy özeti buluta yazılsın).")
    oz = coz(f, sifre)
    yas = (time.time() * 1000 - oz.get("zaman", 0)) / 86400000
    mesaj = (f"Bugün {datetime.now(TR).strftime('%d.%m.%Y')}. Aşağıdaki özet {yas:.1f} gün önce uygulamadan alındı.\n\n"
             + oz["metin"] + "\n\n" + piyasa_metni())
    rapor, model = yz(mesaj)
    rapor["tarih"] = datetime.now(TR).isoformat(timespec="minutes")
    rapor["model"] = model
    eski, sha = oku("rapor.json")
    liste = coz(eski, sifre) if eski else []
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

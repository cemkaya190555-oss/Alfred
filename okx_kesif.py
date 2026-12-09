"""OKX keşif 5: Efe'nin hesabı (245FCB23F543F467) için OKX web sitesinin kopya-trade/topluluk
veri adreslerini doğrudan dener; durum kodlarını ve örnek cevapları data/okx_kesif.json'a yazar."""
import json, time, urllib.request, urllib.error

KOD = "245FCB23F543F467"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
YOLLAR = [
    "/priapi/v5/ecotrade/public/community/user/position-current",
    "/priapi/v5/ecotrade/public/community/user/position-history",
    "/priapi/v5/ecotrade/public/community/user/trade-records",
    "/priapi/v5/ecotrade/public/community/user/basic-info",
    "/priapi/v5/ecotrade/public/community/user/asset",
    "/priapi/v5/ecotrade/public/community/user/pnl",
    "/priapi/v5/ecotrade/public/positions-v2",
    "/priapi/v5/ecotrade/public/position-summary",
    "/priapi/v5/ecotrade/public/trade-records",
    "/priapi/v5/ecotrade/public/basic-info",
    "/priapi/v5/ecotrade/public/trade-data",
    "/priapi/v5/ecotrade/public/yield-pnl",
    "/api/v5/copytrading/public-current-subpositions",
]
HOSTLAR = ["https://www.okx.com", "https://my.okx.com", "https://tr.okx.com"]

def dene(u):
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA, "Accept": "application/json",
                "Accept-Language": "en-US,en;q=0.9", "Referer": f"https://www.okx.com/copy-trading/account/{KOD}?tab=trade"}), timeout=20) as r:
            return r.status, r.read(3000).decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, e.read(500).decode("utf-8", "ignore")
    except Exception as e:
        return 0, repr(e)[:200]

sonuc = []
for h in HOSTLAR:
    for y in YOLLAR:
        q = f"uniqueName={KOD}&instType=SWAP&limit=10&t={int(time.time()*1000)}"
        if "copytrading" in y:
            q = f"uniqueCode={KOD}&instType=SWAP"
        st, t = dene(f"{h}{y}?{q}")
        sonuc.append({"host": h, "yol": y, "durum": st, "ornek": t[:2000]})
        print(st, h, y, t[:120].replace("\n", " "))
        time.sleep(0.4)
json.dump({"zaman": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), "sonuc": sonuc},
          open("data/okx_kesif.json", "w"), ensure_ascii=False, indent=1)

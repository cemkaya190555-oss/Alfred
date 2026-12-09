"""OKX keşif 4: Efe'nin copy-trading hesap sayfasını (tab=trade) gerçek tarayıcıda açar,
sayfanın pozisyon/işlem verisini çektiği /priapi adreslerini ve örnek cevaplarını data/okx_kesif.json'a yazar."""
import asyncio, json, time
from playwright.async_api import async_playwright

KOD = "245FCB23F543F467"
SAYFALAR = [f"https://www.okx.com/copy-trading/account/{KOD}?tab=trade",
            f"https://www.okx.com/en-eu/copy-trading/account/{KOD}?tab=trade"]
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

async def incele(b, url, sonuc):
    ctx = await b.new_context(locale="en-US", user_agent=UA, viewport={"width": 1280, "height": 1000})
    pg = await ctx.new_page()
    k = {"sayfa": url, "istekler": [], "hata": None}
    async def yanit(r):
        if r.request.resource_type not in ("xhr", "fetch") or "/priapi/" not in r.url and "/api/" not in r.url:
            return
        try:
            t = await r.text()
        except Exception:
            t = ""
        k["istekler"].append({"url": r.url[:700], "durum": r.status, "ornek": t[:2200]})
    pg.on("response", yanit)
    try:
        await pg.goto(url, wait_until="networkidle", timeout=90000)
        await pg.wait_for_timeout(6000)
        for ad in ("Trade", "Trades", "Positions", "Current positions", "Position history", "Order history", "History"):
            try:
                el = pg.get_by_text(ad, exact=True).first
                if await el.count():
                    await el.click(timeout=3000); await pg.wait_for_timeout(3500)
            except Exception:
                pass
        k["son_adres"] = pg.url
        k["baslik"] = await pg.title()
        k["metin"] = (await pg.inner_text("body"))[:4000]
    except Exception as e:
        k["hata"] = repr(e)[:400]
    sonuc.append(k)
    await ctx.close()

async def main():
    sonuc = []
    async with async_playwright() as p:
        b = await p.chromium.launch()
        for u in SAYFALAR:
            await incele(b, u, sonuc)
        await b.close()
    json.dump({"zaman": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), "sonuc": sonuc},
              open("data/okx_kesif.json", "w"), ensure_ascii=False, indent=1)
    print([(s["sayfa"], len(s["istekler"]), s["hata"]) for s in sonuc])

asyncio.run(main())

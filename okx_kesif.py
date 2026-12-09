"""OKX keşif: Efe'nin 'Canlı Cüzdan' profil sayfasını gerçek bir tarayıcıda açar,
sayfanın pozisyon verisini hangi adresten çektiğini bulur ve data/okx_kesif.json'a yazar.
Gizli bilgi kullanmaz; sadece herkese açık sayfayı ziyaret eder."""
import asyncio, json, re, time
from playwright.async_api import async_playwright

LINKLER = ["https://okx.com/ul/6MGCVZe", "https://okx.com/ul/LoEShnj"]
ANAHTAR = re.compile(r"instId|posSide|avgPx|openAvgPx|lever|upl|position|subPos", re.I)
SEKME = ["Trading", "Positions", "Current positions", "Portfolio", "İşlem", "Pozisyonlar", "Trades"]

async def incele(b, link, sonuc):
    ctx = await b.new_context(locale="en-US", viewport={"width": 1280, "height": 900},
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36")
    pg = await ctx.new_page()
    kayit = {"link": link, "yonlendirme": [], "istekler": [], "adaylar": [], "sekmeler": [], "hata": None}
    pg.on("framenavigated", lambda f: f == pg.main_frame and kayit["yonlendirme"].append(f.url))
    async def yanit(r):
        u = r.url
        if r.request.resource_type not in ("xhr", "fetch"):
            return
        kayit["istekler"].append(u.split("?")[0] + ("?" + u.split("?", 1)[1][:200] if "?" in u else ""))
        try:
            t = await r.text()
        except Exception:
            return
        if ANAHTAR.search(t):
            kayit["adaylar"].append({"url": u[:600], "durum": r.status, "ornek": t[:2500]})
    pg.on("response", yanit)
    try:
        await pg.goto(link, wait_until="domcontentloaded", timeout=60000)
        await pg.wait_for_timeout(8000)
        for s in SEKME:
            try:
                el = pg.get_by_text(s, exact=True).first
                if await el.count():
                    await el.click(timeout=3000)
                    kayit["sekmeler"].append(s)
                    await pg.wait_for_timeout(4000)
            except Exception:
                pass
        for _ in range(4):
            await pg.mouse.wheel(0, 1500); await pg.wait_for_timeout(1500)
        kayit["son_adres"] = pg.url
        kayit["baslik"] = await pg.title()
        govde = await pg.content()
        kayit["kimlikler"] = sorted(set(re.findall(r'"(?:uniqueName|uniqueCode|userId|uid|authorId|traderId|profileId)"\s*:\s*"([^"]{4,64})"', govde)))[:40]
        kayit["metin"] = (await pg.inner_text("body"))[:3000]
        await pg.screenshot(path=f"data/okx_kesif_{len(sonuc)}.png", full_page=False)
    except Exception as e:
        kayit["hata"] = repr(e)[:500]
    kayit["istekler"] = sorted(set(kayit["istekler"]))[:300]
    sonuc.append(kayit)
    await ctx.close()

async def main():
    sonuc = []
    async with async_playwright() as p:
        b = await p.chromium.launch()
        for l in LINKLER:
            await incele(b, l, sonuc)
        await b.close()
    json.dump({"zaman": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), "sonuc": sonuc},
              open("data/okx_kesif.json", "w"), ensure_ascii=False, indent=1)
    print(json.dumps([{k: (len(v) if isinstance(v, list) else v) for k, v in s.items() if k != "metin"} for s in sonuc], ensure_ascii=False, indent=1))

asyncio.run(main())

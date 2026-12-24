"""探测：打开创作者主页，截获 user/profile 接口，查找 IP 属地字段。"""
import asyncio, json, sys
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as pw:
        br = await pw.chromium.connect_over_cdp("http://127.0.0.1:9223")
        ctx = br.contexts[0]
        for sec in sys.argv[1:]:
            page = await ctx.new_page(); got = {}
            async def on_resp(r):
                if "/user/profile/other" in r.url:
                    try: got["p"] = await r.json()
                    except Exception: pass
            page.on("response", on_resp)
            await page.goto(f"https://www.douyin.com/user/{sec}", wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(8000)
            u = (got.get("p") or {}).get("user") or {}
            text = await page.evaluate("document.body.innerText")
            print(json.dumps({"api_captured": bool(u), "ip_location": u.get("ip_location"), "city": u.get("city"),
                              "province": u.get("province"),
                              "dom": [l for l in text.splitlines() if "IP" in l][:2]}, ensure_ascii=False))
            await page.close()
asyncio.run(main())

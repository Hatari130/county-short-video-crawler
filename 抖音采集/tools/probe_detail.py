"""探测：打开视频页，截获页面自己请求的 aweme/detail 接口，查找 IP 属地字段。"""
import asyncio, json, sys
from playwright.async_api import async_playwright

IDS = sys.argv[1:]

def find_ip(o, path=""):
    hits = []
    if isinstance(o, dict):
        for k, v in o.items():
            p = f"{path}.{k}"
            if any(s in k.lower() for s in ("ip_attribution", "ip_label", "iplabel", "ipattribution", "ip_location")):
                hits.append((p, v))
            hits += find_ip(v, p)
    elif isinstance(o, list):
        for i, v in enumerate(o[:50]):
            hits += find_ip(v, f"{path}[{i}]")
    return hits

async def main():
    async with async_playwright() as pw:
        br = await pw.chromium.connect_over_cdp("http://127.0.0.1:9223")
        ctx = br.contexts[0]
        for vid in IDS:
            page = await ctx.new_page()
            got = {}
            async def on_resp(r):
                if "/aweme/v1/web/aweme/detail" in r.url:
                    try: got["detail"] = await r.json()
                    except Exception: pass
            page.on("response", on_resp)
            await page.goto(f"https://www.douyin.com/video/{vid}", wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(8000)
            text = await page.evaluate("document.body.innerText")
            dom_ip = [l for l in text.splitlines() if "IP" in l][:3]
            d = got.get("detail") or {}
            print(json.dumps({"id": vid, "detail_api_captured": bool(d),
                              "ip_fields": find_ip(d)[:5], "dom_ip_lines": dom_ip}, ensure_ascii=False))
            await page.close()

asyncio.run(main())

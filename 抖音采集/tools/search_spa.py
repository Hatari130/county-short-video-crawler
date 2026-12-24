"""检索一个关键词的作品列表 —— 替代 MediaCrawler 的 main.py --type search。纯本机代码，不调用 AI。

为什么不用 MediaCrawler 的检索：2026-12-06 起抖音搜索接口的 a_bogus 算法更新，
MediaCrawler 里那份 JS 签名（以及桥里的同步实现）算出来的签名一律被服务端判
`verify_check`，返回空列表。本脚本改成让 ego 页面自己发搜索请求（前端 SDK 签名
必然正确），从 CDP 的 Network 事件里抓响应体，再用与 MediaCrawler
`store/douyin/__init__.py::update_douyin_aweme` 完全一致的字段映射落盘，
下游的 creators.py / comments.py / downloader.py / frames.py 无需改动。

用法（在 抖音采集 目录下）：
  python tools/search_spa.py --dir "data/黑龙江省-海伦市" --kw "海伦市" --n 50
产出：
  <dir>/douyin/jsonl/search_contents_<日期>.jsonl   作品摘要（与 MediaCrawler 同结构）
  <dir>/dy/raw/raw_aweme.jsonl                      原始作品 JSON（供补采字段用）
"""
import argparse, json, random, sys, time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "tools"))
from ts_bridge import spa_search  # noqa: E402
from poi_util import extract_poi, parse_county_dir  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--dir", required=True)
ap.add_argument("--kw", required=True)
ap.add_argument("--n", type=int, default=50)
ap.add_argument("--rounds", type=int, default=12, help="综合排序滚轮次数，影响能翻到多少页")
ap.add_argument("--sort", default="general", choices=("general", "latest", "both", "hybrid"),
                help="排序模式：general(综合) / latest(最新) / both(全词双排序) / hybrid(首词双排序+其余词综合n=100)")
ap.add_argument("--latest-n", type=int, default=80, help="sort=both/latest 时最新发布目标条数")
ap.add_argument("--latest-rounds", type=int, default=16, help="最新发布滚轮次数")
ap.add_argument("--micro-poi-only", action="store_true",
                help="仅将带本县微观 POI 的视频写入 search_contents 与 raw_aweme")
a = ap.parse_args()

DATA = Path(a.dir).resolve()
_, COUNTY_NAME, COUNTY_ADCODE = parse_county_dir(DATA)
JL = DATA / "douyin" / "jsonl"
RAW = DATA / "dy" / "raw"
JL.mkdir(parents=True, exist_ok=True)
RAW.mkdir(parents=True, exist_ok=True)

# ---- 以下四个函数与 MediaCrawler media_platform/douyin/media.py 保持一致 ----
_VIDEO_ADDR_KEYS = ("play_addr_h264", "play_addr_256", "play_addr")
_COVER_KEYS = ("raw_cover", "origin_cover", "cover", "dynamic_cover")


def _url_list_of(container):
    if not isinstance(container, dict):
        return []
    return [u for u in (container.get("url_list") or []) if u and isinstance(u, str)]


def extract_image_urls(item):
    urls = []
    for image in item.get("images") or []:
        cand = _url_list_of(image)
        if cand:
            urls.append(cand[-1])
    return urls


def extract_cover_url(item):
    video = item.get("video")
    if not isinstance(video, dict):
        return ""
    for key in _COVER_KEYS:
        cand = _url_list_of(video.get(key))
        if cand:
            return cand[-1]
    return ""


def extract_video_urls(item):
    video = item.get("video")
    if not isinstance(video, dict):
        return []
    for key in _VIDEO_ADDR_KEYS:
        cand = _url_list_of(video.get(key))
        if cand:
            return list(reversed(cand))
    bit_rates = [e for e in (video.get("bit_rate") or []) if isinstance(e, dict)]
    for entry in sorted(bit_rates, key=lambda x: x.get("bit_rate", 0), reverse=True):
        cand = _url_list_of(entry.get("play_addr"))
        if cand:
            return list(reversed(cand))
    return []


def anonymize_user_id(user_id):
    import hashlib
    if user_id is None:
        return ""
    s = str(user_id).strip()
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16] if s else ""


def mask_nickname(name):
    if name is None:
        return ""
    s = str(name)
    if len(s) <= 1:
        return "*"
    if len(s) == 2:
        return s[0] + "*"
    return s[0] + "***" + s[-1]
# ---- 以上与 MediaCrawler 保持一致 ----


def to_row(item, keyword):
    author = item.get("author") or {}
    st = item.get("statistics") or {}
    music = item.get("music") or {}
    poi = extract_poi(item, expected_adcode=COUNTY_ADCODE, county_name=COUNTY_NAME)
    aid = item.get("aweme_id")
    return {
        "aweme_id": aid,
        "aweme_type": str(item.get("aweme_type")),
        "title": item.get("desc", ""),
        "desc": item.get("desc", ""),
        "create_time": item.get("create_time"),
        "creator_hash": anonymize_user_id(author.get("uid")),
        "nickname": mask_nickname(author.get("nickname")),
        "liked_count": str(st.get("digg_count")),
        "collected_count": str(st.get("collect_count")),
        "comment_count": str(st.get("comment_count")),
        "share_count": str(st.get("share_count")),
        "last_modify_ts": int(time.time() * 1000),
        "aweme_url": f"https://www.douyin.com/video/{aid}",
        "cover_url": extract_cover_url(item),
        "video_download_url": (extract_video_urls(item) or [""])[0],
        "music_download_url": ((music.get("play_url") or {}).get("uri") or ""),
        "note_download_url": ",".join(extract_image_urls(item)),
        "source_keyword": keyword,
        "sort_mode": item.get("_sort_mode") or a.sort,
        "ip_location": item.get("ip_attribution") or item.get("ip_label") or "",
        "duration_ms": (item.get("video") or {}).get("duration") or item.get("duration"),
        "music_title": music.get("title", ""),
        "music_author": music.get("author", ""),
        "poi_name": poi["poi_name"],
        "poi_id": poi["poi_id"],
        "poi_type_code": poi["poi_type_code"],
        "poi_lng": poi["poi_lng"],
        "poi_lat": poi["poi_lat"],
        "poi_adcode": poi["poi_adcode"],
        "poi_district": poi["poi_district"],
        "poi_user_count": poi["poi_user_count"],
        "poi_item_count": poi["poi_item_count"],
        "poi_level": poi["poi_level"],
        "is_local_micro_poi": poi["is_local_micro_poi"],
    }


def existing_ids():
    ids = set()
    for p in JL.glob("search_contents_*.jsonl"):
        for line in open(p, encoding="utf-8", errors="ignore"):
            try:
                ids.add(json.loads(line)["aweme_id"])
            except Exception:
                pass
    return ids


t0 = time.time()
kw_list = [k.strip() for k in a.kw.split(",") if k.strip()]
KW_DONE_FILE = DATA / "dy" / "keywords_done.jsonl"

def done_keywords():
    done_by_kw = {}  # kw -> set of completed sort modes
    if KW_DONE_FILE.exists():
        for line in open(KW_DONE_FILE, encoding="utf-8", errors="ignore"):
            try:
                r = json.loads(line)
                if r.get("ok") and r.get("keyword") and r.get("sort"):
                    done_by_kw.setdefault(r["keyword"], set()).add(r["sort"])
            except Exception:
                pass
    return done_by_kw

done_by_kw = done_keywords()
have = existing_ids()
out_path = JL / f"search_contents_{time.strftime('%Y-%m-%d')}.jsonl"
raw_path = RAW / "raw_aweme.jsonl"

tot_fetched = tot_new = tot_micro_new = tot_micro_gen = tot_micro_lat = tot_reqs = tot_verify = tot_rate_limit = 0
any_nav_fail = False
per_kw = []

for kw_idx, kw in enumerate(kw_list):
    if a.sort == "hybrid":
        eff_sort = "both" if kw_idx == 0 else "general"
        eff_n = a.n if kw_idx == 0 else min(a.n, 100)
        eff_rounds = a.rounds if kw_idx == 0 else min(a.rounds, 18)
    else:
        eff_sort = a.sort
        eff_n = a.n
        eff_rounds = a.rounds

    got_sorts = done_by_kw.get(kw, set())
    is_done = ("both" in got_sorts) or (eff_sort in got_sorts)
    if is_done:
        per_kw.append({"keyword": kw, "sort": eff_sort, "skipped": True})
        continue
    kt0 = time.time()
    res = spa_search(
        kw,
        max_items=eff_n,
        rounds=eff_rounds,
        sort=eff_sort,
        latest_max=a.latest_n,
        latest_rounds=a.latest_rounds,
    )
    items = res.get("items") or []
    new = [it for it in items if it.get("aweme_id") and str(it["aweme_id"]) not in have]
    for it in new:
        have.add(str(it["aweme_id"]))

    new_rows = [to_row(it, kw) for it in new]
    if a.micro_poi_only:
        paired = [(it, row) for it, row in zip(new, new_rows) if row["is_local_micro_poi"]]
        save_items = [it for it, _ in paired]
        save_rows = [row for _, row in paired]
    else:
        save_items = new
        save_rows = new_rows

    if save_rows:
        with open(out_path, "a", encoding="utf-8") as f:
            for row in save_rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        with open(raw_path, "a", encoding="utf-8") as f:
            for it in save_items:
                f.write(json.dumps(it, ensure_ascii=False) + "\n")

    vh = int(res.get("verifyHits") or 0)
    rl = int(res.get("rateLimitHits") or 0)
    nf = bool(res.get("navFailed"))
    if nf:
        any_nav_fail = True
    n_micro = sum(1 for r in new_rows if r["is_local_micro_poi"])
    n_mgen = sum(1 for r in new_rows if r["is_local_micro_poi"] and r["sort_mode"] == "general")
    n_mlat = sum(1 for r in new_rows if r["is_local_micro_poi"] and r["sort_mode"] == "latest")

    tot_fetched += len(items)
    tot_new += len(new)
    tot_micro_new += n_micro
    tot_micro_gen += n_mgen
    tot_micro_lat += n_mlat
    tot_reqs += int(res.get("requests") or 0)
    # 区分真被验证码挡死（抓回 < 40 条）vs 深翻尾页偶发 1 次验证（已抓回 >= 40 条主体数据）
    hard_verify = (vh > 0 and len(items) < 40)
    if hard_verify:
        tot_verify += vh
    tot_rate_limit += rl

    kw_ok = (len(items) > 0 and not hard_verify and rl == 0 and not nf)
    kw_rec = {
        "keyword": kw,
        "sort": eff_sort,
        "mode": a.sort,
        "fetched": len(items),
        "new": len(new),
        "new_micro": n_micro,
        "latestClicked": res.get("latestClicked"),
        "verifyHits": vh,
        "softTailVerify": bool(vh > 0 and not hard_verify),
        "rateLimitHits": rl,
        "navFailed": nf,
        "ok": kw_ok,
        "minutes": round((time.time() - kt0) / 60, 1),
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if res.get("diag"):
        kw_rec["diag"] = res["diag"]
    per_kw.append(kw_rec)
    with open(KW_DONE_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(kw_rec, ensure_ascii=False) + "\n")

    if hard_verify or rl > 0:
        # 触发真验证码卡死或频控 2484，立刻中止本县剩余关键词，避免继续空烧
        break
    if vh > 0 and kw != kw_list[-1]:
        # 尾页偶发验证：额外多冷却一会儿再进下一词
        time.sleep(random.uniform(25.0, 40.0))
    elif kw != kw_list[-1]:
        # 词间随机停顿 12-20 秒，柔化请求频率、降低触发滑块概率
        time.sleep(random.uniform(12.0, 20.0))

print(json.dumps({
    "keywords": kw_list,
    "sort": a.sort,
    "fetched": tot_fetched,
    "new": tot_new,
    "new_local_micro_poi": tot_micro_new,
    "new_micro_general": tot_micro_gen,
    "new_micro_latest": tot_micro_lat,
    "requests": tot_reqs,
    "verifyHits": tot_verify,
    "rateLimitHits": tot_rate_limit,
    "navFailed": any_nav_fail,
    "per_kw": per_kw,
    "minutes": round((time.time() - t0) / 60, 1),
}, ensure_ascii=False))
if tot_rate_limit > 0:
    sys.exit(3)
if tot_verify > 0:
    sys.exit(2)

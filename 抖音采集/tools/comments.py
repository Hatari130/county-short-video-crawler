"""补采一个县城的一级评论（直连 TaskSpace 桥版，不采二级回复）。
纯本机代码，不调用 AI。

相比旧版逐批拉起 MediaCrawler：
  - 跳过多余的 aweme/detail 重复抓取与进程冷启动，直接调用 /aweme/v1/web/comment/list/
  - 落盘字段与 MediaCrawler store/douyin/__init__.py::update_dy_aweme_comment 完全一致
  - 同步写入 douyin/jsonl/detail_comments_<日期>.jsonl 与 dy/raw/raw_comment.jsonl
  - 支持断点续采（自动跳过已采完的视频，含实际返回 0 条评论的视频）

用法（在 抖音采集 目录下）：
  # 采该县全部带本县微观 POI 的视频，每条最多 100 条一级评论（有多少采多少）
  python tools/comments.py --dir "data/安徽省-肥东县" --micro-poi-only
  # 兼容旧用法：取评论最多的前 5 条视频
  python tools/comments.py --dir "data/安徽省-泾县" --top 5 --per 100
"""
import argparse, collections, glob, hashlib, json, os, random, subprocess, sys, time, urllib.parse
from pathlib import Path

NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "tools"))
import ts_bridge  # noqa: E402
from poi_util import local_micro_poi_map  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--dir", required=True)
ap.add_argument("--top", type=int, default=None,
                help="最多采几条视频（0=不限全采；开启 --micro-poi-only 时默认 0，否则默认 5）")
ap.add_argument("--per", type=int, default=100, help="每条视频最多采多少条一级评论")
ap.add_argument("--micro-poi-only", action="store_true",
                help="仅采带本县微观 POI 的视频（不限数量，每条有多少采多少至 --per）")
ap.add_argument("--max-per-poi", type=int, default=0,
                help="同一微观 POI 最多选几条视频（0=不限）")
ap.add_argument("--delay-min", type=float, default=1.4, help="每页评论请求最小间隔秒数")
ap.add_argument("--delay-max", type=float, default=2.4, help="每页评论请求最大间隔秒数")
a = ap.parse_args()

if a.top is None:
    a.top = 0 if a.micro_poi_only else 5

DATA = Path(a.dir).resolve()
JL = DATA / "douyin" / "jsonl"
RAW = DATA / "dy" / "raw"
LOGS = DATA / "logs"
JL.mkdir(parents=True, exist_ok=True)
RAW.mkdir(parents=True, exist_ok=True)
LOGS.mkdir(parents=True, exist_ok=True)

DONE_IDS_FILE = DATA / "dy" / "comments_fetched_ids.jsonl"
CMT_OUT = JL / f"detail_comments_{time.strftime('%Y-%m-%d')}.jsonl"
RAW_OUT = RAW / "raw_comment.jsonl"

COMMON = {
    "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
    "version_code": "190600", "version_name": "19.6.0", "update_version_code": "170400",
    "pc_client_type": "1", "cookie_enabled": "true", "browser_language": "zh-CN",
    "browser_platform": "MacIntel", "browser_name": "Chrome", "browser_version": "125.0.0.0",
    "browser_online": "true", "engine_name": "Blink", "os_name": "Mac OS", "os_version": "10.15.7",
    "cpu_core_num": "8", "device_memory": "8", "engine_version": "109.0", "platform": "PC",
    "screen_width": "2560", "screen_height": "1440", "effective_type": "4g", "round_trip_time": "50",
}


def num(x):
    try:
        return int(x)
    except Exception:
        return 0


def anonymize_user_id(uid):
    if uid is None:
        return ""
    s = str(uid).strip()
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


def extract_comment_images(comment_item):
    urls = []
    for img in comment_item.get("image_list") or []:
        if not isinstance(img, dict):
            continue
        for key in ("origin_url", "medium_url", "thumb_url"):
            u = img.get(key)
            if isinstance(u, dict) and u.get("url_list"):
                urls.append(u["url_list"][0])
                break
    return urls


def to_comment_row(aweme_id, c):
    user = c.get("user") or {}
    return {
        "comment_id": str(c.get("cid") or ""),
        "create_time": c.get("create_time"),
        "aweme_id": str(aweme_id),
        "content": c.get("text") or "",
        "creator_hash": anonymize_user_id(user.get("uid")),
        "nickname": mask_nickname(user.get("nickname")),
        "sub_comment_count": str(c.get("reply_comment_total", 0)),
        "like_count": c.get("digg_count") if c.get("digg_count") else 0,
        "last_modify_ts": int(time.time() * 1000),
        "parent_comment_id": str(c.get("reply_id", "0")),
        "pictures": ",".join(extract_comment_images(c)),
        "ip_location": c.get("ip_label", ""),
        "reply_to_reply_id": str(c.get("reply_to_reply_id", "0")),
    }


def load_done_aweme_ids_and_cids():
    done_vids = set()
    seen_cids = set()
    for p in glob.glob(str(JL / "detail_comments_*.jsonl")):
        for line in open(p, encoding="utf-8", errors="ignore"):
            try:
                r = json.loads(line)
            except Exception:
                continue
            aid = str(r.get("aweme_id") or "")
            cid = str(r.get("comment_id") or "")
            if aid:
                done_vids.add(aid)
            if cid:
                seen_cids.add(cid)
    if DONE_IDS_FILE.exists():
        for line in open(DONE_IDS_FILE, encoding="utf-8", errors="ignore"):
            try:
                r = json.loads(line)
                if r.get("ok") and r.get("aweme_id"):
                    done_vids.add(str(r["aweme_id"]))
            except Exception:
                pass
    return done_vids, seen_cids


def build_headers():
    headers = {"x-tt-argus": "1"}
    try:
        ck = ts_bridge.cookie_info()
        uifid = ck.get("uifid") or ""
        if uifid:
            headers["uifid"] = uifid
    except Exception:
        pass
    return headers


def get_ms_token():
    try:
        import urllib.request
        st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{ts_bridge.PORT}/state", timeout=5).read().decode("utf-8"))
        return st.get("msToken") or ""
    except Exception:
        return ""


def fetch_page(aweme_id, cursor, headers, ms_token, referer):
    params = dict(COMMON, aweme_id=str(aweme_id), cursor=str(cursor), count="20", item_type="0")
    if ms_token:
        params["msToken"] = ms_token
    for attempt in range(3):
        try:
            d = ts_bridge.call(
                "https://www.douyin.com/aweme/v1/web/comment/list/",
                params=params,
                referer=referer,
                headers=headers,
                timeout=60,
                retries=1,
            )
            if isinstance(d, dict) and ("comments" in d or "status_code" in d):
                return d
        except Exception as e:
            if attempt == 2:
                raise e
        time.sleep(2.5 + 2.5 * attempt)
        ts_bridge.ensure()
    return {}


def main():
    vids = {}
    kw_sample = DATA.name.split("-", 1)[-1]
    for p in sorted(glob.glob(str(JL / "search_contents_*.jsonl"))):
        for line in open(p, encoding="utf-8", errors="ignore"):
            try:
                r = json.loads(line)
                aid = str(r.get("aweme_id") or "")
                if aid:
                    vids[aid] = num(r.get("comment_count"))
                    if r.get("source_keyword"):
                        kw_sample = str(r["source_keyword"])
            except Exception:
                pass

    poi_map = local_micro_poi_map(DATA) if a.micro_poi_only else None
    cands = [
        (k, v) for k, v in sorted(vids.items(), key=lambda x: -x[1])
        if v > 0 and (poi_map is None or k in poi_map)
    ]

    if a.max_per_poi > 0 and poi_map is not None:
        selected = []
        poi_used = collections.Counter()
        overflow = []
        for k, v in cands:
            pid = poi_map.get(k) or k
            if poi_used[pid] < a.max_per_poi:
                selected.append(k)
                poi_used[pid] += 1
                if a.top > 0 and len(selected) >= a.top:
                    break
            else:
                overflow.append(k)
        if a.top > 0 and len(selected) < a.top:
            selected.extend(overflow[: a.top - len(selected)])
    else:
        selected = [k for k, _ in (cands[:a.top] if a.top > 0 else cands)]

    done_vids, seen_cids = load_done_aweme_ids_and_cids()
    todo = [aid for aid in selected if aid not in done_vids]
    print(f"{DATA.name}：总视频 {len(vids)} 条，候选 {len(cands)} 条，选中 {len(selected)} 条，待补采 {len(todo)} 条", flush=True)

    t0 = time.time()
    if todo:
        if not ts_bridge.ensure():
            print("TaskSpace 桥未就绪，退出", file=sys.stderr)
            sys.exit(2)
        headers = build_headers()
        ms_token = get_ms_token()
        referer = f"https://www.douyin.com/search/{urllib.parse.quote(kw_sample)}?type=general"

        consec_errors = 0
        with open(CMT_OUT, "a", encoding="utf-8") as fout, \
             open(RAW_OUT, "a", encoding="utf-8") as fraw, \
             open(DONE_IDS_FILE, "a", encoding="utf-8") as fdone, \
             open(LOGS / "comments.log", "a", encoding="utf-8") as flog:
            for idx, aid in enumerate(todo, 1):
                cursor = 0
                has_more = 1
                got = 0
                pages = 0
                ok = True
                err_msg = ""
                try:
                    while has_more and got < a.per:
                        res = fetch_page(aid, cursor, headers, ms_token, referer)
                        pages += 1
                        if not res or ("comments" not in res and res.get("status_code") not in (0, None)):
                            ok = False
                            err_msg = f"bad_resp:{str(res)[:120]}"
                            break
                        cmts = res.get("comments") or []
                        has_more = int(res.get("has_more") or 0)
                        next_cursor = res.get("cursor", 0)
                        if not cmts:
                            break
                        for c in cmts:
                            if got >= a.per:
                                break
                            cid = str(c.get("cid") or "")
                            if not cid or cid in seen_cids:
                                continue
                            seen_cids.add(cid)
                            row = to_comment_row(aid, c)
                            fout.write(json.dumps(row, ensure_ascii=False) + "\n")
                            fraw.write(json.dumps(c, ensure_ascii=False) + "\n")
                            got += 1
                        if next_cursor == cursor and has_more:
                            break
                        cursor = next_cursor
                        if has_more and got < a.per:
                            time.sleep(random.uniform(a.delay_min, a.delay_max))
                except Exception as e:
                    ok = False
                    err_msg = str(e)[:150]

                fout.flush()
                fraw.flush()
                fdone.write(json.dumps({
                    "aweme_id": aid, "expected": vids.get(aid, 0),
                    "fetched": got, "pages": pages, "ok": ok, "error": err_msg,
                    "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                }, ensure_ascii=False) + "\n")
                fdone.flush()

                msg = f"[{idx}/{len(todo)}] aweme={aid} (标称{vids.get(aid, 0)}) -> 实采 {got} 条 ({pages}页)"
                if not ok:
                    msg += f" ERR={err_msg}"
                    consec_errors += 1
                else:
                    consec_errors = 0
                print("  " + msg, flush=True)
                flog.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
                flog.flush()

                if consec_errors >= 6:
                    print("连续 6 条视频评论请求失败，疑似限流，安全停止。", flush=True)
                    sys.exit(2)
                time.sleep(random.uniform(a.delay_min, a.delay_max))

    ntop = nall = 0
    got_vids = set()
    for p in glob.glob(str(JL / "detail_comments_*.jsonl")):
        for line in open(p, encoding="utf-8", errors="ignore"):
            try:
                r = json.loads(line)
            except Exception:
                continue
            nall += 1
            got_vids.add(str(r.get("aweme_id") or ""))
            if str(r.get("parent_comment_id", "0")) in ("0", ""):
                ntop += 1
    summary = {
        "selected_videos": len(selected),
        "videos_with_comments": len(got_vids & set(selected)),
        "top_level": ntop,
        "all_comments": nall,
        "micro_poi_only": a.micro_poi_only,
        "minutes": round((time.time() - t0) / 60, 1),
        "finished": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (DATA / "_comments_done").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()

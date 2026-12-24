"""快手单县全流程微观 POI 采集器（数据完全物理隔离在 E:/05 项目/00 毕业论文数据/data_ks/<省>-<县>/）。

流程：
  1. 两词无偏搜索（复用抖音 poi_util.build_keywords(county_key)[:2]，每词默认最多 100 条）
  2. 纯 HTTP 免登录批量调 https://v.m.chenzhongtech.com/rest/wd/ugH5App/photo/simple/info
     补齐完整 POI 名称、门牌地址、精确经纬度（GCJ-02）、评论数、转发数、作者粉丝/作品数
  3. 仅保留“本县微观 POI”视频落盘到 ks/search_contents.jsonl（字段与抖音完全对齐）
  4. 仅对本县微观 POI 下载 MP4 并抽取 5–8 张差异最大化关键帧（抽完自动删 MP4 省盘）
  5. 仅对有评论的本县微观 POI 全量拉取一级评论（每条视频上限 100 条，自动断点续采）

用法：
  python ks_run.py 黑龙江省-集贤县
  python ks_run.py 黑龙江省-集贤县 --max 100 --max-comments 100
"""
import argparse, json, os, random, re, shutil, subprocess, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

NOWIN = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

KS_BASE = Path(__file__).resolve().parent
DY_TOOLS = KS_BASE.parent / "抖音采集" / "tools"
sys.path.insert(0, str(DY_TOOLS))
sys.path.insert(0, str(KS_BASE))

import numpy as np
try:
    import cv2
except ImportError:
    cv2 = None
try:
    from PIL import Image
except ImportError:
    Image = None
import poi_util
from ks_bridge import ks_search, ks_comments, up as bridge_up

DATA_KS = Path(r"E:\05 项目\00 毕业论文数据\data_ks")
SIMPLE_INFO_URL = "https://v.m.chenzhongtech.com/rest/wd/ugH5App/photo/simple/info"
H5_HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
    "Content-Type": "application/json",
    "Referer": "https://v.m.chenzhongtech.com/",
}
MIN_F, MAX_F, MIN_DIST = 5, 8, 0.12
_RE_MACRO_ADMIN = re.compile(r"^[\u4e00-\u9fa5]{2,12}(省|市|自治区|自治州|地区|盟)$")


def fetch_simple_info(photo_id, retries=2):
    """免登录获取快手视频完整 POI + 评论数 + 转发数 + 作者统计（约 9KB JSON）。"""
    payload = json.dumps({"photoId": str(photo_id)}).encode("utf-8")
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(SIMPLE_INFO_URL, data=payload, headers=H5_HEADERS, method="POST")
            with urllib.request.urlopen(req, timeout=12) as r:
                j = json.loads(r.read().decode("utf-8", errors="ignore"))
            if j.get("result") == 1:
                return j
            time.sleep(0.6 * (i + 1))
        except Exception:
            time.sleep(0.8 * (i + 1))
    return None


def classify_ks_poi(poi, prov, city, county):
    """判定快手 POI 是否为“本县具体微观 POI”，口径与抖音 poi_util.extract_poi 对齐。"""
    empty = {
        "poi_id": "", "poi_name": "", "poi_address": "", "poi_city": "",
        "poi_lng": None, "poi_lat": None, "poi_level": "none", "is_local_micro_poi": False,
    }
    if not isinstance(poi, dict):
        return empty
    pname = str(poi.get("title") or poi.get("name") or "").strip()
    addr = str(poi.get("address") or "").strip()
    pcity = str(poi.get("city") or "").strip()
    if not pname:
        return empty

    def _f(v):
        try:
            x = float(v)
            return x if x != 0.0 else None
        except Exception:
            return None

    lng = _f(poi.get("longitude"))
    lat = _f(poi.get("latitude"))

    short_c = county.rstrip("县市区") if len(county) >= 3 else county
    prov_s = poi_util._prov_short(prov)
    city_s = poi_util._city_short(city)

    # 1. 排除省/市/县级泛行政定位
    is_macro = (
        poi_util._RE_ADMIN_DOT.match(pname) is not None
        or pname in (prov, prov_s, city, city_s, county, short_c)
        or (_RE_MACRO_ADMIN.match(pname) is not None and len(pname) <= 6)
    )
    if is_macro:
        return {
            "poi_id": str(poi.get("id") or ""),
            "poi_name": pname, "poi_address": addr, "poi_city": pcity,
            "poi_lng": lng, "poi_lat": lat, "poi_level": "admin_macro", "is_local_micro_poi": False,
        }

    # 2. 判定是否落在本县境内
    in_county = False
    if county and county in addr:
        in_county = True
    elif county and county in pname and (not pcity or not city_s or city_s in pcity or prov_s in addr):
        in_county = True
    elif short_c and len(short_c) >= 2 and (not pcity or not city_s or city_s in pcity):
        # 例如地址写“集贤福双路”但没带“县”字；同时排除明确写着别的区县的情况
        if short_c in addr and not re.search(r"[\u4e00-\u9fa5]{2,4}(区|县|市)", addr.replace(prov, "").replace(city, "").replace(short_c, "")):
            in_county = True

    level = "micro_local" if (in_county and lng is not None and lat is not None) else "micro_other"
    return {
        "poi_id": str(poi.get("id") or ""),
        "poi_name": pname,
        "poi_address": addr,
        "poi_city": pcity,
        "poi_lng": lng,
        "poi_lat": lat,
        "poi_level": level,
        "is_local_micro_poi": (level == "micro_local"),
    }


def _imread(p):
    if cv2 is not None:
        return cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
    if Image is not None:
        try:
            return Image.open(str(p)).convert("HSV")
        except Exception:
            return None
    return str(p)


def _hist(img):
    if cv2 is not None:
        small = cv2.resize(img, (160, max(1, int(160 * img.shape[0] / img.shape[1]))))
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        h = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256])
        return cv2.normalize(h, h).flatten()
    if Image is not None:
        w, h0 = img.size
        small = img.resize((160, max(1, int(160 * h0 / max(1, w)))))
        arr = np.asarray(small, dtype=np.uint8)
        h_bin = (arr[:, :, 0].astype(np.int32) * 32) >> 8
        s_bin = (arr[:, :, 1].astype(np.int32) * 32) >> 8
        hist = np.bincount((h_bin * 32 + s_bin).ravel(), minlength=1024).astype(np.float32)
        s = hist.sum()
        return hist / s if s > 0 else hist
    return None


def _bhattacharyya(h1, h2):
    if cv2 is not None:
        return float(cv2.compareHist(h1, h2, cv2.HISTCMP_BHATTACHARYYA))
    bc = float(np.sum(np.sqrt(np.maximum(h1 * h2, 0.0))))
    return float(np.sqrt(max(0.0, 1.0 - min(1.0, bc))))


def _duration(mp4):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp4)],
        capture_output=True, text=True, creationflags=NOWIN,
    )
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def _farthest(hs, k):
    if not hs or hs[0] is None:
        n = len(hs)
        if n <= k:
            return list(range(n))
        return sorted({int(round(i * (n - 1) / (k - 1))) for i in range(k)})
    chosen = [0]
    while len(chosen) < min(k, len(hs)):
        best, best_d = None, -1.0
        for i in range(len(hs)):
            if i in chosen:
                continue
            d = min(_bhattacharyya(hs[i], hs[j]) for j in chosen)
            if d > best_d:
                best, best_d = i, d
        if best_d < MIN_DIST and len(chosen) >= MIN_F:
            break
        chosen.append(best)
    return sorted(chosen)


def download_and_extract_frames(pid, video_url, frames_dir, tmp_root):
    """下载单条 MP4，抽 5–8 帧后立即删 MP4。"""
    t0 = time.time()
    tmp = tmp_root / pid
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    mp4 = tmp / "video.mp4"
    try:
        req = urllib.request.Request(video_url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.kuaishou.com/"})
        with urllib.request.urlopen(req, timeout=40) as r, open(mp4, "wb") as f:
            shutil.copyfileobj(r, f)
        subprocess.run(
            ["ffmpeg", "-v", "error", "-skip_frame", "nokey", "-i", str(mp4),
             "-vf", "scale='min(1080,iw)':-2", "-vsync", "vfr", "-q:v", "3", str(tmp / "k_%05d.jpg")],
            check=False, creationflags=NOWIN,
        )
        cands = sorted(tmp.glob("k_*.jpg"))
        dur = _duration(mp4)
        if len(cands) < MIN_F and dur > 0:
            for i in range(MIN_F):
                t = dur * (i + 0.5) / MIN_F
                subprocess.run(
                    ["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(mp4), "-frames:v", "1",
                     "-vf", "scale='min(1080,iw)':-2", "-q:v", "3", str(tmp / f"u_{i:05d}.jpg")],
                    check=False, creationflags=NOWIN,
                )
            cands = sorted(tmp.glob("k_*.jpg")) + sorted(tmp.glob("u_*.jpg"))
        imgs = [(p, _imread(p)) for p in cands]
        imgs = [(p, im) for p, im in imgs if im is not None]
        saved = 0
        if imgs:
            pick = _farthest([_hist(im) for _, im in imgs], MAX_F)
            for n, idx in enumerate(pick, 1):
                shutil.copyfile(imgs[idx][0], frames_dir / f"{pid}_{n:02d}.jpg")
                saved += 1
        return {"photo_id": pid, "frames": saved, "candidates": len(cands), "duration_s": round(dur, 1), "sec": round(time.time() - t0, 1)}
    except Exception as e:
        return {"photo_id": pid, "frames": 0, "error": str(e)[:180], "sec": round(time.time() - t0, 1)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_county(county_key, max_per_kw=100, rounds=10, max_comments=100, skip_frames=False, skip_comments=False, custom_keywords=None):
    t_start = time.time()
    meta = poi_util.load_county_meta().get(county_key)
    if not meta:
        raise ValueError(f"county_list.csv 中未找到: {county_key}")
    prov, city, county = meta["省"], meta.get("地级", ""), meta["名称"]
    keywords = [k.strip() for k in custom_keywords.split(",") if k.strip()] if custom_keywords else poi_util.build_keywords(county_key)[:2]  # 默认只搜 2 词

    cdir = DATA_KS / county_key
    ks_dir = cdir / "ks"
    frames_dir = cdir / "frames"
    tmp_dir = ks_dir / "_tmp"
    ks_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    kw_log = ks_dir / "keywords_done.jsonl"
    sc_path = ks_dir / "search_contents.jsonl"
    raw_all_path = ks_dir / "poi_checked_ids.jsonl"
    cmt_path = ks_dir / "comments.jsonl"
    cmt_done_path = ks_dir / "comments_done.jsonl"
    frames_log = ks_dir / "frames_log.jsonl"

    # 读取断点状态
    done_kws = set()
    if kw_log.exists():
        for line in open(kw_log, encoding="utf-8", errors="ignore"):
            try:
                r = json.loads(line)
                if r.get("ok"):
                    done_kws.add(r.get("keyword"))
            except Exception:
                pass

    checked_ids = set()
    if raw_all_path.exists():
        for line in open(raw_all_path, encoding="utf-8", errors="ignore"):
            try:
                checked_ids.add(json.loads(line)["photo_id"])
            except Exception:
                pass

    micro_records = {}
    if sc_path.exists():
        for line in open(sc_path, encoding="utf-8", errors="ignore"):
            try:
                r = json.loads(line)
                if r.get("photo_id"):
                    micro_records[r["photo_id"]] = r
            except Exception:
                pass

    print(f"\n=== [{county_key}] 快手 2 词采集: {keywords} ===", flush=True)
    if not bridge_up():
        return {"ok": False, "error": "bridge_down"}

    # 1. 搜索 + 2. 免登录 simple/info 补 POI + 3. 过滤入库本县微观 POI
    verify_hits = 0
    for ki, kw in enumerate(keywords):
        if kw in done_kws:
            print(f"  [词 {ki+1}/{len(keywords)}] '{kw}' 已完成，跳过", flush=True)
            continue
        t_kw = time.time()
        res = ks_search(kw, max_items=max_per_kw, rounds=rounds)
        feeds = res.get("feeds") or []
        vh = int(res.get("verifyHits") or 0)
        verify_hits += vh
        print(f"  [词 {ki+1}/{len(keywords)}] '{kw}' 搜回 {len(feeds)} 条 (req={res.get('requests')}, verify={vh})", flush=True)
        if vh > 0 and len(feeds) < 15:
            print(f"  ! 触发风控/空结果，中止本县搜索", flush=True)
            return {"ok": False, "verify_blocked": True, "county": county_key}

        # 过滤出未检查过 POI 的新 photoId
        new_feeds = []
        for f in feeds:
            pid = str((f.get("photo") or {}).get("id") or "")
            if pid and pid not in checked_ids:
                checked_ids.add(pid)
                new_feeds.append(f)

        # 并发免登录查 simple/info（4 线程，温和限速）
        added_micro = 0
        if new_feeds:
            def _check(feed):
                pid = str(feed["photo"]["id"])
                time.sleep(random.uniform(0.15, 0.35))
                info = fetch_simple_info(pid)
                return feed, info

            with ThreadPoolExecutor(max_workers=4) as ex:
                futs = [ex.submit(_check, f) for f in new_feeds]
                for fut in as_completed(futs):
                    feed, info = fut.result()
                    ph = feed.get("photo") or {}
                    au = feed.get("author") or {}
                    pid = str(ph.get("id") or "")
                    info_ph = (info or {}).get("photo") or {}
                    counts = (info or {}).get("counts") or {}
                    poi_res = classify_ks_poi(info_ph.get("poi"), prov, city, county)

                    with open(raw_all_path, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps({
                            "photo_id": pid, "kw": kw,
                            "poi_level": poi_res["poi_level"], "poi_name": poi_res["poi_name"],
                        }, ensure_ascii=False) + "\n")

                    if not poi_res["is_local_micro_poi"]:
                        continue

                    # 选择最稳定的 MP4 链接（优先 H264 photoUrls）
                    v_url = ""
                    for uobj in (ph.get("photoUrls") or info_ph.get("mainMvUrls") or ph.get("photoH265Urls") or []):
                        if isinstance(uobj, dict) and uobj.get("url"):
                            v_url = uobj["url"]
                            break

                    rec = {
                        "photo_id": pid,
                        "platform": "kuaishou",
                        "county_key": county_key,
                        "source_keyword": kw,
                        "caption": str(ph.get("caption") or info_ph.get("caption") or "").strip(),
                        "tags": [t.get("name") for t in (feed.get("tags") or []) if isinstance(t, dict) and t.get("name")],
                        "admin_tags": info_ph.get("adminTags") or [],
                        "timestamp": ph.get("timestamp") or info_ph.get("timestamp") or 0,
                        "duration_ms": ph.get("duration") or info_ph.get("duration") or 0,
                        "width": ph.get("width") or info_ph.get("width") or 0,
                        "height": ph.get("height") or info_ph.get("height") or 0,
                        "view_count": int(ph.get("viewCount") or info_ph.get("viewCount") or 0),
                        "like_count": int(ph.get("likeCount") or info_ph.get("likeCount") or 0),
                        "collect_count": int(ph.get("collectCount") or counts.get("collectionCount") or 0),
                        "comment_count": int(info_ph.get("commentCount") or 0),
                        "forward_count": int(info_ph.get("forwardCount") or 0),
                        **poi_res,
                        "author_id": str(au.get("id") or info_ph.get("userEid") or ""),
                        "author_name": str(au.get("name") or info_ph.get("userName") or ""),
                        "author_sex": str(info_ph.get("userSex") or ""),
                        "author_verified": bool(info_ph.get("verified") or (au.get("verifiedDetail") or {}).get("verified")),
                        "author_verified_desc": str((au.get("verifiedDetail") or {}).get("description") or ""),
                        "author_fans": int(counts.get("fanCount") or 0),
                        "author_follows": int(counts.get("followCount") or 0),
                        "author_photo_count": int(counts.get("photoCount") or 0),
                        "cover_url": str(ph.get("coverUrl") or ""),
                        "video_url": v_url,
                    }
                    if pid not in micro_records:
                        micro_records[pid] = rec
                        added_micro += 1
                        with open(sc_path, "a", encoding="utf-8") as fh:
                            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

        with open(kw_log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "keyword": kw, "fetched": len(feeds), "new_checked": len(new_feeds),
                "added_micro_poi": added_micro, "ok": True,
                "sec": round(time.time() - t_kw, 1), "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            }, ensure_ascii=False) + "\n")
        print(f"    -> 本词新增查验 {len(new_feeds)} 条，命中本县微观 POI +{added_micro} 条 ({time.time()-t_kw:.1f}s)", flush=True)
        if ki < len(keywords) - 1:
            time.sleep(random.uniform(4.0, 7.0))

    # 4. 仅对本县微观 POI 下载并抽帧
    frames_done_ids = set()
    if frames_log.exists():
        for line in open(frames_log, encoding="utf-8", errors="ignore"):
            try:
                r = json.loads(line)
                if r.get("frames", 0) > 0:
                    frames_done_ids.add(r["photo_id"])
            except Exception:
                pass
    # 也识别磁盘上已存在的帧
    for jpg in frames_dir.glob("*_01.jpg"):
        frames_done_ids.add(jpg.name.rsplit("_", 1)[0])

    if not skip_frames:
        todo_frames = [r for pid, r in micro_records.items() if pid not in frames_done_ids and r.get("video_url")]
        if todo_frames:
            print(f"  [抽帧] 待抽帧本县微观 POI 视频: {len(todo_frames)} 条...", flush=True)
            ok_f = 0
            tot_jpg = 0
            with ThreadPoolExecutor(max_workers=3) as ex:
                futs = [ex.submit(download_and_extract_frames, r["photo_id"], r["video_url"], frames_dir, tmp_dir) for r in todo_frames]
                for fut in as_completed(futs):
                    res_f = fut.result()
                    with open(frames_log, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(res_f, ensure_ascii=False) + "\n")
                    if res_f.get("frames", 0) > 0:
                        ok_f += 1
                        tot_jpg += res_f["frames"]
            shutil.rmtree(tmp_dir, ignore_errors=True)
            print(f"    -> 抽帧完成: {ok_f}/{len(todo_frames)} 条，新落盘 {tot_jpg} 帧", flush=True)

    # 5. 仅对有评论的本县微观 POI 拉取一级评论（上限 max_comments）
    cmt_done = set()
    if cmt_done_path.exists():
        for line in open(cmt_done_path, encoding="utf-8", errors="ignore"):
            try:
                cmt_done.add(json.loads(line)["photo_id"])
            except Exception:
                pass

    new_cmts_total = 0
    if not skip_comments:
        todo_cmts = [
            r for pid, r in micro_records.items()
            if pid not in cmt_done and int(r.get("comment_count") or 0) > 0
        ]
        todo_cmts.sort(key=lambda x: -int(x.get("comment_count") or 0))
        if todo_cmts:
            print(f"  [评论] 待采有评论微观 POI 视频: {len(todo_cmts)} 条（上限 {max_comments}/条）...", flush=True)
            for idx, r in enumerate(todo_cmts, 1):
                pid = r["photo_id"]
                cres = ks_comments(pid, max_count=max_comments)
                rows = cres.get("comments") or []
                with open(cmt_path, "a", encoding="utf-8") as fh:
                    for c in rows:
                        fh.write(json.dumps({
                            "photo_id": pid,
                            "county_key": county_key,
                            "poi_id": r["poi_id"],
                            "poi_name": r["poi_name"],
                            "comment_id": str(c.get("comment_id") or ""),
                            "content": str(c.get("content") or ""),
                            "timestamp": c.get("timestamp") or 0,
                            "like_count": int(c.get("likeCount") or 0),
                            "sub_comment_count": int(c.get("commentCount") or 0),
                            "author_id": str(c.get("author_id") or ""),
                            "author_name": str(c.get("author_name") or ""),
                        }, ensure_ascii=False) + "\n")
                with open(cmt_done_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "photo_id": pid, "declared": cres.get("declared", 0),
                        "fetched": len(rows), "verifyHit": bool(cres.get("verifyHit")),
                    }, ensure_ascii=False) + "\n")
                new_cmts_total += len(rows)
                if cres.get("verifyHit"):
                    print(f"    ! [{idx}/{len(todo_cmts)}] {pid} 评论遇风控，停止补评", flush=True)
                    break
                if idx % 10 == 0 or idx == len(todo_cmts):
                    print(f"    [{idx}/{len(todo_cmts)}] 累计实采评论 +{new_cmts_total} 条", flush=True)
                time.sleep(random.uniform(0.6, 1.2))

    # 统计汇总
    total_frames = len(list(frames_dir.glob("*.jpg")))
    total_cmts = sum(1 for _ in open(cmt_path, encoding="utf-8", errors="ignore")) if cmt_path.exists() else 0
    uniq_pois = len({r["poi_name"] for r in micro_records.values() if r.get("poi_name")})
    summary = {
        "ok": True,
        "county": county_key,
        "keywords": keywords,
        "checked_total": len(checked_ids),
        "micro_poi_videos": len(micro_records),
        "unique_pois": uniq_pois,
        "total_frames": total_frames,
        "total_comments": total_cmts,
        "minutes": round((time.time() - t_start) / 60, 2),
        "dir": str(cdir),
    }
    (ks_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"=== 完成 [{county_key}]: 查验 {summary['checked_total']} 条 -> 本县微观 POI {summary['micro_poi_videos']} 条 ({summary['unique_pois']} 个点) | {summary['total_frames']} 帧 | {summary['total_comments']} 评 | {summary['minutes']} min ===", flush=True)
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("county", help="格式: 省份-县名，如 黑龙江省-集贤县")
    ap.add_argument("--max", type=int, default=100, help="每个关键词最多抓取视频数")
    ap.add_argument("--rounds", type=int, default=10, help="每词最大翻页滚轮轮数")
    ap.add_argument("--max-comments", type=int, default=100, help="每条微观POI视频最多评论数")
    ap.add_argument("--keywords", default="", help="自定义逗号分隔检索词（覆盖默认2词）")
    ap.add_argument("--skip-frames", action="store_true")
    ap.add_argument("--skip-comments", action="store_true")
    args = ap.parse_args()
    run_county(args.county, max_per_kw=args.max, rounds=args.rounds, max_comments=args.max_comments,
               skip_frames=args.skip_frames, skip_comments=args.skip_comments, custom_keywords=args.keywords or None)

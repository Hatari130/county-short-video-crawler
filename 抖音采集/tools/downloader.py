"""并行下载视频：读取 data/douyin/jsonl/search_contents_*.jsonl，4 线程下载到 data/dy/media/<ID>/video.mp4。
图集作品（有图片地址；其“视频地址”实为配乐 mp3）直接把前 8 张图存为关键帧。纯代码，不调用 AI。
先写 .part 临时文件，下完再改名，抽帧进程只会读到完整文件。
已优化：
  - 线程安全写锁（LOG_LOCK），杜绝 4 线程并发写 download_log.jsonl 造成拼行损坏
  - 增量 mtime 缓存，避免每 3 秒全盘重读 search_contents / raw_aweme / 重扫 frames 目录
  - 下载中断自动清理残余 .part 文件
用法：python downloader.py <数据根目录> [--micro-poi-only]
"""
import argparse, json, sys, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from poi_util import local_micro_poi_map  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("root")
ap.add_argument("--micro-poi-only", action="store_true",
                help="仅下载带本县微观 POI 的视频/图集")
a = ap.parse_args()

ROOT = Path(a.root).resolve()
MICRO_ONLY = a.micro_poi_only
JL = ROOT / "douyin" / "jsonl"
RAW_AWEME = ROOT / "dy" / "raw" / "raw_aweme.jsonl"
MEDIA = ROOT / "dy" / "media"
FRAMES = ROOT / "dy" / "frames"
LOG = ROOT / "dy" / "download_log.jsonl"
DONE_FLAG = ROOT / "dy" / "_crawl_done"
HEADERS = {"Referer": "https://www.douyin.com/",
           "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"}
WORKERS = 4
LOG_LOCK = threading.Lock()
DONE_IDS = set()


def fetch(url, dest):
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        tmp.replace(dest)
        return dest.stat().st_size
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def job(row):
    vid = str(row["aweme_id"])
    rec = {"aweme_id": vid, "ts": int(time.time())}
    try:
        if row.get("video_download_url") and not row.get("note_download_url"):
            d = MEDIA / vid
            d.mkdir(parents=True, exist_ok=True)
            rec["bytes"] = fetch(row["video_download_url"], d / "video.mp4")
            rec["type"] = "video"
        elif row.get("note_download_url"):
            FRAMES.mkdir(parents=True, exist_ok=True)
            urls = [u for u in row["note_download_url"].split(",") if u][:8]
            for i, u in enumerate(urls, 1):
                fetch(u, FRAMES / f"{vid}_{i:02d}.jpg")
            rec["type"], rec["images"] = "images", len(urls)
        else:
            rec["type"] = "none"
    except Exception as e:
        rec["error"] = str(e)[:200]
    line = json.dumps(rec, ensure_ascii=False) + "\n"
    with LOG_LOCK:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line)
            f.flush()
        if "error" not in rec:
            DONE_IDS.add(vid)
    return rec


def _jsonl_signature():
    sig = []
    if JL.exists():
        for p in sorted(JL.glob("search_contents_*.jsonl")):
            try:
                st = p.stat()
                sig.append((p.name, st.st_mtime_ns, st.st_size))
            except OSError:
                pass
    if RAW_AWEME.exists():
        try:
            st = RAW_AWEME.stat()
            sig.append(("raw_aweme.jsonl", st.st_mtime_ns, st.st_size))
        except OSError:
            pass
    return tuple(sig)


def load_rows():
    out = {}
    for p in sorted(JL.glob("search_contents_*.jsonl")) if JL.exists() else []:
        for line in open(p, encoding="utf-8", errors="ignore"):
            try:
                r = json.loads(line)
                aid = str(r.get("aweme_id") or "")
                if aid:
                    r["aweme_id"] = aid
                    out[aid] = r
            except Exception:
                pass
    return out


def init_already():
    done = set()
    if LOG.exists():
        for line in open(LOG, encoding="utf-8", errors="ignore"):
            try:
                r = json.loads(line)
                if "error" not in r and r.get("aweme_id"):
                    done.add(str(r["aweme_id"]))
            except Exception:
                pass
    if FRAMES.exists():
        done |= {p.name.rsplit("_", 1)[0] for p in FRAMES.glob("*.jpg")}
    return done


def main():
    MEDIA.mkdir(parents=True, exist_ok=True)
    DONE_IDS.update(init_already())
    submitted = set()
    last_sig = None
    cached_rows = {}
    cached_allowed = None

    with ThreadPoolExecutor(WORKERS) as ex:
        pending = {}
        while True:
            sig = _jsonl_signature()
            if sig != last_sig:
                cached_rows = load_rows()
                cached_allowed = local_micro_poi_map(ROOT) if MICRO_ONLY else None
                last_sig = sig

            with LOG_LOCK:
                skip = DONE_IDS | submitted
            todo = [
                r for k, r in cached_rows.items()
                if k not in skip and (cached_allowed is None or k in cached_allowed)
            ]
            for r in todo:
                aid = str(r["aweme_id"])
                submitted.add(aid)
                pending[ex.submit(job, r)] = aid
            for f in [f for f in pending if f.done()]:
                pending.pop(f)
            if DONE_FLAG.exists() and not todo and not pending:
                # 退出前再核验一次文件签名，防止最后一批刚落盘漏检
                if _jsonl_signature() == last_sig:
                    break
            time.sleep(3)


if __name__ == "__main__":
    main()

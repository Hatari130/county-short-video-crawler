"""采集一个县城的视频（流水线版）：检索 + 创作者主页，完成后立即返回；下载和抽帧交给后台的 finish.py。
纯本机代码，不调用 AI。
1. 启动 finish.py（后台）：边检索边下载，检索结束后继续下载、抽帧，最后写 _done
2. MediaCrawler 按关键词检索，写视频信息（含下载地址）
3. creators.py 补采创作者主页 IP 属地与自填省市
4. 写 _videos_done 后返回（不等下载和抽帧）

用法（在 抖音采集 目录下）：
  python tools/run.py --dir "data/安徽省-泾县" --kw "泾县" [--n 50]
文件夹结构：
  <县城文件夹>/douyin/jsonl/   视频信息、创作者、评论
  <县城文件夹>/dy/frames/      关键帧
  <县城文件夹>/dy/raw/         原始数据
  <县城文件夹>/logs/           日志
  <县城文件夹>/_videos_done    检索和主页完成；_done 下载和抽帧也完成
"""
import argparse, json, os, subprocess, sys, time
from pathlib import Path

# 无控制台父进程启动控制台程序会弹黑窗，统一压掉
NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

ap = argparse.ArgumentParser()
ap.add_argument("--dir", required=True)
ap.add_argument("--kw", required=True)
ap.add_argument("--n", default="50")
ap.add_argument("--rounds", default="12")
ap.add_argument("--sort", default="general", choices=("general", "latest", "both", "hybrid"))
ap.add_argument("--latest-n", default="80")
ap.add_argument("--latest-rounds", default="16")
ap.add_argument("--micro-poi-only", action="store_true",
                help="仅对带本县微观 POI 的视频下载抽帧与补采创作者")
ap.add_argument("--no-media", action="store_true", help="只采视频信息和评论，不下载视频、不抽帧（方案B 用）")
a = ap.parse_args()

BASE = Path(__file__).resolve().parent.parent          # 抖音采集/
MC, T = Path(r"D:/Tools/MediaCrawler"), BASE / "tools"
DATA = Path(a.dir).resolve()
DY, LOGS = DATA / "dy", DATA / "logs"
DY.mkdir(parents=True, exist_ok=True)
LOGS.mkdir(exist_ok=True)
for flag in ("_crawl_started", "_crawl_done", "_download_done"):
    (DY / flag).unlink(missing_ok=True)
for flag in ("_done", "_videos_done"):
    (DATA / flag).unlink(missing_ok=True)

env = dict(os.environ, UV_CACHE_DIR="D:/AppData/uv-cache", PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
out = lambda name: open(LOGS / name, "w", encoding="utf-8")
t0 = time.time()

# 后台收尾进程：脱离本进程运行，本进程返回后它继续下载和抽帧
# --no-media 时不启动（只采视频信息和评论，不占磁盘）
flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | NOWIN if os.name == "nt" else 0
if not a.no_media:
    fin_cmd = [sys.executable, str(T / "finish.py"), "--dir", str(DATA), "--kw", a.kw]
    if a.micro_poi_only:
        fin_cmd.append("--micro-poi-only")
    subprocess.Popen(fin_cmd, stdout=out("finish.out"), stderr=subprocess.STDOUT, creationflags=flags)

(DY / "_crawl_started").write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
# 确保后端在跑（批次里 batch.py 已启动过，这里对单县运行兜底）：
# TaskSpace 模式拉起桥，否则拉起 9223 常驻 ego
subprocess.call([sys.executable, str(T / "ts_bridge.py"), "ensure"], creationflags=NOWIN)
# 检索改走 search_spa.py：2026-12-06 起抖音搜索接口的 a_bogus 算法更新，MediaCrawler
# 自带的 JS 签名一律被判 verify_check。新脚本让ego页面自己发请求、从 CDP 抓响应，
# 落盘字段与 MediaCrawler 的 update_douyin_aweme 完全一致，下游无需改动。
search_cmd = [
    sys.executable, str(T / "search_spa.py"),
    "--dir", str(DATA), "--kw", a.kw, "--n", a.n,
    "--rounds", a.rounds, "--sort", a.sort,
    "--latest-n", a.latest_n, "--latest-rounds", a.latest_rounds,
]
if a.micro_poi_only:
    search_cmd.append("--micro-poi-only")
code = subprocess.call(search_cmd, stdout=out("crawler.log"), stderr=subprocess.STDOUT, creationflags=NOWIN)
(DY / "_crawl_done").write_text(f"exit={code} {time.strftime('%Y-%m-%d %H:%M:%S')}", encoding="utf-8")

cre_cmd = ["uv", "run", "python", str(T / "creators.py"), str(DATA)]
if a.micro_poi_only:
    cre_cmd.append("--micro-poi-only")
cre_code = subprocess.call(cre_cmd, cwd=MC, env=env,
                           stdout=out("creators.log"), stderr=subprocess.STDOUT,
                           creationflags=NOWIN)
# TaskSpace 模式下 creators.py 直接用桥，不需要 Playwright

summary = {"keywords": a.kw, "sort": a.sort, "micro_poi_only": a.micro_poi_only,
           "crawler_exit": code, "creators_exit": cre_code,
           "minutes": round((time.time() - t0) / 60, 1),
           "finished": time.strftime("%Y-%m-%d %H:%M:%S")}
(DATA / "_videos_done").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
if a.no_media:
    # 没有 finish.py，_done 自己写，保持与正常流程同样的收尾语义
    ids = set()
    for p in (DATA / "douyin" / "jsonl").glob("search_contents_*.jsonl"):
        for line in open(p, encoding="utf-8", errors="ignore"):
            try:
                ids.add(json.loads(line)["aweme_id"])
            except Exception:
                pass
    cre = DATA / "douyin" / "jsonl" / "creators.jsonl"
    (DATA / "_done").write_text(json.dumps(
        {"keywords": a.kw, "videos": len(ids), "frames": 0,
         "creators": sum(1 for _ in open(cre, encoding="utf-8")) if cre.exists() else 0,
         "search_minutes": summary["minutes"], "finish_minutes": 0,
         "finished": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False), encoding="utf-8")
print(json.dumps(summary, ensure_ascii=False))

"""收尾进程：下载视频、抽关键帧，全部结束后写 _done。纯本机代码，不调用 AI。
由 run.py 在检索开始时启动（与检索同时下载），检索结束后不必等它，批量采集可以直接进入下一个县。
也可单独运行，为中断过的县补完下载和抽帧（已下载、已抽帧的会跳过）：
  python tools/finish.py --dir "data/安徽省-泾县"
运行期间在 data/_finishing/ 下放一个标记文件，batch.py 用它限制同时收尾的县数。
"""
import argparse, json, os, subprocess, sys, time
from pathlib import Path

# 无控制台父进程启动控制台程序会弹黑窗，统一压掉
NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

ap = argparse.ArgumentParser()
ap.add_argument("--dir", required=True)
ap.add_argument("--kw", default="")
ap.add_argument("--micro-poi-only", action="store_true",
                help="仅下载并抽帧带本县微观 POI 的视频")
a = ap.parse_args()

BASE = Path(__file__).resolve().parent.parent
T = BASE / "tools"
DATA = Path(a.dir).resolve()
DY, LOGS = DATA / "dy", DATA / "logs"
LOGS.mkdir(parents=True, exist_ok=True)
if DATA.parent.name == "data":
    _ROOT, _MKEY = DATA.parent, DATA.name
else:
    _ROOT, _MKEY = DATA.parent.parent, f"{DATA.parent.name}-{DATA.name}"
MARK = _ROOT / "_finishing" / _MKEY
MARK.parent.mkdir(exist_ok=True)
MARK.write_text(json.dumps({"pid": os.getpid(), "started": time.time()}), encoding="utf-8")
t0 = time.time()
def pick_frames_python():
    """若当前 Python 缺 cv2（如 Miniconda），自动回退到已装 cv2 的 Python311。"""
    cands = [
        sys.executable,
        r"C:\Users\Administrator.DESKTOP-1OBI06T\AppData\Local\Programs\Python\Python311\python.exe",
    ]
    for exe in cands:
        if exe and Path(exe).exists():
            r = subprocess.run([exe, "-c", "import cv2"], capture_output=True, creationflags=NOWIN)
            if r.returncode == 0:
                return exe
    return sys.executable


try:
    out = lambda name: open(LOGS / name, "a", encoding="utf-8")
    frames = subprocess.Popen([pick_frames_python(), str(T / "frames.py"), str(DATA)], stdout=out("frames.out"),
                              stderr=subprocess.STDOUT, creationflags=NOWIN)
    down_cmd = [sys.executable, str(T / "downloader.py"), str(DATA)]
    if a.micro_poi_only:
        down_cmd.append("--micro-poi-only")
    down = subprocess.Popen(down_cmd, stdout=out("downloader.out"),
                            stderr=subprocess.STDOUT, creationflags=NOWIN)
    down.wait()  # 下载器在检索结束（_crawl_done）且无新任务后自行退出
    (DY / "_download_done").write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
    frames.wait()

    # 等检索和创作者步骤落盘再写 _done：
    # 1) 否则 creators 计数是半截快照（实测郎溪县 _done 记 3 位、实际 21 位）；
    # 2) _done 比 _videos_done 早写会让 batch.py 的 videos_done() 提前为真，创作者失败后再也不会补采。
    # 兜底超时：run.py 一定会写 _videos_done，这里只是防它意外中断时 finish.py 卡死。
    deadline = time.time() + 2400
    while not (DATA / "_videos_done").exists() and time.time() < deadline:
        time.sleep(5)

    ids = set()
    for p in (DATA / "douyin" / "jsonl").glob("search_contents_*.jsonl"):
        for line in open(p, encoding="utf-8", errors="ignore"):
            try:
                ids.add(json.loads(line)["aweme_id"])
            except Exception:
                pass
    cre = DATA / "douyin" / "jsonl" / "creators.jsonl"
    vd = json.loads((DATA / "_videos_done").read_text(encoding="utf-8")) if (DATA / "_videos_done").exists() else {}
    summary = {"keywords": a.kw or vd.get("keywords", ""), "videos": len(ids),
               "frames": len(list((DY / "frames").glob("*.jpg"))) if (DY / "frames").exists() else 0,
               "creators": sum(1 for _ in open(cre, encoding="utf-8")) if cre.exists() else 0,
               "search_minutes": vd.get("minutes"), "finish_minutes": round((time.time() - t0) / 60, 1),
               "finished": time.strftime("%Y-%m-%d %H:%M:%S")}
    (DATA / "_done").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
finally:
    MARK.unlink(missing_ok=True)

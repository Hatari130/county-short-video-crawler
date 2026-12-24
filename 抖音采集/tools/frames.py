"""关键帧抽取（快速版）：监视 data/dy/media/<视频ID>/video.mp4，抽 5–8 帧后删除原视频。纯代码，不调用 AI。

做法：
1. ffmpeg 只解码关键帧（-skip_frame nokey），一遍读完，比逐秒跳转快约 6 倍；编码器通常在镜头切换处放关键帧。
2. 在候选关键帧中按颜色直方图做“最远点”挑选，选出彼此差异最大的 5–8 帧，保证覆盖不同场景。
3. 关键帧少于 5 张（长镜头）时，按时长均匀补帧。
用法：python frames.py <数据根目录>   （持续运行，直到检索与下载都结束且没有待处理视频）
"""
import json, shutil, subprocess, sys, time
from pathlib import Path

# 无控制台父进程启动控制台程序（ffmpeg/ffprobe）会弹黑窗，统一压掉
NOWIN = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

import cv2
import numpy as np

ROOT = Path(sys.argv[1]).resolve()
MEDIA = ROOT / "dy" / "media"
OUT = ROOT / "dy" / "frames"
TMP = ROOT / "dy" / "_kf_tmp"
LOG = ROOT / "dy" / "frames_log.jsonl"
DONE_FLAGS = [ROOT / "dy" / "_crawl_done", ROOT / "dy" / "_download_done"]
MIN_F, MAX_F, MIN_DIST, WORKERS = 5, 8, 0.12, 4  # 内存紧张，用 4 个进程


def imread(p):
    return cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)  # 支持中文路径


def hist(img):
    small = cv2.resize(img, (160, int(160 * img.shape[0] / img.shape[1])))
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    h = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256])
    return cv2.normalize(h, h).flatten()


def duration(mp4):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp4)],
                       capture_output=True, text=True, creationflags=NOWIN)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def farthest(hs, k):
    """最远点挑选：每次加入与已选帧最小距离最大的那一帧"""
    chosen = [0]
    while len(chosen) < min(k, len(hs)):
        best, best_d = None, -1
        for i in range(len(hs)):
            if i in chosen:
                continue
            d = min(cv2.compareHist(hs[i], hs[j], cv2.HISTCMP_BHATTACHARYYA) for j in chosen)
            if d > best_d:
                best, best_d = i, d
        if best_d < MIN_DIST and len(chosen) >= MIN_F:
            break
        chosen.append(best)
    return sorted(chosen)


def extract(mp4):
    vid = mp4.parent.name
    tmp = TMP / vid
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    subprocess.run(["ffmpeg", "-v", "error", "-skip_frame", "nokey", "-i", str(mp4),
                    "-vf", "scale='min(1080,iw)':-2", "-vsync", "vfr", "-q:v", "3", str(tmp / "k_%05d.jpg")],
                   check=False, creationflags=NOWIN)
    cands = sorted(tmp.glob("k_*.jpg"))
    dur = duration(mp4)
    if len(cands) < MIN_F and dur > 0:  # 长镜头：均匀补帧
        for i in range(MIN_F):
            t = dur * (i + 0.5) / MIN_F
            subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(mp4), "-frames:v", "1",
                            "-vf", "scale='min(1080,iw)':-2", "-q:v", "3", str(tmp / f"u_{i:05d}.jpg")],
                           check=False, creationflags=NOWIN)
        cands = sorted(tmp.glob("k_*.jpg")) + sorted(tmp.glob("u_*.jpg"))
    imgs = [(p, imread(p)) for p in cands]
    imgs = [(p, im) for p, im in imgs if im is not None]
    saved = 0
    if imgs:
        pick = farthest([hist(im) for _, im in imgs], MAX_F)
        for n, idx in enumerate(pick, 1):
            shutil.copyfile(imgs[idx][0], OUT / f"{vid}_{n:02d}.jpg")
            saved += 1
    shutil.rmtree(tmp, ignore_errors=True)
    return vid, saved, dur, len(cands)


def work(path_str):
    mp4 = Path(path_str)
    t0 = time.time()
    try:
        vid, saved, dur, ncand = extract(mp4)
        rec = {"aweme_id": vid, "frames": saved, "candidates": ncand, "duration_s": round(dur, 1),
               "sec": round(time.time() - t0, 1), "ts": int(time.time())}
        if saved > 0:
            mp4.unlink()  # 只保留关键帧
        else:
            rec["error"] = "no_video_frames"  # 例如图集作品的配乐 mp3
            mp4.unlink()
    except Exception as e:
        rec = {"aweme_id": mp4.parent.name, "error": str(e)[:200], "ts": int(time.time())}
    return rec


def main():
    from concurrent.futures import ProcessPoolExecutor
    OUT.mkdir(parents=True, exist_ok=True)
    busy, futs = set(), {}
    with ProcessPoolExecutor(WORKERS) as ex:
        while True:
            # 下载器先写 .part 再改名，这里看到的 mp4 都是完整文件
            for mp4 in (sorted(MEDIA.glob("*/*.mp4")) if MEDIA.exists() else []):
                if str(mp4) not in busy:
                    busy.add(str(mp4))
                    futs[ex.submit(work, str(mp4))] = str(mp4)
            for f in [f for f in futs if f.done()]:
                with open(LOG, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(f.result(), ensure_ascii=False) + "\n")
                busy.discard(futs.pop(f))
            if all(p.exists() for p in DONE_FLAGS) and not futs and not list(MEDIA.glob("*/*.mp4")):
                break
            time.sleep(2)


if __name__ == "__main__":
    main()

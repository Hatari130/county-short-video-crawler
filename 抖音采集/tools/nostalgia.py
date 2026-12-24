"""方案B：按“怀念”语义检索，采“关于县城的怀旧内容”，与已有的“风景内容”样本对照。

每县三个检索词：<县名> 老家 / <县名> 记忆 / <县名> 小时候
输出到 data/_nostalgia/<省份>-<县名>，与 data/<省份>-<县名> 的风景样本完全隔离：
run.py 会删自己目录里的完成标记，混在同一个目录里会毁掉已完成的风景样本。

不下载视频、不抽帧（--no-media）：方案B 分析的是标题、文案、话题和评论，不需要画面。
已完成的县自动跳过，中断后重跑即可续采。

用法（在 抖音采集 目录下）：
  python tools/nostalgia.py                      # 安徽省全部县，每词 30 条，每县补 10 条视频的评论
  python tools/nostalgia.py --only 泾县,歙县      # 先跑指定县
  python tools/nostalgia.py --n 40 --top 15
"""
import argparse, csv, json, os, subprocess, sys, time
from pathlib import Path

NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ap = argparse.ArgumentParser()
ap.add_argument("--province", default="安徽省")
ap.add_argument("--n", default="30", help="每个检索词的视频数")
ap.add_argument("--top", type=int, default=10, help="每县补采评论的视频数")
ap.add_argument("--per", default="100", help="每条视频的评论上限")
ap.add_argument("--only", default="")
a = ap.parse_args()

BASE = Path(__file__).resolve().parent.parent
DATA = BASE / "data"
OUT = DATA / "_nostalgia"
TOOLS = BASE / "tools"
SUFFIXES = ("老家", "记忆", "小时候")


def video_rows(d):
    n = 0
    for p in (d / "douyin" / "jsonl").glob("search_contents_*.jsonl"):
        for line in open(p, encoding="utf-8", errors="ignore"):
            if line.strip():
                n += 1
    return n


def search_ok(d):
    """检索成功 = 退出码 0 且有视频。

    只看 _videos_done 存在会漏掉静默失败：桥卡在 verify_check 搜索页时，
    每个关键词 40 秒后返回空数组，crawler_exit 仍是 0，目录里一条视频都没有。
    2026-12-03 17:00-17:23 就是这样丢了 11 个县。
    """
    vd = d / "_videos_done"
    if not vd.exists():
        return False
    try:
        if json.loads(vd.read_text(encoding="utf-8")).get("crawler_exit", 0) != 0:
            return False
    except Exception:
        return False
    return video_rows(d) > 0


def comments_ok(d):
    p = d / "_comments_done"
    if not p.exists():
        return False
    try:
        return int(json.loads(p.read_text(encoding="utf-8")).get("all_comments") or 0) > 0
    except Exception:
        return False


rows = [r for r in csv.DictReader(open(DATA / "county_list.csv", encoding="utf-8-sig")) if r["省"] == a.province]
if a.only:
    want = {x.strip() for x in a.only.split(",")}
    rows = [r for r in rows if r["名称"] in want]
rows.sort(key=lambda r: r["区划代码"])

OUT.mkdir(parents=True, exist_ok=True)
todo = [r for r in rows if not search_ok(OUT / f"{r['省']}-{r['名称']}")
        or not comments_ok(OUT / f"{r['省']}-{r['名称']}")]
print(f"{a.province} 方案B：共 {len(rows)} 个县，待采 {len(todo)} 个", flush=True)

t0 = time.time()
subprocess.call([sys.executable, str(TOOLS / "ts_bridge.py"), "ensure"], creationflags=NOWIN)
streak = 0  # 连续空结果计数：风控时每个县都会静默返回 0 条，必须停下而不是烧完整个列表
for i, r in enumerate(todo, 1):
    d = OUT / f"{r['省']}-{r['名称']}"
    kw = ",".join(r["名称"] + s for s in SUFFIXES)
    print(f"[{i}/{len(todo)}] {d.name}（{kw}）", flush=True)
    if not search_ok(d):
        subprocess.call([sys.executable, str(TOOLS / "run.py"), "--dir", str(d), "--kw", kw,
                         "--n", a.n, "--no-media"], creationflags=NOWIN)
        print("    检索：", (d / "_videos_done").read_text(encoding="utf-8")
              if (d / "_videos_done").exists() else "未完成", flush=True)
    if not search_ok(d):
        streak += 1
        print(f"    空结果，连续 {streak} 个县", flush=True)
        if streak >= 3:
            print("连续 3 个县检索为空，疑似风控（图片验证码）。停下，处理后重跑本脚本即可续采。", flush=True)
            sys.exit(2)
        continue
    streak = 0
    if not comments_ok(d):
        subprocess.call([sys.executable, str(TOOLS / "comments.py"), "--dir", str(d),
                         "--top", str(a.top), "--per", a.per], creationflags=NOWIN)
        print("    评论：", (d / "_comments_done").read_text(encoding="utf-8")
              if (d / "_comments_done").exists() else "未完成", flush=True)

print(f"方案B 结束，用时 {round((time.time() - t0) / 60, 1)} 分钟", flush=True)

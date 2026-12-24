"""东北三省采集驱动（默认顶配 4 词双排序，加 --fast3 切换高效 3 词档省 50%+ 搜索配额）。
遇 data/_BLOCKED.txt 自动停止；中断后重跑即可断点续采。纯本机代码。
用法：
  python tools/_run_dongbei.py           # 原顶配 4 词双排 (top4 + both)
  python tools/_run_dongbei.py --fast3   # 高效 3 词档 (fast3 + hybrid: 首词双排 + 后2词综合n=100)
"""
import argparse, subprocess, sys, time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ap = argparse.ArgumentParser()
ap.add_argument("--fast3", action="store_true", help="启用高效3词档（首词双排+后2词综合，省50%+搜索配额）")
args = ap.parse_args()

BASE = Path(__file__).resolve().parent.parent
DATA = BASE / "data"
KW_MODE = "fast3" if args.fast3 else "top4"
LOG = BASE / "logs" / (f"batch_dongbei_{KW_MODE}.log")
TOOLS = BASE / "tools"
PROVS = ["黑龙江省", "吉林省", "辽宁省"]


def log(msg):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


mode_txt = "高效3词 fast3 (首词双排+后2词综合)" if args.fast3 else "顶配4词 top4 (全词双排)"
log(f"===== start 东北三省 ({mode_txt} + 全微观POI) =====")
for p in PROVS:
    log(f"===== 开始 {p} (--upgrade-old --kw-mode {KW_MODE}) =====")
    with open(LOG, "a", encoding="utf-8") as f:
        code = subprocess.call(
            [sys.executable, str(TOOLS / "batch.py"), p, "--upgrade-old", "--kw-mode", KW_MODE],
            stdout=f, stderr=subprocess.STDOUT,
        )
    log(f"===== 结束 {p} (exit={code}) =====")
    if (DATA / "_BLOCKED.txt").exists():
        log(f"===== 触发风控熔断，详情见 {DATA / '_BLOCKED.txt'} =====")
        sys.exit(0)
log("===== 东北三省 ALL DONE =====")

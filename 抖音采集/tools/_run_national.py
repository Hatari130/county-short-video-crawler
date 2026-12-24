"""全国县城采集驱动：逐省调用 batch.py，遇 _BLOCKED.txt 停止。纯本机代码。"""
import os, subprocess, sys, time
from pathlib import Path
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE = Path(__file__).resolve().parent.parent
DATA = BASE / "data"
LOG = BASE / "logs" / "batch_national_20261216.log"
TOOLS = BASE / "tools"
PROVS = ["广东省", "黑龙江省", "浙江省", "福建省", "辽宁省", "江苏省", "吉林省",
         "四川省", "河北省", "云南省", "河南省", "新疆维吾尔自治区", "山西省", "湖南省",
         "内蒙古自治区", "山东省", "陕西省", "江西省", "贵州省", "广西壮族自治区",
         "甘肃省", "西藏自治区", "湖北省", "青海省", "海南省", "宁夏回族自治区", "重庆市"]

def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(msg + "\n")

log(f"===== start {time.strftime('%Y-%m-%d %H:%M:%S')} =====")
for p in PROVS:
    log(f"===== {time.strftime('%Y-%m-%d %H:%M:%S')} {p} =====")
    with open(LOG, "a", encoding="utf-8") as f:
        subprocess.call([sys.executable, str(TOOLS / "batch.py"), p], stdout=f, stderr=subprocess.STDOUT)
    if (DATA / "_BLOCKED.txt").exists():
        log(f"===== BLOCKED at {time.strftime('%Y-%m-%d %H:%M:%S')} =====")
        sys.exit(0)
log(f"===== ALL DONE {time.strftime('%Y-%m-%d %H:%M:%S')} =====")

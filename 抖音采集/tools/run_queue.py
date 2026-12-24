"""按队列文件依次采集（视频 + 评论）。纯本机代码，不调用 AI。
data/queue.txt 每行一个“省份-县城名”，# 开头为注释；按出现顺序、同省连续的县合并为一次 batch.py 调用。
已完成的县自动跳过，中断后重新运行即可续采。
用法（在 抖音采集 目录下）：
  python tools/run_queue.py                    # 执行 data/queue.txt
  python tools/run_queue.py --first 安徽省      # 先把安徽全部县（含评论补采）跑完，再执行队列
"""
import argparse, subprocess, sys
from pathlib import Path

# 无控制台父进程启动控制台程序会弹黑窗，统一压掉
NOWIN = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

ap = argparse.ArgumentParser()
ap.add_argument("--first", default="", help="先完整执行的省份")
ap.add_argument("--file", default="data/queue.txt")
a = ap.parse_args()

BASE = Path(__file__).resolve().parent.parent
BATCH = str(BASE / "tools" / "batch.py")

if a.first:
    print(f"=== 先执行 {a.first} 全部县城 ===", flush=True)
    subprocess.call([sys.executable, BATCH, a.first], creationflags=NOWIN)

groups = []
for line in open(BASE / a.file, encoding="utf-8"):
    line = line.strip()
    if not line or line.startswith("#") or "-" not in line:
        continue
    prov, county = line.split("-", 1)
    if groups and groups[-1][0] == prov:
        groups[-1][1].append(county)
    else:
        groups.append((prov, [county]))

for prov, counties in groups:
    print(f"=== {prov}：{'、'.join(counties)} ===", flush=True)
    subprocess.call([sys.executable, BATCH, prov, "--only", ",".join(counties)], creationflags=NOWIN)
print("队列全部结束")

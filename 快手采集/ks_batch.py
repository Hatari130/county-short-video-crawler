"""快手批量采集调度器（物理隔离于 E:/05 项目/00 毕业论文数据/data_ks/）。

用法：
  # 按省份跑（自动跳过已完成的县）
  python ks_batch.py 黑龙江省

  # 按自定义县列表跑（例如抽 30 个代表县做跨平台对照）
  python ks_batch.py 黑龙江省-集贤县 安徽省-肥东县 浙江省-安吉县

  # 按文本清单文件跑（每行一个 省份-县名）
  python ks_batch.py --file sample_counties.txt
"""
import argparse, ctypes, json, os, random, sys, time
from pathlib import Path


def keep_awake():
    if os.name != "nt":
        return
    try:
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
    except Exception:
        pass

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

KS_BASE = Path(__file__).resolve().parent
DY_TOOLS = KS_BASE.parent / "抖音采集" / "tools"
sys.path.insert(0, str(DY_TOOLS))
sys.path.insert(0, str(KS_BASE))

import poi_util
from ks_run import run_county, DATA_KS


def is_county_done(county_key):
    s = DATA_KS / county_key / "ks" / "summary.json"
    if not s.exists():
        return False
    try:
        return bool(json.loads(s.read_text(encoding="utf-8")).get("ok"))
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("targets", nargs="*", help="省份名（如 黑龙江省）或具体县（如 黑龙江省-集贤县）")
    ap.add_argument("--file", help="包含 省份-县名 列表的文本文件")
    ap.add_argument("--max", type=int, default=100)
    ap.add_argument("--max-comments", type=int, default=100)
    ap.add_argument("--force", action="store_true", help="强制重跑已完成县（仍走断点续采）")
    args = ap.parse_args()

    meta = poi_util.load_county_meta()
    queue = []
    if args.file:
        for line in open(args.file, encoding="utf-8-sig"):
            k = line.strip()
            if k and k in meta and k not in queue:
                queue.append(k)
    for t in args.targets:
        t = t.strip()
        if "-" in t and t in meta:
            if t not in queue:
                queue.append(t)
        else:
            for k, r in meta.items():
                if r["省"] == t and k not in queue:
                    queue.append(k)

    if not queue:
        print("未匹配到任何有效县城，请检查参数（如 黑龙江省 或 黑龙江省-集贤县）")
        sys.exit(1)

    todo = [k for k in queue if args.force or not is_county_done(k)]
    print(f"快手批量队列：共 {len(queue)} 县，待采 {len(todo)} 县（输出目录: {DATA_KS}）", flush=True)
    keep_awake()

    blocked_file = DATA_KS / "_KS_BLOCKED.txt"
    DATA_KS.mkdir(parents=True, exist_ok=True)
    if blocked_file.exists():
        blocked_file.unlink()

    for i, ck in enumerate(todo, 1):
        print(f"\n[{i}/{len(todo)}] >>> {ck}", flush=True)
        res = run_county(ck, max_per_kw=args.max, max_comments=args.max_comments)
        if not res.get("ok"):
            msg = f"快手采集在 {ck} 触发风控/异常停止: {res}"
            print(msg, flush=True)
            blocked_file.write_text(msg, encoding="utf-8")
            sys.exit(2)
        if i < len(todo):
            cool = random.uniform(18, 30)
            print(f"  [冷却] 休眠 {cool:.0f}s 后进入下一县...", flush=True)
            time.sleep(cool)

    print("\n=== 快手批量采集全部完成 ===", flush=True)


if __name__ == "__main__":
    main()

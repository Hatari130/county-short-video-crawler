"""按省份逐个县城采集（流水线版 · 微观 POI 优先）：
  1. 双排序深翻检索（综合 150 + 同页最新发布 80）→ 全量元数据落盘
  2. 仅对带本县微观 POI 的视频：补采创作者主页（creators.py）+ 后台下载抽帧（finish.py）
  3. 仅对带本县微观 POI 的所有有评论视频：直连采全量一级评论，每条最多 100 条（comments.py）
已完成的步骤自动跳过，中断后重新运行即可续采。纯本机代码，不调用 AI。

用法（在 抖音采集 目录下）：
  python tools/batch.py 四川省                       # 按新规则采四川剩余未完成县
  python tools/batch.py 安徽省 --upgrade-old         # 对已采老县按新规则补深微观 POI + 全量评论
  python tools/batch.py 四川省 --only 天全县,芦山县  # 只采指定县
  python tools/batch.py 四川省 --legacy-all          # 回退旧模式（每县 50 条综合、全量下载、Top 5 评论）
文件夹命名：data/<省份>-<县城名>，如 data/安徽省-泾县
"""
import argparse, ctypes, csv, hashlib, json, os, random, subprocess, sys, time
from pathlib import Path

NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "tools"))
from poi_util import build_keywords, local_micro_poi_map  # noqa: E402
from ts_bridge import rotate_account, active_account  # noqa: E402


def keep_awake():
    """批量跑的时候禁止系统睡眠（防止休眠导致 TaskSpace 回收、整批静默空跑）。"""
    if os.name != "nt":
        return
    try:
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    except Exception:
        pass


ap = argparse.ArgumentParser()
ap.add_argument("province")
ap.add_argument("--n", default="150", help="综合排序目标视频数（默认 150）")
ap.add_argument("--rounds", default="30", help="综合排序滚轮次数（默认 30）")
ap.add_argument("--sort", default="both", choices=("general", "latest", "both", "hybrid"),
                help="排序模式（默认 both；--kw-mode fast3 时自动切换为 hybrid：首词双排+后2词综合n=100）")
ap.add_argument("--latest-n", default="80", help="最新发布目标视频数（默认 80）")
ap.add_argument("--latest-rounds", default="16", help="最新发布滚轮次数（默认 16）")
ap.add_argument("--only", default="")
ap.add_argument("--top", default="0", help="每县采评论视频上限（0=不限，全采所有有评论的微观 POI 视频）")
ap.add_argument("--per", default="100", help="每条视频最多采多少条一级评论（默认 100）")
ap.add_argument("--no-comments", action="store_true")
ap.add_argument("--kw-mode", default="top4", choices=("top4", "fast3", "legacy"),
                help="关键词策略：top4(顶配4词双排，默认) / fast3(高效3词：首词双排+后2词综合，省50%+搜索配额) / legacy(原单检索词)")
ap.add_argument("--legacy-all", action="store_true",
                help="关闭微观 POI 过滤，回退旧版全量下载/创作者/Top 5 评论模式")
ap.add_argument("--upgrade-old", action="store_true",
                help="把已按旧 50 条规则采完的县也纳入队列，按新双排序 + 全量微观 POI 规则补深")
ap.add_argument("--max-finishing", type=int, default=2, help="同时在后台下载、抽帧的县数上限")
a = ap.parse_args()

MICRO_ONLY = not a.legacy_all
if a.legacy_all:
    a.kw_mode = "legacy"
    if a.n == "150":
        a.n = "50"
    if a.rounds == "30":
        a.rounds = "12"
    if a.sort == "both":
        a.sort = "general"
    if a.top == "0":
        a.top = "5"
elif a.kw_mode == "fast3" and a.sort == "both":
    # 高效 3 词档默认首词双排 + 后 2 词综合单排，大幅节省搜索配额
    a.sort = "hybrid"

DATA = BASE / "data"
CUR = DATA / "_current.json"
FIN = DATA / "_finishing"
TOOLS = BASE / "tools"


def finishing():
    """正在收尾的县（标记超过 2 小时视为残留，忽略）"""
    if not FIN.exists():
        return []
    out = []
    for m in FIN.iterdir():
        try:
            if time.time() - json.loads(m.read_text(encoding="utf-8"))["started"] < 7200:
                out.append(m.name)
        except Exception:
            pass
    return out


def county_dir(r):
    """县城数据目录：二级布局 data/<省>/<县>。"""
    return DATA / r["省"] / r["名称"]


def dkey(d):
    """_finishing 标记键：二级布局用 <省>-<县>，旧一级布局用文件夹名。"""
    return f"{d.parent.name}-{d.name}" if d.parent.name != "data" else d.name


def video_rows(d):
    n = 0
    for p in (d / "douyin" / "jsonl").glob("search_contents_*.jsonl"):
        for line in open(p, encoding="utf-8", errors="ignore"):
            if line.strip():
                n += 1
    return n


def keywords_for(r):
    if a.kw_mode == "top4":
        return ",".join(build_keywords(f"{r['省']}-{r['名称']}"))
    if a.kw_mode == "fast3":
        return ",".join(build_keywords(f"{r['省']}-{r['名称']}")[:3])
    return r["检索词"]


def search_ok(d, expected_kws=None):
    """检索是否已按目标口径完成。"""
    vd = d / "_videos_done"
    if not vd.exists():
        if a.upgrade_old:
            return False
        return (d / "_done").exists() and video_rows(d) > 0
    try:
        info = json.loads(vd.read_text(encoding="utf-8"))
    except Exception:
        return (not a.upgrade_old) and video_rows(d) > 0
    if info.get("crawler_exit", 0) != 0:
        return False
    if a.upgrade_old:
        rec_sort = info.get("sort")
        # hybrid 模式下，已完成更深 both(top4) 的县直接算达标，不重复重跑
        if a.sort == "hybrid":
            if rec_sort not in ("hybrid", "both"):
                return False
        elif rec_sort != a.sort:
            return False
        if expected_kws:
            kdf = d / "dy" / "keywords_done.jsonl"
            got_by_kw = {}
            if kdf.exists():
                for line in open(kdf, encoding="utf-8", errors="ignore"):
                    try:
                        kr = json.loads(line)
                        if kr.get("ok") and kr.get("keyword") and kr.get("sort"):
                            got_by_kw.setdefault(kr["keyword"], set()).add(kr["sort"])
                    except Exception:
                        pass
            for idx_k, kw in enumerate(expected_kws):
                sorts = got_by_kw.get(kw, set())
                if a.sort == "hybrid":
                    req_sorts = {"both"} if idx_k == 0 else {"both", "general"}
                    if not (sorts & req_sorts):
                        return False
                else:
                    if a.sort not in sorts:
                        return False
    return video_rows(d) > 0


def creators_ok(d):
    """核对目标视频对应的创作者是否均有一条 ok:true 的主页记录。

    微观 POI 模式下只核对带本县微观 POI 视频的创作者；
    旧版全量模式下核对 raw_aweme 中全部创作者。
    """
    raw = d / "dy" / "raw" / "raw_aweme.jsonl"
    if not raw.exists():
        return True
    allowed = local_micro_poi_map(d) if MICRO_ONLY else None
    want = set()
    for line in open(raw, encoding="utf-8", errors="ignore"):
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if allowed is not None and str(obj.get("aweme_id") or "") not in allowed:
            continue
        au = obj.get("author") or {}
        if au.get("sec_uid") and au.get("uid"):
            want.add(hashlib.sha256(str(au["uid"]).strip().encode("utf-8")).hexdigest()[:16])
    if not want:
        return True
    cre = d / "douyin" / "jsonl" / "creators.jsonl"
    got = set()
    if cre.exists():
        for line in open(cre, encoding="utf-8", errors="ignore"):
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("ok"):
                got.add(r.get("creator_hash"))
    return want <= got


def videos_done(d, expected_kws=None):
    """检索 + 创作者都完成才算完成。"""
    if not search_ok(d, expected_kws=expected_kws):
        return False
    vd = d / "_videos_done"
    if not vd.exists():
        return (d / "_done").exists()
    try:
        info = json.loads(vd.read_text(encoding="utf-8"))
    except Exception:
        return True
    if info.get("creators_exit", 0) != 0:
        return False
    if video_rows(d) == 0:
        return True
    return creators_ok(d)


def comments_ok(d):
    """评论步骤是否完成。"""
    p = d / "_comments_done"
    if not p.exists():
        return False
    try:
        info = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return False
    if a.upgrade_old and MICRO_ONLY and not info.get("micro_poi_only"):
        return False
    if int(info.get("selected_videos") or 0) == 0 and info.get("micro_poi_only"):
        # 极端情况：该县所有微观 POI 视频均 0 评论，已正常跑完
        return True
    return int(info.get("all_comments") or 0) > 0


rows = [r for r in csv.DictReader(open(DATA / "county_list.csv", encoding="utf-8-sig")) if r["省"] == a.province]
if a.only:
    want = {x.strip() for x in a.only.split(",")}
    rows = [r for r in rows if r["名称"] in want]
rows.sort(key=lambda r: r["区划代码"])
def need(r):
    d = county_dir(r)
    kws = keywords_for(r).split(",")
    return (not videos_done(d, expected_kws=kws) or not (d / "_done").exists()
            or (not a.no_comments and not comments_ok(d)))

todo = [r for r in rows if need(r)]
(DATA / "_BLOCKED.txt").unlink(missing_ok=True)
mode_desc = f"微观POI优先(kw={a.kw_mode}, sort={a.sort}, n={a.n}, latest={a.latest_n})" if MICRO_ONLY else f"旧版全量(n={a.n})"
print(f"{a.province} [{mode_desc}]：共 {len(rows)} 个县城，待采 {len(todo)} 个", flush=True)

t0 = time.time()
keep_awake()

fail_streak = 0
verify_streak = 0
county_retries = {}
_, cur_acc, acc_pool = active_account()
print(f"当前启用账号：{cur_acc.get('name')} (profile={cur_acc.get('profileId')}, space={cur_acc.get('space')}) | 账号池容量={len(acc_pool)}", flush=True)
subprocess.call([sys.executable, str(TOOLS / "ts_bridge.py"), "ensure"], creationflags=NOWIN)
try:
    idx = 0
    while idx < len(todo):
        r = todo[idx]
        i = idx + 1
        d = county_dir(r)
        while len(finishing()) >= a.max_finishing:
            time.sleep(10)
        CUR.write_text(json.dumps({
            "province": r["省"], "county": r["名称"], "dir": d.name,
            "index": i, "total": len(todo), "started": time.strftime("%Y-%m-%d %H:%M:%S"),
        }, ensure_ascii=False), encoding="utf-8")
        kw_str = keywords_for(r)
        kws = kw_str.split(",")
        print(f"[{i}/{len(todo)}] {d.name}（检索词：{kw_str}）", flush=True)

        ran_search = False
        last_crawler_exit = 0
        if not search_ok(d, expected_kws=kws):
            ran_search = True
            run_cmd = [
                sys.executable, str(TOOLS / "run.py"),
                "--dir", str(d), "--kw", kw_str,
                "--n", a.n, "--rounds", a.rounds,
                "--sort", a.sort, "--latest-n", a.latest_n, "--latest-rounds", a.latest_rounds,
            ]
            if MICRO_ONLY:
                run_cmd.append("--micro-poi-only")
            subprocess.call(run_cmd, creationflags=NOWIN)
            vd_path = d / "_videos_done"
            if vd_path.exists():
                vd_txt = vd_path.read_text(encoding="utf-8")
                print("    检索：", vd_txt, flush=True)
                try:
                    last_crawler_exit = int(json.loads(vd_txt).get("crawler_exit", 0))
                except Exception:
                    last_crawler_exit = 0
            else:
                print("    检索：未完成", flush=True)
                last_crawler_exit = 1
        elif not videos_done(d, expected_kws=kws):
            print("    补创作者", flush=True)
            env = dict(os.environ, UV_CACHE_DIR="D:/AppData/uv-cache", PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
            cre_cmd = ["uv", "run", "python", str(TOOLS / "creators.py"), str(d)]
            if MICRO_ONLY:
                cre_cmd.append("--micro-poi-only")
            code = subprocess.call(cre_cmd, cwd=Path(r"D:/Tools/MediaCrawler"), env=env,
                                   stdout=open(d / "logs" / "creators.log", "a", encoding="utf-8"),
                                   stderr=subprocess.STDOUT, creationflags=NOWIN)
            try:
                vd = json.loads((d / "_videos_done").read_text(encoding="utf-8"))
                vd["creators_exit"] = code
                (d / "_videos_done").write_text(json.dumps(vd, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
        elif not (d / "_done").exists() and dkey(d) not in finishing():
            fin_cmd = [sys.executable, str(TOOLS / "finish.py"), "--dir", str(d), "--kw", kw_str]
            if MICRO_ONLY:
                fin_cmd.append("--micro-poi-only")
            subprocess.Popen(fin_cmd, creationflags=NOWIN)
            print("    补下载和抽帧（后台）", flush=True)

        if not a.no_comments and videos_done(d, expected_kws=kws) and not comments_ok(d):
            cmt_cmd = [
                sys.executable, str(TOOLS / "comments.py"),
                "--dir", str(d), "--top", a.top, "--per", a.per,
            ]
            if MICRO_ONLY:
                cmt_cmd.append("--micro-poi-only")
            subprocess.call(cmt_cmd, creationflags=NOWIN)
            print("    评论：", (d / "_comments_done").read_text(encoding="utf-8")
                  if (d / "_comments_done").exists() else "未完成", flush=True)

        if ran_search and last_crawler_exit == 3:
            print("    [!] 当前账号触发抖音搜索频控 (2484)，尝试自动轮换账号池...", flush=True)
            rot = rotate_account(reason="rate_limit_2484", cooldown_sec=7200)
            if rot.get("ok") and county_retries.get(d.name, 0) < len(acc_pool):
                county_retries[d.name] = county_retries.get(d.name, 0) + 1
                verify_streak = 0
                fail_streak = 0
                print(f"    [轮换] 已切换至 {rot['account'].get('name')}，立即续采当前县 {d.name}", flush=True)
                time.sleep(8)
                continue
            msg = {"time": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "reason": f"触发抖音搜索频控 (2484)，账号池轮换失败/已全部冷却: {rot.get('reason', '')}",
                   "last": d.name}
            (DATA / "_BLOCKED.txt").write_text(json.dumps(msg, ensure_ascii=False), encoding="utf-8")
            print(f"    [!] {msg['reason']}，熔断停机！", flush=True)
            break

        if ran_search and last_crawler_exit == 2:
            verify_streak += 1
            print(f"    [!] 命中验证码风控（连续 {verify_streak} 个县）", flush=True)
            if verify_streak >= 2:
                print("    [!] 连续 2 县命中验证码，尝试自动轮换账号池...", flush=True)
                rot = rotate_account(reason="verify_streak_2", cooldown_sec=1800)
                if rot.get("ok") and county_retries.get(d.name, 0) < len(acc_pool):
                    county_retries[d.name] = county_retries.get(d.name, 0) + 1
                    verify_streak = 0
                    fail_streak = 0
                    print(f"    [轮换] 已切换至 {rot['account'].get('name')}，立即续采当前县 {d.name}", flush=True)
                    time.sleep(8)
                    continue
                msg = {"time": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "reason": f"连续 {verify_streak} 个县命中验证码风控，且账号池无可用替代账号: {rot.get('reason', '')}",
                       "last": d.name}
                (DATA / "_BLOCKED.txt").write_text(json.dumps(msg, ensure_ascii=False), encoding="utf-8")
                print(f"    [!] {msg['reason']}，熔断停机！", flush=True)
                break
            # 首次偶发验证，冷却 45 秒再试下一县，避免立刻撞墙
            time.sleep(45)
        elif ran_search and last_crawler_exit == 0:
            verify_streak = 0

        if video_rows(d) > 0:
            fail_streak = 0
        else:
            fail_streak += 1
            print(f"    [!] 本次没拿到视频（连续 {fail_streak} 个县）", flush=True)
            if fail_streak >= 3:
                msg = {"time": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "reason": "连续 3 个县检索零产出，疑似验证码/风控", "last": d.name}
                (DATA / "_BLOCKED.txt").write_text(json.dumps(msg, ensure_ascii=False), encoding="utf-8")
                print("连续 3 个县零产出，停止批次。人工解完验证码后重跑即可续采（已完成的县自动跳过）。", flush=True)
                break

        idx += 1
        # 温和节流：每跑完一个正常县，随机休息 45-75 秒再进下一个县
        if idx < len(todo) and ran_search and last_crawler_exit == 0:
            cool = round(random.uniform(45.0, 75.0), 1)
            print(f"    冷却休息 {cool}s...", flush=True)
            time.sleep(cool)
finally:
    CUR.unlink(missing_ok=True)
while finishing():
    time.sleep(10)
print(f"全部结束，用时 {round((time.time() - t0) / 60, 1)} 分钟")

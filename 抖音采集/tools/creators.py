"""补采创作者主页：主页 IP 属地 + 自填省份和城市 + 采集时间。纯代码，不调用 AI。

读取 <县城文件夹>/dy/raw/raw_aweme.jsonl 中的创作者，逐个请求 profile 接口。
请求由 TaskSpace 桥代发（tools/ts_bridge.py up），不需要 Playwright、不开新页面。
输出 <县城文件夹>/douyin/jsonl/creators.jsonl，以 creator_hash（与视频、评论表相同的匿名哈希）关联。
不保存 sec_uid、昵称；已采过且含城市字段的创作者自动跳过（可断点续采；旧记录缺城市会重抓）。
用法（在 抖音采集/MediaCrawler 目录下）：uv run python ../tools/creators.py <县城文件夹>
"""
import argparse, hashlib, json, random, subprocess, sys, time
from pathlib import Path

# 无控制台父进程启动控制台程序会弹黑窗，统一压掉
NOWIN = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "tools"))
from poi_util import local_micro_poi_map  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("root", nargs="?", default=str(BASE / "data"))
ap.add_argument("--micro-poi-only", action="store_true",
                help="仅补采带本县微观 POI 视频的创作者主页")
args = ap.parse_args()

ROOT = Path(args.root).resolve()   # 县城文件夹
MICRO_ONLY = args.micro_poi_only
RAW = ROOT / "dy" / "raw" / "raw_aweme.jsonl"
OUT = ROOT / "douyin" / "jsonl" / "creators.jsonl"

sys.path.insert(0, r"D:/Tools/MediaCrawler")
from media_platform.douyin import ts_bridge  # noqa: E402

COMMON = {
    "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
    "version_code": "190600", "version_name": "19.6.0", "update_version_code": "170400",
    "pc_client_type": "1", "cookie_enabled": "true", "browser_language": "zh-CN",
    "browser_platform": "MacIntel", "browser_name": "Chrome", "browser_version": "125.0.0.0",
    "browser_online": "true", "engine_name": "Blink", "os_name": "Mac OS", "os_version": "10.15.7",
    "cpu_core_num": "8", "device_memory": "8", "engine_version": "109.0", "platform": "PC",
    "screen_width": "2560", "screen_height": "1440", "effective_type": "4g", "round_trip_time": "50",
}


def h(uid):
    return hashlib.sha256(str(uid).strip().encode("utf-8")).hexdigest()[:16] if uid else ""


def creators():
    seen = {}
    if not RAW.exists():  # 该县没有搜到视频
        return seen
    allowed = local_micro_poi_map(ROOT) if MICRO_ONLY else None
    for line in open(RAW, encoding="utf-8", errors="ignore"):
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if allowed is not None and str(obj.get("aweme_id") or "") not in allowed:
            continue
        a = obj.get("author") or {}
        if a.get("sec_uid") and a.get("uid"):
            seen[h(a["uid"])] = a["sec_uid"]
    return seen


def done_hashes():
    """只把真正采到的算完成。

    旧版按 "self_city" 字段存在就算完成，于是 ok:false 的失败记录（城市字段是空串）
    也被当成已完成，永远不再重试——临泉县 41 位创作者里有 16 位就是这样丢掉的。
    """
    if not OUT.exists():
        return set()
    out = set()
    for line in open(OUT, encoding="utf-8"):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("ok"):
            out.add(r["creator_hash"])
    return out


def profile(sec):
    params = dict(COMMON, sec_user_id=sec, publish_video_strategy_type=2, personal_center_strategy=1)
    d = ts_bridge.request(
        "https://www.douyin.com/aweme/v1/web/user/profile/other/",
        params=params,
        referer=f"https://www.douyin.com/user/{sec}",
    )
    return d.get("user") or {}


def bridge_alive():
    """桥的 TaskSpace 还活着吗。睡眠唤醒后 HTTP 服务还在，但 space 已被回收。"""
    try:
        ts_bridge.state()
        return True
    except Exception:
        return False


def ensure_bridge():
    """桥失效就地重启，不让一次睡眠把剩下的县全废掉。"""
    if bridge_alive():
        return True
    print("桥已失效（多半是机器睡眠或 ego 重启），重新拉起", flush=True)
    return subprocess.call([sys.executable, str(BASE / "tools" / "ts_bridge.py"), "up"],
                           creationflags=NOWIN) == 0 and bridge_alive()


def fetch(sec, tries=3):
    """取一个创作者的主页，空响应按限流处理并退避重试。"""
    for n in range(tries):
        try:
            u = profile(sec)
            if u:
                return u
        except Exception as e:
            print(f"  请求失败（第 {n + 1} 次）：{e}", flush=True)
        if n < tries - 1:
            time.sleep(4 + 4 * n)
            ensure_bridge()
    return {}


def main():
    todo = {k: v for k, v in creators().items() if k not in done_hashes()}
    print(f"待补采创作者 {len(todo)} 位")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if todo:
        ensure_bridge()  # 桥没起就立刻报错，别采到一半才发现
    fails = 0
    for i, (ch, sec) in enumerate(todo.items(), 1):
        u = fetch(sec)
        rec = {
            "creator_hash": ch,
            "profile_ip_location": (u.get("ip_location") or "").replace("IP属地：", "").strip(),
            "self_province": u.get("province") or "",
            "self_city": u.get("city") or "",
            "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "ok": bool(u),
        }
        with open(OUT, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"[{i}/{len(todo)}] {rec['profile_ip_location'] or '-'} / {rec['self_province'] or '-'} {rec['self_city']}")
        fails = fails + 1 if not u else 0
        if fails >= 8:
            # 连续 8 位全失败，是环境坏了（登录态掉了、被风控），不是个别限流。
            # 退出码非 0，batch.py 会把该县判为未完成，下一轮重试。
            print(f"连续 {fails} 位创作者采集失败，判定环境异常，退出", flush=True)
            sys.exit(2)
        time.sleep(random.uniform(0.8, 1.6))


if __name__ == "__main__":
    main()

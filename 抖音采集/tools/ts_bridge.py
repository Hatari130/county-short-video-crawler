"""TaskSpace 桥管理 + Python 客户端：在 ego 的 agent space 里代发带签名的抖音请求。

ego 的正确模型是一个浏览器窗口内分多个 space：用户自己用其中一个，agent 用另一个。
采集跑在 agent space 里，用户标签页不受影响。ego 禁止读 cookie，所以请求必须从页面内发。

用法：
  python tools/ts_bridge.py up      # 启动桥（已在跑则什么都不做）
  python tools/ts_bridge.py down    # 关掉桥
  python tools/ts_bridge.py status  # 查看状态

在代码里调用：
  from ts_bridge import call
  data = call("https://www.douyin.com/aweme/v1/web/general/search/single/", params={...})

注意：桥连的是用户日常 ego（TaskSpace 只存在于那个实例），不要和 9223 的 CDP 实例同时跑，
两个 ego 抢 bootstrap 注册会导致 ego-browser 约一半调用失败。
"""
import json, os, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

# 无控制台父进程启动控制台程序会弹黑窗，统一压掉
NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

BASE = Path(__file__).resolve().parent.parent
MJS = BASE / "tools" / "ts_bridge.mjs"
SPACE_CFG = BASE / "tools" / "ts_space.json"
POOL_STATE = BASE / "logs" / "ts_pool_state.json"
LOG = BASE / "logs"
LOG.mkdir(exist_ok=True)


def load_space_cfg():
    try:
        return json.loads(SPACE_CFG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_space_cfg(cfg):
    SPACE_CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def _pool_list(cfg=None):
    cfg = cfg if cfg is not None else load_space_cfg()
    pool = cfg.get("pool")
    if isinstance(pool, list) and pool:
        return pool
    return [{"name": cfg.get("name") or str(cfg.get("profileId") or "default"),
             "space": cfg.get("space", os.environ.get("TS_SPACE", "douyin-crawler")),
             "profileId": cfg.get("profileId", os.environ.get("TS_PROFILE_ID", ""))}]


def active_account():
    cfg = load_space_cfg()
    pool = _pool_list(cfg)
    idx = int(cfg.get("activeIndex") or 0) % len(pool)
    return idx, pool[idx], pool


def _load_cooldowns():
    try:
        return json.loads(POOL_STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cooldowns(st):
    POOL_STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def _acc_key(acc):
    return f"{acc.get('profileId', '')}:{acc.get('space', '')}"


def mark_cooldown(acc, seconds, reason=""):
    st = _load_cooldowns()
    st[_acc_key(acc)] = {
        "name": acc.get("name", ""),
        "until": time.time() + seconds,
        "until_str": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + seconds)),
        "reason": reason,
    }
    _save_cooldowns(st)


def rotate_account(reason="rate_limit", cooldown_sec=7200, require_login=True):
    """当前账号触发 2484 / 连续验证码时，自动冷却并切换到账号池下一个可用 Profile。

    返回: {"ok": True, "account": {...}} 或 {"ok": False, "reason": "..."}
    """
    cfg = load_space_cfg()
    idx, cur, pool = active_account()
    if len(pool) <= 1:
        return {"ok": False, "reason": "账号池仅 1 个账号，无法轮换"}

    mark_cooldown(cur, cooldown_sec, reason=reason)
    cd = _load_cooldowns()
    now = time.time()

    for step in range(1, len(pool)):
        cand_idx = (idx + step) % len(pool)
        cand = pool[cand_idx]
        cinfo = cd.get(_acc_key(cand))
        if cinfo and float(cinfo.get("until") or 0) > now:
            rem_min = round((float(cinfo["until"]) - now) / 60, 1)
            print(f"  [账号池] 跳过冷却中账号 {cand.get('name')} ({cand.get('profileId')})，剩余 {rem_min} 分钟", flush=True)
            continue

        print(f"  [账号池] 尝试切换至 {cand.get('name')} (profile={cand.get('profileId')}, space={cand.get('space')})...", flush=True)
        cfg["activeIndex"] = cand_idx
        cfg["space"] = cand.get("space")
        cfg["profileId"] = cand.get("profileId", "")
        save_space_cfg(cfg)

        down()
        time.sleep(1.5)
        if not up(wait=75):
            print(f"  [账号池] 账号 {cand.get('name')} 启动桥失败，标记短冷却继续试下一个", flush=True)
            mark_cooldown(cand, 600, reason="bridge_start_failed")
            continue

        if require_login:
            try:
                ci = cookie_info()
                st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/state", timeout=10).read().decode("utf-8"))
                logged = bool(ci.get("HasUserLogin") or st.get("hasUserLogin"))
            except Exception:
                logged = False
            if not logged:
                print(f"  [账号池] 账号 {cand.get('name')} 未检测到抖音登录态，跳过并试下一个", flush=True)
                mark_cooldown(cand, 1800, reason="not_logged_in")
                continue

        print(f"  [账号池] 切换成功 -> {cand.get('name')} ({cand.get('profileId')}, space={cand.get('space')})", flush=True)
        return {"ok": True, "account": cand, "index": cand_idx}

    return {"ok": False, "reason": "账号池中所有账号均处于冷却或未登录状态"}


_cfg0 = load_space_cfg()
PORT = int(os.environ.get("TS_PORT", str(_cfg0.get("port", 9333))))
SPACE = str(_cfg0.get("space", os.environ.get("TS_SPACE", "douyin-crawler")))


def is_up(port=PORT):
    """桥可用 = HTTP 服务活着 **且** 它持有的 TaskSpace 还在。

    只看 /health 不够：机器睡眠唤醒后 HTTP 服务照常响应，但 ego 那边的 space
    已经被回收，/health 仍是 ok，真正调页面时才报 "Task space does not exist"。
    """
    try:
        d = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/state", timeout=5).read().decode("utf-8"))
        return "error" not in d
    except Exception:
        return False


def port_in_use(port=PORT):
    import socket
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def up(wait=90):
    """启动桥。ego-browser 有约一半概率回 onboarding 提示，这里重试。"""
    if is_up():
        print(f"桥已在 {PORT} 端口运行")
        return True
    if port_in_use():
        # 端口被占但 space 已失效（睡眠唤醒、ego 重启后）：这是僵尸桥，先清掉
        print(f"端口 {PORT} 被一个失效的桥占着，先清理", flush=True)
        down()
        for _ in range(15):
            if not port_in_use():
                break
            time.sleep(1)
    env = dict(os.environ, TS_PORT=str(PORT), TS_SPACE=SPACE,
               PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    log_path = LOG / "ts_bridge.log"
    for attempt in range(6):
        with open(log_path, "a", encoding="utf-8") as log:
            log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} attempt {attempt + 1} ===\n")
            log.flush()
            p = subprocess.Popen(
                ["ego-browser", "nodejs", "-e", f"await import('file:///{MJS.as_posix()}')"],
                stdout=log, stderr=subprocess.STDOUT, env=env,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | NOWIN
                if os.name == "nt" else 0,
            )
        for _ in range(wait):
            if is_up():
                print(f"桥已启动，端口 {PORT}，space {SPACE}")
                return True
            if p.poll() is not None:
                break  # 进程退了（onboarding 提示），重试
            time.sleep(1)
        # 读日志判断是不是 onboarding
        try:
            tail = log_path.read_text(encoding="utf-8", errors="ignore")[-500:]
        except Exception:
            tail = ""
        if "onboarding" in tail:
            print(f"  第 {attempt + 1} 次遇到 onboarding 提示，重试", flush=True)
            continue
    print(f"桥启动失败，端口 {PORT} 未就绪；看 {log_path}", file=sys.stderr)
    return False


def taskspace_enabled():
    """读 MediaCrawler 的开关，决定用桥还是 9223 常驻 ego。"""
    try:
        cfg = Path(r"D:/Tools/MediaCrawler") / "config" / "base_config.py"
        return "ENABLE_TASKSPACE = True" in cfg.read_text(encoding="utf-8")
    except Exception:
        return True


def ensure():
    """按配置把后端拉起来：TaskSpace 桥 或 9223 常驻 ego。"""
    if taskspace_enabled():
        return up()
    subprocess.call([sys.executable, str(BASE / "tools" / "ego.py"), "up"], creationflags=NOWIN)
    return True


def down():
    # ego-browser 的 nodejs 跑在 ego 的 NodeService 子进程里（ego.exe --utility-sub-type=ego.mojom.NodeService），
    # 不是普通 node.exe，所以按端口找持有者杀，别按进程名。
    ps = (
        f"Get-NetTCPConnection -LocalPort {PORT} -State Listen -ErrorAction SilentlyContinue | "
        "ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, creationflags=NOWIN)
    time.sleep(1)
    print("桥已关闭" if not port_in_use() else "桥仍在运行，可能有别的进程占用端口")


def status():
    idx, acc, pool = active_account()
    cd = _load_cooldowns()
    now = time.time()
    pool_view = []
    for i, p in enumerate(pool):
        c = cd.get(_acc_key(p)) or {}
        rem = max(0, round((float(c.get("until") or 0) - now) / 60, 1))
        pool_view.append({
            "index": i, "active": i == idx, "name": p.get("name"),
            "profileId": p.get("profileId"), "space": p.get("space"),
            "cooldown_min": rem, "cooldown_reason": c.get("reason", "") if rem > 0 else "",
        })
    print(json.dumps({"port": PORT, "active": acc, "running": is_up(), "pool": pool_view}, ensure_ascii=False, indent=2))

def cookie_info():
    """页面可见的 cookie 摘要（uifid / s_v_web_id / 登录态）。"""
    return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/cookie", timeout=20).read().decode("utf-8"))


def spa_search(keyword, max_items=50, rounds=12, sort="general", latest_max=80, latest_rounds=16, timeout=600):
    """让页面自己发搜索请求，从 CDP 抓响应体取作品列表。

    2026-12-06 起搜索接口的 a_bogus 算法更新，本地签名一律被判 verify_check，
    page.fetch 走不通。改用真实页面 + 滚轮触发分页，返回的 aweme_info 结构与
    /general/search/single 的 data[i].aweme_info 完全一致。
    sort: 'general' | 'latest' | 'both'
    """
    if not is_up() and not up():
        raise RuntimeError("TaskSpace 桥未启动")
    payload = json.dumps({
        "keyword": keyword,
        "max": max_items,
        "rounds": rounds,
        "sort": sort,
        "latestMax": latest_max,
        "latestRounds": latest_rounds,
    }).encode("utf-8")
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/spa-search", data=payload,
                                 headers={"Content-Type": "application/json"})
    try:
        d = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read().decode("utf-8"))
        except Exception:
            raise RuntimeError(f"搜索失败: HTTP {e.code}")
    if "error" in d:
        raise RuntimeError(f"搜索失败: {d['error']}")
    return d


def call(url, params=None, method="GET", body=None, referer=None, headers=None, timeout=90, retries=2):
    """发一个带签名的请求，返回解析后的 JSON。

    params: dict，会被 urlencode 拼到 url 上（a_bogus 由桥计算）
    headers: 额外的请求头（如 detail 接口的 x-tt-argus / uifid）
    """
    if params:
        q = urllib.parse.urlencode(params)
        url = url + ("&" if "?" in url else "?") + q
    payload = json.dumps({"url": url, "method": method, "body": body, "referer": referer,
                          "headers": headers or {}}).encode("utf-8")
    last = None
    for _ in range(retries + 1):
        if not is_up():
            if not up():
                raise RuntimeError("TaskSpace 桥未启动")
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}/", data=payload,
                                     headers={"Content-Type": "application/json"})
        try:
            d = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            # 桥自己的错误会带 JSON body，别当成网络故障丢掉
            try:
                d = json.loads(e.read().decode("utf-8"))
            except Exception:
                last = e
                time.sleep(1)
                continue
        except (urllib.error.URLError, ConnectionError) as e:
            last = e
            time.sleep(1)
            continue
        if "error" in d:
            raise RuntimeError(f"桥返回错误: {d['error']}")
        try:
            return json.loads(d["body"])
        except Exception:
            return {"_raw": d.get("body", "")}
    raise RuntimeError(f"请求失败: {last}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "rotate":
        print(json.dumps(rotate_account(reason="manual_rotate", cooldown_sec=300), ensure_ascii=False))
    elif cmd == "clear-cooldown":
        _save_cooldowns({})
        print("已清空所有账号冷却状态")
    else:
        {"up": up, "down": down, "status": status, "ensure": ensure}[cmd]()

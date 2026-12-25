"""快手 TaskSpace 桥管理 + Python 客户端（监听 127.0.0.1:9335，与抖音 9333 隔离）。

用法：
  python ks_bridge.py up      # 启动快手桥
  python ks_bridge.py down    # 关闭快手桥
  python ks_bridge.py status  # 查看状态
"""
import json, os, socket, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
BASE = Path(__file__).resolve().parent
MJS = BASE / "ks_bridge.mjs"
CFG = BASE / "ks_space.json"
LOG_DIR = BASE / "logs"
LOG_DIR.mkdir(exist_ok=True)


def _load_cfg():
    try:
        return json.loads(CFG.read_text(encoding="utf-8"))
    except Exception:
        return {}


_c = _load_cfg()
PORT = int(_c.get("port", 9335))
SPACE = str(_c.get("space", "kuaishou-crawler"))


def port_in_use(port=PORT):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def is_up(port=PORT):
    try:
        d = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/state", timeout=6).read().decode("utf-8"))
        return "error" not in d
    except Exception:
        return False


def down():
    ps = (
        f"Get-NetTCPConnection -LocalPort {PORT} -State Listen -ErrorAction SilentlyContinue | "
        "ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, creationflags=NOWIN)
    time.sleep(1)
    print("快手桥已关闭" if not port_in_use() else "快手桥仍在运行")


def up(wait=75):
    if is_up():
        print(f"快手桥已在 {PORT} 端口运行 (space={SPACE})")
        return True
    if port_in_use():
        print(f"端口 {PORT} 被失效快手桥占用，先清理", flush=True)
        down()
        for _ in range(10):
            if not port_in_use():
                break
            time.sleep(1)
    log_path = LOG_DIR / "ks_bridge.log"
    for attempt in range(4):
        with open(log_path, "a", encoding="utf-8") as log:
            log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} attempt {attempt + 1} ===\n")
            log.flush()
            p = subprocess.Popen(
                ["ego-browser", "nodejs", "-e", f"await import('file:///{MJS.as_posix()}')"],
                stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | NOWIN
                if os.name == "nt" else 0,
            )
        for _ in range(wait):
            if is_up():
                print(f"快手桥已启动，端口 {PORT}，space={SPACE}")
                return True
            if p.poll() is not None:
                break
            time.sleep(1)
    print(f"快手桥启动失败，查看日志 {log_path}", file=sys.stderr)
    return False


def state():
    return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/state", timeout=10).read().decode("utf-8"))


def _post_json(path, payload_obj, timeout=180, retries=1):
    payload = json.dumps(payload_obj).encode("utf-8")
    last = None
    for attempt in range(retries + 1):
        if not is_up() and not up():
            raise RuntimeError("快手桥未启动")
        req = urllib.request.Request(
            f"http://127.0.0.1:{PORT}{path}",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        try:
            d = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8"))
            if "error" in d:
                raise RuntimeError(f"快手接口错误({path}): {d['error']}")
            return d
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            last = e
            if attempt < retries:
                print(f"  [快手桥] 请求 {path} 断连 ({e})，自动重启快手桥重试...", flush=True)
                down()
                time.sleep(2)
                up()
                continue
            raise
    raise RuntimeError(f"快手请求失败: {last}")


def ks_search(keyword, max_items=100, rounds=10, timeout=240):
    return _post_json("/ks-search", {"keyword": keyword, "max": max_items, "rounds": rounds}, timeout=timeout, retries=1)


def ks_comments(photo_id, max_count=100, timeout=180):
    return _post_json("/ks-comments", {"photoId": str(photo_id), "max": max_count}, timeout=timeout, retries=1)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "status":
        print(json.dumps({"port": PORT, "space": SPACE, "running": is_up(), "state": state() if is_up() else None}, ensure_ascii=False))
    elif cmd == "up":
        up()
    elif cmd == "down":
        down()

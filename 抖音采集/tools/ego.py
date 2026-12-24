"""常驻 ego 管理：确保只有一个 ego 实例在 9223 端口跑，所有县复用它。

ego 的正确用法是一个浏览器实例内开多个 TaskSpace/页面，而不是每次新起进程。
MediaCrawler 通过 CDP 连这个实例，自己开页面、用完关页面，不关浏览器。

用法：
  python tools/ego.py up      # 确保 ego 在跑（已在跑则什么都不做）
  python tools/ego.py down    # 关掉 ego
  python tools/ego.py status  # 查看状态
"""
import json, subprocess, sys, time, urllib.request
from pathlib import Path

# 无控制台父进程启动控制台程序会弹黑窗，统一压掉
NOWIN = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

BASE = Path(__file__).resolve().parent.parent
EGO = r"C:\Program Files\Citro Labs\ego lite\Application\ego.exe"
PROFILE = Path(r"D:/Tools/MediaCrawler") / "browser_data" / "cdp_dy_user_data_dir"
PORT = 9223


def is_up(port=PORT):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2).read()
        return True
    except Exception:
        return False


def up():
    if is_up():
        print(f"ego 已在 {PORT} 端口运行")
        return True
    subprocess.Popen([
        EGO, f"--remote-debugging-port={PORT}", "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={PROFILE}", "--no-first-run", "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled", "about:blank",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NOWIN)
    for _ in range(60):
        if is_up():
            print(f"ego 已启动，端口 {PORT}")
            return True
        time.sleep(1)
    print(f"ego 启动超时，端口 {PORT} 未就绪", file=sys.stderr)
    return False


def down():
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='ego.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*--remote-debugging-port={PORT}*' }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, creationflags=NOWIN)
    print("已关闭 ego")


def status():
    print(json.dumps({"port": PORT, "running": is_up(), "profile": str(PROFILE)}, ensure_ascii=False))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    {"up": up, "down": down, "status": status}[cmd]()

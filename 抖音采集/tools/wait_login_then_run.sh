# 等专用 Chrome 窗口关闭 → 检查抖音登录 cookie → 已登录则启动采集
P='cdp_dy_user_data_dir'
CK='D:/Tools/MediaCrawler/browser_data/cdp_dy_user_data_dir/Default/Network/Cookies'
for i in $(seq 1 180); do
  N=$(powershell -NoProfile -Command "(Get-CimInstance Win32_Process -Filter \"name='chrome.exe'\" | Where-Object { \$_.CommandLine -like '*$P*' }).Count" | tr -d '\r')
  [ "${N:-0}" = "0" ] && break
  sleep 5
done
sleep 2
L=$(python -I -c "
import sqlite3,sys
c=sqlite3.connect(sys.argv[1])
print(c.execute(\"select count(*) from cookies where host_key like '%douyin.com' and name in ('sessionid','sessionid_ss','sid_tt')\").fetchone()[0])" "$CK")
echo "login_cookies=$L"
if [ "${L:-0}" -gt 0 ]; then python tools/run.py; else echo "NOT_LOGGED_IN"; fi

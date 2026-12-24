"""采集进度页（全国县城版）：python monitor.py <数据根目录> <日志文件> [端口]
浏览器打开 http://127.0.0.1:8765 。只读文件，不影响采集，不调用 AI。

- 全国地图：1,871 个县城驻地，按采集状态着色，按视频数缩放；悬停看信息，点击看详情，滚轮缩放、拖动平移
- 县城列表：可搜索、按状态/省份筛选、排序；只渲染前 300 行
- 数据按县城分文件夹：data/<省份>-<县城名>；当前进度读 data/_current.json
- 县城详情：视频（含创作者主页 IP / 自填省份）、评论来源、创作者位置、最新关键帧
名单来自 data/county_list.csv；底图首次启动时下载并缓存到 data/map_base.json。
"""
import collections, csv, json, math, sys, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse, parse_qs

ROOT = Path(sys.argv[1]).resolve()
LOGF = Path(sys.argv[2]).resolve()
PORT = int(sys.argv[3]) if len(sys.argv) > 3 else 8765
CACHE_TTL = 4
_cache, _lock = {"t": 0, "d": None}, threading.Lock()

# ---------------- 投影（Albers 等积圆锥，25N/47N，中央经线 105E） ----------------
_p1, _p2, _p0, _l0 = map(math.radians, (25, 47, 0, 105))
_n = (math.sin(_p1) + math.sin(_p2)) / 2
_C = math.cos(_p1) ** 2 + 2 * _n * math.sin(_p1)
_r0 = math.sqrt(_C - 2 * _n * math.sin(_p0)) / _n


def albers(lon, lat):
    rho = math.sqrt(_C - 2 * _n * math.sin(math.radians(lat))) / _n
    th = _n * (math.radians(lon) - _l0)
    return rho * math.sin(th), _r0 - rho * math.cos(th)


def make_fit(lon_rng, lat_rng, box):
    xs, ys = [], []
    for i in range(41):
        lo = lon_rng[0] + (lon_rng[1] - lon_rng[0]) * i / 40
        for la in lat_rng:
            x, y = albers(lo, la); xs.append(x); ys.append(y)
    bx, by, bw, bh = box
    s = min(bw / (max(xs) - min(xs)), bh / (max(ys) - min(ys)))
    ox = bx + (bw - s * (max(xs) - min(xs))) / 2 - s * min(xs)
    oy = by + (bh - s * (max(ys) - min(ys))) / 2 + s * max(ys)
    def f(lon, lat):
        x, y = albers(lon, lat); return ox + s * x, oy - s * y
    return f


W, H = 1000, 800
MAIN = make_fit((73.0, 136.0), (17.5, 54.0), (10, 10, W - 20, H - 20))
INSET_BOX = (812, 560, 168, 222)
INSET = make_fit((106.0, 123.5), (3.0, 24.5), (INSET_BOX[0] + 6, INSET_BOX[1] + 6, INSET_BOX[2] - 12, INSET_BOX[3] - 12))


def dp(pts, eps):
    if len(pts) < 4:
        return pts
    keep = [False] * len(pts); keep[0] = keep[-1] = True
    st = [(0, len(pts) - 1)]
    while st:
        a, b = st.pop(); ax, ay = pts[a]; bx, by = pts[b]
        dx, dy = bx - ax, by - ay; L = math.hypot(dx, dy); best, bi = -1, -1
        for i in range(a + 1, b):
            px, py = pts[i]
            d = abs(dy * px - dx * py + bx * ay - by * ax) / L if L > 1e-9 else math.hypot(px - ax, py - ay)
            if d > best: best, bi = d, i
        if best > eps:
            keep[bi] = True; st += [(a, bi), (bi, b)]
    return [p for p, k in zip(pts, keep) if k]


def geom_paths(geom, f, eps, min_ext):
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    out = []
    for poly in polys:
        for ring in poly:
            pts = [f(lo, la) for lo, la in ring]
            xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
            if max(xs) - min(xs) < min_ext and max(ys) - min(ys) < min_ext:
                continue
            pts = dp(pts, eps)
            if len(pts) >= 3:
                out.append("M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in pts) + "Z")
    return "".join(out)


def build_base():
    """首次运行：下载省界 GeoJSON，投影、简化后缓存（约 200 KB）"""
    cache = ROOT / "map_base.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    req = urllib.request.Request("https://geo.datav.aliyun.com/areas_v3/bound/100000_full.json", headers={"User-Agent": "Mozilla/5.0"})
    gj = json.load(urllib.request.urlopen(req, timeout=120))
    prov, inset, jd, jd_in = [], [], "", ""
    for ft in gj["features"]:
        p = ft["properties"]
        if p.get("adcode") == "100000_JD":
            jd = geom_paths(ft["geometry"], MAIN, 0.3, 0); jd_in = geom_paths(ft["geometry"], INSET, 0.2, 0); continue
        prov.append({"name": p.get("name", ""), "d": geom_paths(ft["geometry"], MAIN, 0.5, 0.8)})
        if p.get("name") in ("海南省", "广东省", "广西壮族自治区", "台湾省", "福建省", "云南省"):
            inset.append(geom_paths(ft["geometry"], INSET, 0.3, 0.3))
    base = {"w": W, "h": H, "prov": prov, "jd": jd, "inset": inset, "jd_in": jd_in, "inset_box": INSET_BOX}
    cache.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
    return base


# ---------------- 县城名单 ----------------
def load_counties():
    rows = list(csv.DictReader(open(ROOT / "county_list.csv", encoding="utf-8-sig")))
    meta, kw2 = [], {}
    for i, r in enumerate(rows):
        x = y = None
        if r.get("经度"):
            x, y = MAIN(float(r["经度"]), float(r["纬度"]))
            if not (0 <= x <= W and 0 <= y <= H):
                x = y = None
        meta.append({"i": i, "name": r["名称"], "prov": r["省"], "city": r["地级"], "type": r["类型"],
                     "x": round(x, 1) if x else None, "y": round(y, 1) if y else None,
                     "region": r.get("区域", ""), "dbig": r.get("到最近大城市距离_km", "")})
        for k in (r.get("检索词") or r["名称"]).split(","):
            if k.strip():
                kw2[k.strip()] = r["名称"]
    return meta, kw2


BASE = build_base()
META, KW2 = load_counties()
IDX = {m["name"]: m["i"] for m in META}


def county_dirs():
    """data/<省份>/<县城名>（二级，新）或 data/<省份>-<县城名>（一级，旧）文件夹"""
    out = []
    if not ROOT.exists():
        return out
    for d in sorted(ROOT.iterdir()):
        if not d.is_dir() or d.name.startswith("_"):
            continue
        if "-" in d.name:
            prov, county = d.name.split("-", 1)
            out.append((prov, county, d))
        else:
            for c in sorted(d.iterdir()):
                if c.is_dir() and not c.name.startswith("_"):
                    out.append((d.name, c.name, c))
    return out


def jsonl(path):
    if not path.exists():
        return
    with open(path, encoding="utf-8", errors="ignore") as f:
        for line in f:
            try:
                yield json.loads(line)
            except Exception:
                pass


def tail(path, n=40):
    if not path or not path.exists():
        return []
    with open(path, encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()[-300:]
    return [l.rstrip() for l in lines if l.strip()][-n:]


def load():
    with _lock:
        if _cache["d"] and time.time() - _cache["t"] < CACHE_TTL:
            return _cache["d"]
        vids, cre, frames, failed, order = {}, {}, {}, set(), []
        coms, dirs = collections.defaultdict(list), {}
        for prov, county, d in county_dirs():
            dirs[county] = d
            jl, dy = d / "douyin" / "jsonl", d / "dy"
            for p in sorted(jl.glob("search_contents_*.jsonl")) if jl.exists() else []:
                for r in jsonl(p):
                    if r.get("aweme_id"):
                        r["_county"], r["_dir"] = county, d.relative_to(ROOT).as_posix()
                        vids[r["aweme_id"]] = r
            for r in jsonl(jl / "creators.jsonl"):
                if r.get("creator_hash"):
                    cre[r["creator_hash"]] = r
            for r in jsonl(dy / "frames_log.jsonl"):
                if r.get("frames"):
                    frames[r["aweme_id"]] = r["frames"]; order.append((r.get("ts", 0), r["aweme_id"]))
                elif r.get("error"):
                    failed.add(r["aweme_id"])
            for r in jsonl(dy / "download_log.jsonl"):
                if r.get("type") == "images" and r.get("images"):
                    frames[r["aweme_id"]] = r["images"]; order.append((r.get("ts", 0), r["aweme_id"]))
            for p in sorted(jl.glob("*_comments_*.jsonl")) if jl.exists() else []:
                for r in jsonl(p):
                    if str(r.get("parent_comment_id", "0")) in ("0", ""):
                        coms[r.get("aweme_id")].append(r)
        d = {"vids": vids, "cre": cre, "frames": frames, "failed": failed, "order": sorted(order), "coms": coms, "dirs": dirs}
        _cache.update(t=time.time(), d=d)
        return d


def global_state():
    curf = ROOT / "_current.json"
    cur = json.loads(curf.read_text(encoding="utf-8")) if curf.exists() else {}
    if cur.get("province") and cur.get("county"):
        d = ROOT / cur["province"] / cur["county"]
    else:
        d = ROOT / cur["dir"] if cur.get("dir") else None
    phase = "空闲"
    if d is not None:
        dy = d / "dy"
        if not (dy / "_crawl_done").exists():
            phase = "检索中"
        elif not (dy / "_download_done").exists():
            phase = "下载 / 抽帧 / 主页"
        else:
            phase = "抽帧收尾"
    pending = len(list((d / "dy" / "media").glob("*/*.mp4"))) if d is not None and (d / "dy" / "media").exists() else 0
    label = f"{cur.get('county', '')}（{cur.get('index', '')}/{cur.get('total', '')}）" if cur else ""
    return phase, label, cur.get("county"), pending, d


ST = ["未开始", "进行中", "未完成", "完成"]


def overview():
    d = load()
    phase, label, cur_county, pending, cur_dir = global_state()
    by = collections.defaultdict(list)
    for v in d["vids"].values():
        by[v["_county"]].append(v)
    rows, pts = [], [[0, 0] for _ in META]
    for county, cdir in d["dirs"].items():
        vs = by.get(county, [])
        hashes = {v.get("creator_hash") for v in vs if v.get("creator_hash")}
        cr = [d["cre"][h] for h in hashes if h in d["cre"] and d["cre"][h].get("ok")]
        framed = sum(1 for v in vs if v["aweme_id"] in d["frames"])
        fail = sum(1 for v in vs if v["aweme_id"] in d["failed"])
        ncom = sum(len(d["coms"].get(v["aweme_id"], [])) for v in vs)
        st = 1 if county == cur_county else (3 if (cdir / "_done").exists() else 2)
        last = max((int(v.get("last_modify_ts", 0) or 0) for v in vs), default=0)
        m = META[IDX[county]] if county in IDX else None
        rows.append({"county": county, "prov": m["prov"] if m else (cdir.parent.name if cdir.parent.name != ROOT.name else cdir.name.split("-")[0]), "type": m["type"] if m else "",
                     "st": st, "videos": len(vs), "framed": framed, "fail": fail,
                     "frames": sum(d["frames"].get(v["aweme_id"], 0) for v in vs), "ncom": ncom,
                     "cre_ok": len(cr), "cre_tot": len(hashes),
                     "last": time.strftime("%m-%d %H:%M", time.localtime(last / 1000 if last > 1e11 else last)) if last else ""})
        if m:
            pts[m["i"]] = [st, len(vs)]
    stc = collections.Counter(p[0] for p in pts)
    tot_cre = {v.get("creator_hash") for v in d["vids"].values() if v.get("creator_hash")}
    return {"phase": phase, "current": label, "now": time.strftime("%H:%M:%S"), "pending": pending,
            "n_total": len(META), "st_count": [stc.get(i, 0) for i in range(4)],
            "videos": len(d["vids"]), "framed": sum(1 for v in d["vids"] if v in d["frames"]),
            "frames": sum(d["frames"].values()), "ncom": sum(len(c) for c in d["coms"].values()),
            "cre_ok": sum(1 for h in tot_cre if d["cre"].get(h, {}).get("ok")), "cre_tot": len(tot_cre),
            "pts": pts, "rows": rows, "log": tail(cur_dir / "logs" / "crawler.log" if cur_dir else None)}


def detail(county):
    d = load()
    vs = [v for v in d["vids"].values() if v["_county"] == county]
    ids = {v["aweme_id"]: v["_dir"] for v in vs}
    hashes = {v.get("creator_hash") for v in vs if v.get("creator_hash")}
    cr = [d["cre"][h] for h in hashes if h in d["cre"] and d["cre"][h].get("ok")]
    unk = lambda x: x or "未填/无"
    fmt = lambda ts: time.strftime("%Y-%m-%d", time.localtime(int(ts))) if str(ts).isdigit() else ""
    likes = lambda v: int(v.get("liked_count") or 0) if str(v.get("liked_count", "")).isdigit() else 0
    top = sorted(vs, key=likes, reverse=True)[:12]
    cs = [c for v in vs for c in d["coms"].get(v["aweme_id"], [])]
    m = META[IDX[county]] if county in IDX else {}
    prov = (m.get("prov") or "")[:2]
    thumbs = []
    for _, vid in reversed(d["order"]):
        if vid in ids:
            thumbs.append(f"{ids[vid]}/{vid}_01.jpg")
        if len(thumbs) >= 12:
            break
    return {
        "county": county, "meta": m,
        "videos": [{"id": v["aweme_id"], "title": (v.get("title") or "")[:70], "time": fmt(v.get("create_time", "")),
                    "likes": likes(v), "ncom": len(d["coms"].get(v["aweme_id"], [])), "framed": d["frames"].get(v["aweme_id"], 0),
                    "cgot": v.get("creator_hash") in d["cre"],
                    "cip": (d["cre"].get(v.get("creator_hash")) or {}).get("profile_ip_location", ""),
                    "cself": " ".join(x for x in ((d["cre"].get(v.get("creator_hash")) or {}).get("self_province", ""),
                                                 (d["cre"].get(v.get("creator_hash")) or {}).get("self_city", "")) if x)} for v in top],
        "cre_ok": len(cr), "cre_tot": len(hashes),
        "cre_ip": collections.Counter(unk(r.get("profile_ip_location")) for r in cr).most_common(8),
        "cre_self": collections.Counter(unk(" ".join(x for x in (r.get("self_province"), r.get("self_city")) if x)) for r in cr).most_common(8),
        "com_n": len(cs), "com_same": sum(1 for c in cs if prov and (c.get("ip_location") or "").startswith(prov)),
        "com_ip": collections.Counter(c.get("ip_location") or "无" for c in cs).most_common(10),
        "thumbs": thumbs,
    }


PAGE = r"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>县城数据采集 · 控制台</title>
<style>
:root{color-scheme:light;--bg:#f5f6f8;--sf:#ffffff;--sf2:#f9fafb;--fg:#0b0b0b;--fg2:#52514e;--mu:#8a8984;--ln:#e7e8ec;--ln2:#d9dbe1;
--s1:#2a78d6;--s2:#eb6834;--s3:#1baf7a;--s0:#c4c6cc;--land:#eef0f3;--edge:#cdd1d8;--hi:rgba(42,120,214,.08);--sh:0 1px 2px rgba(16,24,40,.04),0 1px 3px rgba(16,24,40,.06)}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#111214;--sf:#1a1a19;--sf2:#202022;--fg:#f0efec;--fg2:#c3c2b7;--mu:#8f8e88;--ln:#2a2b2e;--ln2:#36373b;
--s1:#3987e5;--s2:#d95926;--s3:#199e70;--s0:#4a4b50;--land:#222326;--edge:#3a3c41;--hi:rgba(57,135,229,.14);--sh:none}}
*{box-sizing:border-box}html,body{margin:0}body{background:var(--bg);color:var(--fg);font:14px/1.55 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",system-ui,sans-serif;-webkit-font-smoothing:antialiased}
.top{position:sticky;top:0;z-index:20;background:color-mix(in oklab,var(--bg) 82%,transparent);backdrop-filter:blur(10px);border-bottom:1px solid var(--ln)}
.top .in{max-width:1440px;margin:0 auto;padding:12px 24px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.brand{font-weight:700;font-size:16px;letter-spacing:.2px}.brand small{font-weight:500;color:var(--mu);margin-left:8px;font-size:12.5px}
.pill{display:inline-flex;align-items:center;gap:7px;padding:4px 11px;border-radius:99px;background:var(--sf);border:1px solid var(--ln);font-size:12.5px;font-weight:600}
.dot{width:8px;height:8px;border-radius:50%;background:var(--s0)}.dot.live{background:var(--s2);box-shadow:0 0 0 0 rgba(235,104,52,.5);animation:pulse 1.6s infinite}.dot.idle{background:var(--s3)}
@keyframes pulse{70%{box-shadow:0 0 0 7px rgba(235,104,52,0)}100%{box-shadow:0 0 0 0 rgba(235,104,52,0)}}
@media (prefers-reduced-motion:reduce){.dot.live{animation:none}}
.meta{color:var(--mu);font-size:12.5px;margin-left:auto}.meta b{color:var(--fg2);font-weight:600}
main{max-width:1440px;margin:0 auto;padding:20px 24px 40px}
.kpis{display:grid;grid-template-columns:repeat(6,1fr);gap:12px}
.kpi{background:var(--sf);border:1px solid var(--ln);border-radius:14px;padding:14px 16px;box-shadow:var(--sh)}
.kpi .l{font-size:12px;color:var(--mu)}.kpi .v{font-size:26px;font-weight:700;font-variant-numeric:tabular-nums;letter-spacing:-.4px;margin-top:2px}.kpi .s{font-size:12px;color:var(--fg2)}
.bar{height:6px;border-radius:99px;background:var(--ln);overflow:hidden;margin-top:8px;display:flex;gap:2px}.bar i{display:block;height:100%}
.grid{display:grid;grid-template-columns:1.25fr 1fr;gap:16px;margin-top:16px}
.card{background:var(--sf);border:1px solid var(--ln);border-radius:14px;box-shadow:var(--sh);min-width:0}
.card>.hd{display:flex;align-items:center;gap:10px;padding:14px 16px 0}.card>.hd h3{margin:0;font-size:14px;font-weight:650}.card>.hd .sub{color:var(--mu);font-size:12px}
.card>.bd{padding:12px 16px 16px}
.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--fg2);margin-left:auto}.legend span{display:inline-flex;align-items:center;gap:6px}.legend i{width:9px;height:9px;border-radius:50%}
.mapwrap{position:relative;border-radius:10px;overflow:hidden;background:var(--sf2)}
#map{width:100%;height:auto;display:block;cursor:grab;touch-action:none}#map.drag{cursor:grabbing}
#map .pv{fill:var(--land);stroke:var(--edge);stroke-width:.7;vector-effect:non-scaling-stroke}
#map .jd{fill:var(--mu)}#map .ib{fill:var(--sf);stroke:var(--edge);vector-effect:non-scaling-stroke}
.tip{position:absolute;pointer-events:none;background:var(--sf);border:1px solid var(--ln2);border-radius:10px;padding:8px 11px;font-size:12.5px;box-shadow:0 8px 24px rgba(0,0,0,.12);transform:translate(-50%,calc(-100% - 12px));white-space:nowrap;z-index:5}
.tip b{font-size:14px}.tip .k{color:var(--mu)}
.mapbtns{position:absolute;right:10px;top:10px;display:flex;flex-direction:column;gap:6px}
.mapbtns button,.seg button,.btn{font:inherit;font-size:12.5px;background:var(--sf);color:var(--fg);border:1px solid var(--ln2);border-radius:8px;padding:5px 10px;cursor:pointer}
.mapbtns button{width:30px;height:30px;padding:0;font-size:16px}
button:focus-visible,input:focus-visible,select:focus-visible,tr:focus-visible{outline:2px solid var(--s1);outline-offset:2px}
.tools{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:10px}
input[type=search],select{font:inherit;font-size:13px;padding:7px 10px;border:1px solid var(--ln2);border-radius:9px;background:var(--sf);color:var(--fg)}
input[type=search]{width:190px}
.tbl{max-height:540px;overflow:auto;border:1px solid var(--ln);border-radius:10px}
table{width:100%;border-collapse:collapse;font-size:12.5px}
thead th{position:sticky;top:0;background:var(--sf2);color:var(--mu);font-weight:600;text-align:left;padding:8px 10px;border-bottom:1px solid var(--ln);white-space:nowrap;cursor:pointer;user-select:none}
tbody td{padding:7px 10px;border-bottom:1px solid var(--ln);vertical-align:top}
tbody tr{cursor:pointer}tbody tr:hover{background:var(--hi)}tbody tr.sel{background:var(--hi);box-shadow:inset 3px 0 0 var(--s1)}
.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.tag{display:inline-flex;align-items:center;gap:5px;font-size:11.5px;color:var(--fg2);white-space:nowrap}.tag i{width:7px;height:7px;border-radius:50%}
.prog{display:inline-block;width:64px;height:5px;border-radius:99px;background:var(--ln);vertical-align:middle;margin-right:6px;overflow:hidden}.prog i{display:block;height:100%;background:var(--s1)}
.dim{color:var(--mu)}
.det{margin-top:16px}.det .hd h3{font-size:16px}
.dgrid{display:grid;grid-template-columns:1.5fr 1fr;gap:16px}
.mini{font-size:12px;color:var(--mu);margin:2px 0 6px}
.br{display:grid;grid-template-columns:70px 1fr 36px;gap:8px;align-items:center;font-size:12.5px;margin:3px 0}.br .b{height:10px;background:var(--s1);border-radius:0 4px 4px 0}.br .c{text-align:right;font-variant-numeric:tabular-nums;color:var(--fg2)}
.two{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.thumbs{display:grid;grid-template-columns:repeat(6,1fr);gap:6px}.thumbs img{width:100%;aspect-ratio:9/16;object-fit:cover;border-radius:8px;background:var(--ln)}
.empty{color:var(--mu);font-size:13px;padding:18px 0;text-align:center}
details.log{margin-top:16px}details.log summary{cursor:pointer;color:var(--fg2);font-size:13px;padding:8px 2px}
pre{margin:0;font:11.5px/1.55 ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-all;max-height:260px;overflow:auto;color:var(--fg2);background:var(--sf);border:1px solid var(--ln);border-radius:10px;padding:12px}
@media(max-width:1100px){.kpis{grid-template-columns:repeat(3,1fr)}.grid,.dgrid{grid-template-columns:1fr}}
</style></head><body>
<div class="top"><div class="in">
 <div class="brand">县城数据采集<small>抖音 · 全国 1,871 个县</small></div>
 <span class="pill"><span class="dot" id="dot"></span><span id="phase">—</span></span>
 <span class="pill" style="font-weight:500">当前：<b id="cur" style="margin-left:4px">—</b></span>
 <div class="meta">待抽帧 <b id="pend">0</b> · 更新 <b id="now">—</b></div>
</div></div>
<main>
 <section class="kpis" aria-label="总体指标">
  <div class="kpi"><div class="l">县城进度</div><div class="v"><span id="k_done">0</span><span class="s"> / <span id="k_tot">0</span></span></div>
   <div class="bar" id="k_bar" aria-hidden="true"></div></div>
  <div class="kpi"><div class="l">视频</div><div class="v" id="k_v">0</div><div class="s">已抽帧 <span id="k_f">0</span></div></div>
  <div class="kpi"><div class="l">关键帧</div><div class="v" id="k_fr">0</div><div class="s">图片总数</div></div>
  <div class="kpi"><div class="l">一级评论</div><div class="v" id="k_c">0</div><div class="s">带 IP 属地</div></div>
  <div class="kpi"><div class="l">创作者主页</div><div class="v" id="k_cr">0</div><div class="s">已采 / 总数</div></div>
  <div class="kpi"><div class="l">进行中 · 未完成</div><div class="v"><span id="k_act">0</span><span class="s"> · <span id="k_inc">0</span></span></div><div class="s">县城数</div></div>
 </section>

 <section class="grid">
  <div class="card"><div class="hd"><h3>全国县城</h3><span class="sub">点击县城看详情 · 滚轮缩放</span>
    <div class="legend" id="legend"></div></div>
   <div class="bd"><div class="mapwrap" id="mapwrap">
    <svg id="map" role="img" aria-label="全国县城采集状态地图"></svg>
    <div class="mapbtns"><button id="zin" aria-label="放大">+</button><button id="zout" aria-label="缩小">−</button><button id="zre" aria-label="复位" style="font-size:12px">⟲</button></div>
    <div class="tip" id="tip" hidden></div></div></div></div>

  <div class="card"><div class="hd"><h3>县城列表</h3><span class="sub" id="cnt"></span></div>
   <div class="bd"><div class="tools">
     <input type="search" id="q" placeholder="搜索县名或省份" aria-label="搜索县城">
     <select id="fs" aria-label="按状态筛选"><option value="">全部状态</option><option value="3">完成</option><option value="1">进行中</option><option value="2">未完成</option></select>
     <select id="fp" aria-label="按省份筛选"><option value="">全部省份</option></select></div>
    <div class="tbl"><table id="ct"><thead><tr>
     <th data-k="county">县城</th><th data-k="prov">省份</th><th data-k="st">状态</th><th class="n" data-k="videos">视频</th>
     <th data-k="framed">抽帧</th><th class="n" data-k="ncom">评论</th><th class="n" data-k="cre_ok">创作者</th><th data-k="last" class="n">更新</th></tr></thead>
     <tbody></tbody></table></div></div></div>
 </section>

 <section class="card det" aria-live="polite"><div class="hd"><h3 id="dt">县城详情</h3><span class="sub" id="dmeta"></span></div>
  <div class="bd" id="dbody"><div class="empty">在地图或列表中选择一个县城</div></div></section>

 <details class="log"><summary>运行日志</summary><pre id="log"></pre></details>
</main>
<script>
const $=id=>document.getElementById(id);
const ST=["未开始","进行中","未完成","完成"],COL=["var(--s0)","var(--s2)","var(--s3)","var(--s1)"];
let META=[],BASE=null,D=null,sel=null,sk="last",sd=-1,VB=null;
const el=(t,a={},txt)=>{const e=document.createElement(t);for(const k in a)e.setAttribute(k,a[k]);if(txt!=null)e.textContent=txt;return e};
const svgEl=(t,a={})=>{const e=document.createElementNS("http://www.w3.org/2000/svg",t);for(const k in a)e.setAttribute(k,a[k]);return e};

async function init(){
 const m=await (await fetch("/meta")).json();META=m.counties;BASE=m.base;
 const s=$("map");VB=[0,0,BASE.w,BASE.h];s.setAttribute("viewBox",VB.join(" "));
 const g=svgEl("g");BASE.prov.forEach(p=>{const e=svgEl("path",{class:"pv",d:p.d});const t=svgEl("title");t.textContent=p.name;e.appendChild(t);g.appendChild(e)});
 g.appendChild(svgEl("path",{class:"jd",d:BASE.jd}));s.appendChild(g);
 const [ix,iy,iw,ih]=BASE.inset_box,ig=svgEl("g");ig.appendChild(svgEl("rect",{class:"ib",x:ix,y:iy,width:iw,height:ih,rx:6}));
 const cp=svgEl("clipPath",{id:"ic"});cp.appendChild(svgEl("rect",{x:ix,y:iy,width:iw,height:ih}));ig.appendChild(cp);
 const ic=svgEl("g",{"clip-path":"url(#ic)"});BASE.inset.forEach(d=>ic.appendChild(svgEl("path",{class:"pv",d})));ic.appendChild(svgEl("path",{class:"jd",d:BASE.jd_in}));ig.appendChild(ic);
 const lb=svgEl("text",{x:ix+iw-8,y:iy+ih-8,"text-anchor":"end","font-size":11,fill:"var(--mu)"});lb.textContent="南海诸岛";ig.appendChild(lb);s.appendChild(ig);
 const pg=svgEl("g",{id:"pts"});s.appendChild(pg);
 META.forEach(c=>{if(c.x==null)return;const e=svgEl("circle",{cx:c.x,cy:c.y,r:1.6,fill:COL[0]});e.dataset.i=c.i;pg.appendChild(e)});
 const ring=svgEl("circle",{id:"ring",r:6,fill:"none",stroke:"var(--fg)","stroke-width":1.6,"vector-effect":"non-scaling-stroke",visibility:"hidden"});s.appendChild(ring);
 const provs=[...new Set(META.map(c=>c.prov))];provs.forEach(p=>$("fp").appendChild(el("option",{value:p},p)));
 bindMap();tick();setInterval(tick,3500);
}
function renderLegend(){const L=$("legend");L.textContent="";[3,1,2,0].forEach(i=>{const s=el("span");const d=el("i");d.style.background=COL[i];s.appendChild(d);s.appendChild(document.createTextNode(`${ST[i]} ${D.st_count[i]}`));L.appendChild(s)})}
function renderPoints(){const pts=$("pts").children;for(const e of pts){const i=+e.dataset.i,[st,v]=D.pts[i];
 e.setAttribute("fill",COL[st]);e.setAttribute("r",st?Math.min(7,2.4+Math.sqrt(v)*0.55):1.5);if(st)e.parentNode.appendChild(e)}}
function nearest(px,py){let b=null,bd=1e9;for(const c of META){if(c.x==null)continue;const d=(c.x-px)**2+(c.y-py)**2;if(d<bd){bd=d;b=c}}
 const tol=(14*VB[2]/$("map").clientWidth)**2;return bd<=tol?b:null}
function svgPoint(ev){const s=$("map"),r=s.getBoundingClientRect();return [VB[0]+(ev.clientX-r.left)/r.width*VB[2],VB[1]+(ev.clientY-r.top)/r.height*VB[3]]}
function showTip(c,ev){const t=$("tip"),[st,v]=D?D.pts[c.i]:[0,0];t.textContent="";t.appendChild(el("b",{},c.name));
 t.appendChild(el("div",{class:"k"},`${c.prov}${c.city&&c.city!==c.prov?" · "+c.city:""} · ${c.type}`));
 t.appendChild(el("div",{},`${ST[st]}${v?` · 视频 ${v}`:""}`));const r=$("mapwrap").getBoundingClientRect();
 t.style.left=(ev.clientX-r.left)+"px";t.style.top=(ev.clientY-r.top)+"px";t.hidden=false}
function setVB(v){VB=v;$("map").setAttribute("viewBox",v.join(" "))}
function zoom(f,cx,cy){const w=Math.min(BASE.w,Math.max(120,VB[2]*f)),h=w*BASE.h/BASE.w;cx??=VB[0]+VB[2]/2;cy??=VB[1]+VB[3]/2;
 setVB([cx-(cx-VB[0])*w/VB[2],cy-(cy-VB[1])*h/VB[3],w,h])}
function bindMap(){const s=$("map");let drag=null,moved=false;
 s.addEventListener("pointermove",ev=>{if(drag){const r=s.getBoundingClientRect(),dx=(ev.clientX-drag[0])/r.width*VB[2],dy=(ev.clientY-drag[1])/r.height*VB[3];
   if(Math.abs(dx)+Math.abs(dy)>0.5)moved=true;setVB([drag[2]-dx,drag[3]-dy,VB[2],VB[3]]);$("tip").hidden=true;return}
  const [x,y]=svgPoint(ev),c=nearest(x,y);if(c)showTip(c,ev);else $("tip").hidden=true});
 s.addEventListener("pointerleave",()=>{$("tip").hidden=true;drag=null;s.classList.remove("drag")});
 s.addEventListener("pointerdown",ev=>{drag=[ev.clientX,ev.clientY,VB[0],VB[1]];moved=false;s.classList.add("drag")});
 s.addEventListener("pointerup",ev=>{s.classList.remove("drag");drag=null;if(moved)return;const [x,y]=svgPoint(ev),c=nearest(x,y);if(c)select(c.name)});
 s.addEventListener("wheel",ev=>{ev.preventDefault();const [x,y]=svgPoint(ev);zoom(ev.deltaY>0?1.2:1/1.2,x,y)},{passive:false});
 $("zin").onclick=()=>zoom(1/1.4);$("zout").onclick=()=>zoom(1.4);$("zre").onclick=()=>setVB([0,0,BASE.w,BASE.h]);}
function renderTable(){if(!D)return;const q=$("q").value.trim(),f=$("fs").value,fp=$("fp").value;
 let r=D.rows.filter(x=>(!q||x.county.includes(q)||x.prov.includes(q))&&(!f||x.st==+f)&&(!fp||x.prov===fp));
 r.sort((a,b)=>{let x=a[sk],y=b[sk];return (x>y?1:x<y?-1:0)*sd});
 $("cnt").textContent=`已有数据 ${D.rows.length} 个 · 显示 ${Math.min(r.length,300)} 个`;
 const tb=$("ct").tBodies[0];tb.textContent="";
 r.slice(0,300).forEach(x=>{const tr=el("tr",{tabindex:0});if(x.county===sel)tr.className="sel";tr.dataset.c=x.county;
  tr.appendChild(el("td",{},x.county));tr.appendChild(el("td",{class:"dim"},x.prov.replace(/(省|自治区|壮族|回族|维吾尔)/g,"")));
  const st=el("td"),tg=el("span",{class:"tag"}),dt=el("i");dt.style.background=COL[x.st];tg.appendChild(dt);tg.appendChild(document.createTextNode(ST[x.st]));st.appendChild(tg);tr.appendChild(st);
  tr.appendChild(el("td",{class:"n"},x.videos));
  const pf=el("td"),pg=el("span",{class:"prog"}),pi=el("i");pi.style.width=(x.videos?100*x.framed/x.videos:0)+"%";pg.appendChild(pi);pf.appendChild(pg);pf.appendChild(document.createTextNode(`${x.framed}/${x.videos}`));tr.appendChild(pf);
  tr.appendChild(el("td",{class:"n"},x.ncom||"—"));tr.appendChild(el("td",{class:"n"},`${x.cre_ok}/${x.cre_tot}`));tr.appendChild(el("td",{class:"n dim"},x.last));
  tb.appendChild(tr)});}
function bars(arr,unit){const box=el("div");const m=Math.max(1,...arr.map(x=>x[1]));
 if(!arr.length){box.appendChild(el("div",{class:"dim"},"暂无"));return box}
 arr.forEach(([k,c])=>{const r=el("div",{class:"br",title:`${k}：${c} ${unit}`});r.appendChild(el("span",{},k));const b=el("div",{class:"b"});b.style.width=(100*c/m)+"%";r.appendChild(b);r.appendChild(el("span",{class:"c"},c));box.appendChild(r)});return box}
async function select(name){sel=name;renderTable();const c=META.find(x=>x.name===name);const ring=$("ring");
 if(c&&c.x!=null){ring.setAttribute("cx",c.x);ring.setAttribute("cy",c.y);ring.setAttribute("visibility","visible")}else ring.setAttribute("visibility","hidden");
 const d=await (await fetch("/detail?county="+encodeURIComponent(name))).json();
 $("dt").textContent=d.county;$("dmeta").textContent=d.meta&&d.meta.prov?`${d.meta.prov} · ${d.meta.city||""} · ${d.meta.type}${d.meta.dbig?" · 距最近大城市 "+Math.round(d.meta.dbig)+" km":""}`:"";
 const body=$("dbody");body.textContent="";
 if(!d.videos.length){body.appendChild(el("div",{class:"empty"},"这个县城还没有采集数据"));return}
 const g=el("div",{class:"dgrid"}),L=el("div"),R=el("div");
 L.appendChild(el("div",{class:"mini"},`视频（按点赞排序，前 ${d.videos.length} 条）`));
 const t=el("table"),th=el("thead"),hr=el("tr");["标题","发布","创作者主页 IP","自填省市","点赞","评论","帧"].forEach((h,i)=>hr.appendChild(el("th",i>3?{class:"n"}:{},h)));th.appendChild(hr);t.appendChild(th);
 const tb=el("tbody");const cv=(v,x)=>v.cgot?(x||"未填"):"待采";
 d.videos.forEach(v=>{const tr=el("tr");[v.title,v.time,cv(v,v.cip),cv(v,v.cself)].forEach(x=>tr.appendChild(el("td",{},x)));
  [v.likes.toLocaleString(),v.ncom||"—",v.framed||"—"].forEach(x=>tr.appendChild(el("td",{class:"n"},x)));tb.appendChild(tr)});
 t.appendChild(tb);const w=el("div",{class:"tbl"});w.style.maxHeight="420px";w.appendChild(t);L.appendChild(w);
 R.appendChild(el("div",{class:"mini"},`一级评论 ${d.com_n} 条${d.com_n?` · 同省 ${Math.round(100*d.com_same/d.com_n)}%`:""}`));R.appendChild(bars(d.com_ip,"条"));
 const two=el("div",{class:"two"});const a=el("div"),b=el("div");a.appendChild(el("div",{class:"mini"},`创作者主页 IP（${d.cre_ok}/${d.cre_tot}）`));a.appendChild(bars(d.cre_ip,"位"));
 b.appendChild(el("div",{class:"mini"},"创作者自填省市"));b.appendChild(bars(d.cre_self,"位"));two.appendChild(a);two.appendChild(b);two.style.marginTop="14px";R.appendChild(two);
 R.appendChild(el("div",{class:"mini",style:"margin-top:14px"},"最新关键帧"));const th2=el("div",{class:"thumbs"});
 d.thumbs.forEach(n=>{const im=el("img",{loading:"lazy",src:"/frame/"+encodeURIComponent(n),alt:""});th2.appendChild(im)});R.appendChild(th2);
 g.appendChild(L);g.appendChild(R);body.appendChild(g);}
async function tick(){try{D=await (await fetch("/status")).json();
 $("phase").textContent=D.phase;$("dot").className="dot "+(D.phase==="空闲"||D.phase==="未启动"?"idle":"live");$("cur").textContent=D.current||"—";
 $("pend").textContent=D.pending;$("now").textContent=D.now;const sc=D.st_count;
 $("k_done").textContent=sc[3];$("k_tot").textContent=D.n_total;$("k_v").textContent=D.videos.toLocaleString();$("k_f").textContent=D.framed.toLocaleString();
 $("k_fr").textContent=D.frames.toLocaleString();$("k_c").textContent=D.ncom.toLocaleString();$("k_cr").textContent=`${D.cre_ok}/${D.cre_tot}`;$("k_act").textContent=sc[1];$("k_inc").textContent=sc[2];
 const kb=$("k_bar");kb.textContent="";[3,1,2].forEach(i=>{const s=el("i");s.style.width=(100*sc[i]/D.n_total)+"%";s.style.background=COL[i];kb.appendChild(s)});
 renderLegend();renderPoints();renderTable();$("log").textContent=D.log.join("\n");
 if(!sel&&D.rows.length){select(D.rows.slice().sort((a,b)=>a.last<b.last?1:-1)[0].county)}
}catch(e){$("phase").textContent="监控断开";$("dot").className="dot"}}
$("ct").tHead.addEventListener("click",e=>{const k=e.target.dataset.k;if(!k)return;sd=(sk===k)?-sd:-1;sk=k;renderTable()});
$("ct").tBodies[0].addEventListener("click",e=>{const tr=e.target.closest("tr");if(tr)select(tr.dataset.c)});
$("ct").tBodies[0].addEventListener("keydown",e=>{if(e.key==="Enter"){const tr=e.target.closest("tr");if(tr)select(tr.dataset.c)}});
$("q").addEventListener("input",renderTable);$("fs").addEventListener("change",renderTable);$("fp").addEventListener("change",renderTable);
init();
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        js = lambda o: self.send(200, json.dumps(o, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        if u.path == "/":
            return self.send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        if u.path == "/meta":
            return js({"counties": META, "base": BASE})
        if u.path == "/status":
            return js(overview())
        if u.path == "/detail":
            return js(detail(parse_qs(u.query).get("county", [""])[0]))
        if u.path.startswith("/frame/"):
            parts = unquote(u.path[7:]).split("/")  # [<省>/]<县城文件夹>/<文件名>，逐段校验，防止路径穿越
            if len(parts) not in (2, 3) or any(x in ("", ".", "..") or "\\" in x for x in parts):
                return self.send(404, b"not found", "text/plain")
            f = ROOT.joinpath(*parts[:-1]) / "dy" / "frames" / Path(parts[-1]).name
            if f.suffix == ".jpg" and f.exists():
                return self.send(200, f.read_bytes(), "image/jpeg")
        self.send(404, b"not found", "text/plain")


if __name__ == "__main__":
    print(f"监控页：http://127.0.0.1:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()

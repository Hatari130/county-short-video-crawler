"""清洗已采集的存量县城目录：仅保留带本县微观 POI 的视频、关键帧、创作者与评论。

- 只处理 data/<省份>-<县名> 正式目录（不碰 _nostalgia / _pilot_micro_poi 等下划线目录）
- 使用 poi_util.extract_poi（含最新修正的行政区间隔号正则）做统一判定
- 同步把保留下来的 search_contents 补齐完整 POI 字段与 is_local_micro_poi=True
- 删除所有非本县微观 POI 视频的关键帧 .jpg，过滤重写 raw_aweme / search_contents / detail_comments / raw_comment / creators / download_log / frames_log
- 导出清洗前后完整统计表 data/_prune_non_micro_poi_summary.csv 备查
"""
import csv, hashlib, json, os, sys, time
from pathlib import Path

BASE = Path(r"D:\2026\2026 MOVEFAST\毕业论文\县城\抖音采集")
DATA = BASE / "data"
sys.path.insert(0, str(BASE / "tools"))
from poi_util import extract_poi, parse_county_dir

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

def h_uid(uid):
    if not uid:
        return ""
    return hashlib.sha256(str(uid).strip().encode("utf-8")).hexdigest()[:16]

def atomic_write_lines(path, lines):
    tmp = path.with_suffix(path.suffix + ".prunetmp")
    with tmp.open("w", encoding="utf-8") as f:
        for l in lines:
            f.write(l if l.endswith("\n") else l + "\n")
    tmp.replace(path)

county_dirs = []
for p in sorted(DATA.iterdir()):
    if not p.is_dir() or p.name.startswith("_"):
        continue
    if "-" in p.name:  # 旧一级布局 data/<省>-<县>
        county_dirs.append(p)
    else:  # 二级布局 data/<省>/<县>
        county_dirs.extend([c for c in sorted(p.iterdir()) if c.is_dir() and not c.name.startswith("_")])
print(f"准备清洗存量县城目录：{len(county_dirs)} 个", flush=True)

summary_rows = []
tot = {
    "v_before": 0, "v_after": 0,
    "f_before": 0, "f_after": 0, "f_bytes_freed": 0,
    "c_before": 0, "c_after": 0,
    "cr_before": 0, "cr_after": 0,
}

t0 = time.time()
for idx, d in enumerate(county_dirs, 1):
    _, cname, adcode = parse_county_dir(d)
    jl = d / "douyin" / "jsonl"
    dy = d / "dy"
    raw_aweme = dy / "raw" / "raw_aweme.jsonl"
    raw_cmt = dy / "raw" / "raw_comment.jsonl"
    fdir = dy / "frames"

    # 1. Scan raw_aweme.jsonl to determine exact keep_aids & keep_creators & POI metadata
    poi_by_aid = {}
    keep_raw_lines = []
    keep_aids = set()
    keep_creators = set()
    seen_raw = set()
    v_before = 0

    if raw_aweme.exists():
        for line in raw_aweme.open("r", encoding="utf-8", errors="ignore"):
            if not line.strip():
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            aid = str(o.get("aweme_id") or "")
            if not aid or aid in seen_raw:
                continue
            seen_raw.add(aid)
            v_before += 1
            p = extract_poi(o, expected_adcode=adcode, county_name=cname)
            if p["is_local_micro_poi"]:
                keep_aids.add(aid)
                poi_by_aid[aid] = p
                keep_raw_lines.append(line)
                au = o.get("author") or {}
                if au.get("uid"):
                    keep_creators.add(h_uid(au["uid"]))
        atomic_write_lines(raw_aweme, keep_raw_lines)

    # 2. Filter & enrich search_contents_*.jsonl (also recover keep_creators if any creator_hash present)
    sc_files = sorted(jl.glob("search_contents_*.jsonl")) if jl.exists() else []
    sc_before = sc_after = 0
    for scf in sc_files:
        kept = []
        seen_sc = set()
        for line in scf.open("r", encoding="utf-8", errors="ignore"):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            aid = str(r.get("aweme_id") or "")
            if not aid or aid in seen_sc:
                continue
            seen_sc.add(aid)
            sc_before += 1
            if aid in keep_aids:
                p = poi_by_aid[aid]
                r.update({
                    "poi_name": p["poi_name"],
                    "poi_id": p["poi_id"],
                    "poi_type_code": p["poi_type_code"],
                    "poi_lng": p["poi_lng"],
                    "poi_lat": p["poi_lat"],
                    "poi_adcode": p["poi_adcode"],
                    "poi_district": p["poi_district"],
                    "poi_user_count": p["poi_user_count"],
                    "poi_item_count": p["poi_item_count"],
                    "poi_level": p["poi_level"],
                    "is_local_micro_poi": True,
                })
                if r.get("creator_hash"):
                    keep_creators.add(r["creator_hash"])
                kept.append(json.dumps(r, ensure_ascii=False))
                sc_after += 1
        atomic_write_lines(scf, kept)

    # Filter detail_contents_*.jsonl if present
    for dcf in (sorted(jl.glob("detail_contents_*.jsonl")) if jl.exists() else []):
        kept = []
        for line in dcf.open("r", encoding="utf-8", errors="ignore"):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if str(r.get("aweme_id") or "") in keep_aids:
                kept.append(line)
        atomic_write_lines(dcf, kept)

    # 3. Prune frames/*.jpg
    f_before = f_after = f_freed = 0
    if fdir.exists():
        for jpg in list(fdir.glob("*.jpg")):
            f_before += 1
            vid = jpg.name.rsplit("_", 1)[0]
            if vid in keep_aids:
                f_after += 1
            else:
                try:
                    f_freed += jpg.stat().st_size
                    jpg.unlink()
                except Exception:
                    pass

    # Prune download_log.jsonl & frames_log.jsonl
    for lf_name in ("download_log.jsonl", "frames_log.jsonl"):
        lf = dy / lf_name
        if lf.exists():
            kept = []
            for line in lf.open("r", encoding="utf-8", errors="ignore"):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if str(r.get("aweme_id") or "") in keep_aids:
                    kept.append(line)
            atomic_write_lines(lf, kept)

    # 4. Prune creators.jsonl
    cr_before = cr_after = 0
    crf = jl / "creators.jsonl"
    if crf.exists():
        kept = []
        for line in crf.open("r", encoding="utf-8", errors="ignore"):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            cr_before += 1
            if r.get("creator_hash") in keep_creators:
                kept.append(line)
                cr_after += 1
        atomic_write_lines(crf, kept)

    # 5. Prune detail_comments_*.jsonl & raw_comment.jsonl
    c_before = c_after = 0
    for cf in (sorted(jl.glob("detail_comments_*.jsonl")) if jl.exists() else []):
        kept = []
        for line in cf.open("r", encoding="utf-8", errors="ignore"):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            c_before += 1
            if str(r.get("aweme_id") or "") in keep_aids:
                kept.append(line)
                c_after += 1
        atomic_write_lines(cf, kept)

    if raw_cmt.exists():
        kept = []
        for line in raw_cmt.open("r", encoding="utf-8", errors="ignore"):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if str(r.get("aweme_id") or "") in keep_aids:
                kept.append(line)
        atomic_write_lines(raw_cmt, kept)

    vb = max(v_before, sc_before)
    va = len(keep_aids)
    tot["v_before"] += vb; tot["v_after"] += va
    tot["f_before"] += f_before; tot["f_after"] += f_after; tot["f_bytes_freed"] += f_freed
    tot["c_before"] += c_before; tot["c_after"] += c_after
    tot["cr_before"] += cr_before; tot["cr_after"] += cr_after

    summary_rows.append([d.name, vb, va, f_before, f_after, round(f_freed / 1024 / 1024, 2), cr_before, cr_after, c_before, c_after])
    if idx % 100 == 0 or idx == len(county_dirs):
        print(f"  [{idx}/{len(county_dirs)}] 已清洗 | 累计释放帧空间 {tot['f_bytes_freed']/1024/1024/1024:.2f} GB ({time.time()-t0:.1f}s)", flush=True)

sum_csv = DATA / "_prune_non_micro_poi_summary.csv"
with sum_csv.open("w", encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(["县城", "清洗前视频", "保留微观POI视频", "清洗前帧数", "保留帧数", "释放MB", "清洗前创作者", "保留创作者", "清洗前评论", "保留评论"])
    w.writerows(summary_rows)

print("\n=== 500 县存量清洗完成 ===")
print(f"  视频:   {tot['v_before']:,} -> {tot['v_after']:,} (保留 {tot['v_after']/max(tot['v_before'],1)*100:.1f}%)")
print(f"  关键帧: {tot['f_before']:,} -> {tot['f_after']:,} (删除 {tot['f_before']-tot['f_after']:,} 张, 释放 {tot['f_bytes_freed']/1024/1024/1024:.2f} GB)")
print(f"  创作者: {tot['cr_before']:,} -> {tot['cr_after']:,}")
print(f"  评论:   {tot['c_before']:,} -> {tot['c_after']:,}")
print(f"  汇总表: {sum_csv}")

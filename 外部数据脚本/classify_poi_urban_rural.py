"""将抖音与快手微观 POI 统一对齐到 WGS-84，并与 GUB 2020 / 2025 县城建成区矢量叠加，
输出每条微观 POI 视频的空间圈层分类：
  - old_core            : 落在 GUB 2020 建成区内（老城/存量建成核心）
  - new_expansion_20_25 : 落在 GUB 2025 内但不在 GUB 2020 内（2020-2025 新增扩张区）
  - outside_builtup     : 落在 GUB 2025 建成区外（外围乡镇/景区/乡村）

坐标系核验结论（已与 OSM WGS-84 地面真值及双平台同名 POI 交叉证实）：
  - 抖音微观 POI (anchor_info.extra) : 原始即为 WGS-84，直接使用，绝不再做 GCJ-02 纠偏！
  - 快手微观 POI (simple/info)       : 原始为 GCJ-02（火星坐标），需做 gcj02_to_wgs84 转换。

前置依赖：pip install geopandas shapely pandas
用法：python classify_poi_urban_rural.py
"""
import json, math
from pathlib import Path


def gcj02_to_wgs84(lng, lat):
    """仅用于 GCJ-02 坐标（如快手 POI、DataV 底图）转 WGS-84；严禁对抖音 POI 调用。"""
    if not (72.004 <= lng <= 137.8347 and 0.8293 <= lat <= 55.8271):
        return lng, lat
    a, ee = 6378245.0, 0.00669342162296594323

    def _tlat(x, y):
        r = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
        r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
        r += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
        r += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
        return r

    def _tlng(x, y):
        r = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
        r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
        r += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
        r += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
        return r

    dlat, dlng = _tlat(lng - 105.0, lat - 35.0), _tlng(lng - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = 1 - ee * math.sin(radlat) ** 2
    sm = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((a * (1 - ee)) / (magic * sm) * math.pi)
    dlng = (dlng * 180.0) / (a / sm * math.cos(radlat) * math.pi)
    return lng - dlng, lat - dlat


def iter_douyin_county_dirs(dy_data):
    """兼容二级目录 data/<省>/<县> 与旧一级目录 data/<省>-<县>。"""
    if not dy_data.exists():
        return
    for p in sorted(dy_data.iterdir()):
        if not p.is_dir() or p.name.startswith("_"):
            continue
        if "-" in p.name and (p / "douyin" / "jsonl").exists():
            yield p.name, p
        else:
            for c in sorted(p.iterdir()):
                if c.is_dir() and not c.name.startswith("_") and (c / "douyin" / "jsonl").exists():
                    yield f"{p.name}-{c.name}", c


def load_douyin_pois(dy_data):
    rows = []
    seen = set()
    for county_key, d in iter_douyin_county_dirs(dy_data):
        for fp in sorted((d / "douyin" / "jsonl").glob("search_contents_*.jsonl")):
            for line in open(fp, encoding="utf-8", errors="ignore"):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if "is_local_micro_poi" in r and not r.get("is_local_micro_poi"):
                    continue
                aid = str(r.get("aweme_id") or "")
                if not aid or aid in seen:
                    continue
                if r.get("poi_lng") and r.get("poi_lat"):
                    seen.add(aid)
                    # 抖音原始即为 WGS-84，直接读取，不做 GCJ-02 转换！
                    rows.append({
                        "platform": "douyin",
                        "county_key": county_key,
                        "video_id": aid,
                        "poi_name": r.get("poi_name", ""),
                        "poi_type_code": str(r.get("poi_type_code") or ""),
                        "wgs_lng": float(r["poi_lng"]),
                        "wgs_lat": float(r["poi_lat"]),
                    })
    return rows


def load_kuaishou_pois(ks_data):
    rows = []
    seen = set()
    if not ks_data.exists():
        return rows
    for d in sorted(ks_data.iterdir()):
        if not d.is_dir() or d.name.startswith("_"):
            continue
        sc = d / "ks" / "search_contents.jsonl"
        if not sc.exists():
            continue
        county_key = d.name
        for line in open(sc, encoding="utf-8", errors="ignore"):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if "is_local_micro_poi" in r and not r.get("is_local_micro_poi"):
                continue
            pid = str(r.get("photo_id") or "")
            if not pid or pid in seen:
                continue
            if r.get("poi_lng") and r.get("poi_lat"):
                seen.add(pid)
                # 快手原始为 GCJ-02，需转为 WGS-84！
                wlng, wlat = gcj02_to_wgs84(float(r["poi_lng"]), float(r["poi_lat"]))
                rows.append({
                    "platform": "kuaishou",
                    "county_key": county_key,
                    "video_id": pid,
                    "poi_name": r.get("poi_name", ""),
                    "poi_type_code": "",
                    "wgs_lng": round(wlng, 6),
                    "wgs_lat": round(wlat, 6),
                })
    return rows


def main():
    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import Point

    here = Path(__file__).resolve().parent
    gub25_path = here / "china_builtup_gub_2025.gpkg"
    gub20_path = here / "china_builtup_gub_2020.gpkg"
    if not gub25_path.exists():
        raw = here / "raw"
        vecs = list(raw.glob("*.gpkg")) + list(raw.glob("*.shp")) + list(raw.glob("*.geojson")) if raw.exists() else []
        if not vecs:
            print(f"未找到建成区矢量文件（{gub25_path} 或 raw/）")
            return
        gub25_path = vecs[0]

    print(f"读取 GUB 2025 建成区: {gub25_path.name}")
    gub25 = gpd.read_file(gub25_path).to_crs("EPSG:4326")[["geometry"]]
    gub20 = gpd.read_file(gub20_path).to_crs("EPSG:4326")[["geometry"]] if gub20_path.exists() else None

    data_root = here.parent.parent
    dy_rows = load_douyin_pois(data_root / "data")
    ks_rows = load_kuaishou_pois(data_root / "data_ks")
    rows = dy_rows + ks_rows
    if not rows:
        print("未读取到任何微观 POI 记录")
        return
    print(f"读取微观 POI: 抖音 {len(dy_rows):,} 条 (WGS-84 直读) + 快手 {len(ks_rows):,} 条 (GCJ-02→WGS-84)")

    pts = gpd.GeoDataFrame(
        rows,
        geometry=[Point(x["wgs_lng"], x["wgs_lat"]) for x in rows],
        crs="EPSG:4326",
    )
    j25 = gpd.sjoin(pts, gub25, how="left", predicate="within")
    in25_ids = set(j25.loc[j25["index_right"].notna(), "video_id"])
    pts["in_builtup_2025"] = pts["video_id"].isin(in25_ids).astype(int)

    if gub20 is not None:
        j20 = gpd.sjoin(pts, gub20, how="left", predicate="within")
        in20_ids = set(j20.loc[j20["index_right"].notna(), "video_id"])
        pts["in_builtup_2020"] = pts["video_id"].isin(in20_ids).astype(int)
        pts["builtup_zone"] = "outside_builtup"
        pts.loc[pts["in_builtup_2025"] == 1, "builtup_zone"] = "new_expansion_20_25"
        pts.loc[pts["in_builtup_2020"] == 1, "builtup_zone"] = "old_core"
    else:
        pts["in_builtup_2020"] = -1
        pts["builtup_zone"] = pts["in_builtup_2025"].map({1: "in_builtup", 0: "outside_builtup"})

    out_cols = ["platform", "county_key", "video_id", "poi_name", "poi_type_code",
                "wgs_lng", "wgs_lat", "in_builtup_2020", "in_builtup_2025", "builtup_zone"]
    out = pd.DataFrame(pts[out_cols])
    out_csv = here / "poi_builtup_classification.csv"
    out.to_csv(out_csv, index=False, encoding="utf-8-sig")

    # 按县×平台输出汇总表
    summary = out.groupby(["platform", "county_key"], as_index=False).agg(
        total_pois=("video_id", "count"),
        in_2020=("in_builtup_2020", lambda s: int((s == 1).sum())),
        in_2025=("in_builtup_2025", "sum"),
        new_exp=("builtup_zone", lambda s: int((s == "new_expansion_20_25").sum())),
    )
    summary["in_2025_pct"] = (summary["in_2025"] / summary["total_pois"] * 100).round(1)
    summary["old_core_pct"] = (summary["in_2020"] / summary["total_pois"] * 100).round(1)
    sum_csv = here / "county_poi_builtup_summary.csv"
    summary.to_csv(sum_csv, index=False, encoding="utf-8-sig")

    for pf, g in out.groupby("platform"):
        print(f"  [{pf}] 总计 {len(g):,} 条 | GUB2025 建成区内: {g['in_builtup_2025'].mean()*100:.1f}% | 老城核: {(g['builtup_zone']=='old_core').mean()*100:.1f}% | 20-25新扩区: {(g['builtup_zone']=='new_expansion_20_25').mean()*100:.1f}%")
    print(f"已输出: {out_csv.name} 与 {sum_csv.name}")


if __name__ == "__main__":
    main()

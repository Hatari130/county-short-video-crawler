"""把抖音微观 POI 坐标（GCJ-02）转为 WGS-84，与 raw/ 下的建成区矢量（如 GCTB 2022）叠加，
输出每条微观 POI 视频是否落在县城建成区内（in_builtup）以及各县建成区 POI 占比汇总。

前置依赖：pip install geopandas shapely
用法：将下载好的建成区 .shp/.gpkg/.geojson 放入同目录 raw/ 下，直接运行：
  python classify_poi_urban_rural.py
"""
import json, math
from pathlib import Path


def gcj02_to_wgs84(lng, lat):
    if not (72.004 <= lng <= 137.8347 and 0.8293 <= lat <= 55.8271):
        return lng, lat
    a, ee = 6378245.0, 0.00669342162296594323
    def _tlat(x, y):
        r = -100.0 + 2.0*x + 3.0*y + 0.2*y*y + 0.1*x*y + 0.2*math.sqrt(abs(x))
        r += (20.0*math.sin(6.0*x*math.pi) + 20.0*math.sin(2.0*x*math.pi))*2.0/3.0
        r += (20.0*math.sin(y*math.pi) + 40.0*math.sin(y/3.0*math.pi))*2.0/3.0
        r += (160.0*math.sin(y/12.0*math.pi) + 320*math.sin(y*math.pi/30.0))*2.0/3.0
        return r
    def _tlng(x, y):
        r = 300.0 + x + 2.0*y + 0.1*x*x + 0.1*x*y + 0.1*math.sqrt(abs(x))
        r += (20.0*math.sin(6.0*x*math.pi) + 20.0*math.sin(2.0*x*math.pi))*2.0/3.0
        r += (20.0*math.sin(x*math.pi) + 40.0*math.sin(x/3.0*math.pi))*2.0/3.0
        r += (150.0*math.sin(x/12.0*math.pi) + 300.0*math.sin(x/30.0*math.pi))*2.0/3.0
        return r
    dlat, dlng = _tlat(lng - 105.0, lat - 35.0), _tlng(lng - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = 1 - ee * math.sin(radlat) ** 2
    sm = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((a * (1 - ee)) / (magic * sm) * math.pi)
    dlng = (dlng * 180.0) / (a / sm * math.cos(radlat) * math.pi)
    return lng - dlng, lat - dlat


def main():
    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import Point

    here = Path(__file__).resolve().parent
    default_gpkg = here / "china_builtup_gub_2025.gpkg"
    if default_gpkg.exists():
        vecs = [default_gpkg]
    else:
        raw = here / "raw"
        raw.mkdir(exist_ok=True)
        vecs = list(raw.glob("*.shp")) + list(raw.glob("*.gpkg")) + list(raw.glob("*.geojson"))
    if not vecs:
        print(f"未找到建成区矢量文件（{default_gpkg} 或 raw/）")
        return

    print("读取建成区边界:", [v.name for v in vecs])
    gdfs = [gpd.read_file(v).to_crs("EPSG:4326")[["geometry"]] for v in vecs]
    builtup = pd.concat(gdfs, ignore_index=True)
    builtup = gpd.GeoDataFrame(builtup, geometry="geometry", crs="EPSG:4326")

    dy_data = here.parent.parent / "data"
    rows = []
    for d in sorted(dy_data.iterdir()):
        if not d.is_dir() or d.name.startswith("_") or "-" not in d.name:
            continue
        for fp in (d / "douyin" / "jsonl").glob("search_contents_*.jsonl"):
            for line in open(fp, encoding="utf-8", errors="ignore"):
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if r.get("poi_lng") and r.get("poi_lat"):
                    wlng, wlat = gcj02_to_wgs84(float(r["poi_lng"]), float(r["poi_lat"]))
                    rows.append({
                        "county_dir": d.name,
                        "aweme_id": r.get("aweme_id"),
                        "poi_name": r.get("poi_name"),
                        "poi_type_code": r.get("poi_type_code"),
                        "wgs_lng": wlng,
                        "wgs_lat": wlat,
                    })
    pts = gpd.GeoDataFrame(
        rows,
        geometry=[Point(x["wgs_lng"], x["wgs_lat"]) for x in rows],
        crs="EPSG:4326",
    )
    joined = gpd.sjoin(pts, builtup, how="left", predicate="within")
    joined["in_builtup"] = joined["index_right"].notna().astype(int)
    out = joined.drop_duplicates(subset=["aweme_id"])[["county_dir", "aweme_id", "poi_name", "poi_type_code", "wgs_lng", "wgs_lat", "in_builtup"]]
    out.to_csv(here / "poi_builtup_classification.csv", index=False, encoding="utf-8-sig")
    print(f"已输出 {len(out)} 条微观 POI 建成区分类，建成区内占比: {out['in_builtup'].mean()*100:.1f}%")


if __name__ == "__main__":
    main()

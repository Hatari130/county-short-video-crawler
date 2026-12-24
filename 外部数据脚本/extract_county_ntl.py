"""基于 04_标准行政区划底图/study_counties_1871_wgs84.gpkg 对 raw/ 下的年度夜间灯光 GeoTIFF 做极速分区统计，
一键生成全国 1,865 个研究县城的夜间灯光均值、总值、峰值与跨期变化率 CSV（并同步合入 county_master_1871.csv）。

用法：python extract_county_ntl.py
"""
import re
from pathlib import Path
import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from rasterio.features import rasterize
from rasterio.windows import from_bounds


def main():
    here = Path(__file__).resolve().parent
    raw = here / "raw"
    tifs = sorted(raw.glob("*.tif"))
    if not tifs:
        print(f"未在 {raw} 找到 .tif 文件")
        return

    geo_path = here.parent / "04_标准行政区划底图" / "study_counties_1871_wgs84.gpkg"
    counties = gpd.read_file(geo_path)[["county_adcode", "prov", "county_name", "geometry"]].reset_index(drop=True)
    counties["zone_id"] = np.arange(1, len(counties) + 1, dtype=np.int32)
    minx, miny, maxx, maxy = counties.total_bounds

    out = pd.DataFrame({
        "区划代码": counties["county_adcode"],
        "省": counties["prov"],
        "名称": counties["county_name"],
    })

    years = []
    cached_zone = None
    cached_shape_tf = None

    for tif in tifs:
        m = re.search(r"(19\d{2}|20\d{2})", tif.name)
        yr = m.group(1) if m else tif.stem
        with rasterio.open(tif) as src:
            # 仅读取中国研究县域最小外接矩形窗口，极大节省内存与时间
            win = from_bounds(minx - 0.1, miny - 0.1, maxx + 0.1, maxy + 0.1, src.transform)
            win = win.round_offsets().round_lengths()
            arr = src.read(1, window=win, boundless=True, fill_value=np.nan).astype(np.float64)
            tf = src.window_transform(win)
            nodata = src.nodata
            if nodata is not None:
                arr[arr == nodata] = np.nan
            arr[arr < 0] = np.nan

            key = (arr.shape, tuple(tf)[:6])
            if cached_shape_tf != key:
                shapes = ((geom, int(zid)) for geom, zid in zip(counties.geometry, counties["zone_id"]) if geom is not None)
                cached_zone = rasterize(shapes, out_shape=arr.shape, transform=tf, fill=0, dtype=np.int32)
                cached_shape_tf = key

        valid = (cached_zone > 0) & np.isfinite(arr)
        z = cached_zone[valid]
        v = arr[valid]
        n_zones = len(counties) + 1
        cnt = np.bincount(z, minlength=n_zones)[1:]
        sums = np.bincount(z, weights=v, minlength=n_zones)[1:]
        means = np.where(cnt > 0, sums / np.maximum(cnt, 1), np.nan)
        maxs = np.full(n_zones, -np.inf, dtype=np.float64)
        np.maximum.at(maxs, z, v)
        maxs = np.where(cnt > 0, maxs[1:], np.nan)

        years.append(yr)
        out[f"ntl_mean_{yr}"] = np.round(means, 4)
        out[f"ntl_sum_{yr}"] = np.round(sums, 2)
        out[f"ntl_max_{yr}"] = np.round(maxs, 2)
        print(f"  [OK] {tif.name} ({yr}): 有效像元 {int(valid.sum()):,}, 有效覆盖县 {int((cnt > 0).sum())}/{len(counties)}")

    if len(years) >= 2:
        y0, y1 = years[0], years[-1]
        c0 = pd.to_numeric(out[f"ntl_mean_{y0}"], errors="coerce")
        c1 = pd.to_numeric(out[f"ntl_mean_{y1}"], errors="coerce")
        out[f"ntl_mean_growth_{y0}_{y1}_pct"] = ((c1 - c0) / c0.replace(0, np.nan) * 100).round(2)

    out_csv = here / "county_ntl_1871.csv"
    out.to_csv(out_csv, index=False, encoding="utf-8-sig")
    print(f"完成！已输出 {len(out)} 县夜间灯光汇总 -> {out_csv}")
    print(out[out["名称"].isin(["肥东县", "海伦市", "安吉县", "依兰县", "昆山市"])].to_string(index=False))


if __name__ == "__main__":
    main()

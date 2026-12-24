"""一键构建外部数据 01 / 02 / 03 / 04 文件夹的标准清洗表、空间匹配表与研究底图。"""
import csv, io, json, math, re, zipfile
from collections import defaultdict
from pathlib import Path
import openpyxl

EXT = Path(__file__).resolve().parent
DATA_ROOT = EXT.parent / "data"
D01 = EXT / "01_城区人口与建成区规模"
D02 = EXT / "02_县域经济_老龄化_旅游交通"
D03 = EXT / "03_31省地缘与重力模型底表"
D04 = EXT / "04_标准行政区划底图"
RAW2 = D02 / "raw"

COUNTY_CSV = DATA_ROOT / "county_list.csv"


def fnum(v):
    if v is None:
        return None
    s = str(v).strip().replace(",", "").replace("%", "")
    if not s or s.upper() in ("NA", "N/A", "NULL", "NONE", "-", "--"):
        return None
    try:
        return float(s)
    except Exception:
        return None


def haversine_km(lng1, lat1, lng2, lat2):
    R = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(min(1.0, math.sqrt(a)))


def gcj02_to_wgs84(lng, lat):
    """GCJ-02 转 WGS-84 近似精确逆变换（精度 ~1-2 米）。"""
    if not (72.004 <= lng <= 137.8347 and 0.8293 <= lat <= 55.8271):
        return lng, lat
    a = 6378245.0
    ee = 0.00669342162296594323

    def _tlat(x, y):
        r = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
        r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
        r += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
        r += (160.0 * math.sin(y / 12.0 * math.pi) + 320 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
        return r

    def _tlng(x, y):
        r = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
        r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
        r += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
        r += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
        return r

    dlat = _tlat(lng - 105.0, lat - 35.0)
    dlng = _tlng(lng - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1 - ee * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((a * (1 - ee)) / (magic * sqrtmagic) * math.pi)
    dlng = (dlng * 180.0) / (a / sqrtmagic * math.cos(radlat) * math.pi)
    return lng - dlng, lat - dlat


def wgs84_to_gcj02(lng, lat):
    """WGS-84 转 GCJ-02（用于与 DataV/高德县界零偏移空间匹配）。"""
    if not (72.004 <= lng <= 137.8347 and 0.8293 <= lat <= 55.8271):
        return lng, lat
    a = 6378245.0
    ee = 0.00669342162296594323

    def _tlat(x, y):
        r = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
        r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
        r += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
        r += (160.0 * math.sin(y / 12.0 * math.pi) + 320 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
        return r

    def _tlng(x, y):
        r = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
        r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
        r += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
        r += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
        return r

    dlat = _tlat(lng - 105.0, lat - 35.0)
    dlng = _tlng(lng - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1 - ee * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((a * (1 - ee)) / (magic * sqrtmagic) * math.pi)
    dlng = (dlng * 180.0) / (a / sqrtmagic * math.cos(radlat) * math.pi)
    return lng + dlng, lat + dlat


def point_in_ring(x, y, ring):
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-15) + xi):
            inside = not inside
        j = i
    return inside


def point_in_geom(x, y, geom):
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    if gtype == "Polygon":
        if not coords or not point_in_ring(x, y, coords[0]):
            return False
        for hole in coords[1:]:
            if point_in_ring(x, y, hole):
                return False
        return True
    elif gtype == "MultiPolygon":
        for poly in coords:
            if poly and point_in_ring(x, y, poly[0]):
                in_hole = any(point_in_ring(x, y, h) for h in poly[1:])
                if not in_hole:
                    return True
    return False


def geom_bbox(geom):
    xs, ys = [], []
    def walk(c):
        if isinstance(c, (list, tuple)) and c:
            if isinstance(c[0], (int, float)):
                xs.append(c[0]); ys.append(c[1])
            else:
                for sub in c:
                    walk(sub)
    walk(geom.get("coordinates") or [])
    if not xs:
        return (0, 0, 0, 0)
    return (min(xs), min(ys), max(xs), max(ys))


# ============ 1. 加载 DataV 2874 区县边界 ============
print("1. 加载 DataV 县界底图...")
geo_counties = json.loads((D04 / "china_counties_datav.geojson").read_text(encoding="utf-8"))
county_geoms = []  # (adcode_str, name, bbox, geom, centroid)
geo_by_adcode = {}
# 撤县设市后更名（无法靠去后缀匹配的特殊映射）
SPECIAL_OLD_NAME = {
    "450181": ("广西", "横县"),  # 横州市 <- 横县 (2021)
}

geo_by_prov_stem = {}
geo_by_prov_name = {}
for feat in geo_counties["features"]:
    props = feat.get("properties") or {}
    ac = str(props.get("adcode") or "").strip()
    geom = feat.get("geometry") or {}
    if not ac or not geom:
        continue
    bb = geom_bbox(geom)
    ctr = props.get("centroid") or props.get("center") or [(bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2]
    geo_by_adcode[ac] = (feat, bb, ctr)
    county_geoms.append((ac, props.get("name", ""), bb, geom, ctr))
    nm = str(props.get("name") or "").strip()
    p2 = ac[:2]
    if nm:
        geo_by_prov_name[(p2, nm)] = (feat, bb, ctr)
        st = re.sub(r"(县|市|区|自治县|自治旗|旗|特区|林区)$", "", nm).strip()
        if len(st) >= 2 and (p2, st) not in geo_by_prov_stem:
            geo_by_prov_stem[(p2, st)] = (feat, bb, ctr)
print(f"   已索引 {len(county_geoms)} 个区县边界")


def locate_adcode(lng, lat):
    """GCJ-02 经纬度落入哪个区县 adcode。"""
    for ac, nm, (x0, y0, x1, y1), geom, _ in county_geoms:
        if x0 <= lng <= x1 and y0 <= lat <= y1:
            if point_in_geom(lng, lat, geom):
                return ac
    return ""


# ============ 2. 加载 1871 县基础名单 ============
print("2. 加载 1,871 个研究县城并补齐坐标...")
base_rows = list(csv.DictReader(open(COUNTY_CSV, encoding="utf-8-sig")))
adcode_set = {r["区划代码"].strip() for r in base_rows}

# 用 DataV 边界质心补齐缺失坐标
coord_fixed = 0
for r in base_rows:
    ac = r["区划代码"].strip()
    if not (r.get("经度") or "").strip() and ac in geo_by_adcode:
        ctr = geo_by_adcode[ac][2]
        r["经度"] = f"{ctr[0]:.5f}"
        r["纬度"] = f"{ctr[1]:.5f}"
        r["坐标来源"] = "DataV_backfill"
        coord_fixed += 1
print(f"   研究县城数: {len(base_rows)} | 补齐缺失坐标: {coord_fixed}")

# ============ 3. 加载 2020 七普年鉴 (153列) + 2010-2020 普查公报 ============
print("3. 解析 2020 七普分县年鉴 (153列) 与 2010-2020 分县普查...")
wb = openpyxl.load_workbook(RAW2 / "census_census_county_2020_v1.xlsx", read_only=True)
ws = wb[wb.sheetnames[0]]
it = ws.iter_rows(values_only=True)
hdr20 = [str(x).strip() if x is not None else "" for x in next(it)]
idx20 = {h: i for i, h in enumerate(hdr20)}

census20_by_ac = {}
census20_by_prov_name = {}
census20_by_prov_stem = {}
all_census20_for_prov_center = []

def _stem(nm):
    return re.sub(r"(县|市|区|自治县|自治旗|旗|特区|林区)$", "", nm).strip()

for row in it:
    ac_raw = row[idx20["区划代码"]]
    ac = str(int(ac_raw)) if isinstance(ac_raw, (int, float)) else str(ac_raw or "").strip()
    prov = str(row[idx20["省"]] or "").strip()
    name = str(row[idx20["区县"]] or "").strip()
    if not ac or not ac.isdigit() or len(ac) != 6:
        continue
    rec = {h: row[i] for i, h in enumerate(hdr20)}
    census20_by_ac[ac] = rec
    if prov and name:
        census20_by_prov_name[(prov[:2], name)] = rec
        st = _stem(name)
        if len(st) >= 2 and (prov[:2], st) not in census20_by_prov_stem:
            census20_by_prov_stem[(prov[:2], st)] = rec
    if ac.endswith("00"):
        continue
    pop = fnum(rec.get("人口数_合计"))
    if pop and pop > 0:
        all_census20_for_prov_center.append((ac, prov, pop))
wb.close()

# 2010-2020 公报 CSV（补充 2010 年老龄化率与部分缺口）
bull_by_ac = {}
with open(RAW2 / "census_census_county_2010-2020_v1.csv", encoding="utf-8-sig", errors="ignore") as f:
    for r in csv.DictReader(f):
        ac = str(r.get("county_code") or "").strip()
        if ac:
            bull_by_ac[ac] = r

# ============ 4. 空间匹配 4A / 5A 景区到 1871 县（5km 空间去重） ============
print("4. 空间匹配全国 4A & 5A 景区...")
scenic_5a_by_ac = defaultdict(list)  # ac -> [(nm, lng, lat)]
scenic_4a_by_ac = defaultdict(list)

# 4.1 5A: 主库用 atlas (GCJ-02)，再补 loreroutes (WGS-84->GCJ-02) 中距离已有 5A > 8km 的新增景区
atlas_5a = json.loads((RAW2 / "china_5a_scenic_atlas.json").read_text(encoding="utf-8"))
all_5a_pts = []
for s in atlas_5a:
    nm = (s.get("name") or "").strip()
    lng, lat = fnum(s.get("lng")), fnum(s.get("lat"))
    if not nm or lng is None or lat is None:
        continue
    ac = locate_adcode(lng, lat)
    if ac:
        scenic_5a_by_ac[ac].append(nm)
        all_5a_pts.append((lng, lat, nm))

with open(RAW2 / "china_5a_scenic_loreroutes.csv", encoding="utf-8-sig", errors="ignore") as f:
    for s in csv.DictReader(f):
        nm = (s.get("name_zh") or "").strip()
        wlng, wlat = fnum(s.get("longitude")), fnum(s.get("latitude"))
        if not nm or wlng is None or wlat is None:
            continue
        lng, lat = wgs84_to_gcj02(wlng, wlat)
        if any(haversine_km(lng, lat, x, y) < 8.0 for x, y, _ in all_5a_pts):
            continue
        ac = locate_adcode(lng, lat)
        if ac:
            scenic_5a_by_ac[ac].append(nm)
            all_5a_pts.append((lng, lat, nm))

# 4.2 4A: atlas spots-4a.json (GCJ-02)
atlas_4a = json.loads((RAW2 / "china_4a_scenic_atlas.json").read_text(encoding="utf-8"))
for s in atlas_4a:
    nm = (s.get("name") or "").strip()
    lng, lat = fnum(s.get("lng")), fnum(s.get("lat"))
    if not nm or lng is None or lat is None:
        continue
    ac = locate_adcode(lng, lat)
    if ac:
        scenic_4a_by_ac[ac].append(nm)

print(f"   5A 落县数(去重后): {sum(len(v) for v in scenic_5a_by_ac.values())} (涉及 {len(scenic_5a_by_ac)} 区县)")
print(f"   4A 落县数: {sum(len(v) for v in scenic_4a_by_ac.values())} (涉及 {len(scenic_4a_by_ac)} 区县)")

# ============ 5. 基于 2026-12-23 最新全国国铁 GTFS 时刻表精准匹配全部铁路与 G/D/C 高铁站 ============
print("5. 解析 2026-12-23 全国国铁 GTFS 时刻表并空间匹配...")
gtfs_zip = RAW2 / "china_railway_gtfs_20261223.zip"
trip_is_hsr = {}
stop_all_trains = defaultdict(set)
stop_hsr_trains = defaultdict(set)

with zipfile.ZipFile(gtfs_zip) as zf:
    with io.TextIOWrapper(zf.open("trips.txt"), encoding="utf-8", errors="ignore") as f:
        for r in csv.DictReader(f):
            tid = (r.get("trip_id") or "").strip()
            rname = (r.get("trip_short_name") or r.get("route_id") or "").strip().upper()
            if tid:
                trip_is_hsr[tid] = rname.startswith(("G", "D", "C"))
    with io.TextIOWrapper(zf.open("stop_times.txt"), encoding="utf-8", errors="ignore") as f:
        for r in csv.DictReader(f):
            tid = (r.get("trip_id") or "").strip()
            sid = (r.get("stop_id") or "").strip()
            if tid and sid:
                stop_all_trains[sid].add(tid)
                if trip_is_hsr.get(tid):
                    stop_hsr_trains[sid].add(tid)

    rail_stations = []  # (name, lng_gcj, lat_gcj, is_hsr, n_hsr_trains, n_all_trains, ac)
    with io.TextIOWrapper(zf.open("stops.txt"), encoding="utf-8", errors="ignore") as f:
        for r in csv.DictReader(f):
            sid = (r.get("stop_id") or "").strip()
            nm = (r.get("stop_name") or "").strip()
            wlng, wlat = fnum(r.get("stop_lon")), fnum(r.get("stop_lat"))
            if not nm or wlng is None or wlat is None:
                continue
            if not (73 <= wlng <= 136 and 18 <= wlat <= 54):
                continue
            n_all = len(stop_all_trains.get(sid, ()))
            n_hsr = len(stop_hsr_trains.get(sid, ()))
            if n_all == 0:
                continue  # 仅统计实际有客运列车经停的在营车站
            lng, lat = wgs84_to_gcj02(wlng, wlat)
            ac = locate_adcode(lng, lat)
            rail_stations.append((nm, lng, lat, n_hsr > 0, n_hsr, n_all, ac))

rail_by_ac = defaultdict(list)
hsr_by_ac = defaultdict(list)
hsr_trains_by_ac = defaultdict(int)
all_trains_by_ac = defaultdict(int)
all_hsr_pts = []
all_rail_pts = []
for nm, lng, lat, is_hsr, n_hsr, n_all, ac in rail_stations:
    all_rail_pts.append((nm, lng, lat))
    if ac:
        rail_by_ac[ac].append(nm)
        all_trains_by_ac[ac] += n_all
    if is_hsr:
        all_hsr_pts.append((nm, lng, lat))
        if ac:
            hsr_by_ac[ac].append(nm)
            hsr_trains_by_ac[ac] += n_hsr

print(f"   在营客运铁路站: {len(rail_stations)} | 实际有 G/D/C 高铁动车经停的车站: {len(all_hsr_pts)}")

# ============ 6. 组装 01、02 与大宽表 county_master_1871.csv ============
print("6. 生成 01/02 分表与 1,871 县总表...")
rows_01 = []
rows_02_econ = []
rows_02_tour = []
rows_02_rail = []
rows_master = []

matched_census = 0
for r in base_rows:
    ac = r["区划代码"].strip()
    prov = r["省"].strip()
    city = r["地级"].strip()
    name = r["名称"].strip()
    lng, lat = fnum(r.get("经度")), fnum(r.get("纬度"))

    c20 = (
        census20_by_ac.get(ac)
        or census20_by_prov_name.get((prov[:2], name))
        or census20_by_prov_stem.get((prov[:2], _stem(name)))
        or (census20_by_prov_name.get(SPECIAL_OLD_NAME[ac]) if ac in SPECIAL_OLD_NAME else None)
    )
    bl = bull_by_ac.get(ac)
    if c20:
        matched_census += 1

    # 补齐原 county_list.csv 缺失的 2010/2020 人口
    pop20 = fnum(r.get("常住人口2020")) or (fnum(c20.get("人口数_合计")) if c20 else None) or (fnum(bl.get("popu_2020")) if bl else None)
    pop10 = fnum(r.get("常住人口2010")) or (fnum(bl.get("popu_2010")) if bl else None)
    pop_chg = fnum(r.get("人口变化率2010_2020"))
    if pop_chg is None and pop20 and pop10 and pop10 > 0:
        pop_chg = round((pop20 - pop10) / pop10 * 100, 2)

    # 01 城区人口与居住现代化指标
    urban_pop = fnum(c20.get("城镇人口")) if c20 else None
    rural_pop = fnum(c20.get("乡村人口")) if c20 else None
    city_core_pop = fnum(c20.get("城区人口")) if c20 else None  # 县级市一般有城区人口，普通县用城镇人口作参考
    urban_rate = round(urban_pop / pop20 * 100, 2) if (urban_pop is not None and pop20) else None
    hh_long = fnum(c20.get("家庭户户数_长表")) if c20 else None
    per_cap_house = fnum(c20.get("人均住房建筑面积")) if c20 else None
    elev_pct = round(fnum(c20.get("住房所在建筑有电梯")) / hh_long * 100, 2) if (c20 and hh_long and fnum(c20.get("住房所在建筑有电梯")) is not None) else None
    car_pct = round(fnum(c20.get("拥有家用汽车")) / hh_long * 100, 2) if (c20 and hh_long and fnum(c20.get("拥有家用汽车")) is not None) else None
    water_pct = round(fnum(c20.get("住房內有管道自来水")) / hh_long * 100, 2) if (c20 and hh_long and fnum(c20.get("住房內有管道自来水")) is not None) else None
    self_built_pct = round(fnum(c20.get("住房来源_自建")) / hh_long * 100, 2) if (c20 and hh_long and fnum(c20.get("住房来源_自建")) is not None) else None
    bought_pct = round(fnum(c20.get("住房来源_购买")) / hh_long * 100, 2) if (c20 and hh_long and fnum(c20.get("住房来源_购买")) is not None) else None

    eff_urban = city_core_pop if (city_core_pop is not None and city_core_pop > 0) else urban_pop
    over_100w = int(eff_urban >= 1_000_000) if eff_urban is not None else ""
    over_50w = int(eff_urban >= 500_000) if eff_urban is not None else ""

    rows_01.append({
        "区划代码": ac, "省": prov, "地级": city, "名称": name, "类型": r["类型"],
        "常住人口_2020": int(pop20) if pop20 else "",
        "城镇人口_2020": int(urban_pop) if urban_pop is not None else "",
        "乡村人口_2020": int(rural_pop) if rural_pop is not None else "",
        "城区人口_2020七普": int(city_core_pop) if city_core_pop is not None else "",
        "常住城镇化率_2020_pct": urban_rate if urban_rate is not None else "",
        "是否超100万_稳健性标记": over_100w,
        "是否超50万_稳健性标记": over_50w,
        "人均住房建筑面积_m2": per_cap_house if per_cap_house is not None else "",
        "电梯房户占比_pct": elev_pct if elev_pct is not None else "",
        "家用汽车拥有率_pct": car_pct if car_pct is not None else "",
        "自来水普及率_pct": water_pct if water_pct is not None else "",
        "自建房户占比_pct": self_built_pct if self_built_pct is not None else "",
        "商品购买房户占比_pct": bought_pct if bought_pct is not None else "",
        "县城建成区面积_km2_待补年鉴": "",
    })

    # 02 老龄化、就业产业结构、流入人口、受教育年限
    age65_20 = fnum(c20.get("人口比重_65岁及以上")) if c20 else (fnum(bl.get("age_65_2020")) if bl else None)
    age65_10 = fnum(bl.get("age_65_2010")) if bl else None
    age65_chg = round(age65_20 - age65_10, 2) if (age65_20 is not None and age65_10 is not None) else None
    age0_14 = fnum(c20.get("人口比重_0-14岁")) if c20 else None
    age15_64 = fnum(c20.get("人口比重_15-64岁")) if c20 else None
    edu_yr = fnum(c20.get("平均受教育年限_合计")) if c20 else None
    mig_outprov = fnum(c20.get("户口登记地在外乡镇街道人口_省外")) if c20 else None
    mig_outprov_pct = round(mig_outprov / pop20 * 100, 2) if (mig_outprov is not None and pop20) else None
    minor_pct = fnum(c20.get("少数民族人口比重（%）")) if c20 else None

    emp_tot = fnum(c20.get("各种行业人口总计")) if c20 else None
    emp1 = fnum(c20.get("农林牧渔业")) if c20 else None
    emp2_keys = ("采矿业", "制造业", "电力热力燃气及水生产和供应业", "建筑业")
    emp2 = sum(fnum(c20.get(k)) or 0 for k in emp2_keys) if c20 and emp_tot else None
    emp3 = (emp_tot - (emp1 or 0) - (emp2 or 0)) if (emp_tot and emp1 is not None and emp2 is not None) else None
    emp_hosp_cult = ((fnum(c20.get("住宿和餐饮业")) or 0) + (fnum(c20.get("文化体育和娱乐业")) or 0)) if (c20 and emp_tot) else None

    emp1_pct = round(emp1 / emp_tot * 100, 2) if (emp_tot and emp1 is not None) else None
    emp2_pct = round(emp2 / emp_tot * 100, 2) if (emp_tot and emp2 is not None) else None
    emp3_pct = round(emp3 / emp_tot * 100, 2) if (emp_tot and emp3 is not None) else None
    emp_tour_pct = round(emp_hosp_cult / emp_tot * 100, 2) if (emp_tot and emp_hosp_cult is not None) else None

    # 初步 5 类县城启发式分类（严格参照 2022 意见，可后续按官方清单微调）
    dist_big = fnum(r.get("到最近大城市距离_km"))
    if dist_big is not None and dist_big <= 50:
        cat5 = "大城市周边县城"
    elif pop_chg is not None and pop_chg <= -10.0:
        cat5 = "人口流失县城"
    elif (emp2_pct is not None and emp2_pct >= 30) or (emp_tour_pct is not None and emp_tour_pct >= 6.0):
        cat5 = "专业功能县城"
    elif emp1_pct is not None and emp1_pct >= 45:
        cat5 = "农产品主产区/生态功能区县城"
    else:
        cat5 = "一般县城"

    rows_02_econ.append({
        "区划代码": ac, "省": prov, "地级": city, "名称": name, "区域": r["区域"], "类型": r["类型"],
        "常住人口_2010": int(pop10) if pop10 else "",
        "常住人口_2020": int(pop20) if pop20 else "",
        "人口变化率_2010_2020_pct": pop_chg if pop_chg is not None else "",
        "老龄化65plus_2020_pct": age65_20 if age65_20 is not None else "",
        "老龄化65plus_2010_pct": age65_10 if age65_10 is not None else "",
        "老龄化10年增量_pct": age65_chg if age65_chg is not None else "",
        "少儿0_14_2020_pct": age0_14 if age0_14 is not None else "",
        "劳动年龄15_64_2020_pct": age15_64 if age15_64 is not None else "",
        "平均受教育年限_2020": edu_yr if edu_yr is not None else "",
        "省外流入人口占比_2020_pct": mig_outprov_pct if mig_outprov_pct is not None else "",
        "少数民族占比_2020_pct": minor_pct if minor_pct is not None else "",
        "一产就业占比_2020_pct": emp1_pct if emp1_pct is not None else "",
        "二产就业占比_2020_pct": emp2_pct if emp2_pct is not None else "",
        "三产就业占比_2020_pct": emp3_pct if emp3_pct is not None else "",
        "文旅住宿餐饮就业占比_2020_pct": emp_tour_pct if emp_tour_pct is not None else "",
        "初步五类县城分类": cat5,
        "人均GDP_元_待补年鉴": "",
        "一般公共预算收入_万元_待补年鉴": "",
    })

    # 02 旅游 4A/5A
    s5 = scenic_5a_by_ac.get(ac, [])
    s4 = scenic_4a_by_ac.get(ac, [])
    rows_02_tour.append({
        "区划代码": ac, "省": prov, "地级": city, "名称": name,
        "scenic_5a_count": len(s5),
        "scenic_4a_count": len(s4),
        "scenic_4a5a_total": len(s5) + len(s4),
        "scenic_5a_names": "；".join(s5),
        "scenic_4a_names": "；".join(s4[:15]),
    })

    # 02 铁路/高铁
    rst = rail_by_ac.get(ac, [])
    hst = hsr_by_ac.get(ac, [])
    near_hsr_km, near_hsr_nm = "", ""
    near_rail_km, near_rail_nm = "", ""
    if lng is not None and lat is not None:
        if all_hsr_pts:
            best_d, best_n = 1e9, ""
            for sn, slng, slat in all_hsr_pts:
                if abs(slng - lng) > 4.0 or abs(slat - lat) > 4.0:
                    continue
                d = haversine_km(lng, lat, slng, slat)
                if d < best_d:
                    best_d, best_n = d, sn
            if best_d == 1e9:
                for sn, slng, slat in all_hsr_pts:
                    d = haversine_km(lng, lat, slng, slat)
                    if d < best_d:
                        best_d, best_n = d, sn
            near_hsr_km, near_hsr_nm = round(best_d, 1), best_n
        if all_rail_pts:
            best_d, best_n = 1e9, ""
            for sn, slng, slat in all_rail_pts:
                if abs(slng - lng) > 4.0 or abs(slat - lat) > 4.0:
                    continue
                d = haversine_km(lng, lat, slng, slat)
                if d < best_d:
                    best_d, best_n = d, sn
            if best_d == 1e9:
                for sn, slng, slat in all_rail_pts:
                    d = haversine_km(lng, lat, slng, slat)
                    if d < best_d:
                        best_d, best_n = d, sn
            near_rail_km, near_rail_nm = round(best_d, 1), best_n

    rows_02_rail.append({
        "区划代码": ac, "省": prov, "地级": city, "名称": name,
        "has_rail_station": 1 if rst else 0,
        "rail_station_count": len(rst),
        "all_daily_trains": all_trains_by_ac.get(ac, 0),
        "has_hsr_station": 1 if hst else 0,
        "hsr_station_count": len(hst),
        "hsr_daily_trains": hsr_trains_by_ac.get(ac, 0),
        "nearest_hsr_km": near_hsr_km,
        "nearest_hsr_name": near_hsr_nm,
        "nearest_rail_km": near_rail_km,
        "nearest_rail_name": near_rail_nm,
        "rail_stations_in_county": "；".join(rst[:15]),
        "hsr_stations_in_county": "；".join(hst[:10]),
    })

    # 合并为总宽表
    m = dict(r)
    m["常住人口2010"] = int(pop10) if pop10 else ""
    m["常住人口2020"] = int(pop20) if pop20 else ""
    m["人口变化率2010_2020"] = pop_chg if pop_chg is not None else ""
    for k, v in rows_01[-1].items():
        if k not in ("区划代码", "省", "地级", "名称", "类型", "常住人口_2020"):
            m[k] = v
    for k, v in rows_02_econ[-1].items():
        if k not in ("区划代码", "省", "地级", "名称", "区域", "类型", "常住人口_2010", "常住人口_2020", "人口变化率_2010_2020_pct"):
            m[k] = v
    for k in ("scenic_5a_count", "scenic_4a_count", "scenic_4a5a_total"):
        m[k] = rows_02_tour[-1][k]
    for k in ("has_rail_station", "rail_station_count", "all_daily_trains", "has_hsr_station", "hsr_station_count", "hsr_daily_trains", "nearest_hsr_km", "nearest_hsr_name"):
        m[k] = rows_02_rail[-1][k]
    rows_master.append(m)


def write_csv(path, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


write_csv(D01 / "county_urban_pop_2020_census.csv", rows_01)
write_csv(D02 / "county_census_economy_structure_2020.csv", rows_02_econ)
write_csv(D02 / "county_tourism_4a_5a.csv", rows_02_tour)
write_csv(D02 / "county_railway_hsr.csv", rows_02_rail)
write_csv(EXT / "county_master_1871.csv", rows_master)
print(f"   七普年鉴成功匹配: {matched_census}/{len(base_rows)} ({matched_census/len(base_rows)*100:.1f}%)")
print(f"   有 5A 景区的县: {sum(1 for x in rows_02_tour if x['scenic_5a_count']>0)} | 有 4A/5A 的县: {sum(1 for x in rows_02_tour if x['scenic_4a5a_total']>0)}")
print(f"   有铁路站的县: {sum(1 for x in rows_02_rail if x['has_rail_station']==1)} | 境内有 G/D/C 高铁动车站的县: {sum(1 for x in rows_02_rail if x['has_hsr_station']==1)}")

# ============ 7. 构建 03_31省地缘与重力模型底表 ============
print("7. 计算 31 省人口加权中心并生成地缘与重力模型底表...")
# 用全国全量区县七普人口 × DataV 区县质心算 31 省人口加权中心
prov_w_sum = defaultdict(lambda: [0.0, 0.0, 0.0, 0])  # [sum_lng*w, sum_lat*w, sum_w, n_counties]
for ac, prov, pop in all_census20_for_prov_center:
    if ac in geo_by_adcode:
        ctr = geo_by_adcode[ac][2]
        p2 = ac[:2] + "0000"
        prov_w_sum[p2][0] += ctr[0] * pop
        prov_w_sum[p2][1] += ctr[1] * pop
        prov_w_sum[p2][2] += pop
        prov_w_sum[p2][3] += 1

# 国家统计局 2024 官方分省数据 + 七普五号公报年龄构成（权威核对）
PROV_STATS = [
    # adcode, 省全称, 抖音IP简称, 区域, 2024常住人口(万), 2024城镇化率(%), 2024人均可支配收入(元), 七普0-14(%), 七普15-59(%), 七普65+(%), 是否直辖市, 是否京沪津
    ("110000", "北京市", "北京", "东部", 2183, 88.2, 85415, 11.84, 68.53, 13.30, 1, 1),
    ("120000", "天津市", "天津", "东部", 1364, 86.0, 53581, 13.47, 64.87, 14.75, 1, 1),
    ("130000", "河北省", "河北", "东部", 7378, 63.4, 34655, 20.22, 59.92, 13.92, 0, 0),
    ("140000", "山西省", "山西", "中部", 3446, 66.3, 32441, 16.35, 64.72, 12.90, 0, 0),
    ("150000", "内蒙古自治区", "内蒙古", "西部", 2388, 70.7, 40077, 14.04, 66.17, 13.05, 0, 0),
    ("210000", "辽宁省", "辽宁", "东北", 4155, 74.2, 39844, 11.12, 63.16, 17.42, 0, 0),
    ("220000", "吉林省", "吉林", "东北", 2317, 65.8, 31318, 11.71, 65.23, 15.61, 0, 0),
    ("230000", "黑龙江省", "黑龙江", "东北", 3029, 68.1, 31296, 10.32, 66.46, 15.61, 0, 0),
    ("310000", "上海市", "上海", "东部", 2480, 89.9, 88366, 9.80, 66.82, 16.28, 1, 1),
    ("320000", "江苏省", "江苏", "东部", 8526, 75.5, 55415, 15.21, 62.95, 16.20, 0, 0),
    ("330000", "浙江省", "浙江", "东部", 6670, 75.5, 67015, 13.45, 67.86, 13.27, 0, 0),
    ("340000", "安徽省", "安徽", "中部", 6123, 62.6, 36782, 19.24, 61.96, 15.01, 0, 0),
    ("350000", "福建省", "福建", "东部", 4193, 71.8, 47857, 19.32, 64.70, 11.10, 0, 0),
    ("360000", "江西省", "江西", "中部", 4502, 63.8, 36007, 21.96, 61.17, 11.89, 0, 0),
    ("370000", "山东省", "山东", "东部", 10080, 66.5, 42077, 18.78, 60.32, 15.13, 0, 0),
    ("410000", "河南省", "河南", "中部", 9785, 59.2, 31552, 23.14, 58.79, 13.49, 0, 0),
    ("420000", "湖北省", "湖北", "中部", 5834, 66.4, 36947, 16.31, 63.26, 14.59, 0, 0),
    ("430000", "湖南省", "湖南", "中部", 6539, 62.1, 37679, 19.52, 60.60, 14.81, 0, 0),
    ("440000", "广东省", "广东", "东部", 12780, 75.9, 51474, 18.85, 68.80, 8.58, 0, 0),
    ("450000", "广西壮族自治区", "广西", "西部", 5013, 57.4, 31125, 23.63, 59.69, 12.20, 0, 0),
    ("460000", "海南省", "海南", "东部", 1048, 63.1, 34829, 19.97, 65.38, 10.43, 0, 0),
    ("500000", "重庆市", "重庆", "西部", 3190, 72.1, 39713, 15.91, 62.22, 17.08, 1, 0),
    ("510000", "四川省", "四川", "西部", 8364, 60.1, 34325, 16.10, 62.19, 16.93, 0, 0),
    ("520000", "贵州省", "贵州", "西部", 3860, 56.7, 28561, 23.97, 60.65, 11.56, 0, 0),
    ("530000", "云南省", "云南", "西部", 4655, 54.1, 29932, 19.57, 65.52, 10.75, 0, 0),
    ("540000", "西藏自治区", "西藏", "西部", 370, 39.7, 31358, 24.53, 66.95, 5.67, 0, 0),
    ("610000", "陕西省", "陕西", "西部", 3953, 66.1, 33905, 17.33, 63.46, 13.32, 0, 0),
    ("620000", "甘肃省", "甘肃", "西部", 2458, 56.8, 26612, 19.40, 63.57, 12.58, 0, 0),
    ("630000", "青海省", "青海", "西部", 593, 63.9, 30117, 20.81, 67.04, 8.68, 0, 0),
    ("640000", "宁夏回族自治区", "宁夏", "西部", 729, 68.2, 33355, 20.38, 66.09, 9.62, 0, 0),
    ("650000", "新疆维吾尔自治区", "新疆", "西部", 2623, 60.4, 30899, 22.46, 66.26, 7.76, 0, 0),
]

rows_03 = []
for p in PROV_STATS:
    pac, pfull, ip_nm, reg, pop24, urb24, inc24, a0, a15, a65, is_mun, is_bjtjsh = p
    ws_lng, ws_lat, ws_pop, n_sub = prov_w_sum[pac]
    if ws_pop > 0:
        plng_gcj = ws_lng / ws_pop
        plat_gcj = ws_lat / ws_pop
    else:
        plng_gcj, plat_gcj = 0.0, 0.0
    plng_wgs, plat_wgs = gcj02_to_wgs84(plng_gcj, plat_gcj)
    pop_15_59_10k = round(pop24 * a15 / 100.0, 1)
    urban_pop_10k = round(pop24 * urb24 / 100.0, 1)
    rows_03.append({
        "省代码": pac,
        "省全称": pfull,
        "抖音IP名称": ip_nm,
        "四大区域": reg,
        "人口加权中心_经度_GCJ02": round(plng_gcj, 5),
        "人口加权中心_纬度_GCJ02": round(plat_gcj, 5),
        "人口加权中心_经度_WGS84": round(plng_wgs, 5),
        "人口加权中心_纬度_WGS84": round(plat_wgs, 5),
        "加权计算涵盖区县数": n_sub,
        "常住人口_2024_万人": pop24,
        "常住城镇化率_2024_pct": urb24,
        "城镇常住人口_2024_万人": urban_pop_10k,
        "全体居民人均可支配收入_2024_元": inc24,
        "七普_0_14岁占比_pct": a0,
        "七普_15_59岁占比_pct": a15,
        "七普_65岁及以上占比_pct": a65,
        "估算15_59岁青壮年人口_万人": pop_15_59_10k,
        "是否直辖市": is_mun,
        "是否京沪津虚拟变量": is_bjtjsh,
        "是否港澳台海外": 0,
    })

# 追加港澳台参考行（供抖音 IP 匹配）
for pac, pfull, ip_nm, lng, lat in [
    ("710000", "中国台湾", "中国台湾", 120.9820, 23.9739),
    ("810000", "中国香港", "中国香港", 114.1694, 22.3193),
    ("820000", "中国澳门", "中国澳门", 113.5439, 22.1987),
]:
    rows_03.append({
        "省代码": pac, "省全称": pfull, "抖音IP名称": ip_nm, "四大区域": "港澳台",
        "人口加权中心_经度_GCJ02": lng, "人口加权中心_纬度_GCJ02": lat,
        "人口加权中心_经度_WGS84": lng, "人口加权中心_纬度_WGS84": lat,
        "加权计算涵盖区县数": 0, "常住人口_2024_万人": "", "常住城镇化率_2024_pct": "",
        "城镇常住人口_2024_万人": "", "全体居民人均可支配收入_2024_元": "",
        "七普_0_14岁占比_pct": "", "七普_15_59岁占比_pct": "", "七普_65岁及以上占比_pct": "",
        "估算15_59岁青壮年人口_万人": "", "是否直辖市": 0, "是否京沪津虚拟变量": 0, "是否港澳台海外": 1,
    })

write_csv(D03 / "china_31provinces_geodata.csv", rows_03)

# ============ 8. 生成研究对象 1871 县专属 GeoJSON 底图（附带核心属性） ============
print("8. 生成 1,871 个研究县城专属矢量底图 study_counties_1871.geojson...")
master_by_ac = {r["区划代码"]: r for r in rows_master}
study_feats = []
for ac, m in master_by_ac.items():
    grec = (
        geo_by_adcode.get(ac)
        or geo_by_prov_name.get((ac[:2], m["名称"]))
        or geo_by_prov_stem.get((ac[:2], _stem(m["名称"])))
        or (geo_by_prov_name.get((ac[:2], SPECIAL_OLD_NAME[ac][1])) if ac in SPECIAL_OLD_NAME else None)
    )
    if grec:
        feat = json.loads(json.dumps(grec[0]))
        feat["properties"].update({
            "county_adcode": ac,
            "prov": m["省"],
            "pref": m["地级"],
            "county_name": m["名称"],
            "county_type": m["类型"],
            "region": m["区域"],
            "pop_2020": m["常住人口2020"],
            "pop_chg_10_20": m["人口变化率2010_2020"],
            "urban_rate_2020": m["常住城镇化率_2020_pct"],
            "age65_2020": m["老龄化65plus_2020_pct"],
            "scenic_4a5a": m["scenic_4a5a_total"],
            "has_hsr": m["has_hsr_station"],
            "nearest_hsr_km": m["nearest_hsr_km"],
        })
        study_feats.append(feat)

(D04 / "study_counties_1871.geojson").write_text(
    json.dumps({"type": "FeatureCollection", "features": study_feats}, ensure_ascii=False),
    encoding="utf-8",
)
print(f"   study_counties_1871.geojson 匹配成功: {len(study_feats)}/{len(base_rows)} ({len(study_feats)/len(base_rows)*100:.1f}%)")
print("ALL_DONE")

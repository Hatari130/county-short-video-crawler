"""第六章地缘变量工具：根据评论 IP 属地与目标县城，一键计算观看距离、同省/异省、都市强度与重力模型出发地基数。

用法示例：
  from calc_od_distance import GeoODCalculator
  calc = GeoODCalculator()
  print(calc.compute("上海", "230123"))  # 上海 IP 看 黑龙江·依兰县
"""
import csv, math
from pathlib import Path

BASE = Path(__file__).resolve().parent
PROV_CSV = BASE / "china_31provinces_geodata.csv"
MASTER_CSV = BASE.parent / "county_master_1871.csv"


def haversine_km(lng1, lat1, lng2, lat2):
    R = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(min(1.0, math.sqrt(a)))


class GeoODCalculator:
    def __init__(self, prov_csv=PROV_CSV, master_csv=MASTER_CSV):
        self.provs = {}
        with open(prov_csv, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                key = r["抖音IP名称"].strip()
                self.provs[key] = r
                self.provs[r["省全称"].strip()] = r
                self.provs[r["省全称"].replace("省", "").replace("市", "").replace("自治区", "").replace("壮族", "").replace("回族", "").replace("维吾尔", "").strip()] = r

        self.counties = {}
        with open(master_csv, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                self.counties[r["区划代码"].strip()] = r

    def compute(self, ip_location: str, county_adcode: str):
        ip = (ip_location or "").strip()
        c = self.counties.get(str(county_adcode).strip())
        if not c or not ip:
            return None
        c_prov_short = c["省"].replace("省", "").replace("市", "").replace("自治区", "").replace("壮族", "").replace("回族", "").replace("维吾尔", "").strip()
        p = self.provs.get(ip)
        if not p:
            return {
                "ip_clean": ip,
                "is_overseas": 1,
                "is_same_prov": 0,
                "viewing_dist_km": None,
                "urban_intensity_pct": None,
                "disp_income_yuan": None,
                "is_municipality": 0,
                "is_bjtjsh": 0,
                "origin_pop_15_59_10k": None,
            }
        is_hmt = int(p.get("是否港澳台海外") or 0)
        p_short = p["抖音IP名称"]
        is_same = 1 if (not is_hmt and p_short == c_prov_short) else 0
        dist = None
        if c.get("经度") and c.get("纬度") and p.get("人口加权中心_经度_GCJ02"):
            dist = round(haversine_km(
                float(p["人口加权中心_经度_GCJ02"]), float(p["人口加权中心_纬度_GCJ02"]),
                float(c["经度"]), float(c["纬度"]),
            ), 1)
        return {
            "ip_clean": p_short,
            "is_overseas": is_hmt,
            "is_same_prov": is_same,
            "viewing_dist_km": dist,
            "urban_intensity_pct": float(p["常住城镇化率_2024_pct"]) if p.get("常住城镇化率_2024_pct") else None,
            "disp_income_yuan": float(p["全体居民人均可支配收入_2024_元"]) if p.get("全体居民人均可支配收入_2024_元") else None,
            "is_municipality": int(p.get("是否直辖市") or 0),
            "is_bjtjsh": int(p.get("是否京沪津虚拟变量") or 0),
            "origin_pop_15_59_10k": float(p["估算15_59岁青壮年人口_万人"]) if p.get("估算15_59岁青壮年人口_万人") else None,
        }


if __name__ == "__main__":
    calc = GeoODCalculator()
    print("上海 IP -> 黑龙江依兰县(230123):", calc.compute("上海", "230123"))
    print("黑龙江 IP -> 黑龙江依兰县(230123):", calc.compute("黑龙江", "230123"))
    print("江苏 IP -> 浙江安吉县(330523):", calc.compute("江苏", "330523"))

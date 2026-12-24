"""本县微观 POI 统一解析与判定模块。

供 search_spa.py / downloader.py / creators.py / comments.py 共用，保证口径 100% 一致。
判定规则（is_local_micro_poi）：
  1. anchor_info.type == 2 且 anchor_info.extra 中存在非空 poi_name
  2. 排除行政区级定位：type_code 不以 1901 开头（省/市/县/乡镇/村），
     且排除混入泛县级定位（poi_name 不含 '·' 且不等于县城全称/简称）
  3. 归属本县境内：address_info.ad_code_v2 == 本县 6 位区划代码；
     若 ad_code_v2 缺失，则回退检查 address_info.district 是否匹配本县名。
"""
import csv, json, re
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
COUNTY_CSV = BASE / "data" / "county_list.csv"
_ADCODE_CACHE = None
_META_CACHE = None
_RE_ADMIN_DOT = re.compile(r"^[^·]{1,12}(省|市|地区|自治州|盟)·")

# 容易与通用日常词/全国知名地标撞词的裸县简称：跳过裸简称，改用带省/市前缀词消歧
_AMBIGUOUS_SHORTS = {
    "和平", "东方", "朝阳", "大厂", "友谊", "友好", "团结", "新华", "新兴",
    "温泉", "青龙", "石林", "长白", "天山", "清水", "青山", "白山", "黑山",
    "红星", "先锋", "前进", "光明", "东风", "永兴", "平乐", "平安", "宁安",
    "东宁", "建平", "建昌", "新建", "新安", "长安", "永安", "兴安", "正安",
    "临夏", "和田", "伊宁", "沙湾", "精河", "博乐", "塔城", "哈密", "喀什",
}


def load_county_meta():
    global _META_CACHE
    if _META_CACHE is not None:
        return _META_CACHE
    out = {}
    if COUNTY_CSV.exists():
        with COUNTY_CSV.open("r", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                key = f"{r['省']}-{r['名称']}"
                out[key] = r
    _META_CACHE = out
    return out


def _prov_short(p):
    p = (p or "").strip()
    for suf in ("壮族自治区", "回族自治区", "维吾尔自治区", "自治区", "省", "市"):
        if p.endswith(suf):
            return p[:-len(suf)]
    return p


def _city_short(c):
    c = (c or "").strip()
    if not c or "直辖" in c or "直管" in c or c in ("县", "自治县"):
        return ""
    for suf in (
        "布依族苗族自治州", "苗族侗族自治州", "土家族苗族自治州", "藏族羌族自治州",
        "哈尼族彝族自治州", "壮族苗族自治州", "傣族景颇族自治州", "白族自治州",
        "彝族自治州", "藏族自治州", "傣族自治州", "傈僳族自治州", "回族自治州",
        "朝鲜族自治州", "蒙古族藏族自治州", "哈萨克自治州", "蒙古自治州", "柯尔克孜自治州",
        "自治州", "地区", "林区", "盟", "市",
    ):
        if c.endswith(suf) and len(c) > len(suf) + 1:
            return c[:-len(suf)]
    return c


def _county_short(r):
    cs = (r.get("常用简称") or "").strip()
    if cs:
        return cs
    name = (r.get("名称") or "").strip()
    if len(name) <= 2:
        return name
    for suf in ("县", "市"):
        if name.endswith(suf) and len(name) >= 3:
            return name[:-1]
    return name


def build_keywords(county_key):
    """为单个县生成“顶配 4 词档”纯地名无偏关键词列表（去重保序）：
      1. {县简称}          (如 肥东；若易歧义/重名/两字县则跳过裸简称)
      2. {县全称}          (如 肥东县)
      3. {省简称}{县简称}  (如 安徽肥东)
      4. {市简称}{县简称}  (如 合肥肥东；省直辖无地级市时回退为 {省简称}{县全称})
    """
    r = load_county_meta().get(county_key)
    if not r:
        cname = county_key.split("-", 1)[-1]
        return [cname]
    full = r["名称"].strip()
    ps = _prov_short(r.get("省"))
    cs = _city_short(r.get("地级"))
    short = _county_short(r)

    cands = []
    # 1. 安全裸简称（>=2字、不等于全称、不在高歧义表里）
    if len(short) >= 2 and short != full and short not in _AMBIGUOUS_SHORTS:
        cands.append(short)
    # 2. 县全称
    cands.append(full)
    # 3. 省简称 + 县简称
    if ps:
        cands.append(f"{ps}{short}")
    # 4. 市简称 + 县简称（若地级市与省同名或为省直辖，改补 省简称+县全称）
    if cs and cs != ps and cs != short:
        cands.append(f"{cs}{short}")
    elif ps:
        cands.append(f"{ps}{full}")
    # 若因跳过高歧义裸简称导致不足 4 词，用 省简称+县全称 补齐到最多 4 词
    if len(cands) < 4 and ps:
        cands.append(f"{ps}{full}")

    out = []
    for kw in cands:
        kw = kw.strip()
        if kw and kw not in out:
            out.append(kw)
    return out[:4]


def load_adcodes():
    global _ADCODE_CACHE
    if _ADCODE_CACHE is not None:
        return _ADCODE_CACHE
    out = {}
    if COUNTY_CSV.exists():
        with COUNTY_CSV.open("r", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                key = f"{r['省']}-{r['名称']}"
                out[key] = str(r["区划代码"]).strip()
    _ADCODE_CACHE = out
    return out


def parse_county_dir(county_dir):
    """解析县城目录 → (目录名, 县名, expected_adcode)。

    兼容两种布局：
      - 二级：data/<省>/<县>（如 data/黑龙江省/依兰县）
      - 旧一级：data/<省>-<县>（如 data/安徽省-泾县）
    """
    d = Path(county_dir).resolve()
    name = d.name
    prov = d.parent.name
    key = name if "-" in name else (f"{prov}-{name}" if prov and prov != "data" else name)
    cname = name.split("-", 1)[1] if "-" in name else name
    adcodes = load_adcodes()
    adcode = adcodes.get(key, "")
    if not adcode:
        hits = [v for k, v in adcodes.items() if k.split("-", 1)[-1] == cname]
        if len(hits) == 1:
            adcode = hits[0]
    return name, cname, adcode


def extract_poi(item, expected_adcode="", county_name=""):
    """从单条 raw aweme 对象提取完整地理 POI 字段与本县微观 POI 标记。"""
    empty = {
        "poi_id": "",
        "poi_name": "",
        "poi_type_code": "",
        "poi_lng": None,
        "poi_lat": None,
        "poi_adcode": "",
        "poi_district": "",
        "poi_user_count": 0,
        "poi_item_count": 0,
        "poi_level": "none",
        "is_local_micro_poi": False,
    }
    ai = item.get("anchor_info") or {}
    if ai.get("type") != 2:
        # 兜底看顶层 poi_info（通常为空，仅保留兼容）
        pi = item.get("poi_info") or {}
        if not pi.get("poi_name"):
            return empty
        ex = pi
    else:
        ex_raw = ai.get("extra")
        if not ex_raw:
            return empty
        try:
            ex = json.loads(ex_raw) if isinstance(ex_raw, str) else ex_raw
        except Exception:
            return empty
        if not isinstance(ex, dict):
            return empty

    pname = str(ex.get("poi_name") or "").strip()
    if not pname:
        return empty

    tc = str(ex.get("type_code") or "").strip()
    addr = ex.get("address_info") or {}
    ac = str(addr.get("ad_code_v2") or "").strip()
    dist = str(addr.get("district") or "").strip()

    def _f(v):
        try:
            x = float(v)
            return x if x != 0.0 else None
        except Exception:
            return None

    def _i(v):
        try:
            return int(v)
        except Exception:
            return 0

    lng = _f(ex.get("poi_longitude"))
    lat = _f(ex.get("poi_latitude"))
    short_c = county_name.rstrip("县市区") if county_name else ""

    in_county = False
    if expected_adcode and ac:
        in_county = (ac == expected_adcode)
    elif county_name and dist:
        in_county = (dist == county_name or county_name.startswith(dist) or (short_c and dist.startswith(short_c)))

    if tc in ("190101", "190102", "190103", "190104", "190105"):
        level = "admin_county"
    elif tc in ("190106", "190107", "190108", "190109"):
        level = "admin_town"
    elif _RE_ADMIN_DOT.match(pname) or (county_name and pname == county_name) or (short_c and pname == short_c):
        # 清洗 130206/060000 等里混入的“XX市·XX县”泛行政定位，但保留店名含“·”的真实商户/景区
        level = "admin_county"
    else:
        level = "micro_local" if in_county else "micro_other"

    return {
        "poi_id": str(ex.get("poi_id") or "").strip(),
        "poi_name": pname,
        "poi_type_code": tc,
        "poi_lng": lng,
        "poi_lat": lat,
        "poi_adcode": ac,
        "poi_district": dist,
        "poi_user_count": _i(ex.get("user_count")),
        "poi_item_count": _i(ex.get("item_count")),
        "poi_level": level,
        "is_local_micro_poi": (level == "micro_local"),
    }


def local_micro_poi_map(county_dir):
    """返回该县目录中所有本县微观 POI 视频的映射 {aweme_id: poi_id}。

    优先读取 search_contents_*.jsonl 中的 is_local_micro_poi；
    对老数据（尚未含该字段的记录）自动回退从 dy/raw/raw_aweme.jsonl 解析。
    """
    d = Path(county_dir).resolve()
    _, cname, adcode = parse_county_dir(d)
    jl = d / "douyin" / "jsonl"
    raw = d / "dy" / "raw" / "raw_aweme.jsonl"

    result = {}
    need_raw = set()
    if jl.exists():
        for p in sorted(jl.glob("search_contents_*.jsonl")):
            for line in open(p, encoding="utf-8", errors="ignore"):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                aid = str(r.get("aweme_id") or "")
                if not aid:
                    continue
                if "is_local_micro_poi" in r:
                    if r.get("is_local_micro_poi"):
                        result[aid] = str(r.get("poi_id") or "")
                else:
                    need_raw.add(aid)

    if raw.exists() and (need_raw or not result):
        for line in open(raw, encoding="utf-8", errors="ignore"):
            if not line.strip():
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            aid = str(o.get("aweme_id") or "")
            if not aid or aid in result:
                continue
            if need_raw and aid not in need_raw:
                continue
            info = extract_poi(o, expected_adcode=adcode, county_name=cname)
            if info["is_local_micro_poi"]:
                result[aid] = info["poi_id"]
    return result

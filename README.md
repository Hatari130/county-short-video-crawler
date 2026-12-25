# 中国县城短视频多模态微观 POI 采集工具集（抖音 + 快手）

面向全国 1,871 个县/县级市的多模态微观空间数据采集代码库，基于 `ego-browser` TaskSpace 架构，物理隔离数据落盘，支持断点续采与多账号池自动轮换。

---

## 目录结构

```text
county-short-video-crawler/
├── 抖音采集/
│   ├── data/
│   │   └── county_list.csv          # 全国 1,871 县行政区划与检索基表
│   └── tools/
│       ├── ts_space.json            # 多 Profile 账号池配置（端口 9333）
│       ├── ts_bridge.mjs            # ego-browser TaskSpace 请求与滚动拦截桥
│       ├── ts_bridge.py             # 桥管理 + 账号池冷却与自动轮换
│       ├── poi_util.py              # 无偏多词生成 + 本县微观 POI 判定（GCJ-02）
│       ├── search_spa.py            # 双排序/混合排序深翻检索（含流式首屏解析）
│       ├── creators.py              # 创作者主页 IP 属地与自填省市补采
│       ├── comments.py              # 直连桥全量拉取微观 POI 一级评论（上限 100/条）
│       ├── downloader.py            # 4 线程安全下载器（含写锁与增量缓存）
│       ├── frames.py                # 镜头关键帧 + HSV 最远点 5–8 帧抽帧
│       ├── finish.py                # 后台下载与抽帧收尾调度
│       ├── run.py                   # 单县检索 + 创作者 + 后台抽帧流水线
│       ├── batch.py                 # 省级批量调度 + 账号池轮换 + 熔断保护
│       ├── prune_non_micro_poi.py   # 存量数据清洗（仅保留本县微观 POI）
│       └── _run_dongbei.py / _run_national.py
├── 快手采集/
│   ├── ks_space.json                # 独立快手空间配置（端口 9335，与抖音隔离）
│   ├── ks_bridge.mjs                # 快手 REST 搜索（/rest/v/search/feed）与评论桥
│   ├── ks_bridge.py                 # 快手桥管理客户端
│   ├── ks_run.py                    # 单县 2 词搜索 + H5 免登录 simple/info 精准 POI + 抽帧 + 评论
│   └── ks_batch.py                  # 快手批量调度与断点续采
└── 外部数据脚本/
    ├── _build_external_datasets.py  # 七普/4A5A/高铁 GTFS/省地缘主表构建
    ├── calc_od_distance.py          # 跨省评论 IP 关注流 OD 距离测算
    ├── classify_poi_urban_rural.py  # 抖音 WGS-84 直读 + 快手 GCJ-02→WGS-84 纠偏 + GUB 2020/2025 老城/新扩/外围叠加
    └── extract_county_ntl.py        # 夜间灯光 PCNL 县域分区统计
```

---

## 快速使用

### 1. 抖音采集（端口 `9333`）
在 `抖音采集/` 目录下运行：
```powershell
# 查看 / 管理多账号池状态
python tools/ts_bridge.py status
python tools/ts_bridge.py rotate
python tools/ts_bridge.py clear-cooldown

# 高效 3 词混合排序采集某省（遇 2484 或连续验证码自动轮换账号池）
python tools/batch.py 黑龙江省 --kw-mode fast3 --upgrade-old

# 顶配 4 词双排序采集
python tools/batch.py 西藏自治区 --kw-mode top4
```

### 2. 快手采集（端口 `9335`，与抖音完全隔离）
在 `快手采集/` 目录下运行：
```powershell
# 单县 2 词采集（默认输出至 E:\05 项目\00 毕业论文数据\data_ks\<省>-<县>\）
python ks_run.py 黑龙江省-集贤县

# 自定义消歧关键词
python ks_run.py 西藏自治区-萨迦县 --keywords "西藏萨迦,日喀则萨迦"

# 批量采集指定县或整省
python ks_batch.py 安徽省-肥东县 浙江省-安吉县 黑龙江省-海伦市
python ks_batch.py 黑龙江省
```

---

## 依赖环境

- Windows 10/11 + `ego-browser`（已登录抖音 / 快手对应浏览器 Profile）
- Node.js（供 `ego-browser nodejs` 运行桥脚本）
- Python 3.11+（`numpy`, `pillow` / `opencv-python`, `pandas`, `geopandas`, `rasterio`）
- `ffmpeg` & `ffprobe`（位于系统 PATH，用于视频抽帧）

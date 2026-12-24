#!/bin/bash
cd "D:/2026/2026 MOVEFAST/毕业论文/县城/抖音采集" || exit 1
LOG=logs/batch_national_20261216.log
PROVS=("广东省" "黑龙江省" "浙江省" "福建省" "辽宁省" "江苏省" "吉林省" "四川省" "河北省" "云南省" "河南省" "新疆维吾尔自治区" "山西省" "湖南省" "内蒙古自治区" "山东省" "陕西省" "江西省" "贵州省" "广西壮族自治区" "甘肃省" "西藏自治区" "湖北省" "青海省" "海南省" "宁夏回族自治区" "重庆市")
echo "===== start $(date '+%F %T') =====" >> "$LOG"
for p in "${PROVS[@]}"; do
  echo "===== $(date '+%F %T') $p =====" >> "$LOG"
  python tools/batch.py "$p" >> "$LOG" 2>&1
  if [ -f data/_BLOCKED.txt ]; then
    echo "===== BLOCKED at $(date '+%F %T') =====" >> "$LOG"
    exit 0
  fi
done
echo "===== ALL DONE $(date '+%F %T') =====" >> "$LOG"

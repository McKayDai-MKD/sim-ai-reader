#!/usr/bin/env bash
# 把主项目里最新的 sim_ai_reader.py 同步到本仓库，提交并推送。
# 本仓库是发布副本；源码在 ../hotspot-topic-sop/scripts/sim_ai_reader.py
#
# 用法：./update.sh ["提交说明"]
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$HERE/../hotspot-topic-sop/scripts/sim_ai_reader.py"

[ -f "$SRC" ] || { echo "❌ 找不到源脚本：$SRC"; exit 1; }

cp "$SRC" "$HERE/sim_ai_reader.py"
echo "已同步：$SRC → $HERE/sim_ai_reader.py"

cd "$HERE"
if git diff --quiet && git diff --cached --quiet; then
  echo "没有变化，无需提交"
  exit 0
fi

git add -A
git commit -m "${1:-sync: 更新 sim_ai_reader.py}"
git push
echo "✅ 已推送"

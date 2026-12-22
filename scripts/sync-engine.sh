#!/usr/bin/env bash
# 抓取引擎单向同步（2026-12-22 评审 1′ 第③项）
#
# 铁律：抓取引擎的唯一真源是公开仓 feedmill/scripts/。
# 私有仓 kindleear-rss-push/scripts/ 里的同名脚本只是搬运副本，一律不许手改。
# 要改引擎，先改 feedmill，再跑本脚本把副本盖过去，最后重新生成 ENGINE_SHA256。
#
# 历史背景：2026-12 两仓 16 个同名脚本里有 8 个发生分叉（capture_sent 差 600+ 行），
# 线上跑公开仓、运维改私有仓，改完很久才发现没生效。本脚本即为堵这个洞。
#
# 用法：
#   ./scripts/sync-engine.sh /path/to/kindleear-rss-push
#   FEEDMILL=/other/feedmill ./scripts/sync-engine.sh /path/to/private

set -euo pipefail

SRC="${FEEDMILL:-$(cd "$(dirname "$0")/.." && pwd)}"
DST="${1:-}"
if [ -z "$DST" ]; then
  echo "用法: $0 <私有仓根目录>" >&2
  exit 2
fi
if [ ! -d "$DST/scripts" ]; then
  echo "目标不是仓库根：$DST" >&2
  exit 2
fi

# 9 个抓取引擎脚本 + 1 个台账检查器
FILES=(
  capture_feed.py
  capture_sent.py
  patch_window.py
  ledger_after.py
  window_gate.py
  apply_sources.py
  auto_fulltext.py
  reddit_capture.py
  sources_log.py
  check_sources.py
)

for f in "${FILES[@]}"; do
  if [ ! -f "$SRC/scripts/$f" ]; then
    echo "缺源文件 scripts/$f" >&2
    exit 1
  fi
  install -m 644 "$SRC/scripts/$f" "$DST/scripts/$f"
  echo "同步 $f"
done

# 重新生成哈希清单（路径统一取 scripts/xxx.py，与仓库相对路径一致）
( cd "$SRC" && sha256sum "${FILES[@]/#/scripts/}" > ENGINE_SHA256 )
echo "已重写 $SRC/ENGINE_SHA256"
echo "完成。两仓请分别 commit & push。"

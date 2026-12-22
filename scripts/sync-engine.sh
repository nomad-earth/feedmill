#!/usr/bin/env bash
# 抓取引擎漂移检查（2026-12-22 评审 1′ 第③项 · 修正版 v2）
#
# 为什么改版（2026-12-22 第三方审计 P0-1，已逐条实测确认）：
#   原版声称「10 个脚本单向同步、两仓一致」，实测不成立：
#   - capture_sent.py：私有 1850 行 / 公开 1253 行。私有独有 18 个顶层函数（含嵌套闭包共 27 个），含
#     _toc_polish / _toc_hierarchy / polish_bytes / translate / _split_zh /
#     _declutter / load_day_map / collect_titles（目录打磨与翻译）；公开独有
#     install_local_archive_dns_fallback。
#   - 两仓 deliver.yml 各自把「本仓」的 capture_sent.py 挂进容器当 sitecustomize.py
#     （各在「Deliver to Kindle」步骤的 capture_sent.py:/patch_site/sitecustomize.py 那一行；
#      不写行号因为插步骤就漂——182/275 实际已变 228/293），另分别挂 notes_inject.py（私有）
#     与 article_dedup.py（公开）。它们是两种投递实现，不是「一份真源 + 落后副本」。
#   - patch_window / ledger_after / window_gate / auto_fulltext 也在两仓投递链上，
#     且都分叉（ledger_after 私有 0 函数 vs 公开 7 函数，私有明显落后）。
#   所以整份覆盖 = 直接改投递行为，可能删掉私有仓独有的排版/翻译能力。
#
# 本版纪律（两类脚本分开管）：
#   抓取侧（共用，允许一致）：capture_feed.py / check_sources.py / reddit_capture.py /
#                             sources_log.py（共 4 个）
#   只报告不覆盖（apply_sources.py）：私有仓版 178 行含 12-20「同址多通道」与
#                             12-21「active 占位保护」两处修复；本仓 140 行是旧版且
#                             本仓 workflow 不调用它。按共用处理会把修复抹回旧版。
#   投递侧（分仓各自维护，禁止互相同步）：capture_sent.py / patch_window.py /
#                             ledger_after.py / window_gate.py / auto_fulltext.py /
#                             patch_*.py / notes_*.py / article_dedup.py
#
# 用法：
#   ./scripts/sync-engine.sh <私有仓根目录>           # 只打印漂移报告（默认，安全）
#   ./scripts/sync-engine.sh <私有仓根目录> --apply   # 仅把抓取侧 4 个覆盖到私有仓
#
# 退出码：0 = 抓取侧无漂移；1 = 有漂移

set -euo pipefail

SRC="${FEEDMILL:-$(cd "$(dirname "$0")/.." && pwd)}"
DST=""
APPLY=""
for a in "$@"; do
  case "$a" in
    --apply) APPLY=1 ;;
    -*) echo "未知参数 $a" >&2; exit 2 ;;
    *) DST="$a" ;;
  esac
done
if [ -z "$DST" ]; then
  echo "用法: $0 <私有仓根目录> [--apply]" >&2
  exit 2
fi
if [ ! -d "$DST/scripts" ]; then
  echo "目标不是仓库根：$DST" >&2
  exit 2
fi

SHARED=(capture_feed.py check_sources.py reddit_capture.py sources_log.py)
# apply_sources.py 只报告、绝不覆盖（2026-12-22 验收）：私有仓那份 178 行，
# 含 12-20「同址多通道」与 12-21「active 占位保护」两处修复（误删财新 879 的教训），
# 公开仓这份 140 行是旧的；且公开仓 workflows 根本不调用它。按 SHARED 处理会把修复抹掉。
PRIVATE_ONLY=(apply_sources.py)
DELIVERY=(capture_sent.py patch_window.py ledger_after.py window_gate.py auto_fulltext.py)

drift=0
echo "== 抓取侧（共用，允许一致）=="
for f in "${SHARED[@]}"; do
  s="$SRC/scripts/$f"; d="$DST/scripts/$f"
  if [ ! -f "$s" ] || [ ! -f "$d" ]; then
    echo "  MISSING $f"; drift=1; continue
  fi
  if cmp -s "$s" "$d"; then
    echo "  OK      $f"
  else
    drift=1
    printf "  DRIFT   %-18s 公开 %s 行 / 私有 %s 行，差异 " "$f" "$(wc -l <"$s" | tr -d ' ')" "$(wc -l <"$d" | tr -d ' ')"
    diff -u "$s" "$d" | grep -cE '^[+-][^+-]' || true
    if [ -n "$APPLY" ]; then
      install -m 644 "$s" "$d"
      echo "          → 已按 --apply 覆盖"
    fi
  fi
done

echo "== 只报告（私有仓独有且更新，禁止覆盖）=="
for f in "${PRIVATE_ONLY[@]}"; do
  s="$SRC/scripts/$f"; d="$DST/scripts/$f"
  if [ ! -f "$s" ] || [ ! -f "$d" ]; then echo "  MISSING $f"; continue; fi
  if cmp -s "$s" "$d"; then
    echo "  SAME    $f"
  else
    printf "  KEEP    %-18s 公开 %s 行 / 私有 %s 行（私有仓版含修复且公开仓不调用，永不覆盖）\n" "$f" "$(wc -l <"$s" | tr -d ' ')" "$(wc -l <"$d" | tr -d ' ')"
  fi
done

echo "== 投递侧（分仓各自维护，禁止覆盖）=="
for f in "${DELIVERY[@]}"; do
  s="$SRC/scripts/$f"; d="$DST/scripts/$f"
  if [ ! -f "$s" ] || [ ! -f "$d" ]; then echo "  MISSING $f"; continue; fi
  if cmp -s "$s" "$d"; then
    echo "  SAME    $f"
  else
    printf "  SPLIT   %-18s 公开 %s 行 / 私有 %s 行（各自挂进本仓投递容器，不得同步）\n" "$f" "$(wc -l <"$s" | tr -d ' ')" "$(wc -l <"$d" | tr -d ' ')"
  fi
done

echo
if [ -n "$APPLY" ]; then
  ( cd "$SRC" && sha256sum "${SHARED[@]/#/scripts/}" > ENGINE_SHA256 )
  echo "已重写 $SRC/ENGINE_SHA256（仅抓取侧 4 个，apply_sources 不在内）"
fi
if [ "$drift" -eq 0 ]; then echo "结论：抓取侧无漂移。"; else echo "结论：抓取侧存在漂移，见上。"; fi
exit "$drift"

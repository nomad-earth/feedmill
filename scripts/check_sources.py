#!/usr/bin/env python3
"""源清单一致性检查器。

为什么有这个脚本（2026-12-22）："源"的信息分散在 6 个落点 ——
  sources/registry.tsv           权威台账（status/名字/分类/备注）
  sources/registry.json          云端白名单 + 抓取参数（url/cap/keep_hours）
  sources/sites.json             站点解析器配置（parser/cn_fetch/base）
  sources/capture-plan-hourly.txt  小时档名单
  sources/capture-plan-light.txt   轻量档名单
  sources/capture-skip.txt         云端排除名单
六处各自表达同一件事的不同侧面，靠 id 字符串弱关联，没有任何校验。
历史上出过真故障：台账标 dropped 的源（fortune_magazine/huxiu/the_verge 等）
因为 json 里还留着，默认档照抓照写，feeds 一直在更新 —— "在台账里撤源"不生效。

用法：python3 scripts/check_sources.py [--strict]
  默认：有 error 也返回 0（只报）
  --strict：有 error 返回 1（CI 用，提交前拦）
"""
import csv, json, os, sys, glob

ROOT = os.environ.get("KE_REPO_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = os.path.join(ROOT, "sources")
ERRORS, WARNS = [], []


def norm(k):
    return (k or "").split(":", 1)[-1].replace("-", "_").strip().lower()


def load_plan(name):
    p = os.path.join(S, name)
    if not os.path.exists(p):
        return []
    raw = open(p, encoding="utf-8").read().replace("\n", ",")
    return [x.strip() for x in raw.split(",") if x.strip()]


def main():
    rows = list(csv.DictReader(open(os.path.join(S, "registry.tsv"), encoding="utf-8"), delimiter="\t"))
    reg = json.load(open(os.path.join(S, "registry.json"), encoding="utf-8"))
    sites = json.load(open(os.path.join(S, "sites.json"), encoding="utf-8"))
    js = {norm(k): (k, v) for k, v in list(reg.items()) + list(sites.items())}

    by_norm = {}
    for r in rows:
        by_norm.setdefault(norm(r["id"]), []).append(r)

    # E1 双 active 镜像：同一源多行都 active → 双抓/重复入册
    for n, rs in by_norm.items():
        act = [r for r in rs if r["status"] == "active"]
        if len(act) > 1:
            ERRORS.append("E1 双 active 镜像 %s: %s" % (n, [r["id"] for r in act]))

    # E2 json 有、台账完全无行（盲区：下线/统计都看不到）
    for n, (k, v) in js.items():
        if n not in by_norm:
            ERRORS.append("E2 台账无此行 %s（json 仍在跑）" % k)

    # W0 台账里的 id 全是 dropped/paused，但 json 里还留着（运行时已被 _apply_status_gate 拦住，
    # 文件本身属历史残留，建议清理，不再算 error）
    for n, rs in by_norm.items():
        if n in js and all(r["status"] != "active" for r in rs):
            WARNS.append("W0 台账已撤、json 残留（运行时已拦）: %s" % js[n][0])

    # E4 live_feed 是本机地址（云端必然失败）
    for r in rows:
        if any(x in (r.get("live_feed") or "") for x in ("127.0.0.1", "localhost", "host.docker.internal", "0.0.0.0")):
            ERRORS.append("E4 live_feed 为本机地址 %s: %s" % (r["id"], r["live_feed"][:60]))

    # E5 plan 名单引用了台账里不存在或非 active 的 id（会静默空跑）
    for plan in ("capture-plan-hourly.txt", "capture-plan-light.txt", "capture-skip.txt"):
        for pid in load_plan(plan):
            rs = by_norm.get(norm(pid), [])
            if not rs:
                ERRORS.append("E5 %s 引用台账无此 id: %s" % (plan, pid))
            elif all(r["status"] != "active" for r in rs):
                ERRORS.append("E5 %s 引用非 active 源: %s" % (plan, pid))

    # W1 命名风格：连字符 vs 下划线（同一批政务源两种写法，会造成假冲突/难对账）
    for n, rs in by_norm.items():
        for r in rs:
            if "-" in r["id"].split(":", 1)[-1]:
                WARNS.append("W1 id 含连字符（新源统一用下划线）: %s" % r["id"])

    # W2 active 且 feed 是本机地址、live_feed 为空 → 云端不抓，只能本机跑（设计使然，需知情）
    for r in rows:
        if r["status"] == "active" and not (r.get("live_feed") or "").strip():
            if any(x in r["feed"] for x in ("127.0.0.1", "localhost", "host.docker.internal")):
                WARNS.append("W2 仅本机可抓（云端跳过）: %s" % r["id"])

    # W3 paused 但 live_feed 非空（备胎候选，playbook 要求留空防双抓）
    for r in rows:
        if r["status"] == "paused" and (r.get("live_feed") or "").strip():
            WARNS.append("W3 paused 仍留 live_feed（确认不会被 --all-active 抓）: %s" % r["id"])

    # W4 dropped 但 feeds/ 仍有产物（历史残留，不算错，但要知道）
    for r in rows:
        if r["status"] == "dropped":
            for f in glob.glob(os.path.join(ROOT, "feeds", "*%s*.xml" % r["id"].replace(":", "_"))):
                WARNS.append("W4 dropped 源仍有归档文件: %s" % os.path.basename(f))

    # E6 同一 URL 对应多行不同状态：闸门按 id 判，换 id 就能绕开暂停/撤源裁决
    def ukey(u):
        u = (u or "").strip().lower().split("#")[0]
        if "://" in u:
            u = u.split("://", 1)[1]
        return u.rstrip("/").rstrip()

    seen = {}
    for r in rows:
        for col in ("feed", "live_feed"):
            k = ukey(r.get(col) or "")
            if not k or any(x in k for x in ("127.0.0.1", "localhost", "host.docker.internal", "0.0.0.0")):
                continue
            seen.setdefault(k, []).append((r["id"], r["status"]))
    for k, lst in seen.items():
        st_of = {}
        for i, st in lst:
            st_of.setdefault(i, st)
        ids = sorted(st_of)
        if len(ids) < 2:
            continue
        act = [i for i in ids if st_of[i] == "active"]
        oth = [(i, st_of[i]) for i in ids if st_of[i] != "active"]
        if len(act) > 1:
            ERRORS.append("E6 同一 URL 双 active（真双抓）: %s %s" % (k[:70], act))
        elif act and oth:
            WARNS.append("W5 同 URL 跨状态（id 迁移残留，需确认旧 id 已真撤）: %s active=%s 非active=%s" % (k[:60], act, oth))

    print("台账 %d 行 / json %d 条 | 状态: %s" % (
        len(rows), len(js),
        {s: sum(1 for r in rows if r["status"] == s) for s in ("active", "dropped", "paused")}))
    print("\n== 错误 %d ==" % len(ERRORS))
    for e in ERRORS:
        print("  " + e)
    print("\n== 警告 %d ==" % len(WARNS))
    for w in WARNS[:40]:
        print("  " + w)
    if len(WARNS) > 40:
        print("  ... 其余 %d 条略" % (len(WARNS) - 40))
    if ERRORS and "--strict" in sys.argv:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

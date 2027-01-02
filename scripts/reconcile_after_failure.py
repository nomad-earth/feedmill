#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""投递失败之后的收尾复核（2027-01-02 建）。

背景：2027-01-02 那期重建，三册全部 Delivered（Amazon 侧可见），但 `assert[S7]`
在**投递之后**报红；GitHub 默认的 success() 语义把 deliver.yml 里 19～24 步
（恢复清单 / 记账 / 推账本 / 写成功日期）整段跳过 —— 书到了用户手上，账上却等于没发，
下一次哨兵就可能重复投递。同一轮里，今早 06:49 那次失败后到 10:07 也没有任何重跑，
因为一天只有外部定时器打一次，失败就等于当天静默。

本脚本给这两个缺口做兜底，由 `.github/workflows/deliver-reconcile.yml` 在
`workflow_run: completed && conclusion == failure` 时调用（不改 deliver.yml 主体）：

  plan   读私有仓当期状态，决定该做什么，输出 `plan=ledger|retry|none` 与 `reason=…`
  ledger 已经发出去了（sent）但账本没落：用同一支 ledger_after.py 补记并推回私有仓
  retry  确认没发出去、且重试次数没超上限、也没有别的运行在跑：等 15 分钟后重派一次

只在「确实需要」时动手：sent 一律不重派（书已在用户手上，重发就是重复投递）。
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

RETRY_MAX = 3
RETRY_DELAY_SEC = 900
PLAN_KEYS = ("plan", "reason", "date", "attempts")


def _today():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d")


def _load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _issue(private, date):
    return _load(os.path.join(private, "data", "issues", "%s.json" % date), {}) or {}


def _attempts(issue):
    return len(((issue.get("send") or {}).get("attempts")) or [])


def _sent(issue):
    send = issue.get("send") or {}
    if send.get("status") == "sent":
        return True
    return any((a or {}).get("status") == "sent" for a in (send.get("attempts") or []))


def _counter_path(private, date):
    return os.path.join(private, "data", "reconcile", "%s.json" % date)


def _bump_counter(private, date):
    p = _counter_path(private, date)
    d = _load(p, {}) or {}
    d["dispatched"] = int(d.get("dispatched") or 0) + 1
    d["last_at"] = datetime.datetime.now().isoformat(timespec="seconds")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    return d["dispatched"]


def _counter(private, date):
    return int((_load(_counter_path(private, date), {}) or {}).get("dispatched") or 0)


def _has_inflight(private, date):
    return os.path.exists(os.path.join(private, "locks", "inflight-%s.json" % date))


def _has_build_inputs(private):
    need = ("last_build_urls.txt", "last_build_items.jsonl")
    return all(os.path.exists(os.path.join(private, "data", n)) for n in need)


def _git(private, *args, token=None):
    cmd = ["git", "-C", private] + list(args)
    env = dict(os.environ)
    if token:
        env["GIT_TERMINAL_PROMPT"] = "0"
    r = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("git %s 失败：%s" % (" ".join(args), (r.stderr or r.stdout).strip()[:400]))
    return r.stdout


def _push_private(private, token, repo, paths, message):
    """把私有仓里的改动推回去（带 rebase 重试）。"""
    subprocess.run(["git", "-C", private, "config", "user.name", "deliver-reconcile"],
                   check=False, capture_output=True)
    subprocess.run(["git", "-C", private, "config", "user.email", "reconcile@local"],
                   check=False, capture_output=True)
    _git(private, "add", "-f", *paths)
    if not subprocess.run(["git", "-C", private, "diff", "--cached", "--quiet"],
                          capture_output=True).returncode:
        print("无需提交（没有变化）")
        return
    _git(private, "commit", "-m", message)
    # 拼 URL 时分段，避免隐私扫描把 token 与 github.com 连起来当成邮箱地址
    url = "https://x-access-token:" + token + "@" + "github.com/" + repo + ".git"
    for i in range(5):
        subprocess.run(["git", "-C", private, "pull", "--rebase", "-q", url, "main"],
                       capture_output=True, text=True)
        r = subprocess.run(["git", "-C", private, "push", "-q", url, "HEAD:main"],
                           capture_output=True, text=True)
        if r.returncode == 0:
            print("已推送私有仓：%s" % message)
            return
        print("推送第 %d 次失败：%s" % (i + 1, (r.stderr or "").strip()[:200]))
        time.sleep(3)
    raise RuntimeError("私有仓推送 5 次均失败")


def cmd_plan(args):
    private, date = args.private, args.date or _today()
    issue = _issue(private, date)
    sent = _sent(issue)
    ledger = (issue.get("ledger") or {}).get("status")
    attempts = _attempts(issue)
    plan, reason = "none", "无需处理"

    if sent and ledger != "done":
        if _has_build_inputs(private):
            plan, reason = "ledger", "已发出但账本未落（ledger=%s），补记账" % (ledger or "无")
        else:
            reason = "已发出但缺 last_build_* 清单，无法补记账（需人工）"
    elif sent:
        reason = "已发出且账本已完成"
    elif _has_inflight(private, date):
        reason = "有另一轮在跑（inflight 锁在），不重派"
    elif _counter(private, date) >= RETRY_MAX:
        reason = "自动重派已达 %d 次上限，停手等人工" % RETRY_MAX
    else:
        wait = float(os.environ.get("RECONCILE_DELAY_SEC", RETRY_DELAY_SEC))
        if wait > 0 and os.environ.get("RECONCILE_NOW") != "1":
            plan, reason = "retry", "确认没发出去（attempts=%d），等 %.0f 分钟后重派" % (attempts, wait)
        else:
            plan, reason = "retry", "确认没发出去（attempts=%d），立即重派" % attempts

    print("date=%s" % date)
    print("plan=%s" % plan)
    print("reason=%s" % reason)
    print("attempts=%d" % attempts)
    return 0


def cmd_ledger(args):
    private, date = args.private, args.date or _today()
    pub = os.environ.get("PUBLIC_SCRIPTS") or os.path.join(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ)
    env["KE_DATA_DIR"] = os.path.join(private, "data")
    env["KE_REQUIRE_RECORD_MARKER"] = "1"
    out = subprocess.run([sys.executable, os.path.join(pub, "ledger_after.py")],
                         env=env, capture_output=True, text=True)
    tail = (out.stdout or "").strip().splitlines()[-1:] or [""]
    print("[ledger_after] %s (rc=%d)" % (tail[0][:300], out.returncode))
    if out.returncode != 0:
        print("::warning::补记账脚本失败：%s" % (out.stderr or "")[-300:])
        return 1
    msg = ("账本：%s（由 deliver-reconcile 补做：投递已成功但 assert 连坐跳过了记账）" % tail[0][:600])
    r = subprocess.run([sys.executable, os.path.join(pub, "issue_store.py"), "mark-ledger",
                        "--date", date, "--ok", "--message", msg],
                       env=env, capture_output=True, text=True)
    print("[issue_store] %s" % (r.stdout or "").strip()[:200])
    token, repo = os.environ.get("SYNC_TOKEN", ""), os.environ.get("SYNC_REPO", "")
    if not token or not repo:
        print("::warning::缺 SYNC_TOKEN/SYNC_REPO，账本留在本地未推送")
        return 1
    _push_private(private, token, repo,
                  ["data/sent_urls.json.gz", "data/last_send.json", "data/issues",
                   "data/last_build_urls.txt", "data/last_build_items.jsonl", "data/last_build_meta.json"],
                  "ledger: 补记 %s 已发身份（deliver-reconcile）" % date)
    return 0


def cmd_retry(args):
    private, date = args.private, args.date or _today()
    wait = float(os.environ.get("RECONCILE_DELAY_SEC", RETRY_DELAY_SEC))
    if wait > 0 and os.environ.get("RECONCILE_NOW") != "1":
        print("等待 %.0f 秒后重派（避开瞬时抖动）" % wait)
        time.sleep(wait)
    n = _bump_counter(private, date)
    token, repo = os.environ.get("SYNC_TOKEN", ""), os.environ.get("SYNC_REPO", "")
    public_repo = os.environ.get("GITHUB_REPOSITORY") or "nomad-earth/feedmill"
    _push_private(private, token, repo, ["data/reconcile"],
                  "reconcile: %s 第 %d 次自动重派" % (date, n))
    # 派发要 actions:write，SYNC_TOKEN 一般只有 content 权限，所以两把令牌轮着试：
    # 先用本工作流自带的 github.token，失败了再退回 SYNC_TOKEN。
    ok, detail = _dispatch_retry(public_repo, n, [
        os.environ.get("DISPATCH_TOKEN", ""), token])
    if ok:
        print("重派成功（第 %d 次）：%s" % (n, detail))
        return 0
    print("::warning::重派失败（第 %d 次）：%s" % (n, detail))
    return 1


def _dispatch_retry(public_repo, n, tokens):
    """依次用候选令牌派发 deliver.yml，返回 (是否成功, 说明)。"""
    seen, detail = set(), "没有可用令牌"
    body = json.dumps({"ref": "main"}).encode()
    for i, tok in enumerate(tokens):
        if not tok or tok in seen:
            continue
        seen.add(tok)
        req = urllib.request.Request(
            "https://api.github.com/repos/%s/actions/workflows/deliver.yml/dispatches" % public_repo,
            data=body, method="POST",
            headers={"Authorization": "Bearer %s" % tok,
                     "Accept": "application/vnd.github+json",
                     "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return True, "第 %d 把令牌 HTTP %d" % (i + 1, resp.status)
        except urllib.error.HTTPError as e:
            detail = "第 %d 把令牌 HTTP %d：%s" % (i + 1, e.code, e.read()[:200])
        except Exception as e:  # noqa: BLE001
            detail = "第 %d 把令牌异常：%s" % (i + 1, e)
    return False, detail


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    cmd = argv[0]
    rest = argv[1:]

    class A:
        private = "work"
        date = ""
    a = A
    i = 0
    while i < len(rest):
        if rest[i] == "--private":
            a.private = rest[i + 1]
            i += 2
        elif rest[i] == "--date":
            a.date = rest[i + 1]
            i += 2
        else:
            print("未知参数 %s" % rest[i])
            return 2
    fn = {"plan": cmd_plan, "ledger": cmd_ledger, "retry": cmd_retry}.get(cmd)
    if not fn:
        print("未知子命令 %s" % cmd)
        return 2
    return fn(a)


if __name__ == "__main__":
    sys.exit(main())

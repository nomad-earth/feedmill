#!/usr/bin/env python3
"""跨仓投递互斥锁（2026-12-22 审计 P0-2 处置，方案 B）。

问题：公开仓 deliver.yml 与私有仓 deliver.yml 各有一套 concurrency group，
GitHub 的 concurrency 作用域只在单仓库内排队，跨仓不生效；两套又都靠
「昨天/今天」的成功日期标记去重，在「读到未投 → 投递 30-70 分钟 → 写标记」
这个窗口里，两仓可能同时判为「今天还没发」并各投一封。

做法：投递前在**私有数据仓**抢一个锁文件，抢不到就跳过。
锁路径 locks/inflight-<issue_date>.json（不放 logs/，因为两仓 Heartbeat 的
`git add -A data logs` 会把 logs/ 里的文件提交进 git，锁一旦入库就永久占位）。

抢锁原语：GitHub contents API 的 PUT 不带 sha —— 文件不存在返回 201，
已存在返回 422。422 由服务端保证原子性，可直接当 CAS 使用。

锁内容：{"run_id","repo","started_at","issue_date"}
超时接管：超过 --ttl 分钟（默认 150）的旧锁，带 sha 覆盖并打 ::warning::。
释放：仅当锁内 run_id == 自己的 run_id 才 DELETE，避免删掉别人刚接管的锁。

CLI：
  inflight_lock.py acquire --repo O/R --issue-date 2026-12-22 --run-id 123 \
      --repo-name nomad-earth/feedmill [--token T] [--ttl 150]
  返回 0=持有锁 / 2=被占用（调用方应跳过投递）/ 1=错误
  inflight_lock.py release --repo O/R --issue-date 2026-12-22 --run-id 123 [--token T]
"""
import argparse
import base64
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.request

API = "https://api.github.com/repos/%s/contents/%s"


def _request(repo, path, token, method="GET", data=None, tries=3):
    """带重试：仅对网络层错误重试，HTTP 4xx/5xx 原样抛给调用方判断。"""
    url = API % (repo, path)
    headers = {"Authorization": "Bearer " + token,
               "Accept": "application/vnd.github+json"}
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=body, method=method, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError:
            raise
        except Exception as e:  # URLError / SSL / 超时
            last = e
            if i < tries - 1:
                time.sleep(2)
    raise last


def _get(repo, path, token):
    try:
        _, body = _request(repo, path, token)
        return base64.b64decode(body["content"]).decode("utf-8", "replace"), body.get("sha")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return "", None
        raise


def _lock_path(issue_date):
    return "locks/inflight-%s.json" % issue_date


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _token(explicit):
    return explicit or os.environ.get("LOCK_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""


# ---------------------------------------------------------------- 投递优先权（A 方案，2026-12-31）
# 背景：两个仓各自挂自己的 scripts/capture_sent.py 出书，两份早已漂移——公开仓这份停在
# 12-18 前后，既没有「源必入册」占位（零条源整节消失，12-31 实测 157 个源无声缺席），
# 也没有 12-25 的命名识别修复。cron 3,33 每半小时一枪，永远抢在私仓 06:07 那枪前面，
# 于是「谁先发」决定了书的形态，占位修好了也到不了成品里。
#
# 用户 12-31 拍板 A 方案：**私仓优先，公开仓只兜底**。
#
# 2027-01-01 修：原来「北京 07:40 前钟表让位」，前提是私仓那枪真的会来；实测并不成立——
# 私仓 deliver.yml 的 GitHub schedule 常年不按时触发（12-31 那天 priv 全天没有一次
# 22:07Z/22:37Z 的定时运行），兜底 nudge 又挂在私仓 capture-feed 上，而它从 12-21 起
# 就没再跑过。结果 01-01 06:07 cron-job.org 打到本仓，本仓照着规则让位、私仓没来，
# 用户一封信都没收到（logs/last-success-date.txt 停在 12-31）。
# 所以让位不再看钟，改看**证据**：私仓今天有没有投递真的在跑（queued/in_progress）
# 或已经跑成功。看不到这类证据就本仓照发；宁可发的是公开仓版本，也不能整封消失。
#
# 落在 lock 模块而不是 workflow 里，是因为本机 gh 令牌没有 workflow scope（写不进
# .github/workflows），而这里本来就是「现在能不能发」的唯一闸口。两条护栏：
#   1. 只对公开仓生效（repo_name 末段必须是 feedmill）——将来若有人把本文件同步回私仓，
#      也不会把私仓自己也拦住，变成两边都不发。
#   2. 只拦「自动档」：check_success 且非 force，且没带 WINDOW_INPUT / CONFIRM_INPUT
#      （补发、手动窗口、test 都是人明确要发，一律不拦）。
DEFER_REPO_BASENAMES = ("feedmill",)
# 2027-01-01 事故后：默认关闭让位（0 = 不让位，本仓照发）。
# 原因：私仓的出版社这条链必须跑在本机 self-hosted runner（私有仓托管分钟数按量计费、12-16 已耗尽），
# 一旦这台 Mac 睡了 / Docker 没起，私仓就不出书；而公开仓是公共仓库，Actions 分钟免费、跑在云端，
# 是唯一不依赖本机的投递方。让位把「唯一不依赖本机的投递方」在关键时刻关掉了，等于两边都可能不发。
# 现在改成：公开仓默认发；真要让位（例如私仓短暂在跑）时显式设 KE_DEFER_UNTIL_HHMM=740，
# 且仍然只认「私仓今天确实在跑」这一条证据。
DEFER_UNTIL_HHMM = int(os.environ.get("KE_DEFER_UNTIL_HHMM", "0"))  # 北京时间 HHMM，0=不让位
# 晚于这个钟点还没看到私仓动静，就不再等（私仓 schedule 可能延迟数小时，
# 但 07:40 之后本仓本来就照发，这里只用来给「等证据」兜一个上限）。
DEFER_EVIDENCE_SINCE_HHMM = int(os.environ.get("KE_DEFER_SINCE_HHMM", "0"))

RUNS_API = ("https://api.github.com/repos/%s/actions/workflows/deliver.yml/runs"
            "?created=%s&per_page=20")


def _priv_deliver_state(repo, token):
    """私仓今天有没有投递在跑 / 已跑成 —— 让位判定唯一的依据。

    返回 "running"（在跑，别抢）/ "ok"（已发成，本仓后面自然会跳过）/ ""（没证据）。
    任何异常一律返回 ""：宁可本仓多看一眼锁、也不能把「没人发」当成「私仓在发」。
    """
    if not repo or not token:
        return ""
    try:
        import urllib.parse as _up
        cst_now = _now() + datetime.timedelta(hours=8)
        since_cst = cst_now.replace(hour=0, minute=0, second=0, microsecond=0) \
            + datetime.timedelta(minutes=DEFER_EVIDENCE_SINCE_HHMM % 60,
                                 hours=DEFER_EVIDENCE_SINCE_HHMM // 100)
        since = (since_cst - datetime.timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
        url = RUNS_API % (repo, _up.quote(">=" + since, safe=""))
        req = urllib.request.Request(url, headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
        })
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read() or b"{}")
        for run in (data.get("workflow_runs") or []):
            status = (run.get("status") or "").lower()
            if status in ("queued", "in_progress", "pending", "waiting", "requested"):
                return "running"
            if status == "completed" and (run.get("conclusion") or "") == "success":
                return "ok"
        return ""
    except Exception:
        return ""


def _defer_reason(repo_name, repo="", token=""):
    try:
        if not DEFER_UNTIL_HHMM:
            return ""
        base = str(repo_name or "").split("/")[-1].strip().lower()
        if base not in DEFER_REPO_BASENAMES:
            return ""
        if (os.environ.get("WINDOW_INPUT") or "").strip():
            return ""
        if (os.environ.get("CONFIRM_INPUT") or "").strip():
            return ""
        cst = _now() + datetime.timedelta(hours=8)
        if int(cst.strftime("%H%M")) >= DEFER_UNTIL_HHMM:
            return ""
        state = _priv_deliver_state(repo, token)
        if state == "running":
            return "私仓今日投递在跑（北京 %s）" % cst.strftime("%H:%M")
        if state == "ok":
            return ""     # 已发成，后面 check_success 读到标记自然会跳过
        return ""         # 看不到私仓动静 → 本仓照发，不许整封消失
    except Exception:
        return ""


def acquire(repo, token, issue_date, run_id, repo_name, ttl_min=150,
            check_success=False, force=False):
    """返回 (code, msg)：0 持有锁，2 被占用，3 抢到但已送达（已释放），1 错误。

    check_success=True 时，抢到锁后会再读一次 logs/last-success-date.txt：
    另一仓可能恰好在抢锁前投完并写了标记，此时释放锁并返回 3（跳过）。
    force=True 跳过这次复查（补发/重发语义：明确要再发一封）。

    另有投递优先权：公开仓在北京 07:40 前的自动档一律让位私仓（见 _defer_reason），
    返回 3（语义同「不必再发」），不抢锁、不写任何状态。
    """
    if check_success and not force:
        _why = _defer_reason(repo_name, repo, token)
        if _why:
            return 3, "A 方案让位：%s，优先等私仓发信（本仓 07:40 后兜底）" % _why
    path = _lock_path(issue_date)
    now = _now()
    payload = {"run_id": str(run_id), "repo": repo_name,
               "started_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
               "issue_date": issue_date}
    content = base64.b64encode(
        json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    body = {"message": "lock: inflight %s by %s" % (issue_date, repo_name),
            "content": content}

    def put(extra=None):
        merged = dict(body)
        if extra:
            merged.update(extra)
        return _request(repo, path, token, "PUT", merged)

    got = False
    try:
        put()
        got = True
    except urllib.error.HTTPError as e:
        if e.code != 422:
            raise
    if got:
        if check_success and not force:
            try:
                succ = _get(repo, "logs/last-success-date.txt", token)[0].strip()
            except Exception:
                succ = ""
            if succ == issue_date:
                release(repo, token, issue_date, run_id)
                return 3, "抢到锁后复查：%s 已有成功记录 → 释放锁并跳过" % issue_date
        return 0, "抢到投递锁 %s（owner=%s）" % (path, repo_name)

    text, sha = _get(repo, path, token)
    try:
        lock = json.loads(text)
    except Exception:
        lock = {}
    started = lock.get("started_at", "")
    try:
        st = datetime.datetime.strptime(started, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)
        age = (now - st).total_seconds() / 60.0
    except Exception:
        age = float("inf")

    owner = lock.get("repo", "?")
    if str(lock.get("run_id")) == str(run_id):
        return 0, "锁已由本 run 持有（重复执行）%s" % path
    if age >= ttl_min:
        try:
            put({"sha": sha})
            return 0, "::warning::接管超时锁（原 owner=%s started=%s 已 %.0f 分钟）" % (
                owner, started, age)
        except urllib.error.HTTPError as e2:
            if e2.code in (409, 422):
                return 2, "接管失败，锁被他人抢先（owner=%s）" % owner
            raise
    return 2, "锁被占用（owner=%s started=%s 已 %.0f 分钟）" % (owner, started, age)


def release(repo, token, issue_date, run_id):
    """仅当锁内 run_id 属于自己才删。返回 (code, msg)。"""
    path = _lock_path(issue_date)
    text, sha = _get(repo, path, token)
    if not sha:
        return 0, "无锁可释放（%s）" % path
    try:
        lock = json.loads(text)
    except Exception:
        lock = {}
    if str(lock.get("run_id")) != str(run_id):
        return 0, "锁不属于本 run（owner=%s run=%s），不删" % (
            lock.get("repo"), lock.get("run_id"))
    try:
        _request(repo, path, token, "DELETE",
                 {"message": "lock: release %s by %s" % (issue_date, run_id),
                  "sha": sha})
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return 0, "锁已不存在（%s）" % path
        raise
    return 0, "已释放锁 %s" % path


def main(argv=None):
    ap = argparse.ArgumentParser(description="跨仓投递互斥锁")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("acquire", help="抢锁")
    a.add_argument("--repo", required=True, help="锁所在仓库 owner/name（私有数据仓）")
    a.add_argument("--issue-date", required=True)
    a.add_argument("--run-id", required=True)
    a.add_argument("--repo-name", required=True, help="调用方仓库 owner/name")
    a.add_argument("--ttl", type=int, default=150)
    a.add_argument("--check-success", action="store_true",
                   help="抢到锁后复查 last-success-date，已投则释放并返回 3")
    a.add_argument("--force", action="store_true", help="跳过复查（补发语义）")
    a.add_argument("--token", default="")

    r = sub.add_parser("release", help="释放锁")
    r.add_argument("--repo", required=True)
    r.add_argument("--issue-date", required=True)
    r.add_argument("--run-id", required=True)
    r.add_argument("--token", default="")

    args = ap.parse_args(argv)
    token = _token(args.token)
    if not token:
        print("::error::缺少 token（--token 或 LOCK_TOKEN / GITHUB_TOKEN）")
        return 1
    try:
        if args.cmd == "acquire":
            code, msg = acquire(args.repo, token, args.issue_date,
                                args.run_id, args.repo_name, args.ttl,
                                check_success=args.check_success,
                                force=args.force)
        else:
            code, msg = release(args.repo, token, args.issue_date, args.run_id)
    except Exception as e:
        print("::error::锁操作失败：%s" % e)
        return 1
    print(msg)
    if code == 2:
        print("→ 本次跳过投递（另一仓持有锁）")
    elif code == 3:
        print("→ 本次跳过投递（已送达）")
    return code


if __name__ == "__main__":
    sys.exit(main())

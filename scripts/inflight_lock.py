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


def acquire(repo, token, issue_date, run_id, repo_name, ttl_min=150,
            check_success=False, force=False):
    """返回 (code, msg)：0 持有锁，2 被占用，3 抢到但已送达（已释放），1 错误。

    check_success=True 时，抢到锁后会再读一次 logs/last-success-date.txt：
    另一仓可能恰好在抢锁前投完并写了标记，此时释放锁并返回 3（跳过）。
    force=True 跳过这次复查（补发/重发语义：明确要再发一封）。
    """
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

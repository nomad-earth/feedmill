#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""兜底哨兵：抓取工作流每次跑完，顺手看一眼「今天送到了没有」，没送就补一次投递。

2027-01-02 事故：06:07 那次投递构建失败（正文链接 netloc 带全角标点，convert_book
整本判失败），锁在 06:49 释放后，到 07:38 没有任何哨兵再跑一次 —— 公开仓 deliver.yml
只挂 GitHub 自己的 cron（"3,33 * * * *"），实测长期不触发；外部定时器只打 capture
和私有仓 deliver。结果：一次构建失败 = 当天彻底静默，只能靠人工补发通道救回。

本脚本不判断「能不能发」（那是 deliver.yml gate + inflight_lock 的职责，它会抢锁、
按当日去重），只负责「有没有人再去看一眼」，三类护栏都在这里：
  1. 冷却：距上一次投递运行开始不足 SENTINEL_MIN_GAP_MIN 分钟 → 不补；
  2. 上限：今天已经失败 SENTINEL_MAX_FAILS 次 → 停止自动重试，只留告警（防止无脑烧分钟）；
  3. 让位：今天已经有运行在排队/在跑、或跳仓锁未超时 → 不补。

每条决策都会打一行 ::notice::（title=sentinel），运行页上不用登录也能看到这次是
「已送达跳过」还是「补投了一次」，这也是这条链的自证方式。

环境变量：
  SYNC_TOKEN       读写私有数据仓（跟 capture 其它步骤同一个）
  SYNC_REPO        owner/repo（私有数据仓）
  GITHUB_TOKEN     同仓 dispatch 用（需要 actions: write）
  GITHUB_REPOSITORY  owner/repo（Actions 自动提供）
可选：
  SENTINEL_MIN_GAP_MIN   默认 25
  SENTINEL_MAX_FAILS     默认 3
  SENTINEL_WORKFLOW      默认 deliver.yml
  SENTINEL_DRY_RUN=1     只打印决策，不真 dispatch

退出码恒为 0：这一步永远不许拖垮抓取。
"""
import base64
import datetime
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"
TZ = datetime.timezone(datetime.timedelta(hours=8))


def say(msg, notice=True):
    """打印决策，同时上一条 ::notice:: 注解（运行页无登录也能核对）。"""
    print("[sentinel] " + msg)
    if notice:
        print("::notice title=sentinel::" + msg.replace("\n", " ")[:400])


def _req(url, token, method="GET", data=None, tries=2):
    body = None
    headers = {"Accept": "application/vnd.github+json",
               "Authorization": "Bearer " + token}
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    last = None
    for i in range(tries):
        try:
            r = urllib.request.Request(url, data=body, method=method, headers=headers)
            with urllib.request.urlopen(r, timeout=30) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as e:
            return e.code, {"error": str(e)}
        except Exception as e:      # URLError / 超时
            last = e
    return 0, {"error": repr(last)}


def _priv_text(repo, path, token):
    code, body = _req("%s/repos/%s/contents/%s" % (API, repo, path), token)
    if code != 200:
        return None
    try:
        return base64.b64decode(body["content"]).decode("utf-8", "replace")
    except Exception:
        return None


def _tail_reason(repo, token, limit=400):
    """从投递日志尾部捞一条失败原因，写进哨兵记录，方便人回看。"""
    text = _priv_text(repo, "logs/last-deliver-tail.log", token) or ""
    keep = []
    for line in text.splitlines():
        low = line.lower()
        if ("failed" in low or "error" in low or "::error" in low) and len(line) < 500:
            keep.append(line.strip())
    return (" | ".join(keep[-2:])[:limit]) if keep else ""


def main():
    try:
        priv = os.environ.get("SYNC_REPO", "").strip()
        stoken = os.environ.get("SYNC_TOKEN", "").strip()
        gtoken = os.environ.get("GITHUB_TOKEN", "").strip()
        repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
        wf = os.environ.get("SENTINEL_WORKFLOW", "deliver.yml").strip()
        gap_min = int(os.environ.get("SENTINEL_MIN_GAP_MIN", "25"))
        max_fails = int(os.environ.get("SENTINEL_MAX_FAILS", "3"))
        dry = os.environ.get("SENTINEL_DRY_RUN", "") == "1"

        if not (priv and stoken and gtoken and repo):
            say("缺环境变量（SYNC_REPO/SYNC_TOKEN/GITHUB_TOKEN/GITHUB_REPOSITORY），跳过")
            return 0

        now = datetime.datetime.now(TZ)
        today = now.strftime("%Y-%m-%d")
        say("北京时间 %s 开始判定（数据仓=%s，令牌已注入）"
            % (now.strftime("%Y-%m-%d %H:%M"), priv))

        if now.hour < 6:
            say("未到投递点（<06:00），不补")
            return 0

        succ = (_priv_text(priv, "logs/last-success-date.txt", stoken) or "").strip()
        if succ == today:
            say("今天已送达（%s），不补" % succ)
            return 0
        say("今天尚未送达：last-success=%r" % (succ or "空"))

        # 私有仓的跳仓锁：有活锁就不揉和（TTL 150 分钟，与 inflight_lock 一致）
        lock = _priv_text(priv, "locks/inflight-%s.json" % today, stoken)
        if lock:
            started = ""
            try:
                started = json.loads(lock).get("started_at", "")
                st = datetime.datetime.strptime(started, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=datetime.timezone.utc)
                age = (datetime.datetime.now(datetime.timezone.utc) - st).total_seconds() / 60.0
            except Exception:
                age = 999
            if age < 150:
                say("投递锁被占用（%s 起，%.0f 分钟前），不补" % (started, age))
                return 0

        # 本仓 deliver 今天的运行状况
        code, body = _req("%s/repos/%s/actions/workflows/%s/runs?per_page=30"
                          % (API, repo, wf), gtoken)
        if code != 200:
            say("读不到本仓投递运行列表（HTTP %s），为免重复不补" % code)
            return 0
        runs = body.get("workflow_runs") or []
        today_runs, fails, latest = [], 0, None
        for r in runs:
            # created_at 是 UTC，必须换算成北京时间再比日期（否则 07:57 CST 会被算到前一天）
            cst_day = ""
            try:
                cst_day = datetime.datetime.strptime(r.get("created_at") or "",
                                                     "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=datetime.timezone.utc).astimezone(TZ).strftime("%Y-%m-%d")
            except Exception:
                cst_day = ""
            if cst_day == today:
                today_runs.append(r)
                if (r.get("conclusion") or "") == "failure":
                    fails += 1
            if latest is None and r.get("created_at"):
                latest = r
        for r in runs:
            if (r.get("status") or "") in ("queued", "in_progress", "pending",
                                           "waiting", "requested"):
                say("已有运行在排队/在跑（id=%s），不补" % r.get("id"))
                return 0

        if latest:
            try:
                t0 = datetime.datetime.strptime(latest["created_at"],
                                                "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=datetime.timezone.utc)
                mins = (datetime.datetime.now(datetime.timezone.utc) - t0).total_seconds() / 60.0
            except Exception:
                mins = 999
            if mins < gap_min:
                say("距上次运行仅 %.0f 分钟（冷却 %d 分钟），不补" % (mins, gap_min))
                return 0
        say("今天投递运行 %d 次，其中失败 %d 次" % (len(today_runs), fails))
        if fails >= max_fails:
            say("今天已失败 %d 次（上限 %d），停止自动重试；请人工看原因：%s"
                % (fails, max_fails, _tail_reason(priv, stoken)))
            return 0

        reason = _tail_reason(priv, stoken)
        if reason:
            say("上次失败原因（投递日志尾部）：%s" % reason, notice=False)

        if dry:
            say("DRY-RUN：本该 dispatch %s" % wf)
            return 0

        code, body = _req("%s/repos/%s/actions/workflows/%s/dispatches" % (API, repo, wf),
                          gtoken, method="POST", data={"ref": "main"})
        if code in (204, 201, 200):
            say("已 dispatch %s（今天未送达，第 %d 次补投）" % (wf, fails + 1))
        else:
            say("dispatch 失败 HTTP %s %s" % (code, str(body)[:200]))
        return 0
    except Exception as e:
        say("异常但吞掉：%r" % e)
        return 0


if __name__ == "__main__":
    sys.exit(main())

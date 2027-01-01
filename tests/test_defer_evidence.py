"""A 方案让位判定：只看证据，不看钟（2027-01-01 事故回归）。

事故现场：01-01 06:07 cron-job.org 打到公开仓，公开仓按「07:40 前一律让位」退出，
而私仓 deliver 的 GitHub schedule 当天一次都没触发 → 用户一封信都没收到。
这里锁死修正后的语义：只有看到私仓真的在跑才让位；看不到就本仓照发。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import inflight_lock as L  # noqa: E402


def _freeze_at(monkeypatch, hhmm):
    """把「现在」钉到北京时间 hh:mm（让位窗口的钟点判定要靠它）。"""
    import datetime as _dt
    h, m = divmod(int(hhmm), 100)
    fixed = _dt.datetime(2027, 1, 1, h, m, tzinfo=_dt.timezone(_dt.timedelta(hours=8)))
    monkeypatch.setattr(L, "_now", lambda: fixed.astimezone(_dt.timezone.utc))


def _enable_defer(monkeypatch, hhmm=740):
    """显式开启让位窗口（2027-01-01 后默认关闭，见 inflight_lock.DEFER_UNTIL_HHMM）。"""
    monkeypatch.setattr(L, "DEFER_UNTIL_HHMM", int(hhmm))


def _clear_env(monkeypatch):
    for k in ("WINDOW_INPUT", "CONFIRM_INPUT", "KE_DEFER_UNTIL_HHMM"):
        monkeypatch.delenv(k, raising=False)


def test_no_priv_evidence_means_send(monkeypatch):
    """私仓没有任何今日运行 → 不让位，本仓发（01-01 就栽在这）。"""
    _clear_env(monkeypatch)
    _freeze_at(monkeypatch, 607)
    _enable_defer(monkeypatch)
    monkeypatch.setattr(L, "_priv_deliver_state", lambda repo, token: "")
    assert L._defer_reason("nomad-earth/feedmill", "nomad-earth/kindleear-rss-push", "t") == ""


def test_priv_running_defers(monkeypatch):
    """私仓那枪正在跑 → 让位，别抢锁。"""
    _clear_env(monkeypatch)
    _freeze_at(monkeypatch, 607)
    _enable_defer(monkeypatch)
    monkeypatch.setattr(L, "_priv_deliver_state", lambda repo, token: "running")
    why = L._defer_reason("nomad-earth/feedmill", "nomad-earth/kindleear-rss-push", "t")
    assert why and "在跑" in why


def test_priv_already_ok_does_not_defer(monkeypatch):
    """私仓今天已发成 → 不让位也不必让位，交给 last-success-date 判定。"""
    _clear_env(monkeypatch)
    _freeze_at(monkeypatch, 607)
    _enable_defer(monkeypatch)
    monkeypatch.setattr(L, "_priv_deliver_state", lambda repo, token: "ok")
    assert L._defer_reason("nomad-earth/feedmill", "nomad-earth/kindleear-rss-push", "t") == ""


def test_guard_only_public_repo(monkeypatch):
    """私仓自己跑时不许被自己的让位逻辑挡住。"""
    _clear_env(monkeypatch)
    monkeypatch.setattr(L, "_priv_deliver_state", lambda repo, token: "running")
    assert L._defer_reason("nomad-earth/kindleear-rss-push",
                           "nomad-earth/kindleear-rss-push", "t") == ""


def test_manual_window_and_confirm_bypass(monkeypatch):
    """人明确要发（补发窗口 / confirm）一律不拦。"""
    _clear_env(monkeypatch)
    monkeypatch.setattr(L, "_priv_deliver_state", lambda repo, token: "running")
    monkeypatch.setenv("WINDOW_INPUT", "1.0")
    assert L._defer_reason("nomad-earth/feedmill", "x/y", "t") == ""
    monkeypatch.delenv("WINDOW_INPUT", raising=False)
    monkeypatch.setenv("CONFIRM_INPUT", "RESEND-2027-01-01")
    assert L._defer_reason("nomad-earth/feedmill", "x/y", "t") == ""


def test_state_api_failure_is_not_evidence(monkeypatch):
    """API 报错/令牌无效 → 空证据，不许当成「私仓在发」。"""
    monkeypatch.delenv("KE_DEFER_SINCE_HHMM", raising=False)
    assert L._priv_deliver_state("nomad-earth/kindleear-rss-push", "") == ""
    assert L._priv_deliver_state("", "t") == ""
    # 指向一个必然 404 的仓库名，走真实网络失败分支
    assert L._priv_deliver_state("nomad-earth/__no_such_repo__", "invalid") == ""


def test_default_no_defer_even_if_priv_running(monkeypatch):
    """默认档：哪怕私仓真在跑，公开仓也不许让位退出（01-01 教训）。

    私仓投递依赖本机 runner + Docker，它「在跑」也可能是注定失败的一趟；
    公开仓是公共仓库、云端免费跑，必须无条件兜住这一天。
    """
    _clear_env(monkeypatch)
    monkeypatch.setattr(L, "DEFER_UNTIL_HHMM", int(os.environ.get("KE_DEFER_UNTIL_HHMM", "0")))
    _freeze_at(monkeypatch, 607)
    monkeypatch.setattr(L, "_priv_deliver_state", lambda repo, token: "running")
    assert L._defer_reason("nomad-earth/feedmill", "nomad-earth/kindleear-rss-push", "t") == ""

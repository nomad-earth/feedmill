#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""判定「本期电子书是否整批送达」——判据只看逐封回执，不看日志文本。

为什么不能再用日志里那行 `Sent "..."`（审计 C-1）：
KindleEar 给**母本**发信时会打 `Sent "每日资讯.epub" (14.6 MB)`，而分册后的
每一册是由本仓 sitecustomize（capture_sent.py）代发的，本身不产生这一行。
所以 grep 在结构上看不见「某一册失败」——3 册只成 1 册与全成，grep 结果完全一样。
一旦判成「已发」，账本就把这批文章全部记为已发，第二天不补，永久丢。

现在改看 /data/delivery-receipt.jsonl：一封一行，带 part_index / parts_total，
全部册都成功且无 error 才算整批送达。

用法：
  python3 scripts/delivery_verdict.py --data-dir data [--log deliver.log] [--require N]
退出码：0 = 整批送达；1 = 未送达 / 证据不全（调用方据此不记账）。
"""
import argparse
import json
import os
import re
import sys

RECEIPT = "delivery-receipt.jsonl"


def read_receipts(path):
    rows = []
    if not os.path.exists(path):
        return rows
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return rows
    return rows


def judge(rows):
    """返回 (ok, parts_sent, parts_total, reason)。

    2026-12-22 修 P3：以**每册最后一条**回执为准，先失败后重试成功的册不该永久判失败
    （当前单 run 内异常即 raise，暂时触发不到；以后加重试就必须这样判）。
    """
    if not rows:
        return False, 0, 0, "没有回执（证据不全不等于通过）"
    total = max(int(r.get("parts_total") or 1) for r in rows)
    latest = {}
    for r in rows:
        latest[int(r.get("part_index") or 1)] = r
    sent = {i for i, r in latest.items() if not r.get("error")}
    errors = [r for _i, r in sorted(latest.items()) if r.get("error")]
    if errors:
        first = errors[0]
        return (False, len(sent), total,
                "有 %d 封报错（第 %s 册）：%s"
                % (len(errors), first.get("part_index"), first.get("error")))
    missing = sorted(set(range(1, total + 1)) - sent)
    if missing:
        return (False, len(sent), total,
                "缺第 %s 册（%d/%d）"
                % (",".join(str(x) for x in missing), len(sent), total))
    return True, len(sent), total, "整批送达 %d/%d" % (len(sent), total)



def legacy_log_hit(log_path):
    """过渡期兜底：老链路（私有仓 1850 行版）只写被覆盖的 json、不写 jsonl。

    这时退回原来的 grep 判据，并明确标 legacy —— 至少不比现状更差，
    等投递链路收敛到一条之后这段就该删掉。
    """
    if not log_path or not os.path.exists(log_path):
        return False
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except Exception:
        return False
    return bool(re.search(r'Sent "[^"]+[.](?:epub|mobi|azw3)"', text))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("KE_DATA_DIR", "data"))
    ap.add_argument("--log", default="deliver.log")
    ap.add_argument("--require", type=int, default=0,
                    help="期望册数（0=以回执里的 parts_total 为准）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--require-receipt", action="store_true",
                    help="没有 jsonl 回执直接判失败（拒绝退回日志判据；公开仓生产用这个）")
    args = ap.parse_args(argv)

    rows = read_receipts(os.path.join(args.data_dir, RECEIPT))
    if rows:
        ok, sent, total, reason = judge(rows)
        mode = "receipt"
    elif args.require_receipt:
        # 2026-12-22 修 P2：公开仓唯一会出现「一条回执都没有」的场景，恰恰是
        # capture_sent 没加载成功——那种情况下 KindleEar 自己发母本、日志里有 Sent 行，
        # 退回 grep 会把 C-1 的洞原样打开。所以生产必须 --require-receipt。
        ok, sent, total = False, 0, 0
        mode = "receipt-missing"
        reason = "没有任何 jsonl 回执（capture_sent 可能没加载）→ 判定失败"
        print("::error::" + reason)
    else:
        ok = legacy_log_hit(args.log)
        sent, total = (1 if ok else 0), 1
        mode = "legacy"
        reason = ("无 jsonl 回执，退回日志判据：" + ("命中" if ok else "未命中")
                  + "（过渡期，链路收敛后删除）")
        print("::warning::delivery_verdict 走了 legacy 兜底：%s" % reason)


    if ok and args.require and total != args.require:
        ok = False
        reason = "回执册数 %d 与期望 %d 不一致" % (total, args.require)

    if args.json:
        print(json.dumps({"ok": ok, "parts_sent": sent, "parts_total": total,
                          "mode": mode, "reason": reason}, ensure_ascii=False))
    else:
        print("verdict: ok=%s parts=%d/%d mode=%s — %s"
              % (ok, sent, total, mode, reason))

    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        try:
            with open(out, "a", encoding="utf-8") as f:
                f.write("sent=%s\nparts_sent=%d\nparts_total=%d\nverdict_mode=%s\n"
                        % ("true" if ok else "false", sent, total, mode))
        except Exception:
            pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""把订阅源名称与地址送进 Actions 的 ::add-mask:: 通道。

用途：本项目的源码可以公开，但「订阅了哪些源」属于使用者的私有数据。
workflow 在克隆私有数据仓库后调用本脚本，GitHub 会把后续日志里出现的这些
字符串统一替换成 ***，从而避免源清单随日志外泄。

数据来源（存在才读，缺一个不影响另一个）：
  sources/registry.json   —— 归档 feed 用的源表（name/url/title）
  data/kindleear.db       —— KindleEar 的 recipe 表（title/url，即订阅列表）

用法：python3 tools/emit_masks.py [数据目录，默认当前工作目录]
"""
import json
import os
import re
import sqlite3
import sys

MINLEN = 4  # 太短的串会把正常日志打成马赛克


def emit(value):
    s = str(value or "").strip()
    if len(s) >= MINLEN:
        print("::add-mask::%s" % s)


MAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def from_keuser(root):
    """把用户配置里的邮箱地址（收件地址、SMTP 账号）一并送进 mask。

    只读不打印：值只作为 ::add-mask:: 的参数送出，日志里显示为 ***。
    """
    path = os.path.join(root, "data", "kindleear.db")
    if not os.path.exists(path):
        return 0
    n = 0
    conn = None
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        rows = conn.execute("select base_config from keuser").fetchall()
        for row in rows:
            for addr in MAIL_RE.findall(str(row[0] or "")):
                emit(addr)
                n += 1
    except Exception as exc:
        print("::warning::邮箱脱敏读取失败：%s" % exc)
    finally:
        if conn is not None:
            conn.close()
    return n


def from_registry(root):
    path = os.path.join(root, "sources", "registry.json")
    if not os.path.exists(path):
        return 0
    try:
        with open(path, encoding="utf-8") as fp:
            data = json.load(fp)
    except Exception as exc:
        print("::warning::registry.json 读取失败：%s" % exc)
        return 0
    n = 0
    for name, cfg in data.items():
        for key in ("title", "url", "base"):
            emit(cfg.get(key) if isinstance(cfg, dict) else None)
        for u in (cfg.get("urls") or []) if isinstance(cfg, dict) else []:
            emit(u)
        n += 1
    return n


def from_sites(root):
    path = os.path.join(root, "sources", "sites.json")
    if not os.path.exists(path):
        return 0
    try:
        with open(path, encoding="utf-8") as fp:
            data = json.load(fp)
    except Exception as exc:
        print("::warning::sites.json 读取失败：%s" % exc)
        return 0
    for _name, cfg in data.items():
        if isinstance(cfg, dict):
            for key in ("title", "url", "base"):
                emit(cfg.get(key))
    return len(data)


def from_db(root):
    path = os.path.join(root, "data", "kindleear.db")
    if not os.path.exists(path):
        return 0
    n = 0
    try:
        db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        for title, url in db.execute("select title, url from recipe"):
            emit(title)
            emit(url)
            n += 1
    except Exception as exc:
        print("::warning::recipe 表读取失败：%s" % exc)
    return n


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
    a = from_registry(root)
    c = from_sites(root)
    b = from_db(root)
    m = from_keuser(root)
    # 只报数量，绝不报内容
    print("已登记脱敏词：RSS 归档源 %d 个、站点源 %d 个、订阅源 %d 行、邮箱 %d 个" % (a, c, b, m))


if __name__ == "__main__":
    main()

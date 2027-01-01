"""「源必入册」占位补丁回归（2027-01-01 移植到公开仓后的护栏）。

背景：calibre 的 FeedCollection 构造时会把 articles 为空的源直接丢掉，
书里那个小节就消失了，用户分不清「源今天没产出」还是「源挂了」。
私仓的 capture_sent.py 里有个 monkeypatch 补丁给空源塞一条【今日无新增】占位文章；
2027-01-01 把这段原样搬到了公开仓（公共仓 Actions 免费、跑在云端，是唯一不依赖本机的投递方）。

这里不 import 整个 capture_sent（它依赖 calibre 全家桶），而是用 ast 取出补丁函数本体，
在假的 calibre.web.feeds 上跑一遍，锁住三条语义：
  1. 空源不再被丢；
  2. 占位标题带源名，正文带抓取时刻与源地址；
  3. 本机归档地址（127.0.0.1:8123/<id>.xml）印订阅 id，不印 127.0.0.1。
"""
import ast
import os
import sys
import types
import datetime

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
TARGET = os.path.join(ROOT, "scripts", "capture_sent.py")


def _load_patch_func():
    """从 capture_sent.py 里按名字取出补丁函数（不执行模块其余部分）。"""
    src = open(TARGET, encoding="utf-8").read()
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "_ke_install_no_new_patch":
            seg = ast.get_source_segment(src, node)
            ns = {"os": os, "sys": sys, "__name__": "ke_patch_probe"}
            exec(compile(seg, "<capture_sent>", "exec"), ns)
            return ns["_ke_install_no_new_patch"]
    raise AssertionError("capture_sent.py 里找不到 _ke_install_no_new_patch")


def _fake_calibre():
    """最小 calibre.web.feeds 替身：Article 是个承载字段的壳，FeedCollection 复刻「丢空源」的行为。"""
    for name in ("calibre", "calibre.web", "calibre.web.feeds"):
        sys.modules.pop(name, None)

    class Article(object):
        def __init__(self, id=None, title="", url="", author="", summary="",
                     published=None, content=""):
            self.id = id
            self.title = title
            self.url = url
            self.author = author
            self.summary = summary
            self.published = published
            self.content = content
            self.downloaded = False

    class FeedCollection(object):
        def __init__(self, feeds):
            self.feeds = [f for f in feeds if len(getattr(f, "articles", []) or []) > 0]
            self.ke_filtered = True

    calibre = types.ModuleType("calibre")
    web = types.ModuleType("calibre.web")
    feeds = types.ModuleType("calibre.web.feeds")
    feeds.Article = Article
    feeds.FeedCollection = FeedCollection
    web.feeds = feeds
    calibre.web = web
    sys.modules["calibre"] = calibre
    sys.modules["calibre.web"] = web
    sys.modules["calibre.web.feeds"] = feeds
    return Article, FeedCollection


class _Feed(object):
    def __init__(self, title, url, n_articles):
        self.title = title
        self.url = url
        self.articles = [object() for _ in range(n_articles)]


def test_empty_feed_kept_with_placeholder():
    Article, FeedCollection = _fake_calibre()
    _load_patch_func()()

    empty = _Feed("深圳新闻网", "http://127.0.0.1:8123/sznews.xml", 0)
    filled = _Feed("中国气象局·重要天气", "http://127.0.0.1:8123/cma_zhongyao.xml", 3)
    fc = FeedCollection([empty, filled])

    assert len(fc.feeds) == 2, "空源被丢掉了，源必入册补丁没生效"
    assert len(empty.articles) == 1
    stub = empty.articles[0]
    assert "【今日无新增】" in stub.title
    assert "深圳新闻网" in stub.title
    # 本机归档地址要印订阅 id，不能印 127.0.0.1
    assert "sznews" in stub.title
    assert "127.0.0.1" not in stub.title
    assert "http://127.0.0.1:8123/sznews.xml" in stub.content
    assert datetime.datetime.now().strftime("%Y-%m-%d") in stub.content
    assert stub.downloaded is True
    # 有文章的源不能被塞占位
    assert len(filled.articles) == 3


def test_non_local_url_prints_domain():
    Article, FeedCollection = _fake_calibre()
    _load_patch_func()()

    empty = _Feed("某海外源", "https://example.org/feed.xml", 0)
    fc = FeedCollection([empty])
    assert len(fc.feeds) == 1
    assert "example.org" in empty.articles[0].title
    assert "本机归档" not in empty.articles[0].content


def test_patch_is_idempotent_and_swallowable(monkeypatch):
    """重复安装不叠加；KE_NO_NEW_PATCH=0 时不动手（给出关掉的开关）。"""
    Article, FeedCollection = _fake_calibre()
    patch = _load_patch_func()
    patch()
    first = FeedCollection.__init__
    patch()
    assert FeedCollection.__init__ is first, "重复安装又包了一层"

    Article, FeedCollection = _fake_calibre()
    monkeypatch.setenv("KE_NO_NEW_PATCH", "0")
    _load_patch_func()()
    empty = _Feed("空源", "https://a.example/f.xml", 0)
    fc = FeedCollection([empty])
    assert len(fc.feeds) == 0, "KE_NO_NEW_PATCH=0 应该回到 calibre 原生行为"

def test_published_struct_time_fallback():
    """镜像里这套 calibre 的 Article 只吃 time.struct_time，datetime 会 TypeError。

    01-01 事故就是这里：占位 Article 用 datetime 构造 → 抛异常被吞 → 空源照样被丢，
    一整天 154 个源在书里消失。这里锁死「datetime 不行就退 struct_time」。
    """
    import time as _time

    for name in ("calibre", "calibre.web", "calibre.web.feeds"):
        sys.modules.pop(name, None)
    mods = types.ModuleType("calibre"), types.ModuleType("calibre.web")
    feeds = types.ModuleType("calibre.web.feeds")

    class Article(object):
        def __init__(self, id=None, title="", url="", author="", summary="",
                     published=None, content=""):
            # 复刻镜像：只接受 struct_time，传 datetime 直接炸
            published[0:6]
            self.id, self.title, self.url = id, title, url
            self.summary, self.content = summary, content

    class FeedCollection(object):
        def __init__(self, feeds):
            self.feeds = [f for f in feeds if len(getattr(f, "articles", []) or []) > 0]

    feeds.Article = Article
    feeds.FeedCollection = FeedCollection
    mods[1].feeds = feeds
    mods[0].web = mods[1]
    sys.modules["calibre"], sys.modules["calibre.web"], sys.modules["calibre.web.feeds"] = mods[0], mods[1], feeds

    _load_patch_func()()
    empty = _Feed("深圳新闻网", "http://127.0.0.1:8123/sznews.xml", 0)
    fc = FeedCollection([empty])
    assert len(fc.feeds) == 1, "struct_time 兼容分支没生效，空源被丢了"
    assert "【今日无新增】" in empty.articles[0].title


def test_deferred_hook_patches_when_calibre_appears_later():
    """sitecustomize 阶段 calibre 还不可导入（要等 main.py 插路径），钩子必须补装。"""
    import builtins
    for name in ("calibre", "calibre.web", "calibre.web.feeds"):
        sys.modules.pop(name, None)

    src = open(TARGET, encoding="utf-8").read()
    tree = ast.parse(src)
    ns = {"os": os, "sys": sys, "__name__": "ke_hook_probe"}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in (
                "_ke_install_no_new_patch", "_ke_no_new_hook_install"):
            exec(compile(ast.get_source_segment(src, node), "<capture_sent>", "exec"), ns)

    orig_import = builtins.__import__
    had_flag = getattr(builtins, "_ke_no_new_hook", None)
    try:
        ns["_ke_no_new_hook_install"]()      # 此刻 calibre 不存在；钩子只挂观察器
        Article, FeedCollection = _fake_calibre()   # 模拟 main.py 之后 calibre 变得可导入
        builtins.__import__("calibre.web.feeds")    # 触发观察器
        assert getattr(FeedCollection, "_ke_no_new", False) is True, "钩子没有补装占位补丁"
        empty = _Feed("空源", "http://127.0.0.1:8123/a.xml", 0)
        assert len(FeedCollection([empty]).feeds) == 1
    finally:
        builtins.__import__ = orig_import
        if had_flag is None:
            try:
                del builtins._ke_no_new_hook
            except Exception:
                pass

def test_stub_urls_are_unique_so_dedupe_keeps_all():
    """镜像的 FeedCollection 会按 url 去重，占位共用一个兜底 url 就会只剩第一个。

    真实数据里 276 个 0 更新源只保留 1 个占位，其余小节全被清掉。
    """
    class Article(object):
        def __init__(self, id=None, title="", url="", author="", summary="",
                     published=None, content=""):
            self.id, self.title, self.url = id, title, url
            self.content, self.summary = content, summary

    class FeedCollection(object):
        def __init__(self, feeds):
            kept = [f for f in feeds if len(getattr(f, "articles", []) or []) > 0]
            out, seen = [], set()
            for f in kept:
                arts = []
                for a in f.articles:
                    key = a.url or ("~" + str(a.content))
                    if key in seen:
                        continue
                    seen.add(key)
                    arts.append(a)
                f.articles = arts
                if arts:
                    out.append(f)
            self.feeds = out

    for name in ("calibre", "calibre.web", "calibre.web.feeds"):
        sys.modules.pop(name, None)
    cal, web, feeds = (types.ModuleType(n) for n in
                       ("calibre", "calibre.web", "calibre.web.feeds"))
    feeds.Article, feeds.FeedCollection = Article, FeedCollection
    web.feeds = feeds
    cal.web = web
    sys.modules["calibre"], sys.modules["calibre.web"], sys.modules["calibre.web.feeds"] = cal, web, feeds

    _load_patch_func()()
    # url 为空的源（没有归档地址时就是这种）也必须各留一节
    feeds_in = [_Feed("源A", "", 0), _Feed("源B", "", 0), _Feed("源C", "", 0)]
    fc = FeedCollection(feeds_in)
    assert len(fc.feeds) == 3, "占位 url 撞车被去重，只剩 %d 节" % len(fc.feeds)
    titles = [f.articles[0].title for f in fc.feeds]
    assert len(set(titles)) == 3

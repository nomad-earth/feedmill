#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
投递前在容器内给按钮条加一个 TOC 按钮，并能精确落到「本文标题在目录页里的那一条」。

两处改动，都用原代码自己的 add_separator / add_navitem 生成，所以样式与其它按钮一致：
1) writer8/toc.py：给每条文章标题所在的 <li> 打 id（toc_f2_a1 = 第2个源第1篇）。
2) recipe_input.py：Prev 和 Sec 之间插 TOC，指向 ../../contents.xhtml#toc_f{源}_a{篇}。

失败安全：锚点对不上就跳过并告警，绝不阻断投递。
"""
import os
import sys

SKIP = {'/proc', '/sys', '/dev', '/run'}

NAVBAR_OLD = """                add_separator(soup, div)
                add_navitem(soup, div, 'Sec', f'../index.html#article_{idx}')"""

NAVBAR_NEW = """                add_separator(soup, div)
                add_navitem(soup, div, 'TOC', f'../../contents.xhtml#toc_f{feedIdx}_a{idx}')
                add_separator(soup, div)
                add_navitem(soup, div, 'Sec', f'../index.html#article_{idx}')"""

TOC_OLD = """        a = parent.makeelement(XHTML('a'), href=href or '#')
        a.text = toc.title
        li.append(a)"""

TOC_NEW = """        try:
            import re as _toc_re
            _m = _toc_re.search(r'feed_(\\d+)/article_(\\d+)/', href or '')
            if _m:
                li.set('id', 'toc_f%s_a%s' % (_m.group(1), _m.group(2)))
        except Exception:
            pass
        a = parent.makeelement(XHTML('a'), href=href or '#')
        a.text = toc.title
        li.append(a)"""


def find_file(mark, hint):
    if os.path.exists(hint):
        try:
            s = open(hint, encoding='utf-8', errors='ignore').read()
            if mark in s:
                return hint
        except Exception:
            pass
    for root, dirs, files in os.walk('/'):
        dirs[:] = [d for d in dirs if os.path.join(root, d) not in SKIP]
        for f in files:
            if f.endswith('.py'):
                p = os.path.join(root, f)
                try:
                    if mark in open(p, encoding='utf-8', errors='ignore').read():
                        return p
                except Exception:
                    continue
    return None


def apply(path, old, new, tag):
    s = open(path, encoding='utf-8', errors='ignore').read()
    n = s.count(old)
    if n != 1:
        print('[TOC:%s] 锚点命中 %d 次（应为1），跳过' % (tag, n))
        return
    open(path, 'w', encoding='utf-8').write(s.replace(old, new))
    print('[TOC:%s] ok -> %s' % (tag, path))


p = find_file("def create_article_navbar", '/usr/kindleear/application/lib/calibre/ebooks/conversion/plugins/recipe_input.py')
if p:
    apply(p, NAVBAR_OLD, NAVBAR_NEW, '按钮')
else:
    print('[TOC:按钮] 未找到 recipe_input.py，跳过')

p = find_file("def process_toc_node", '/usr/kindleear/application/lib/calibre/ebooks/mobi/writer8/toc.py')
if p:
    apply(p, TOC_OLD, TOC_NEW, '锚点')
else:
    print('[TOC:锚点] 未找到 toc.py，跳过')

sys.exit(0)

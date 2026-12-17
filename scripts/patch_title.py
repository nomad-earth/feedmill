#!/usr/bin/env python3
# 投递前在容器内给 KindleEar 打补丁：正文开头无条件写入文章标题，
# 保证每篇都有一行稳定、可高亮的标题（用户高亮标题 -> 下游据以抓正文）。
# 失败安全：找不到锚点就保持原样并告警，绝不阻断投递。
import os, sys

NEWS_MARK = "extract_readable_article"   # 用来定位 news.py

OLD = (
    "            h_tag = body_tag.find(['h1','h2']) #type:ignore\n"
    "            #也要判断此H1/H2是否在文章中间出现，如果是则不是文章标题\n"
    "            if not h_tag or any(len(tag.get_text(strip=True)) > 100 for tag in h_tag.previous_siblings): #type:ignore\n"
    "                h_tag = soup.new_tag('h2')\n"
    "                h_tag.string = title\n"
    "                body_tag.insert(0, h_tag)\n"
    "            elif h_tag: #去掉标题前面的部分内容\n"
    "                for tag in h_tag.previous_siblings: #type:ignore\n"
    "                    if len(tag.get_text(strip=True)) < 20:\n"
    "                        tag.extract()\n"
    "                if not h_tag.get_text(strip=True):\n"
    "                    h_tag.string = title\n"
)
NEW = (
    "            #PATCHED 无条件在正文开头写入文章标题，保证标题稳定可高亮\n"
    "            _ke_norm = lambda s: ''.join((s or '').split())\n"
    "            _ke_nt = _ke_norm(title)\n"
    "            for _ke_ex in body_tag.find_all(['h1', 'h2']):\n"
    "                if _ke_norm(_ke_ex.get_text()) == _ke_nt:\n"
    "                    _ke_ex.extract()\n"
    "                    break\n"
    "            h_tag = soup.new_tag('h2')\n"
    "            h_tag.string = title\n"
    "            body_tag.insert(0, h_tag)\n"
)

SKIP = {'/proc', '/sys', '/dev', '/run'}

def find_targets():
    # 1) 优先走环境变量（便于本地/测试）
    p = os.environ.get('KE_NEWS_PY')
    if p and os.path.exists(p):
        try:
            s = open(p, encoding='utf-8', errors='ignore').read()
            if OLD in s:
                return [(p, s)]
        except Exception:
            pass
    # 2) 容器内遍历文件系统定位 news.py
    found = []
    for root, dirs, files in os.walk('/'):
        dirs[:] = [d for d in dirs if os.path.join(root, d) not in SKIP]
        for f in files:
            if not f.endswith('.py'):
                continue
            fp = os.path.join(root, f)
            try:
                s = open(fp, encoding='utf-8', errors='ignore').read()
            except Exception:
                continue
            if NEWS_MARK in s and OLD in s:
                found.append((fp, s))
    return found

targets = find_targets()
if not targets:
    print('patch_title: 锚点未找到，保持原样（不影响投递）')
    sys.exit(0)

for p, s in targets:
    try:
        open(p, 'w', encoding='utf-8').write(s.replace(OLD, NEW, 1))
        print('patch_title: patched', p)
    except Exception as e:
        print('patch_title: fail', p, repr(e))
sys.exit(0)

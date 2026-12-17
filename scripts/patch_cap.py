#!/usr/bin/env python3
# 在容器内把 KindleEar「自定义 RSS 每源最多 30 条」的默认值改掉，保证 24h 内有多少发多少
import os
OLD = 'max_articles=' + '30'
NEW = 'max_articles=' + '5000'
SKIP = {'/proc', '/sys', '/dev', '/run'}
hits, fails = [], []
for root, dirs, files in os.walk('/'):
    dirs[:] = [d for d in dirs if os.path.join(root, d) not in SKIP]
    for f in files:
        if not f.endswith('.py') or f == 'patch_cap.py':
            continue
        p = os.path.join(root, f)
        try:
            s = open(p, encoding='utf-8', errors='ignore').read()
        except Exception:
            continue
        if OLD in s:
            try:
                open(p, 'w', encoding='utf-8').write(s.replace(OLD, NEW))
                hits.append(p)
            except Exception as e:
                fails.append((p, repr(e)))
print('patched:', hits if hits else 'NONE FOUND')
for p, e in fails:
    print('fail:', p, e)

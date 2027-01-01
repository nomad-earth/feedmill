#!/usr/bin/env python3
# 容器内运行时补丁（容器 --rm，每次投递重打，不改镜像）：
# 1) 自定义 RSS「每源最多 30 条」→ 5000（原有逻辑，24h 内有多少发多少）
# 2) 2027-01-02 事故补丁：正文里出现 netloc 带全角标点的链接时，Python 的
#    urllib.parse.urlsplit 抛 ValueError("... contains invalid characters under
#    NFKC normalization")，KindleEar 的 convert_book 把整本判失败，当天一封没发出。
#    实证：v2ex 某条正文里的 "https://highclaws.com）：Proxmox ..."。
#    处理：给 urllib/parse.py 追加守卫——先按 URL 规范截断非法 netloc 再解析；
#    并把 _checknetloc 改成不抛异常兜底，防止已 from-import 原函数的调用点仍炸。
import os
import subprocess
import sys
import urllib.parse as _up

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

MARK = '_ke-urlguard-20270102'
GUARD = '''

# === _ke-urlguard-20270102 ===
try:
    _KE_ORIG_CHECKNETLOC = _checknetloc
except NameError:
    _KE_ORIG_CHECKNETLOC = None

if _KE_ORIG_CHECKNETLOC is not None:
    def _checknetloc(netloc):
        try:
            return _KE_ORIG_CHECKNETLOC(netloc)
        except ValueError:
            return None

_KE_ALLOWED_NETLOC = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-_:@[]%")

def _ke_fix_url(u):
    try:
        s = str(u)
        i = s.find("://")
        if i < 0:
            return s
        start = i + 3
        end = len(s)
        for k in range(start, len(s)):
            if s[k] in "/?#":
                end = k
                break
        net = s[start:end]
        for k, ch in enumerate(net):
            if ch not in _KE_ALLOWED_NETLOC:
                return s[:start] + net[:k]
        return s
    except Exception:
        return u

_KE_ORIG_URLSPLIT = urlsplit

def urlsplit(url, scheme="", allow_fragments=True):
    fixed = _ke_fix_url(url)
    return _KE_ORIG_URLSPLIT(fixed, scheme, allow_fragments)
# === end _ke-urlguard-20270102 ===
'''

p = getattr(_up, '__file__', '')
try:
    src = open(p, encoding='utf-8', errors='ignore').read() if p and os.path.exists(p) else ''
except Exception:
    src = ''
if not p or not os.path.exists(p):
    print('urlguard: NOT FOUND', p)
elif MARK in src:
    print('urlguard: already patched', p)
else:
    try:
        compile(src + GUARD, p, 'exec')
    except Exception as e:
        print('urlguard: guard 语法自检失败，放弃打补丁', repr(e))
    else:
        try:
            with open(p, 'a', encoding='utf-8') as fp:
                fp.write(GUARD)
            print('urlguard: appended to', p)
        except Exception as e:
            print('urlguard: 写入失败', repr(e))
    try:
        r = subprocess.run([sys.executable, '-c',
                            "import urllib.parse as u;"
                            "print(u.urlsplit('https://highclaws.com\uff09\uff1aProxmox 上').netloc)"],
                           capture_output=True, text=True, timeout=60)
        print('urlguard 验证:', r.returncode, (r.stdout or r.stderr).strip()[:200])
    except Exception as e:
        print('urlguard 验证异常:', repr(e))

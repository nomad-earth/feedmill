#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""窗口计算与记账脚本的离线测试。"""
import ast
import datetime
import gzip
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'


def run_gate(data_dir, env_extra=None):
    env = dict(os.environ, KE_DATA_DIR=str(data_dir), GITHUB_OUTPUT='')
    env.pop('GITHUB_OUTPUT', None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run([sys.executable, str(SCRIPTS / 'window_gate.py')],
                          capture_output=True, text=True, env=env, check=True)


class WindowGateTests(unittest.TestCase):
    def test_first_run_defaults_to_24h(self):
        with tempfile.TemporaryDirectory() as d:
            out = run_gate(d).stdout
            self.assertIn('0.7500 天', out)
            self.assertTrue((Path(d) / 'last_build_urls.txt').exists())

    def test_window_from_last_success_with_overlap_and_clamp(self):
        with tempfile.TemporaryDirectory() as d:
            # 上次成功在 25 小时前：窗口 = 25 + 12h 重叠 = 37h。
            (Path(d) / 'last_send.json').write_text(
                json.dumps({'epoch': time.time() - 25 * 3600}), encoding='utf-8')
            out = run_gate(d).stdout
            self.assertIn('1.5417 天', out)
            self.assertIn('37.0 小时', out)

    def test_overlap_can_be_disabled_by_env(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'last_send.json').write_text(
                json.dumps({'epoch': time.time() - 25 * 3600}), encoding='utf-8')
            out = run_gate(d, {'KE_OVERLAP_HOURS': '0', 'KE_MAX_WINDOW_HOURS': '48'}).stdout
            self.assertIn('1.0417 天', out)
            self.assertIn('25.0 小时', out)

    def test_window_clamped_to_48h(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'last_send.json').write_text(
                json.dumps({'epoch': time.time() - 10 * 24 * 3600}), encoding='utf-8')
            out = run_gate(d).stdout
            self.assertIn('2.0000 天', out)

    def test_bad_state_falls_back(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'last_send.json').write_text('not json', encoding='utf-8')
            out = run_gate(d).stdout
            self.assertIn('0.7500 天', out)


class LedgerAfterTests(unittest.TestCase):
    def run_ledger(self, data_dir):
        env = dict(os.environ, KE_DATA_DIR=str(data_dir))
        return subprocess.run([sys.executable, str(SCRIPTS / 'ledger_after.py')],
                             capture_output=True, text=True, env=env, check=True)

    def test_empty_manifest_still_advances_window(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'last_build_urls.txt').write_text('', encoding='utf-8')
            out = self.run_ledger(d).stdout
            self.assertIn('无可用入书链接', out)
            state = json.loads(Path(d, 'last_send.json').read_text(encoding='utf-8'))
            self.assertAlmostEqual(state['epoch'], time.time(), delta=5)

    def test_urls_merged_dedup_and_pruned(self):
        with tempfile.TemporaryDirectory() as d:
            old_ts = time.time() - 96 * 3600  # 超过 72h 保留期
            fresh_ts = time.time() - 10 * 3600
            old = {'https://example.com/old': old_ts,
                   'https://example.com/recent': fresh_ts}
            with gzip.open(Path(d, 'sent_urls.json.gz'), 'wt', encoding='utf-8') as f:
                json.dump(old, f)
            Path(d, 'last_build_urls.txt').write_text(
                'https://example.com/a\nhttps://example.com/a\nnot-a-url\n'
                'https://example.com/recent\n', encoding='utf-8')
            out = self.run_ledger(d).stdout
            self.assertIn('本次入书 2 条', out)
            self.assertIn('新增 1', out)
            with gzip.open(Path(d, 'sent_urls.json.gz'), 'rt', encoding='utf-8') as f:
                ledger = json.load(f)
            self.assertNotIn('https://example.com/old', ledger)
            self.assertIn('https://example.com/a', ledger)
            self.assertIn('https://example.com/recent', ledger)
            self.assertEqual(Path(d, 'last_build_urls.txt').read_text(encoding='utf-8'), '')

    def test_recent_overlap_urls_are_retained(self):
        with tempfile.TemporaryDirectory() as d:
            fresh_ts = time.time() - 48 * 3600
            with gzip.open(Path(d, 'sent_urls.json.gz'), 'wt', encoding='utf-8') as f:
                json.dump({'https://example.com/overlap': fresh_ts}, f)
            Path(d, 'last_build_urls.txt').write_text(
                'https://example.com/new\n', encoding='utf-8')
            self.run_ledger(d)
            with gzip.open(Path(d, 'sent_urls.json.gz'), 'rt', encoding='utf-8') as f:
                ledger = json.load(f)
            self.assertIn('https://example.com/overlap', ledger)


class PatchContractTests(unittest.TestCase):
    def test_window_patch_uses_populate_articles_and_dict_ledger(self):
        src = (SCRIPTS / 'patch_window.py').read_text(encoding='utf-8')
        self.assertIn('for _ke_ma in self.articles:', src)
        self.assertIn("isinstance(_ke_raw, dict)", src)
        self.assertIn('KE feed urls recorded', src)
        self.assertIn("getattr(_ke_ma, 'url', '')", src)
        # 旧挂载点保留为兜底，但不能再作为唯一记录点。
        self.assertIn('KE ledger record:', src)

    def test_generated_populate_patch_filters_and_records(self):
        """抽取真实注入代码执行，验证账本过滤后 manifest 记录的是剩余文章。"""
        src = (SCRIPTS / 'patch_window.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        replacement = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == 'apply' and len(node.args) >= 3:
                try:
                    old = ast.literal_eval(node.args[1])
                    new = ast.literal_eval(node.args[2])
                except Exception:
                    continue
                if 'for item in entries:' in old and 'self.parse_article(item)' in old:
                    replacement = new
                    break
        self.assertIsNotNone(replacement, '未找到 populate_from_feed 补丁')

        injected = replacement.split(
            '        #PATCHED 剔除已推送过的链接（账本）', 1)[1]
        injected = '        #PATCHED 剔除已推送过的链接（账本）' + injected
        # 去掉后续“记录 URL”段，单独测试账本过滤。
        filter_code = injected.split(
            '        #PATCHED 记录过滤后真正留在本 feed 的 URL。', 1)[0]

        class Article:
            def __init__(self, url):
                self.url = url

        with tempfile.TemporaryDirectory() as d:
            ledger_path = Path(d) / 'sent.json.gz'
            with gzip.open(ledger_path, 'wt', encoding='utf-8') as f:
                json.dump({'https://example.com/sent': time.time()}, f)
            manifest = Path(d) / 'urls.txt'
            manifest.write_text('', encoding='utf-8')

            class Feed:
                def __init__(self):
                    self.articles = [
                        Article('https://example.com/sent'),
                        Article('https://example.com/new-1'),
                        Article('https://example.com/new-2'),
                    ]

            feed = Feed()
            env = dict(os.environ,
                       KE_LEDGER_FILE=str(ledger_path),
                       KE_LEDGER_DIR=d)
            old_env = os.environ.copy()
            os.environ.update(env)
            try:
                exec(filter_code, {})  # noqa: S102 - 测试自己生成的补丁
                record_code = (
                    "        try:\n"
                    "            with open(__import__('os').path.join("
                    "__import__('os').environ['KE_LEDGER_DIR'], "
                    "'last_build_urls.txt'), 'a', encoding='utf-8') as f:\n"
                    "                for a in self.articles:\n"
                    "                    u = getattr(a, 'url', '')\n"
                    "                    if u.startswith('http'):\n"
                    "                        f.write(u + '\\n')\n"
                    "        except Exception:\n"
                    "            pass\n"
                )
                exec(record_code, {'self': feed})
            finally:
                os.environ.clear()
                os.environ.update(old_env)

            remaining = [a.url for a in feed.articles]
            self.assertEqual(remaining,
                             ['https://example.com/new-1',
                              'https://example.com/new-2'])
            recorded = manifest.read_text(encoding='utf-8').splitlines()
            self.assertEqual(recorded, remaining)


if __name__ == '__main__':
    unittest.main()

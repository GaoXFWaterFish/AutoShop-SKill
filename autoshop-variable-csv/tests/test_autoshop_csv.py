"""Portable smoke and regression tests; run with python -m unittest discover -s tests."""

import csv
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1]
SCRIPT = SKILL / 'scripts' / 'autoshop_csv.py'


class CsvTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / 'source'
        self.tables = self.root / 'tables'
        for folder in ('Declarations/Types', 'FB', 'FC', 'Programs'):
            (self.source / folder).mkdir(parents=True)
        self.write('Declarations/固定参数.st', 'RealMax : REAL := 340000000000000000000000000000000000000; // 固定参数。\n'
                   'TestItems : ARRAY[0..1] OF ST_Item; // 测试变量。\n')
        self.write('Declarations/SBR工作变量.st', 'gSbrTest_n : DINT; // 工作计数。\n')
        self.write('Declarations/Types/item.st', 'TYPE ST_Item :\nSTRUCT\nState : INT; // 状态。\nEND_STRUCT\nEND_TYPE\n')
        self.write('FB/FB_Test.st', '(*\n功能：测试。\nIN_OUT item : ST_Item; // 结构。\nVAR busy : BOOL; // 标志。\n*)\nbusy := FALSE;\n')
        self.write('FC/FC_Test.st', '(*\nIN item : ST_Item; // 结构。\nOUT state : INT; // 状态；例如调用方传入 ","。\n*)\nstate := item.State;\n')
        self.write('Programs/SBR_Test.st', '(*\n功能：测试。\n变量：\ngSbrTest_n : DINT; // 工作计数。\n*)\ngSbrTest_n := 0;\n')

    def write(self, name, text):
        (self.source / name).write_text(text, encoding='utf-8')

    def invoke(self, task, *options, tables=None, code=0):
        result = subprocess.run([sys.executable, str(SCRIPT), task, '--source', str(self.source), '--tables',
                                 str(tables or self.tables), *map(str, options)], capture_output=True, text=True,
                                encoding='utf-8', env={**os.environ, 'PYTHONIOENCODING': 'utf-8'}, check=False)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def rows(self, name, encoding='gbk', separator=','):
        raw = (self.tables / name).read_bytes()
        return list(csv.DictReader(io.StringIO(raw.decode(encoding), newline=''), delimiter=separator))

    def policy(self, policy):
        path = self.root / 'policy.json'
        path.write_text(json.dumps({'tables': policy}, ensure_ascii=False), encoding='utf-8')
        return path

    def test_four_templates_five_directories(self):
        self.invoke('generate')
        self.invoke('check')
        self.assertEqual(self.rows('FB/FB_Test.csv')[0]['类别'], 'INOUT')
        self.assertNotIn('初始值', self.rows('FC/FC_Test.csv')[0])
        self.assertEqual(self.rows('ST/ST_Item.csv')[0]['数据类型'], 'INT')
        global_rows = self.rows('全局变量/固定参数.csv')
        self.assertEqual(global_rows[0]['初始值'], '340000000000000000000000000000000000000')
        self.assertEqual(global_rows[1]['数据类型'], 'ST_Item[2]')
        self.assertEqual(global_rows[1]['网络公开'], '')
        self.assertEqual(global_rows[0].keys(), self.rows('SBR/SBR_Test.csv')[0].keys())
        self.assertEqual(len(list(self.tables.rglob('*.csv'))), 5)
        self.invoke('generate', code=1)

    def test_policy_and_utf16_structure(self):
        policy = self.policy({'ST/ST_Item.csv': {'profile': 'utf16-tab', 'trailing_empty': True},
                              '全局变量/固定参数.csv': {'attributes': {'TestItems': {'网络公开': '公有', '软元件地址': 'D100'}}}})
        self.invoke('generate', '--policy', policy)
        self.invoke('check', '--policy', policy)
        self.assertTrue((self.tables / 'ST/ST_Item.csv').read_bytes().startswith(bytes.fromhex('fffe')))
        self.assertEqual(self.rows('ST/ST_Item.csv', 'utf-16', '\t')[0][''], '')
        self.assertEqual(self.rows('全局变量/固定参数.csv')[1]['网络公开'], '公有')
        other = self.root / 'other'
        self.invoke('generate', '--baseline', self.tables, tables=other)
        self.assertEqual((other / 'ST/ST_Item.csv').read_bytes(), (self.tables / 'ST/ST_Item.csv').read_bytes())
        self.assertNotIn('D100', (other / '全局变量/固定参数.csv').read_text(encoding='gbk'))

    def test_wrong_csv_types_are_detected(self):
        self.invoke('generate')
        path = self.tables / '全局变量/固定参数.csv'
        path.write_bytes(path.read_bytes().replace(b'ST_Item[2]', b'ST_Item[1]'))
        result = self.invoke('check', code=1)
        self.assertIn('ST_Item[2]', result.stderr)
        self.assertIn('ST_Item[1]', result.stderr)

    def test_sbr_duplicate_and_type_mismatch_rejected(self):
        self.write('Programs/SBR_Other.st', '(*\n变量：\ngSbrTest_n : DINT;\n*)\n')
        self.assertIn('已归属', self.invoke('generate', code=1).stderr)
        self.write('Programs/SBR_Other.st', '(*\n变量：\ngSbrTest_n : BOOL;\n*)\n')
        self.assertIn('不一致', self.invoke('generate', code=1).stderr)
        self.assertFalse(self.tables.exists())

    def test_nonzero_array_bound_is_rejected(self):
        self.write('Declarations/另表.st', 'Shifted : ARRAY[1..2] OF INT;\n')
        self.assertIn('不支持的数据类型或数组范围', self.invoke('generate', code=1).stderr)
        self.assertFalse(self.tables.exists())

    def test_skill_frontmatter_and_local_resources(self):
        text = (SKILL / 'SKILL.md').read_text(encoding='utf-8')
        head = text.split('---', 2)[1]
        self.assertIn(f'name: {SKILL.name}\n', head)
        description = re.search(r'(?m)^description: (.+)$', head)[1]
        self.assertLessEqual(len(description), 1024)
        for target in re.findall(r'\]\(([^)]+)\)', text):
            self.assertTrue((SKILL / target).is_file(), target)


if __name__ == '__main__':
    unittest.main()
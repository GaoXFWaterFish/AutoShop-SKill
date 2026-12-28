#!/usr/bin/env python3
"""Generate and check AutoShop import tables from text declarations."""

import argparse
import csv
import io
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path


SPEC_FILE = Path(__file__).resolve().parents[1] / 'references' / 'csv-spec.json'
IDENT = r'[^\W\d]\w*'
DECL = re.compile(rf'(?:(?P<pin>IN_OUT|INOUT|IN|OUT|VAR)\s+)?(?P<name>{IDENT})\s*:\s*(?P<type>.+?)(?:\s*:=\s*(?P<init>[^;]+))?\s*;\s*(?://\s*(?P<comment>.*))?', re.I)
TYPES = re.compile(rf'(?ims)^\s*TYPE[ \t]+({IDENT})[ \t]*:[ \t]*\n[ \t]*STRUCT\b[ \t]*\n(.*?)^[ \t]*END_STRUCT\s*;?\s*END_TYPE\b[ \t]*;?[ \t]*(?://[^\n]*)?$')


@dataclass(frozen=True)
class Declaration:
    name: str
    dtype: str
    pin: str = ''
    initial: str = ''
    comment: str = ''


class ContractError(ValueError):
    pass


def canonical_type(value):
    value = value.strip()
    simple = re.fullmatch(IDENT, value)
    if simple:
        return value
    array = re.fullmatch(rf'ARRAY\s*\[\s*0\s*\.\.\s*(\d+)\s*\]\s*OF\s*({IDENT})', value, re.I)
    if array:
        return f'{array[2]}[{int(array[1]) + 1}]'
    bracket = re.fullmatch(rf'({IDENT})\s*\[\s*(\d+)\s*\]', value)
    if bracket and int(bracket[2]) > 0:
        return f'{bracket[1]}[{int(bracket[2])}]'
    raise ContractError(f'不支持的数据类型或数组范围：{value}')


def same_type(a, b):
    return canonical_type(a).casefold() == canonical_type(b).casefold()


def read_st(path):
    return path.read_text(encoding='utf-8-sig')


def unique_map(entries, key, location):
    result = {}
    for entry in entries:
        label = key(entry).casefold()
        if label in result:
            raise ContractError(f'{location}：重复名称 {key(entry)}')
        result[label] = entry
    return result


def declarations(text, path, aliases, mode):
    rows = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('//'):
            continue
        if mode == 'pins' and not re.match(r'^(?:IN(?:_OUT|OUT)?|OUT|VAR)\b', line, re.I):
            if not re.match(rf'^(?:VAR_\w+|RET)\b|^{IDENT}\s*:(?:[^：]|$)', line, re.I):
                continue
        match = DECL.fullmatch(line)
        if not match or (mode == 'pins') != bool(match['pin']):
            raise ContractError(f'{path}，声明段第 {number} 行：无法解析 {line!r}')
        rows.append(Declaration(match['name'], canonical_type(match['type']), aliases.get((match['pin'] or '').upper(), ''),
                                (match['init'] or '').strip(), (match['comment'] or '').strip()))
    unique_map(rows, lambda row: row.name, path)
    return rows


def header(text, path):
    match = re.match(r'\s*\(\*(.*?)\*\)', text, re.S)
    if not match:
        raise ContractError(f'{path}：缺少头部声明块注释。')
    return match[1]


def source_dirs(parent, names):
    found = {name.casefold(): [] for name in names}
    if parent.is_dir():
        for path in parent.iterdir():
            if path.is_dir() and path.name.casefold() in found:
                found[path.name.casefold()].append(path)
    if any(len(paths) > 1 for paths in found.values()):
        raise ContractError(f'{parent}：存在大小写不同的同名源码目录。')
    return {name: paths[0] for name, paths in found.items() if paths}


def source_files(directory, legacy):
    suffixes = {'.st', '.cs'} if legacy else {'.st'}
    files = sorted((path for path in directory.iterdir() if path.is_file() and path.suffix.lower() in suffixes),
                   key=lambda path: path.name.casefold())
    unique_map(files, lambda path: path.stem, directory)
    return files


def load_objects(root, spec, legacy):
    dirs = source_dirs(root, ('Declarations', 'FB', 'FC', 'Programs', 'Types'))
    aliases = spec['pin_aliases']
    objects = {}
    globals_ = {}
    sbr_declarations = {}
    sbr_uses = {}

    def add(folder, name, rows):
        if not rows:
            return
        key = f'{folder}/{name}.csv'
        if any(key.casefold() == existing.casefold() for existing in objects):
            raise ContractError(f'重复输出表：{key}')
        objects[key] = rows

    for folder in ('FB', 'FC'):
        for path in source_files(dirs[folder.lower()], legacy) if folder.lower() in dirs else []:
            add(folder, path.stem, declarations(header(read_st(path), path), path, aliases, 'pins'))

    if 'declarations' in dirs:
        for path in source_files(dirs['declarations'], legacy):
            rows = declarations(read_st(path), path, aliases, 'plain')
            is_sbr = bool(re.fullmatch(r'(?:\d+_)?SBR工作变量', path.stem, re.I))
            for row in rows:
                key = row.name.casefold()
                if key in globals_:
                    raise ContractError(f'{path}：全局变量 {row.name} 与 {globals_[key]} 重复。')
                globals_[key] = path
                if is_sbr:
                    sbr_declarations[key] = row
            if not is_sbr:
                add('全局变量', path.stem, rows)

    for path in source_files(dirs['programs'], legacy) if 'programs' in dirs else []:
        if not path.stem.casefold().startswith('sbr_'):
            continue
        head = header(read_st(path), path)
        marker = re.search(r'(?m)^\s*变量\s*[:：][ \t]*$', head)
        if not marker:
            if any(DECL.fullmatch(line.strip()) for line in head.splitlines()):
                raise ContractError(f'{path}：SBR 工作变量前缺少“变量：”。')
            continue
        rows = declarations(head[marker.end():], path, aliases, 'plain')
        effective = []
        for row in rows:
            key = row.name.casefold()
            canonical = sbr_declarations.get(key)
            if canonical is None or not same_type(row.dtype, canonical.dtype):
                raise ContractError(f'{path}：{row.name} 的类型 {row.dtype} 与 SBR工作变量声明不一致或缺失。')
            if key in sbr_uses:
                raise ContractError(f'{path}：{row.name} 已归属 {sbr_uses[key]}。')
            if row.initial and row.initial != canonical.initial:
                raise ContractError(f'{path}：{row.name} 的初值应只由 SBR工作变量声明定义。')
            sbr_uses[key] = path
            effective.append(canonical)
        add('SBR', path.stem, effective)
    unowned = sorted(sbr_declarations.keys() - sbr_uses.keys())
    if unowned:
        raise ContractError('存在未归属 SBR 的工作变量：' + '、'.join(sbr_declarations[key].name for key in unowned))

    inner_types = source_dirs(dirs['declarations'], ('Types',)).get('types') if 'declarations' in dirs else None
    if inner_types and 'types' in dirs:
        raise ContractError('同时存在 Declarations/Types 和顶层 types；请只保留一种结构体来源。')
    type_dir = inner_types or dirs.get('types')
    for path in source_files(type_dir, legacy) if type_dir else []:
        text = read_st(path)
        blocks = list(TYPES.finditer(text))
        if not blocks or len(blocks) != len(re.findall(r'(?mi)^\s*TYPE\b', text)):
            raise ContractError(f'{path}：仅支持 TYPE / STRUCT 结构体定义。')
        for block in blocks:
            rows = declarations(block[2], path, aliases, 'plain')
            if not rows:
                raise ContractError(f'{path}：结构体 {block[1]} 没有成员。')
            add('ST', block[1], rows)
    if not objects:
        raise ContractError('未识别到可生成的 ST 声明；确认源码目录和扩展名，旧 .cs 文本需显式启用 --legacy-cs。')
    return objects


def read_table(path, columns, structure, spec):
    raw = path.read_bytes()
    profile = spec['default_profile']
    for name, candidate in spec['profiles'].items():
        bom = bytes.fromhex(candidate.get('bom_hex', ''))
        if bom and raw.startswith(bom):
            profile = name
            raw = raw[len(bom):]
            break
    fmt = spec['profiles'][profile]
    try:
        rows = list(csv.reader(io.StringIO(raw.decode(fmt['encoding']), newline=''), delimiter=fmt['delimiter'], strict=True))
    except (UnicodeError, csv.Error) as exc:
        raise ContractError(f'{path}：无法按 {profile} 读取：{exc}') from exc
    trailing = structure and bool(rows) and rows[0] == columns + ['']
    header_row = columns + [''] if trailing else columns
    if not rows or rows[0] != header_row:
        raise ContractError(f'{path}：列名、分隔符或列顺序不符合模板。')
    records = []
    for index, values in enumerate(rows[1:], 1):
        if len(values) != len(header_row) or trailing and values[-1] != '' or values[0] != str(index):
            raise ContractError(f'{path}：第 {index + 1} 行的列数、空尾列或序号不合法。')
        row = dict(zip(columns, values))
        canonical_type(row['数据类型'])
        for attr, choices in spec['attribute_values'].items():
            if attr in row and row[attr] not in choices:
                raise ContractError(f'{path}：第 {index + 1} 行的 {attr} 值不合法。')
        records.append(row)
    return records, profile, trailing


def policy_values(policy, allowed, path, spec):
    if not isinstance(policy, dict) or any(k not in allowed or not isinstance(v, str) for k, v in policy.items()):
        raise ContractError(f'{path}：策略包含不适用的列或属性值不是字符串。')
    for attr, value in policy.items():
        if attr in spec['attribute_values'] and value not in spec['attribute_values'][attr]:
            raise ContractError(f'{path}：{attr} 的策略值不合法：{value!r}')
    return policy


def build_table(relative, rows, spec, policy, baseline):
    folder = relative.split('/')[0]
    schema = spec['outputs'][folder]
    columns = spec['columns'][schema]
    name_col = columns[2] if '类别' in columns else columns[1]
    allowed = set(spec['attributes']) & set(columns)
    entry = policy.get(relative, {})
    if not isinstance(entry, dict) or entry.keys() - {'profile', 'trailing_empty', 'defaults', 'attributes'}:
        raise ContractError(f'{relative}：存在未知的策略键。')
    defaults = policy_values(entry.get('defaults', {}), allowed, relative, spec)
    overrides = entry.get('attributes', {})
    if not isinstance(overrides, dict) or overrides.keys() - {row.name for row in rows}:
        raise ContractError(f'{relative}：属性策略引用了不存在的变量。')
    profile = spec['default_profile']
    trailing = schema == 'structure' and spec['default_structure_trailing_empty']
    original = {}
    if baseline is not None and (baseline / relative).is_file():
        base_file = baseline / relative
        data, profile, trailing = read_table(base_file, columns, schema == 'structure', spec)
        original = unique_map(data, lambda row: row[name_col], base_file)
    profile = entry.get('profile', profile)
    trailing = entry.get('trailing_empty', trailing)
    if not isinstance(profile, str) or profile not in spec['profiles'] or not isinstance(trailing, bool) or trailing and schema != 'structure':
        raise ContractError(f'{relative}：不适用的编码配置或空尾列设置。')
    formatted = []
    checks = []
    for index, row in enumerate(rows, 1):
        old = original.get(row.name.casefold(), {})
        if old and (not same_type(row.dtype, old['数据类型']) or old.get('类别', row.pin) != row.pin):
            old = {}
        record = {col: '' for col in columns}
        required = {'序号': str(index), name_col: row.name, '数据类型': row.dtype}
        if '类别' in columns:
            required['类别'] = row.pin
        record.update(required)
        record['注释'] = row.comment
        record.update(defaults)
        for attr in allowed - {'软元件地址'}:
            if attr in old and old[attr] != '':
                record[attr] = old[attr]
        if old:
            record['数据类型'] = old['数据类型']
        if row.initial:
            if '初始值' not in allowed:
                raise ContractError(f'{relative}：{row.name} 的该类表不支持初值。')
            record['初始值'] = row.initial
            required['初始值'] = row.initial
        explicit = policy_values(overrides.get(row.name, {}), allowed, relative, spec)
        record.update(explicit)
        required.update({key: record[key] for key in defaults.keys() | explicit.keys()})
        checks.append(required)
        formatted.append(record)
    return columns, profile, trailing, formatted, checks


def serialize(columns, profile, trailing, rows, spec):
    fmt = spec['profiles'][profile]
    out = io.StringIO(newline='')
    writer = csv.writer(out, delimiter=fmt['delimiter'], lineterminator=fmt['line_end'])
    tail = [''] if trailing else []
    writer.writerow(columns + tail)
    writer.writerows([row[column] for column in columns] + tail for row in rows)
    return bytes.fromhex(fmt.get('bom_hex', '')) + out.getvalue().encode(fmt['encoding'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('formats', help='显示共享格式规范。')
    for task in ('generate', 'check'):
        cmd = commands.add_parser(task)
        cmd.add_argument('--source', type=Path, required=True)
        cmd.add_argument('--tables', type=Path, required=True)
        cmd.add_argument('--policy', type=Path)
        cmd.add_argument('--legacy-cs', action='store_true')
        cmd.add_argument('--baseline', type=Path)
    args = parser.parse_args()
    try:
        spec = json.loads(SPEC_FILE.read_text(encoding='utf-8-sig'))
        if args.command == 'formats':
            print(json.dumps(spec, ensure_ascii=False, indent=2))
            return 0
        if not args.source.is_dir():
            raise ContractError(f'源码目录不存在：{args.source}')
        policy_root = json.loads(args.policy.read_text(encoding='utf-8-sig')) if args.policy else {}
        if not isinstance(policy_root, dict) or policy_root.keys() - {'tables'} or not isinstance(policy_root.get('tables', {}), dict):
            raise ContractError('策略须为仅包含可选 tables 对象的 JSON。')
        policy = policy_root.get('tables', {})
        objects = load_objects(args.source, spec, args.legacy_cs)
        if policy.keys() - objects.keys():
            raise ContractError('策略引用了未知表：' + '、'.join(sorted(policy.keys() - objects.keys())))
        baseline = getattr(args, 'baseline', None)
        if baseline is not None and not baseline.is_dir():
            raise ContractError(f'样表目录不存在：{baseline}')
        errors = []
        payloads = {}
        pending = 0
        for relative, rows in sorted(objects.items()):
            columns, profile, trailing, records, checks = build_table(relative, rows, spec, policy, baseline)
            if args.command == 'generate':
                try:
                    payloads[relative] = serialize(columns, profile, trailing, records, spec)
                except UnicodeError as exc:
                    raise ContractError(f'{relative}：不能按 {profile} 编码：{exc}') from exc
                pending += sum(any(col in record and not record[col] for col in ('初始值', '掉电保持', '网络公开'))
                               for record in records)
                continue
            folder = relative.split('/')[0]
            try:
                actual, detected, has_tail = read_table(args.tables / relative, columns, spec['outputs'][folder] == 'structure', spec)
                preferences = policy.get(relative, {})
                if detected != preferences.get('profile', detected) or has_tail != preferences.get('trailing_empty', has_tail):
                    errors.append(f'{relative}：文件编码或尾空列与策略不一致。')
                if len(actual) != len(checks):
                    errors.append(f'{relative}：声明应为 {len(checks)} 行，表格有 {len(actual)} 行。')
                for got, expected in zip(actual, checks):
                    for key, target in expected.items():
                        equal = same_type(got[key], target) if key == '数据类型' else got[key] == target
                        if not equal:
                            errors.append(f'{relative} 第 {got["序号"]} 项 {key}：表格 {got[key]!r}，应为 {target!r}。')
            except (OSError, ContractError) as exc:
                errors.append(f'{relative}：{exc}')
        if args.command == 'generate':
            target = args.tables.resolve()
            if target.exists() and (not target.is_dir() or any(target.iterdir())):
                raise ContractError(f'输出须为不存在或空的目录，拒绝覆盖：{target}')
            if target == args.source.resolve() or any(path in target.parents or path == target for path in source_dirs(args.source.resolve(), ('Declarations', 'FB', 'FC', 'Programs', 'Types')).values()):
                raise ContractError(f'输出不能位于源码目录中：{target}')
            if any(any(path.is_file() and path.suffix.lower() in {'.hcp', '.hcpp'} for path in parent.iterdir())
                   for parent in target.parents if parent.is_dir() and parent != Path(parent.anchor)):
                raise ContractError(f'输出不能位于 AutoShop 原生工程目录：{target}')
            for folder in spec['outputs']:
                (target / folder).mkdir(parents=True, exist_ok=True)
            for relative, payload in payloads.items():
                with (target / relative).open('xb') as output:
                    output.write(payload)
            if pending:
                print(f'待确认：{pending} 行留有未明确的初值、保持或网络公开属性。', file=sys.stderr)
        else:
            for error in errors:
                print(error, file=sys.stderr)
            if errors:
                return 1
            for folder in spec['outputs']:
                for extra in sorted((args.tables / folder).glob('*.csv')):
                    if f'{folder}/{extra.name}' not in objects:
                        print(f'提示：忽略未映射样表 {folder}/{extra.name}。', file=sys.stderr)
        verb = '生成' if args.command == 'generate' else '核对'
        print(f'{verb}完成：{len(objects)} 张表，{sum(map(len, objects.values()))} 条声明；未运行 AutoShop。')
        return 0
    except (OSError, ValueError, csv.Error) as exc:
        print(f'错误：{exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
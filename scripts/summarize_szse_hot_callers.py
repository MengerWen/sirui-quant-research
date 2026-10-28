"""从已签收的 P75 剖析文件提取高调用次数函数及完整调用者。"""
from __future__ import annotations

import argparse
from collections import deque
import hashlib
import json
from pathlib import Path
import pstats


TARGETS = (
    ('isinstance', '~', 0, '<built-in method builtins.isinstance>'),
    ('len', '~', 0, '<built-in method builtins.len>'),
    ('dict.get', '~', 0, "<method 'get' of 'dict' objects>"),
    ('str.upper', '~', 0, "<method 'upper' of 'str' objects>"),
    ('math.isfinite', '~', 0, '<built-in method math.isfinite>'),
    ('string_lambda', 'object_array.py', 439, '<lambda>'),
    ('exactness_generator', 'formal_exactness.py', 273, '<genexpr>'),
    ('datetime_iteration', 'datetimes.py', 647, '__iter__'),
    ('deepcopy', 'copy.py', 110, 'deepcopy'),
    ('namedtuple_make', '__init__.py', 453, '_make'),
    ('series_init', 'series.py', 0, '__init__'),
)


def function_row(key, values):
    primitive, calls, own, cumulative = values[:4]
    return dict(file=key[0], line=key[1], function=key[2],
        primitive_calls=primitive, calls=calls, self_cpu_seconds=own,
        cumulative_cpu_seconds=cumulative)


def project_callers(stats, key):
    """越过库包装层，列出最先进入的项目调用者及对应边。"""
    pending, visited, found = deque([(key, 0)]), set(), {}
    while pending and len(visited) < 256:
        target, depth = pending.popleft()
        if target in visited or depth >= 8:
            continue
        visited.add(target)
        for caller, counts in stats[target][4].items():
            normalized = caller[0].replace('\\', '/')
            if '/sirui-quant-research/' in normalized:
                entry = found.setdefault(caller, dict(**function_row(caller, stats[caller]),
                    library_depth=depth + 1, edges=[]))
                if len(entry['edges']) < 4:
                    entry['edges'].append(dict(callee=dict(file=target[0], line=target[1], function=target[2]),
                        **function_row(caller, counts)))
            elif caller in stats:
                pending.append((caller, depth + 1))
    return sorted(found.values(), key=lambda row: (row['library_depth'], -row['cumulative_cpu_seconds'], row['file']))[:32]


def summarize(summary_path):
    document = json.loads(summary_path.read_text(encoding='utf-8'))
    if not document['all_stock_calls_profiled'] or not document['panel_bit_comparison']['passed']:
        raise ValueError('输入不是完整且已签收的剖析摘要')
    merged = None
    for row in document['profile_files']:
        path = Path(row['path'])
        payload = path.read_bytes()
        if len(payload) != row['bytes'] or hashlib.sha256(payload).hexdigest() != row['sha256']:
            raise ValueError('归档剖析文件身份不符: ' + str(path))
        if merged is None:
            merged = pstats.Stats(str(path))
        else:
            merged.add(str(path))
    if merged is None:
        raise ValueError('没有已登记的剖析文件')
    functions = []
    for label, file, line, name in TARGETS:
        matches = [(key, value) for key, value in merged.stats.items()
            if key[0].endswith(file) and key[2] == name and (not line or key[1] == line)]
        if len(matches) != 1:
            raise ValueError(f'目标函数定位不唯一: {label}, {len(matches)}')
        key, value = matches[0]
        callers = [function_row(caller, counts) for caller, counts in value[4].items()]
        callers.sort(key=lambda row: (-row['calls'], -row['cumulative_cpu_seconds'], row['file']))
        functions.append(dict(label=label, **function_row(key, value), callers=callers,
            project_callers=project_callers(merged.stats, key)))
    return dict(schema_version='szse-profile-hot-callers-v1', date=document['date'],
        revision=document['revision'], files=len(document['profile_files']),
        source_summary=dict(path=str(summary_path), sha256=hashlib.sha256(summary_path.read_bytes()).hexdigest()),
        profile_files=document['profile_files'],
        caveat='秒数包含 cProfile 插桩开销，只用于调用链诊断；不用于未插桩速度外推。嵌套累计秒数不能相加。库包装层聚合不同操作，间接项目入口仅为候选，最多展示最近32个入口，不能将其全部累计时间归因于目标。完整直接调用者不截断。',
        functions=functions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile-summary', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = summarize(args.profile_summary)
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps(dict(output=str(args.output), files=result['files'],
        functions=[dict(label=row['label'], calls=row['calls'],
            cumulative_cpu_seconds=row['cumulative_cpu_seconds'], top_callers=row['callers'][:5])
            for row in result['functions']]), ensure_ascii=False))


if __name__ == '__main__':
    main()

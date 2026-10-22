"""Enumerate canonical Git source and function changes in calibration identities."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import subprocess

ROOTS = ('因子/algobench/src/algobench/', '因子/lowlat/src/lowlat/', 'lv2_snapshot_workspace/src/snapshot/')
SCRIPTS = {'scripts/'+name for name in (
    'calibrate_kernel_scales.py', 'run_open5m_kernel_calibration_szse_history.py',
    'build_open5m_kernel_calibration_result.py', 'run_open5m_real_data_calibration.py',
    'run_open5m_selected_date_calibration.py', 'build_open5m_selected_date_calibration_result.py',
    'calibrate_open5m_f40_stages.py', 'build_open5m_runtime_parameters.py')}


def sources(revision):
    names = subprocess.check_output(['git', 'ls-tree', '-rz', '--name-only', revision]).decode().split('\0')
    selected = [name for name in names if name.endswith('.py') and
                (name in SCRIPTS or (name.startswith(ROOTS) and '/ml/' not in name))]
    packed = subprocess.check_output(['git', 'cat-file', '--batch'],
        input=''.join(revision+':'+name+'\n' for name in selected).encode())
    result, position = {}, 0
    for name in selected:
        end = packed.index(b'\n', position)
        header = packed[position:end].split()
        if len(header) != 3 or header[1] != b'blob':
            raise ValueError('scientific source is not a Git blob')
        size = int(header[2])
        result[name] = packed[end+1:end+1+size]
        position = end+size+2
    return result


def functions(raw):
    tree = ast.parse(raw.decode('utf-8-sig'))
    result = {}
    def visit(node, prefix=''):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix+child.name
                if not isinstance(child, ast.ClassDef):
                    result[name] = hashlib.sha256(ast.dump(child, include_attributes=False).encode()).hexdigest()
                visit(child, name+'.')
            else:
                visit(child, prefix)
    visit(tree)
    return result


def classification(name):
    leaf = Path(name).name
    if leaf in {'options.py', 'szse.py', 'visible.py', 'event_prestate.py', 'event_prestate_accel.py'}:
        return 'replay_path', 'S1签收的股票日无terminal_incomplete；新增v7分支为空，原数值路径保持。'
    if leaf in {'preregister.py', 'formal_model328_manifest.py', 'formal_corrected344_manifest.py'}:
        return 'frozen_scope_identity', '冻结清单按其历史注册定义重建；344身份及六核config_hash与S1一致。'
    if leaf in {'formal_calibration_lineage.py', 'formal_calibration_source_gaps.py', 'formal_calibration_compatibility.py',
                 'run_open5m_kernel_calibration_szse_history.py', 'build_open5m_kernel_calibration_result.py'}:
        return 'calibration_control_and_lineage', '复用既有候选、sink、正值过滤及三层中位数；缺口仅在精确失败四元组匹配时生效。'
    if leaf == 'formal_engine.py':
        return 'shared_graph_inactive_impacts_branch', '六核仅请求PAIRS或LIFECYCLE；依赖闭包不含IMPACTS，改动的market impacts构造不执行。'
    if leaf.startswith('sse_visible') or leaf in {'depth_match_panel.py', 'depth_match_registry.py'}:
        return 'outside_szse_kernel_path', '沪市可见口径及深度匹配因子不在SZSE六核候选统计依赖闭包内。'
    return 'outside_kernel_statistical_path', '结构、冲击、响应和评分定义在候选统计sink之后；六核不请求这些结果。'


def run(base, target):
    before, after = sources(base), sources(target)
    changes = []
    for name in sorted(set(before) | set(after)):
        a, b = before.get(name, b''), after.get(name, b'')
        if a == b:
            continue
        old, new = functions(a), functions(b)
        category, reason = classification(name)
        changes.append(dict(path=name, source_sha256=hashlib.sha256(a).hexdigest(),
            target_sha256=hashlib.sha256(b).hexdigest(), classification=category, rationale=reason,
            changed_functions=[key for key in sorted(set(old) | set(new)) if old.get(key) != new.get(key)],
            canonical_git_bytes=True))
    identity = dict(schema_version='open5m-calibration-scientific-code-v1',
                    files={name:hashlib.sha256(raw).hexdigest() for name,raw in after.items()})
    encoded = json.dumps(identity,sort_keys=True,ensure_ascii=False,separators=(',', ':'),allow_nan=False).encode()
    return dict(base_revision=base, target_revision=target, changed_file_count=len(changes), changes=changes,
        target_scientific_code_sha256=hashlib.sha256(encoded).hexdigest(),
        kernel_dependency_closure=['prestate', 'lifecycle', 'pairs'],
        prior_acceptance_invariant='all S1 signed stock-days passed the complete-known-contiguous-v1 strict terminal closure check')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', required=True)
    parser.add_argument('--target', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(run(args.base,args.target),ensure_ascii=False,indent=2,sort_keys=True)+'\n',encoding='utf-8',newline='\n')

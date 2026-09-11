#!/usr/bin/env python3
"""Integrate verified, sealed C3.3 results into three bounded report regions."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
from pathlib import Path
import re


def _one(pattern, replacement, text):
    result, count = re.subn(pattern, lambda _: replacement, text, flags=re.S)
    if count != 1:
        raise ValueError(f'expected exactly one C33 target; found {count}')
    return result


def render_update(source, visual, result):
    if not all(result.get(k) is True for k in ('complete_business_run', 'correctness_passed', 'performance_passed', 'sealed')):
        raise ValueError('HTML integration requires a complete correct performance-passed sealed run')
    if set(visual.get('modules', {})) != set('Q T L A W R'.split()):
        raise ValueError('all six C33 modules are required')
    day = html.escape(visual['date'])
    seconds = result['business_wall_seconds']
    target = result.get('performance_target_seconds', 30)
    if seconds > target or visual.get('full_history_executed') is not False:
        raise ValueError('single-day report has invalid scope or performance evidence')
    status = f'{day} 单日完整预检；性能达标，等待人工审核；全历史尚未执行。'
    summary = ''.join(f'<tr><td>{module}</td><td>{html.escape(value["table"])}</td><td>{value.get("rows", len(value.get("display_records", []))):,}</td></tr>'
                      for module, value in visual['modules'].items())
    detail = []
    for module, value in visual['modules'].items():
        columns = value.get('display_columns', list(value.get('display_records', [{}])[0]) if value.get('display_records') else [])
        records = value.get('display_records', [])
        header = ''.join('<th>' + html.escape(c) + '</th>' for c in columns)
        body = ''.join('<tr>' + ''.join('<td>' + html.escape(str(row.get(c, ''))) + '</td>' for c in columns) + '</tr>' for row in records)
        detail.append(f'<details><summary>{module}：实测统计</summary><div style="overflow:auto;max-height:40vh"><table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div></details>')
    records = visual['modules']['Q'].get('display_records', [])
    maximum = max((r.get('pair_count', 0) for r in records), default=1) or 1
    bars = []
    for i, row in enumerate(records):
        count = row['pair_count']
        height = 180 * count / maximum
        x = 55 + i * 67
        color = {'BB': '#2675bf', 'SS': '#d75b4a', 'BS': '#5d9672'}[row['side_relation']]
        bars.append(f'<rect x="{x}" y="{205-height}" width="40" height="{height}" fill="{color}"/>'
                    f'<text x="{x+20}" y="{195-height}" text-anchor="middle" font-size="10">{count:,}</text>'
                    f'<text x="{x+20}" y="225" text-anchor="middle" font-size="10">{row["time_tolerance_ms"]}ms {row["side_relation"]}</text>'
                    f'<text x="{x+20}" y="241" text-anchor="middle" font-size="10">{html.escape(str(row.get("quantity_group", "全部股数")))}</text>')
    chart = f'<svg id="c33-single-day" viewBox="0 0 {max(700, 75 + len(records) * 67)} 260" role="img" aria-label="单日配对数：时间容差、买卖方向和股数组别">' + ''.join(bars) + '</svg>'
    figure = (f'<section class="slide" data-label="C3.3"><div class="slide-inner">'
              f'<header class="slide-head"><span class="figure-no">FIGURE 04 · SINGLE DAY</span>'
              f'<div><h2>C3.3：跨股票同步订单行为</h2><p class="dek">{status}</p></div></header>'
              '<div class="chart-card">' + chart + '<table><thead><tr><th>模块</th><th>派生表</th><th>结果行数</th></tr></thead>'
              f'<tbody>{summary}</tbody></table><p>时间容差：20ms / 100ms / 1s；方向：BB / SS / BS；全部正整数股数。</p>'
              '<p>每对跨股票订单只计一次，每张订单可以参与多对。100 股和其他股数均保留。</p>'
              f'<p>完整业务进程实测 {seconds:.6f} 秒。只完成一次达标运行，未验证多次运行稳定性。</p>'
              '<p>旧版 10ms / 20ms 历史结果在后续独立图页保留，与本次合同不同。</p></div>'
              + ''.join(detail) +
              f'<div class="caption"><span>{status}</span><span>C3.3 · Q / T / L / A / W / R</span></div></div></section>')
    target_pattern = r'<section\b[^>]*data-label="C3\.3"[^>]*>.*?</section>'
    original = re.findall(target_pattern, source, flags=re.S)
    if len(original) != 1:
        raise ValueError('expected exactly one C33 target')
    history = ''
    if 'data-label="C3.3 历史初筛"' not in source:
        history = original[0].replace('data-label="C3.3"', 'data-label="C3.3 历史初筛"', 1)
    updated = _one(target_pattern, figure + history, source)
    updated = _one(r'<article class="evidence">(?:(?!</article>).)*C3\.3(?:(?!</article>).)*</article>',
        f'<article class="evidence"><b>{seconds:.2f}s</b><h3>C3.3 六模块完整单日预检</h3><p>{status}</p>'
        '<span class="status fix">等待人工审核</span></article>', updated)
    updated = _one(r'<article class="route-card">(?:(?!</article>).)*C3\.3(?:(?!</article>).)*</article>',
        '<article class="route-card"><span class="micro">C3.3 / REVIEW</span><h3>审核六类同步行为证据</h3>'
        f'<p>{status}配对数、参与订单数和股票端点数分别报告；保留多对多配对定义。</p></article>', updated)
    ids = re.findall(r'\bid=["\x27]([^"\x27]+)["\x27]', updated)
    if len(ids) != len(set(ids)):
        raise ValueError('duplicate DOM IDs in report')
    return updated


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run-root', type=Path, required=True)
    parser.add_argument('--html', type=Path, required=True)
    args = parser.parse_args()
    root = args.run_root
    seal = json.loads((root / 'SEALED.json').read_text(encoding='utf-8'))
    if seal.get('sealed') is not True:
        raise ValueError('run is not sealed')
    evidence = root / 'evidence/SHA256SUMS'
    if hashlib.sha256(evidence.read_bytes()).hexdigest() != seal.get('evidence_sha256'):
        raise ValueError('sealed evidence manifest hash mismatch')
    for line in evidence.read_text(encoding='utf-8').splitlines():
        digest, name = line.split('  ', 1)
        target = (root / name).resolve()
        if not target.is_relative_to(root.resolve()) or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError(f'sealed artifact hash mismatch: {name}')
    for name, expected in json.loads((root / 'evidence/business-sha256.json').read_text(encoding='utf-8')).items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f'business artifact hash mismatch: {name}')
    manifest = json.loads((root / 'run_manifest.json').read_text(encoding='utf-8'))
    visual_name = 'visualization.json' if manifest.get('schema') == 'c33-full-market-summary-v2' else 'c33-visual-data.json'
    visual = json.loads((root / 'report' / visual_name).read_text(encoding='utf-8'))
    result = json.loads((root / 'RESULT.json').read_text(encoding='utf-8'))
    source = args.html.read_bytes()
    updated = render_update(source.decode('utf-8'), visual, result)
    args.html.write_bytes(updated.encode('utf-8'))
    print(json.dumps({'target': str(args.html.resolve()), 'before_sha256': hashlib.sha256(source).hexdigest(),
                      'after_sha256': hashlib.sha256(updated.encode('utf-8')).hexdigest()}))


if __name__ == '__main__':
    main()

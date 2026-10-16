"""从已保存的股票日计时收据绘制13层规模对照，不读取逐笔数据。"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.ticker import ScalarFormatter


def read(path):
    return json.loads(gzip.decompress(path.read_bytes()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence', type=Path, required=True)
    parser.add_argument('--activity', type=Path, required=True)
    args = parser.parse_args()
    with args.activity.open(encoding='utf-8-sig', newline='') as stream:
        activity = {row['code']: int(row['N']) for row in csv.DictReader(stream)}
    rows = []
    for path in sorted((args.evidence/'baseline13').glob('*-v2.json.gz')):
        old, new = read(path), read(args.evidence/'optimized13-stream'/path.name)
        code = old['code']
        if old['member_fingerprints'] != new['member_fingerprints'] or old['column_sha256'] != new['column_sha256']:
            raise ValueError('计时对照必须对应逐位相等的计算：'+code)
        rows.append(dict(code=code, orders=activity[code], candidates=old['candidates']['rows'],
            baseline_engine_seconds=old['phases']['engine'], stream_engine_seconds=new['phases']['engine']))
    rows.sort(key=lambda row: (row['orders'], row['code']))
    if len(rows) != 13:
        raise ValueError('需要完整13层收据')
    with (args.evidence/'timing13.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=tuple(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    plt.rcParams.update({'font.family':'sans-serif', 'font.sans-serif':['Microsoft YaHei','DejaVu Sans'],
        'font.size':11, 'axes.spines.top':False, 'axes.spines.right':False, 'svg.fonttype':'none'})
    figure, axes = plt.subplots(1, 2, figsize=(11.6, 4.8), sharey=True)
    for axis, xkey, xlabel in zip(axes, ('orders','candidates'), ('公开订单数（笔，对数刻度）','候选边数（条，对数刻度）')):
        for ykey, label, color, marker, line in (
            ('baseline_engine_seconds','ef5ae7fe 基准','#9C3B10','o','--'),
            ('stream_engine_seconds','可见资格在线归约','#155A83','s','-')):
            ordered = sorted(rows, key=lambda row: row[xkey])
            axis.plot([row[xkey] for row in ordered], [row[ykey] for row in ordered],
                marker=marker, linestyle=line, color=color, linewidth=1.3, markersize=5, label=label)
        axis.set(xscale='log', yscale='log', xlabel=xlabel)
        axis.grid(axis='y', which='major', color='#DADADA', linewidth=.6)
        axis.xaxis.set_major_formatter(ScalarFormatter())
        for code, offset in (('002712',(-47,-22)),('301630',(-25,12)),('002001',(-16,-26))):
            row = next(row for row in rows if row['code'] == code)
            axis.annotate(code, (row[xkey],row['baseline_engine_seconds']), xytext=offset,
                textcoords='offset points', fontsize=10, color='#222222')
    axes[0].set_ylabel('引擎耗时（秒，对数刻度）')
    handles, labels = axes[0].get_legend_handles_labels()
    figure.legend(handles, labels, loc='upper center', bbox_to_anchor=(.5,.92),
        ncol=2, frameon=False, fontsize=10)
    figure.suptitle('2026-06-30 深市13层代表股：规模与可见口径耗时', fontsize=14, y=.98)
    figure.text(.08,.015,'同一冻结R19；57成员、270列逐位相等。连线仅连接代表股，不作统计拟合。',fontsize=10,color='#333333')
    figure.tight_layout(rect=(0,.06,1,.85))
    for suffix in ('png','svg'):
        path = args.evidence/f'timing13.{suffix}'
        figure.savefig(path, dpi=180)
        if suffix == 'svg':
            path.write_text('\n'.join(line.rstrip() for line in path.read_text(encoding='utf-8').splitlines())+'\n', encoding='utf-8')
    plt.close(figure)
    print(json.dumps({'stocks':len(rows),'csv':'timing13.csv','figures':['timing13.png','timing13.svg']}))


if __name__ == '__main__':
    main()

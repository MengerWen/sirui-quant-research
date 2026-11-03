"""Render the archived Development diagnostics without selecting candidate columns."""
from __future__ import annotations

import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path

import pandas as pd
from candidate_diagnostic_statistics import restore_summary


def number(value, precision=6):
    if value is None or pd.isna(value):
        return 'NA'
    return f'{value:.{precision}g}'


def cell(value):
    return f"{number(value['mean'])} / {number(value['se'])} / {value['n']}"


def table(lines, headers, rows):
    lines.extend(['', '| '+' | '.join(headers)+' |', '| '+' | '.join(['---']*len(headers))+' |'])
    for row in rows:
        lines.append('| '+' | '.join(str(x).replace('|', '\\|').replace('\n',' ') for x in row)+' |')


def render(evidence, output):
    run = json.loads((evidence/'run.json').read_text(encoding='utf-8'))
    raw = (evidence/'summary.json.gz').read_bytes()
    if hashlib.sha256(raw).hexdigest() != run['output_sha256']['summary']:
        raise ValueError('summary SHA differs from run identity')
    csv_raw = (evidence/'variants.csv').read_bytes()
    if hashlib.sha256(csv_raw).hexdigest() != run['output_sha256']['variants']:
        raise ValueError('flat results SHA differs from run identity')
    summary = restore_summary(json.loads(gzip.decompress(raw)))
    if not run['passed'] or any(day > '2025-09-30' or day < '2024-01-02' for day in summary['dates']):
        raise ValueError('report requires passed Development-only results')
    guard_path = evidence/'guard.json'
    guard = json.loads(guard_path.read_text(encoding='utf-8')) if guard_path.exists() else None
    lifecycle_path = evidence/'lifecycle.json'
    lifecycle = json.loads(lifecycle_path.read_text(encoding='utf-8')) if lifecycle_path.exists() else {}
    flat = pd.read_csv(evidence/'variants.csv')
    variants, signals, horizons = summary['variants'], summary['signals'], summary['horizons']
    lines = ['# 候选因子单因子诊断：深市 Development', '',
        '只使用 Development 段（2024-01-02 至 2025-09-30）；test 段未统计。结果只存档，不作入库或入模依据。61 列 × 6 条信号 × 3 个周期涉及大量比较，单个 t 值不能单独解读。', '',
        f"实际覆盖 {len(summary['dates'])} 个交易日、{run['stock_days']:,} 个股票日、{run['variant_count']} 列。股票池取深市 683 日结果集合的逐日键；候选值逐日一一对应，收益标签按股票池左连接，缺成交保留缺失。", '',
        '收益合同：09:36 分钟 VWAP 入场，09:46 分钟 VWAP、11:30 分钟 VWAP、15:00 收盘价出场；分钟按结束时刻标记，不复权，不回退。逐日 IC 至少 30 个有效配对；常数截面为缺失。跨日有效日等权，Newey–West 使用 Bartlett lag 1，ICIR 不年化。', '',
        '平均秩分组保留并列值，空组记缺失。控制变量的连续分组在每条信号、每个周期的配对股票内重新形成；缺失独立成组，类别变量保留原生类别，未知和缺失分别成组。market 三等份只按 Development 全段变量值形成，分期继续使用同一组别。', '',
        '下表组内单元格按“均值 / 普通标准误 / 有效日数”排列。跨日 NW 标准误、NW t、ICIR、正值占比、年度、季度、月度及逐日序列均保存在证据。控制项自身收益 IC 是附表，不是这类因子的检验对象；接近 0 不说明它没用。名义类别没有有序 Pearson/Rank IC，不作整数编码。', '',
        f"代码版本：`{run['code_sha']}`。集合 SHA：`{run['collection_sha256']}`；标签 manifest SHA：`{run['labels_sha256']}`。输入 manifest、载荷 SHA、解释器和参数见 [run.json]({evidence.name}/run.json)；函数级复用清单见 [reuse.json]({evidence.name}/reuse.json)。", '',
        '## 覆盖和信号方向']
    coverage = Counter(('market' if v['metadata']['scope']=='market' else v['metadata']['role']) for v in variants)
    table(lines,['角色','列数'],[(k,coverage[k]) for k in ('predictor','conditioner','control','market')])
    table(lines,['变体','行数','已知值','缺失','未知','非缺失唯一值数'],
          [(identity,*[c[k] for k in ('rows','known','missing','unknown','distinct_nonmissing_values')])
           for identity,c in run['coverage'].items()])
    table(lines,['信号','10m 的 s','lunch 的 s','close 的 s'],
          [(signal,*[number(s,2) for s in summary['signal_signs'][j]]) for j,signal in enumerate(signals)])
    lines.extend(['', 's 为该信号在 Development 全段日均 Rank IC 的符号，强度为逐日 Rank IC × s。净信号分别为同分母下 f54 买减卖、f133 买减卖。', '',
                  '`VAR-ACTIVITY-GRAIN-001-06`、`VAR-REGIME-LISTINGAGE-001-02` 按签收记录标注为“不入模”，本次照常诊断。', '', '## 预测收益：6 列'])
    rows = []
    for v in variants:
        m=v['metadata']
        if m['scope']!='stock' or m['role']!='predictor':continue
        for h in horizons:
            result=v['predictor'][h];full=result['periods'][0]
            rows.append((m['variant_id'],h,number(full['ic'][0][0]),number(full['ic'][1][0]),number(full['ic'][1][3]),
                int(full['ic'][1][4]),*[number(x[0]) for x in full['spread']],
                int(min(result['daily_unique_values'])),int(max(result['daily_unique_values']))))
    table(lines,['变体','周期','Pearson IC','Rank IC','Rank NW t','日数','G10−G1','G40−G1','前20%−后20%','逐日唯一值最少','最多'],rows)
    lines.extend(['','每个变体的 10/40 组原始收益、分组超额、实际股票数、原值分箱、散点和 OLS 存于 summary。原值分箱的 0.5%/99.5% 边界在读取收益标签前冻结。','','## 股票调节：9 列'])
    rows=[]
    for v in variants:
        m=v['metadata']
        if m['scope']!='stock' or m['role']!='conditioner':continue
        full=v['periods'][0]
        for j,signal in enumerate(signals):
            for h_index,h in enumerate(horizons):
                d=full['difference'][j][h_index]
                rows.append((m['variant_id'],signal,h,*[cell(full['groups'][g][j][h_index]) for g in range(5)],
                             number(d['mean']),number(d['nw_t']),d['n']))
    table(lines,['变体','信号','周期','G1','G2','G3','G4','G5','G5−G1','配对差 NW t','日数'],rows)
    lines.extend(['','## 股票控制：30 列','','原 IC 和残差 IC 使用每天同一批信号、收益均有效的股票。残差为信号减去组内均值；差值为残差 IC 减原 IC。'])
    rows=[]
    for v in variants:
        m=v['metadata']
        if m['scope']!='stock' or m['role']!='control':continue
        full=v['periods'][0]
        for j,signal in enumerate(signals):
            for h_index,h in enumerate(horizons):
                a,b,d=[full[k][j][h_index] for k in ('raw','residual','difference')]
                rows.append((m['variant_id']+('（不入模）' if m['excluded_from_model'] else ''),signal,h,
                    cell(a),number(a['nw_t']),cell(b),number(b['nw_t']),number(d['mean']),number(d['nw_t']),number(full['residual_ratio'][j][h_index])))
    table(lines,['变体','信号','周期','原 IC','原 NW t','残差 IC','残差 NW t','差值','差值 NW t','残差/原均值'],rows)
    lines.extend(['','### 连续控制项与信号的日均截面 Spearman 相关'])
    rows=[]
    for v in variants:
        m=v['metadata']
        if m['scope']!='stock' or m['role']!='control' or m['categorical']:continue
        for j,signal in enumerate(signals):
            s=v['periods'][0]['exposure'][j]
            rows.append((m['variant_id'],signal,cell(s),number(s['nw_t'])))
    table(lines,['变体','信号','相关','NW t'],rows)
    lines.extend(['','### 类别控制项：各类别信号均值（先逐日平均）'])
    rows=[]
    for v in variants:
        m=v['metadata']
        if not m['categorical']:continue
        for category,values in v['periods'][0]['category_means'].items():
            for j,signal in enumerate(signals):rows.append((m['variant_id'],category,signal,cell(values[j])))
    table(lines,['变体','类别','信号','均值 / SE / 日数'],rows)
    lines.extend(['','## market：16 列'])
    rows=[]
    for v in variants:
        m=v['metadata']
        if m['scope']!='market':continue
        full=v['periods'][0]
        rows.append((m['variant_id'],full['unique_values'],full['missing_days'],*full['counts'],v['longest_constant_run_days']))
    table(lines,['变体','唯一值','缺失日','第一份日数','第二份日数','第三份日数','最长同值连续日数'],rows)
    rows=[]
    for v in variants:
        m=v['metadata']
        if m['scope']!='market':continue
        full=v['periods'][0]
        for j,signal in enumerate(signals):
            for h_index,h in enumerate(horizons):
                d=full['differences'][j][h_index];c=full['correlations'][j][h_index]
                rows.append((m['variant_id'],signal,h,*[cell(full['groups'][g][j][h_index]) for g in range(3)],
                             number(d['difference']),number(d['welch_t']),number(c['spearman']),c['n']))
    table(lines,['变体','信号','周期','第一份','第二份','第三份','第三份−第一份','Welch t','变量与强度 Spearman','日数'],rows)
    lines.extend(['','## 方向对照','','predictor 按各变体、周期的 Rank IC 均值对照，六条信号行不重复计数；conditioner 按变体、信号、周期的组差对照。control 不对照；unknown/nonmonotonic 仅记录形状。'])
    rows=[]
    for role, scope in [('predictor','stock'),('conditioner','stock'),('conditioner','market'),('control','stock'),('control','market')]:
        selected=flat.loc[flat.role.eq(role)&flat.scope.eq(scope)]
        if role=='predictor':selected=selected.drop_duplicates(['variant_id','horizon'])
        counts=Counter(selected.direction_observed)
        rows.append((role,scope,len(selected),*[counts[k] for k in ('same','opposite','undefined','shape_only','not_applicable')]))
    table(lines,['role','scope','对照项','同号','异号','未定义','只记形状','不适用'],rows)
    lines.extend(['','逐变体的对照保存在 [variants.csv]('+evidence.name+'/variants.csv)。这些数字只记录符号对应关系。','','## 附表：调节和控制项自身的收益 IC'])
    rows=[]
    for v in variants:
        m=v['metadata']
        if m['scope']!='stock' or m['role']=='predictor' or m['categorical']:continue
        for h_index,h in enumerate(horizons):
            a,b=v['own_return_ic']['periods'][0][h_index]
            rows.append((m['variant_id'],h,number(a['mean']),number(a['nw_t']),number(b['mean']),number(b['nw_t']),b['n']))
    table(lines,['变体','周期','Pearson IC','NW t','Rank IC','NW t','日数'],rows)
    lines.extend(['','### market 与当日全股票等权收益的时序 Spearman'])
    rows=[]
    for v in variants:
        if v['metadata']['scope']!='market':continue
        for h_index,h in enumerate(horizons):
            c=v['periods'][0]['return_correlation'][h_index]
            rows.append((v['metadata']['variant_id'],h,number(c['spearman']),c['n']))
    table(lines,['变体','周期','Spearman','日数'],rows)
    lines.extend(['','## 运行、资源与容量','',f"入口墙钟 {number(run['wall_seconds'])} 秒，累计 CPU {number(run['cpu_seconds'])} 秒；逐日计算墙钟 {number(run['compute_wall_seconds'])} 秒，CPU {number(run['day_cpu_seconds'])} 秒，平均有效核 {number(run['average_compute_cores'])}，吞吐 {number(run['stock_days_per_second'])} 股票日/秒。进程数 {run['workers']}，进程内原生线程 {run['native_threads']}。"])
    if run.get('postprocessing'):
        p=run['postprocessing']
        lines.extend(['',f"计算 guard 退出码为 {p['source_guard_exit_code']}，触发项为 30 MB 证据体积检查。控制项逐日差值通过原 IC 和残差 IC 精确重建，全部统计量及逐日序列的规范内容 SHA 为 `{p['scientific_content_sha256']}`。使用 `candidate_diagnostic_statistics.restore_summary` 读取完整结构；没有重跑诊断计算。"])
    if guard is not None:
        usage=guard.get('resource_usage',guard.get('command_resource_usage',{}))
        lines.extend(['',f"guard 端到端吞吐 {number(run['stock_days']/usage['wall_seconds'])} 股票日/秒，内存峰值 {number(usage['memory_peak_bytes']/1024**3)} GiB。逐日阶段包含签收回读与计算，现有计时没有拆分两者；平均有效核是混合阶段的指标，未达到 16 核满载。",'', 'guard 实际资源记录：','', '```json',json.dumps(usage,ensure_ascii=False,indent=2),'```'])
    lines.extend(['','容量记录：','','```json',json.dumps(run['capacity'],ensure_ascii=False,indent=2),'```','',
        '检查按短计算缩减：不做进程数对照、恢复矩阵和速度门。保留静态身份与逐日键检查、计数守恒、各角色独立复算；容差 1e-10。检查结果、适用日期和变体见 run.json。','','## 保留、清理和未完成项','','```json',json.dumps(lifecycle,ensure_ascii=False,indent=2),'```'])
    output.write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return dict(report=str(output),bytes=output.stat().st_size,rows=len(flat))


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(render(args.evidence,args.output),ensure_ascii=False))

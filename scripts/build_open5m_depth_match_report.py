#!/usr/bin/env python3
"""Build an offline DM research report, figures and 24 portable notebooks."""
from __future__ import annotations

import argparse
import base64
from datetime import datetime
import html
import json
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import nbformat
from algobench.depth_match_registry import depth_match_columns,depth_match_contract
from algobench.depth_match_evaluation import LABEL,align,ols
from algobench.depth_match_run import exact_checkout,read_json,atomic_json,file_hash,json_safe
from evaluate_open5m_depth_match import load_inputs


def save(fig,path):
    fig.tight_layout();fig.savefig(path,dpi=120);plt.close(fig)


def plot_scatter(x,y,path):
    x=np.asarray(x,float);y=np.asarray(y,float);mask=np.isfinite(x)&np.isfinite(y);x=x[mask];y=y[mask]
    fit=ols(x,y);fig,axes=plt.subplots(1,2,figsize=(12,4))
    counts=[]
    for ax,title in zip(axes,('All paired observations','P0.5–P99.5 view; fit uses all observations')):
        collection=ax.scatter(x,y,s=.3,alpha=.15,rasterized=True)
        counts.append(len(collection.get_offsets()))
        if len(x) and np.isfinite(fit['beta']):
            limits=np.array([x.min(),x.max()]);ax.plot(limits,fit['alpha']+fit['beta']*limits,color='#b33827')
        ax.set_title(title);ax.set_xlabel('Raw factor');ax.set_ylabel('Same-day return')
    if len(x):
        for setter,values in ((axes[1].set_xlim,x),(axes[1].set_ylim,y)):
            low,high=np.quantile(values,[.005,.995])
            if low<high:setter(low,high)
    save(fig,path)
    return dict(full_points=counts[0],zoom_points=counts[1],fit_n=fit['n'],sampled=False)


def build_notebooks(root,revision):
    root=Path(root);directory=root/'notebooks'
    if directory.exists():raise FileExistsError(directory)
    directory.mkdir()
    contract=depth_match_contract();files={};names=[]
    for spec in contract['specs']:
        column=f"{spec['name']}_{spec['side']}";name=column+'.ipynb'
        markdown=(f"# {column} · {spec['title']}\n\n公式：`{spec['formula']}`。方向：{spec['side']}。\n\n"
            f"分母：窗口内全部有效去重新订单数，双边合计。窗口：[09:30:00,09:35:00)，Asia/Shanghai。\n\n"
            f"参数：`{json.dumps(spec['parameters'],ensure_ascii=False)}`。\n\n"
            "未知订单不给分子正贡献；分母保留。N=0 或该侧有订单但全部不可判定时为 NaN；空侧为 0。\n\n"
            "收益为同日 [09:44,09:45) VWAP / 09:35 前最后有效成交价 - 1。累计 IC 不是资金净值。")
        code=('from pathlib import Path\nimport json\nimport pandas as pd\n'
            'RUN_ROOT = Path("..").resolve()\nRUN_ROOT = Path(RUN_ROOT)\n'
            'manifest = json.loads((RUN_ROOT / "evaluation/evaluation_manifest.json").read_text(encoding="utf-8"))\n'
            'assert manifest["status"] == "complete"\n'
            f'assert manifest["revision"] == "{revision}"\n'
            f'column = "{column}"\n'
            'daily = pd.read_parquet(RUN_ROOT / "evaluation/daily_ic.parquet")\n'
            'daily = daily.loc[daily.formal_column.eq(column)].copy()\n'
            'daily.head()')
        notebook=nbformat.v4.new_notebook(cells=[nbformat.v4.new_markdown_cell(markdown),nbformat.v4.new_code_cell(code)],
            metadata={'kernelspec':{'display_name':'Python 3','language':'python','name':'python3'},
                      'language_info':{'name':'python'},'depth_match':{'revision':revision,'column':column}})
        nbformat.write(notebook,directory/name);names.append(name)
        files['notebooks/'+name]=file_hash(directory/name)
    index=dict(status='complete',revision=revision,notebooks=names,files=files,
               real_notebooks_executed=False,execution_note='Generated and schema-validated; execution reported separately.')
    atomic_json(directory/'NOTEBOOK_INDEX.json',index)
    return index


def image_html(path,title):
    encoded=base64.b64encode(Path(path).read_bytes()).decode()
    return f'<figure><figcaption>{html.escape(title)}</figcaption><a download="{html.escape(Path(path).name)}" href="data:image/png;base64,{encoded}"><img alt="{html.escape(title)}" src="data:image/png;base64,{encoded}"></a></figure>'


def render_html(contract,sections,summary,downloads,revision):
    encoded=json.dumps(json_safe(summary),ensure_ascii=False,allow_nan=False).replace('</','<\\/')
    select=''.join(f'<option>{html.escape(c)}</option>' for c in contract['columns'])
    options=''.join(f'<option>{html.escape(p)}</option>' for p in dict.fromkeys(r['period'] for r in summary))
    links=' '.join(f'<a download="{html.escape(name)}" href="data:application/octet-stream;base64,{value}">{html.escape(name)}</a>' for name,value in downloads.items())
    return '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>盘口深度匹配因子评价</title><style>
body{font-family:system-ui,sans-serif;max-width:1200px;margin:32px auto;padding:0 20px;background:#f7f7f3;color:#242823;line-height:1.65}
header,section,details{background:white;border:1px solid #ddd;padding:20px;margin:18px 0}h1,h2,h3{line-height:1.3}img{width:100%}figure{margin:20px 0}
input,select,button{padding:8px;margin:6px;border:1px solid #aaa}table{border-collapse:collapse;width:100%;font-size:13px}td,th{padding:6px;border-bottom:1px solid #ddd;text-align:right}td:first-child,th:first-child{text-align:left}
.scroll{overflow:auto;max-height:450px}pre{white-space:pre-wrap}a{color:#285f51;margin-right:12px}summary{cursor:pointer;font-weight:650}nav{position:sticky;top:0;background:#f7f7f3;padding:8px;z-index:1}
</style><header><h1>盘口深度匹配因子评价</h1><p>12 个定义 × buy/sell，全部保留原始方向。历史区间为 2024—2026Q2；分期结果属于同一历史材料上的观察性筛查。</p>
<p>分母是双边全部有效去重新订单数。未知值、覆盖率和分子另存。累计 IC 不是资金净值；NW 采用 Bartlett lag=1，区间未校正多重比较。</p><p>业务 revision：<code>'''+html.escape(revision)+'''</code></p></header>
<nav><label>检索 <input id="search" placeholder="dm 编号 / 中文定义 / buy / sell"></label><label>时期 <select id="period">'''+options+'''</select></label>
<label>日度明细起始 <input id="start" type="date" value="2024-01-01"></label><label>结束 <input id="end" type="date" value="2026-06-30"></label></nav>
<section><h2>分期总览</h2><p>时期选择使用预计算统计。日期选择过滤日度明细；静态图和 OLS 保持全期样本，范围在图题中标明。</p><div id="summary" class="scroll"></div></section>
<datalist id="columns">'''+select+'''</datalist>'''+''.join(sections)+'''
<section><h2>数据、图表和证据下载</h2><p>点击图表下载 PNG；CSV/JSON 与表格来自同一份评价清单。</p>'''+links+'''</section>
<script>const stats='''+encoded+''';
const search=document.getElementById('search'),period=document.getElementById('period'),start=document.getElementById('start'),end=document.getElementById('end');
function render(){const q=search.value.toLowerCase();document.querySelectorAll('details.factor').forEach(e=>e.hidden=!e.dataset.search.includes(q));
const rows=stats.filter(r=>r.period===period.value&&r.formal_column.includes(q));const keys=['formal_column','metric','mean','std','icir','ordinary_t','nw_t','ci_low','ci_high','positive_fraction','valid_days','effective_stock_days'];
const table=document.createElement('table'),head=table.insertRow();keys.forEach(k=>{let c=document.createElement('th');c.textContent=k;head.append(c)});
rows.forEach(r=>{const tr=table.insertRow();keys.forEach(k=>{const td=tr.insertCell();td.textContent=r[k]===null?'NaN':typeof r[k]==='number'?Number(r[k].toPrecision(6)):r[k]})});document.getElementById('summary').replaceChildren(table);
document.querySelectorAll('tr[data-date]').forEach(r=>r.hidden=r.dataset.date<start.value||r.dataset.date>end.value)}
[search,period,start,end].forEach(e=>e.addEventListener('input',render));render();</script></html>'''


def build_report(root,revision):
    root=Path(root);manifest=read_json(root/'evaluation/evaluation_manifest.json')
    if manifest['status']!='complete' or manifest['revision']!=revision:raise ValueError('evaluation identity differs')
    for relative,h in manifest['files'].items():
        path=(root/relative).resolve()
        if not path.is_relative_to(root.resolve()) or file_hash(path)!=h:raise ValueError('evaluation file hash differs')
    p,l,d=load_inputs(root);merged=align(p,l)
    output=root/'report'
    if output.exists():raise FileExistsError(output)
    assets=output/'assets';assets.mkdir(parents=True)
    daily=pd.read_parquet(root/'evaluation/daily_ic.parquet');summary=pd.read_parquet(root/'evaluation/period_summary.parquet')
    grouped=pd.read_parquet(root/'evaluation/decile_summary.parquet');dispersion=pd.read_parquet(root/'evaluation/group_dispersion.parquet')
    diagnostics=pd.read_parquet(root/'evaluation/group_diagnostics.parquet');fits=read_json(root/'evaluation/ols.json')
    contract=depth_match_contract();sections=[];audit=[];files={};started=time.perf_counter()
    for spec in contract['specs']:
        c=f"{spec['name']}_{spec['side']}";rows=daily.loc[daily.formal_column.eq(c)].sort_values('date')
        dates=pd.to_datetime(rows.date);images=[]
        fig,axes=plt.subplots(2,3,figsize=(13,6))
        for j,metric in enumerate(('pearson_ic','rank_ic')):
            for k,(suffix,title) in enumerate((('',metric),('_rolling20','20-day rolling (min 10)'),('_cumulative','Cumulative IC; not NAV'))):
                axes[j,k].plot(dates,rows[metric+suffix],lw=.7);axes[j,k].set_title(title);axes[j,k].tick_params(axis='x',rotation=45)
        path=assets/(c+'-daily.png');save(fig,path);images.append(image_html(path,'全期日度 IC、20 日滚动均值和累计 IC'))
        month=summary.loc[summary.formal_column.eq(c)&summary.period.str.fullmatch(r'\d{4}-\d{2}')]
        fig,axes=plt.subplots(2,1,figsize=(12,6))
        for ax,metric in zip(axes,('pearson_ic','rank_ic')):
            m=month.loc[month.metric.eq(metric)];ax.bar(m.period,m['mean']);ax.tick_params(axis='x',rotation=90);ax.set_title(metric)
        path=assets/(c+'-monthly.png');save(fig,path);images.append(image_html(path,'30 个月的日度 IC 等权均值'))
        g=grouped.loc[grouped.formal_column.eq(c)&grouped.period.eq('full')].sort_values('group')
        dp=dispersion.loc[dispersion.formal_column.eq(c)&dispersion.period.eq('full')].sort_values('group')
        fig,axes=plt.subplots(1,2,figsize=(12,4))
        for ax,error,title in ((axes[0],1.96*g.nw_se,'Mean ± 1.96 NW SE'),(axes[1],dp.typical_within_std,'Mean ± typical within-day group SD')):
            ax.bar(g.group,g['mean']);finite=np.isfinite(error)&np.isfinite(g['mean'])
            ax.errorbar(g.group[finite],g['mean'][finite],yerr=error[finite],fmt='none',color='black',capsize=3)
            ax.set_xticks(range(1,11));ax.set_title(title);ax.set_ylabel('Return; unadjusted multiple comparisons')
        path=assets/(c+'-groups.png');save(fig,path);images.append(image_html(path,'全期十分组：均值置信区间与组内离散度分图展示'))
        path=assets/(c+'-scatter.png');evidence=plot_scatter(merged[c],merged[LABEL],path)
        if evidence['fit_n']!=fits[c]['n']:raise ValueError('scatter/OLS sample count differs')
        audit.append(dict(formal_column=c,**evidence));images.append(image_html(path,'全期完整散点与 OLS，放大图仅改变坐标范围'))
        values=merged[c].to_numpy(float);values=values[np.isfinite(values)]
        fig,axes=plt.subplots(1,2,figsize=(12,4))
        for ax in axes:ax.hist(values,bins=100);ax.set_xlabel('Raw factor');ax.set_ylabel('Stock-days')
        axes[0].set_title('Full range');axes[1].set_title('P0.5–P99.5 range')
        if len(values):
            low,high=np.quantile(values,[.005,.995])
            if low<high:
                axes[1].clear();axes[1].hist(values,bins=100,range=(low,high));axes[1].set_title('P0.5–P99.5 view')
        path=assets/(c+'-distribution.png');save(fig,path);images.append(image_html(path,'全期原始值分布：全范围与可读放大'))
        daily_table=rows[['date','n','pearson_ic','rank_ic']].to_html(index=False,border=0)
        for day in rows.date:daily_table=daily_table.replace(f'<tr>\n      <td>{day}</td>',f'<tr data-date="{day}">\n      <td>{day}</td>')
        dg=diagnostics.loc[diagnostics.formal_column.eq(c)&diagnostics.period.eq('full')]
        content=(f'<details class="factor" data-search="{html.escape(c+" "+spec["title"])}"><summary>{html.escape(c+" · "+spec["title"])}</summary>'
            f'<h3>定义</h3><p><code>{html.escape(spec["formula"])}</code></p><pre>{html.escape(json.dumps(spec,ensure_ascii=False,indent=2))}</pre>'
            +''.join(images)+f'<h3>OLS</h3><pre>{html.escape(json.dumps(fits[c],ensure_ascii=False,indent=2))}</pre>'
            +'<h3>十分组人数与均值</h3><div class="scroll">'+g.to_html(index=False,border=0)+'</div>'
            +'<h3>收益排名、中位数、缩尾与尾部贡献</h3><div class="scroll">'+dg.to_html(index=False,border=0)+'</div>'
            +'<h3>可按日期过滤的日度明细</h3><div class="scroll">'+daily_table+'</div></details>')
        sections.append(content)
        print(f'report factor={c} points={evidence["fit_n"]}',flush=True)
    downloads={}
    for relative in manifest['files']:
        path=root/relative
        if path.suffix in ('.csv','.json'):downloads[path.name]=base64.b64encode(path.read_bytes()).decode()
    downloads['evaluation_manifest.json']=base64.b64encode((root/'evaluation/evaluation_manifest.json').read_bytes()).decode()
    document=render_html(contract,sections,summary.to_dict('records'),downloads,revision)
    report_path=output/(datetime.now().date().isoformat()+'-depth-match-factor-evaluation.show.html')
    report_path.write_text(document,encoding='utf-8')
    notebook_index=build_notebooks(root,revision)
    for path in sorted(output.rglob('*')):
        if path.is_file():files[path.relative_to(root).as_posix()]=file_hash(path)
    result=dict(status='complete',revision=revision,html=report_path.relative_to(root).as_posix(),files=files,
        evaluation_manifest_hash=file_hash(root/'evaluation/evaluation_manifest.json'),wall_seconds=time.perf_counter()-started,
        notebook_index_hash=file_hash(root/'notebooks/NOTEBOOK_INDEX.json'))
    atomic_json(output/'report.json',result)
    files={**files,'report/report.json':file_hash(output/'report.json')}
    report_audit=dict(status='complete',revision=revision,files=files,scatter_audits=audit,
        factor_count=24,notebook_count=len(notebook_index['notebooks']),offline_external_dependencies=0,
        real_notebooks_executed=False,period_controls='precomputed period summary; custom date filters daily rows',
        static_figures_scope='full history',browser_verified=False)
    atomic_json(output/'REPORT_AUDIT.json',report_audit)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-root',type=Path,required=True)
    p.add_argument('--expected-revision',required=True);args=p.parse_args()
    exact_checkout(args.expected_revision);build_report(args.run_root,args.expected_revision)

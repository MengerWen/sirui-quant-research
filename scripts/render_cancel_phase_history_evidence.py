#!/usr/bin/env python3
"""从完整年度附表生成机械撤单预检的可复核摘要和研究图。"""
from pathlib import Path
import argparse
import json
import hashlib
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from run_cancel_phase_prescreen import ROOT
from algobench.cancel_phase_prescreen import descriptor_names


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--evidence',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    src=a.evidence;out=a.output;out.mkdir(parents=True,exist_ok=True)
    names=descriptor_names();mapping={n:f'F{i+1:02}' for i,n in enumerate(names[:24])}
    pd.DataFrame([dict(id=f'F{i+1:02}',descriptor=n) for i,n in enumerate(names[:24])]).to_csv(out/'factor_dictionary.csv',index=False)
    same=pd.read_csv(src/'same_sample_annual.csv');same['id']=same.descriptor.map(mapping).fillna(same.descriptor)
    same.to_csv(out/'same_sample_annual.csv',index=False)
    same.loc[same.descriptor.isin(names[:24])].to_csv(out/'original_72_annual.csv',index=False)
    annual=pd.read_parquet(src/'annual_research_tables.parquet');annual['id']=annual.descriptor.map(mapping).fillna(annual.descriptor)
    selected=annual[(annual.analysis=='conditional_groups')&annual.id.isin(['F01','F05','F09','F13','F21','F22'])]
    valid=selected.loc[selected.date_equal_mean.notna()]
    valid.pivot(index=['direction','descriptor','id','stratum','stratum_group','peak_group','period'],columns='metric',
                values=['date_equal_mean','hac_se_lag_5']).to_csv(out/'selected_conditional_groups.csv',float_format='%.10g')
    models=pd.read_csv(src/'model_comparison.csv');models.to_csv(out/'model_comparison.csv',index=False)
    delta=models[models.metric=='spearman'].pivot(index=['split','direction','direction_state','descriptor'],columns='model',values='date_equal_mean')
    delta['add']=delta['X+S']-delta['X'];delta['interaction']=delta['X+S+S*D']-delta['X+S'];delta.to_csv(out/'model_rank_ic_deltas.csv')
    ds=delta.groupby(['split','direction'])[['add','interaction']].agg(['median','min','max'])
    ds.columns=['_'.join(c) for c in ds.columns];ds.reset_index().to_csv(out/'model_delta_summary.csv',index=False)
    coverage=pd.read_csv(src/'model_coverage.csv');coverage['loss_fraction']=coverage.common_sample_loss/(coverage.common_sample_loss+coverage['count']);coverage.to_csv(out/'model_coverage.csv',index=False)
    hist=pd.read_csv(src/'age_histogram_annual.csv',dtype={'period':str})
    hist.to_csv(out/'age_histogram_annual.csv',index=False)
    h=[]
    for (side,period),frame in hist.groupby(['direction','period']):
        bins=frame.age_ms.to_numpy();integer=(bins%1000<20)|(bins%1000>=980);half=(bins%1000>=480)&(bins%1000<520)
        h.append(dict(direction=side,period=period,integer_20ms_mass=frame.loc[integer,'stock_equal'].sum(),half_20ms_mass=frame.loc[half,'stock_equal'].sum(),first_100ms_mass=frame.loc[bins<1100,'stock_equal'].sum()))
    pd.DataFrame(h).to_csv(out/'age_mass_summary.csv',index=False)
    support=pd.read_csv(src/'support_annual.csv',dtype={'period':str});support['id']=support.descriptor.map(mapping).fillna(support.descriptor)
    ss=support.loc[support.id.isin(['F01','F05','F09','F13','F21','F22'])];ss.to_csv(out/'support_selected.csv',index=False)
    correlations=pd.read_csv(src/'descriptor_correlations_annual.csv',dtype={'period':str})
    correlations['id']=correlations.descriptor.map(mapping).fillna(correlations.descriptor)
    correlations['reference_id']=correlations.reference.map(mapping).fillna(correlations.reference)
    c=correlations[(correlations.id.isin(['F01','F05','F09','F13','F21','F22']))&
        (correlations.reference.isin(['cancel_relative_intensity','age_1_3_share','age_3_6_share','age_6_10_share','early_integer_area','late_integer_area','change_integer_area'])|
         correlations.reference.str.match(r'anchor_(1000|1500|2000|3000)_half_20_area'))]
    c.to_csv(out/'descriptor_correlations_selected.csv',index=False)
    daily=pd.read_csv(src/'descriptor_daily_means.csv');daily['year']=daily.date.str[:4]
    early=[n for n in names if n.startswith(('age_','early_','late_','change_'))]
    daily.groupby(['direction','year'])[early].mean().reset_index().to_csv(out/'age_time_means.csv',index=False)
    counts=pd.read_csv(src/'support_daily_counts.csv');counts['year']=counts.date.str[:4]
    counts.groupby(['direction','year']).mean(numeric_only=True).reset_index().to_csv(out/'support_coverage.csv',index=False)
    plt.rcParams.update({'font.family':'Microsoft YaHei','axes.unicode_minus':False,'font.size':10,'figure.dpi':140})
    colors=['#1768ac','#ec8a2f','#228b71'];sides=['total','buy','sell'];labels=['Total','Buy','Sell']
    fig,axes=plt.subplots(2,3,figsize=(13,6),sharex=True)
    for j,side in enumerate(sides):
        for year,color in zip(['2024','2025','2026'],colors):
            f=hist[(hist.direction==side)&(hist.period==year)]
            axes[0,j].plot(f.age_ms/1000,f.stock_equal*100,color=color,lw=.8,label=year if year!='2026' else '2026H1')
            axes[1,j].plot(f.age_ms/1000,f.event_weighted*100,color=color,lw=.8)
        axes[0,j].set_title(labels[j]);axes[1,j].set_xlabel('撤单年龄（秒）');axes[0,j].legend(fontsize=8)
    axes[0,0].set_ylabel('股票等权：每 10ms 质量（%）');axes[1,0].set_ylabel('事件加权：每 10ms 质量（%）')
    fig.suptitle('每个交易日先归一化，再按日期等权汇总');fig.tight_layout();fig.savefig(out/'age_histograms.png');plt.close(fig)
    fig,axes=plt.subplots(1,3,figsize=(12,3.6),sharey=True)
    for ax,side,label in zip(axes,sides,labels):
        for year,color in zip([2024,2025,2026],colors):
            f=same[(same.direction==side)&(same.year==year)&(same.target=='absolute_return')&same.id.isin(['F01','F02','F03','F04','F21','F22'])]
            ax.scatter(f.same_sample_raw_rank_correlation,f.controlled_rank_correlation,c=color,label=str(year))
        ax.axhline(0,color='grey',lw=.5);ax.set_title(label);ax.set_xlabel('同样本原始 Rank_IC');ax.legend(fontsize=8)
    axes[0].set_ylabel('控制后秩相关');fig.suptitle('集中度与绝对收益：F01—F04、F21—F22');fig.tight_layout();fig.savefig(out/'controlled_amplitude.png');plt.close(fig)
    fig,axes=plt.subplots(2,3,figsize=(12,6),sharex=True)
    for i,factor in enumerate(['F05','F09']):
        for j,side in enumerate(sides):
            for year,color in zip(['2024','2025','2026'],colors):
                f=selected[(selected.id==factor)&(selected.direction==side)&(selected.period.astype(str)==year)&(selected.stratum=='all')&(selected.metric=='centered_mean_return')].sort_values('peak_group')
                axes[i,j].plot(f.peak_group,f.date_equal_mean*1e4,marker='o',color=color,label=year)
            axes[i,j].axhline(0,c='grey',lw=.5);axes[i,j].set_title(f'{side} {factor}');axes[i,j].legend(fontsize=8)
            if i==1:axes[i,j].set_xlabel('因子五分组')
        axes[i,0].set_ylabel('减当日总体均值后的收益（bp）')
    fig.tight_layout();fig.savefig(out/'nonmonotonic_groups.png');plt.close(fig)
    fig,axes=plt.subplots(1,2,figsize=(11,4),sharey=True)
    for ax,split in zip(axes,['2024_to_2025','2024_2025_to_2026H1']):
        d=delta.reset_index();d=d[d.split==split];data=[];ticks=[]
        for side in sides:
            for field,label in [('add','加 S'),('interaction','加交互')]:data.append(d.loc[d.direction==side,field].to_numpy());ticks.append(side+'\n'+label)
        ax.boxplot(data,tick_labels=ticks,showfliers=False);ax.axhline(0,color='grey',lw=.6);ax.set_title(split)
    axes[0].set_ylabel('相对前一级模型的日均 Rank_IC 变化');fig.tight_layout();fig.savefig(out/'model_deltas.png');plt.close(fig)
    for name in ['cross_day_verification.json','model_numeric_reference.json','day_acceptance.json','research_collection.json']:
        (out/name).write_bytes((src/name).read_bytes())
    (out/'.gitattributes').write_text('* text eol=lf\n*.png binary\n',encoding='utf-8',newline='\n')
    for file in out.iterdir():
        if file.is_file() and file.suffix in ('.csv','.md','.json'):
            file.write_bytes(file.read_bytes().replace(b'\r\n',b'\n'))
    report='2026-09-11-mechanical-cancel-prescreen-research.md'
    if (out/report).exists():
        files={v.name:hashlib.sha256(v.read_bytes()).hexdigest() for v in sorted(out.iterdir()) if v.is_file() and v.name!='report_bundle.json'}
        (out/'report_bundle.json').write_text(json.dumps(dict(report=report,research_questions_completed=list(range(1,9)),files=files),indent=2,ensure_ascii=False)+'\n',encoding='utf-8',newline='\n')
    print(json.dumps(dict(output=str(out),files=len(list(out.iterdir())),support_rows=len(support),correlation_rows=len(correlations)),ensure_ascii=False))


if __name__=='__main__':main()

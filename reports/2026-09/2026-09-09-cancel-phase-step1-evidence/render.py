"""将逐日诊断渲染为全因子对照表和可独立引用的研究图。"""
from pathlib import Path
import json
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

P=Path(__file__).resolve().parent
plt.rcParams.update({'font.sans-serif':['Microsoft YaHei','DejaVu Sans'],'axes.unicode_minus':False,'font.size':10})
SIDES=['total','buy','sell'];NAMES=['Total','Buy','Sell'];IDS=[f'F{i:02d}' for i in range(1,25)]
f=pd.read_csv(P/'factor_summary.csv');g=pd.read_csv(P/'group_summary.csv');e=pd.read_csv(P/'exposure_summary.csv')
full=f[f.period.eq('full')];gg=g[g.period.eq('full')]


def heat(ax,data,title,labels,lim,fmt='.3f'):
    im=ax.imshow(data,aspect='auto',cmap='RdBu_r',vmin=-lim,vmax=lim)
    ax.set_xticks(range(len(labels)),labels,rotation=0)
    ax.set_yticks(range(24),IDS);ax.set_title(title,pad=12)
    for i in range(24):
        for j in range(len(labels)):
            value=data[i,j]
            if np.isfinite(value):ax.text(j,i,format(value,fmt),ha='center',va='center',fontsize=8,color='white' if abs(value)>lim*.65 else '#17202a')
    return im


fig,axes=plt.subplots(1,3,figsize=(15,12),layout='constrained')
for ax,metric,title,lim in zip(axes,['rank_ic','rank_abs','spread_bps'],['日均 Rank IC：未来收益','日均秩相关：未来绝对收益','G10−G1 日均收益差 / bp'],[.025,.22,8]):
    a=full.pivot(index='factor',columns='side',values=metric).reindex(index=IDS,columns=SIDES).to_numpy()
    im=heat(ax,a,title,NAMES,lim,'.2f' if metric=='spread_bps' else '.3f');fig.colorbar(im,ax=ax,shrink=.35)
fig.suptitle('72 个现有版本：方向、幅度与端点组差（601 日）',fontsize=16)
fig.savefig(P/'all-factor-outcomes.png',dpi=160);plt.close(fig)

features=['cancel_events','eligible_orders','cancel_fraction','price','abs_open_to_0935_move','prev_range','prev_turnover','prev_amount']
labels=['撤单消息数','有效订单数','撤单消息/订单','09:35 价格','开盘至09:35绝对变动','此前日内高低幅度','此前换手率','此前成交额']
for side in SIDES:
    fig,ax=plt.subplots(figsize=(15,11),layout='constrained')
    a=e[e.period.eq('full')&e.side.eq(side)].pivot(index='factor',columns='feature',values='rank_corr').reindex(index=IDS,columns=features).to_numpy()
    im=heat(ax,a,f'{side.title()}：当前因子区分的股票特征',labels,.85,'.2f')
    ax.set_xticklabels(labels,rotation=32,ha='right');fig.colorbar(im,ax=ax,shrink=.5)
    fig.text(.01,.005,'逐日成对有效相关后日期等权。价格/计数覆盖601日；市场特征仅覆盖2025—2026H1可用日期。后四列均不是五分钟实现波动率或报价价差。',fontsize=8)
    fig.savefig(P/f'exposures-{side}.png',dpi=160);plt.close(fig)

for metric,title,name in [('mean_bps','每日十分组平均收益的时间均值 / bp','all-factor-deciles'),('sd_bps','每日组内股票收益标准差的时间均值 / bp','all-factor-within-dispersion')]:
    fig,axes=plt.subplots(6,4,figsize=(17,18),layout='constrained')
    for ax,factor in zip(axes.flat,IDS):
        for side,color in zip(SIDES,['#273c75','#007f73','#c24634']):
            v=gg[gg.factor.eq(factor)&gg.side.eq(side)].sort_values('group')
            ax.plot(v.group,v[metric],label=side.title(),color=color,lw=1.8)
        ax.set_title(factor,loc='left');ax.set_xticks([1,5,10]);ax.grid(alpha=.18)
        if metric=='mean_bps':ax.axhline(0,color='#808080',lw=.7)
    axes[0,0].legend(frameon=False,fontsize=8)
    fig.suptitle(title,fontsize=16);fig.savefig(P/f'{name}.png',dpi=150);plt.close(fig)


def md_table(frame,formatters=None):
    formatters=formatters or {}
    result=['| '+' | '.join(map(str,frame.columns))+' |','| '+' | '.join(['---']*len(frame.columns))+' |']
    for _,row in frame.iterrows():
        vals=[]
        for col in frame:
            value=row[col]
            if pd.isna(value):s='NA'
            elif col in formatters:s=formatters[col](value)
            elif isinstance(value,(float,np.floating)):s=f'{value:.4f}'
            else:s=str(value)
            vals.append(s)
        result.append('| '+' | '.join(vals)+' |')
    return '\n'.join(result)


report=json.loads(Path('D:/MG/！Internship/BUILD/汇报/content/assets/cancel-phase-2026-09-06/report.json').read_text(encoding='utf-8'))
families={1:'事件对集中度',2:'跨年龄周期相干',3:'交叉拟合总偏离',4:'全订单平方分母',5:'跨订单集中度',6:'事件对锐度',7:'跨订单锐度'}
catalog=[]
for x in report['factors']:
    catalog.append(dict(编号=x['id'],族=families[x['family']],周期ms=x['period'],核=x['kernel'],正式列名=x['column']))
pd.DataFrame(catalog).to_csv(P/'factor_catalog.csv',index=False,encoding='utf-8-sig')
parts=['# 2026-09-09 撤单相位第一步：72 个版本逐项结果','数值均为现有历史的描述性统计。G1 为原因子低值组，G10 为高值组，没有事后翻转因子。']
parts+=['## 编号与正式定义',md_table(pd.DataFrame(catalog).drop(columns='正式列名'))]
for side in SIDES:
    a=full[full.side.eq(side)].set_index('factor').reindex(IDS)
    tab=a[['ic','rank_ic','rank_abs','rank_positive','spread_bps','within_ratio','eta_squared','paired']].copy().reset_index()
    tab.columns=['因子','IC','Rank IC','与绝对收益秩相关','与上涨指示秩相关','G10-G1 bp','每日SD比(G1/G10)的均值','日均组间解释比例','有效股票日']
    parts += [f'## {side.title()} 全区间',md_table(tab,{'有效股票日':lambda v:str(int(v))})]
    a=f[f.side.eq(side)].pivot(index='factor',columns='period',values=['rank_ic','rank_abs']).reindex(IDS)
    a=a.loc[:,[(m,p) for m in ['rank_ic','rank_abs'] for p in ['2024','2025','2026H1']]]
    a.columns=[f'{p} '+('Rank IC' if m=='rank_ic' else 'abs(r)秩相关') for m,p in a.columns]
    parts += [f'## {side.title()} 年度变化',md_table(a.reset_index())]
    for group in [1,10]:
        a=gg[gg.side.eq(side)&gg.group.eq(group)].set_index('factor').reindex(IDS)
        tab=a[['mean_bps','upside_bps','downside_bps','positive_fraction','positive_cond_bps','negative_cond_bps','sd_bps','daily_mean_sd_bps','daily_excess_sd_bps','low100_fraction']].reset_index()
        tab.columns=['因子','均值bp','上涨贡献bp','下跌贡献bp','上涨概率','涨时幅度bp','跌时幅度bp','组内SD bp','组均值跨日SD bp','去共同收益后跨日SD bp','撤单不足100比例']
        parts += [f'## {side.title()} G{group} 分布',md_table(tab)]
    a=full[full.side.eq(side)][['factor','decomposition_days','decomposition_spread_bps','probability_component_bps','magnitude_component_bps']].copy()
    a.columns=['因子','可分解日数','同样本组差bp','概率项bp','条件幅度项bp']
    parts += [f'## {side.title()} 组差的概率/幅度分解',md_table(a)]
    a=e[e.period.eq('full')&e.side.eq(side)].pivot(index='factor',columns='feature',values='rank_corr').reindex(IDS)
    for cols in [features,['open_to_0935_return','window_order_messages','prev_num_trades','prev_cap','prev_illiquidity','chinext']]:
        parts += [f'## {side.title()} 特征相关',md_table(a[cols].reset_index())]
parts += ['## 统计口径','上涨与下跌贡献均对组内全部股票计均值，另一侧记零。涨时/跌时幅度为条件均值，再对有定义的日期等权，不能用表中跨日平均概率乘平均幅度重建贡献。概率/条件幅度分解使用每日对称分解，只在G1、G10均有涨跌样本的日期定义；与同样本组差比较。组间解释比例为单日分组均值解释的横截面收益平方离差比例，属于样本内描述量，并非样本外R²。']
(P.parent/'2026-09-09-cancel-phase-step1-all-factors.md').write_text('\n\n'.join(parts)+'\n',encoding='utf-8')
print('Rendered 6 figures, catalog and all-factor appendix.')

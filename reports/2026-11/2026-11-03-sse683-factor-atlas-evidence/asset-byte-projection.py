"""用已发布全期资产和本次10日资产的压缩分量计量体积；只输出字节数。"""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
import math
from pathlib import Path
import re


def size(value):
    return len(gzip.compress(json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode(),compresslevel=6,mtime=0))


def measure(path):
    raw=path.read_bytes()
    match=re.fullmatch(rb'window.rawbankFactorLoaded\("[^"]+",("[^"]+"),"[^"]+"\);',raw)
    packet=base64.b64decode(json.loads(match[1]));d=json.loads(gzip.decompress(packet))
    assert len(d['group_diagnostics'])==len(d['periods'])
    daily={k:d[k] for k in ('daily_ic','daily_health','daily_spread')}
    return dict(js_bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),packet_bytes=len(packet),days=len(d['daily_ic']),period_count=len(d['periods']),
        fixed=size({k:v for k,v in d.items() if k not in (*daily,'periods','group_diagnostics','segments')}),daily=size(daily),periods=size(d['periods']),diagnostics=size(d['group_diagnostics']),segments={k:size(v) for k,v in d['segments'].items()})


def main():
    p=argparse.ArgumentParser();p.add_argument('--baseline',type=Path,required=True);p.add_argument('--profile',type=Path,required=True);p.add_argument('--trial',type=Path);p.add_argument('--output',type=Path);a=p.parse_args()
    if not a.profile.exists():
        inventory=json.loads((a.baseline/'factor-assets.json').read_bytes())
        paths=[]
        for row in inventory:
            path=a.baseline/row['path']
            if any(x in path.name for x in ('dm03_price_room','dm04_price_cap')):continue
            paths.append((row['path'],row))
        assert len(paths)==1020
        rows={}
        with ThreadPoolExecutor(max_workers=2) as pool:
            for i,((name,expected),value) in enumerate(zip(paths,pool.map(lambda item:measure(a.baseline/item[0]),paths)),1):
                assert value['sha256']==expected['sha256'] and value['js_bytes']==expected['bytes']
                rows[name]=value
                if i%100==0:print(json.dumps(dict(event='baseline_byte_profile',completed=i,total=1020)),flush=True)
        all_files=[x for x in a.baseline.rglob('*') if x.is_file()]
        factor_all=sum(r['bytes'] for r in inventory)
        summary=sum(x.stat().st_size for x in a.baseline.glob('*/summary.js'))
        document=dict(method='paired_szse683_baseline_plus_observed_positive_component_expansion',rows=rows,baseline_assets_bytes=sum(x.stat().st_size for x in all_files),paired_factor_bytes=sum(v['js_bytes'] for v in rows.values()),summary_bytes=summary,other_bytes=sum(x.stat().st_size for x in all_files)-factor_all-summary,
            assumptions=['三段683/601/82日期与既有深市页一致，正式周期及去重分期数量沿用同名列已发布资产。','每列每周期以已发布683日压缩包为基数；若本次10日的每日、每分期或固定分量压缩字节率更高，只向上追加差额。','分段分量按本次10日最大分段与已发布各分段比较，只加正差额；不复制或输出混合市场统计。','外推是容量估计，不是沪市683日实际体积或数学上界；正式构建后仍须核对实际值。'])
        a.profile.write_text(json.dumps(document,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
    baseline=json.loads(a.profile.read_text(encoding='utf-8'))
    if not a.trial:return
    paths=sorted(a.trial.glob('*/factors/*.js'));assert len(paths)==1020
    rows=[]
    for path in paths:
        name=path.relative_to(a.trial).as_posix();trial=measure(path);old=baseline['rows'][name]
        assert trial['days']==10 and old['days']==683 and set(trial['segments'])=={'full','base'}
        fixed=max(0,trial['fixed']-old['fixed'])
        daily=max(0,trial['daily']/10-old['daily']/683)*683
        periods=sum(max(0,trial[k]/trial['period_count']-old[k]/old['period_count'])*old['period_count'] for k in ('periods','diagnostics'))
        segments=sum(max(0,max(trial['segments'].values())-v) for v in old['segments'].values())
        adjustment=math.ceil(fixed+daily+periods+segments)
        rows.append(dict(path=name,trial_js_bytes=trial['js_bytes'],trial_packet_bytes=trial['packet_bytes'],baseline_js_bytes=old['js_bytes'],positive_packet_adjustment_bytes=adjustment,projected_js_bytes=old['js_bytes']+math.ceil(adjustment*4/3)))
    summary=sum(x.stat().st_size for x in a.trial.glob('*/summary.js'))
    projected_factors=sum(r['projected_js_bytes'] for r in rows)
    projected_summaries=max(baseline['summary_bytes'],math.ceil(summary*9/6))
    projected=projected_factors+projected_summaries+baseline['other_bytes']+1024**2
    result=dict(method=baseline['method'],assumptions=baseline['assumptions'],trial_factor_files=len(rows),trial_factor_js_bytes=sum(r['trial_js_bytes'] for r in rows),trial_packet_bytes=sum(r['trial_packet_bytes'] for r in rows),trial_summaries_bytes=summary,
        baseline_paired_factor_bytes=baseline['paired_factor_bytes'],projected_factor_bytes=projected_factors,projected_summary_bytes=projected_summaries,baseline_other_bytes=baseline['other_bytes'],comparison_reserve_bytes=1024**2,projected_assets_bytes=projected,stop_threshold_bytes=800000000,passed=projected<=800000000,rows=rows)
    a.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k not in ('rows','assumptions')},ensure_ascii=False),flush=True)


if __name__=='__main__':main()

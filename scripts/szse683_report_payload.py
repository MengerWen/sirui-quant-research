"""Lossless sharing of nested daily series and period statistics."""
import gzip
import json


def normalized_factor(task):
    inputs=task
    packet=dict(schema='rawbank-segmented-factor-v1',periods=[],group_diagnostics=[],segments={})
    lookup={}
    full_dates=inputs[0][2]['dates']
    for segment,raw,summary in inputs:
        factor=json.loads(gzip.decompress(raw))
        if segment=='full':
            packet.update(metadata=factor['metadata'],diagnostic=False,
                **{k:factor[k] for k in ('daily_ic','daily_health','daily_spread')})
        if factor['metadata']!=packet['metadata']:raise ValueError('segment metadata differs')
        indices=[]
        for period,stats,diag in zip(summary['periods'],factor['periods'],factor['details']['group_diagnostics'],strict=True):
            interval=(period['start'],period['end'])
            if interval not in lookup:
                lookup[interval]=len(packet['periods']);packet['periods'].append(stats);packet['group_diagnostics'].append(diag)
            i=lookup[interval]
            if packet['periods'][i]!=stats or packet['group_diagnostics'][i]!=diag:
                raise ValueError('identical intervals have different statistics')
            indices.append(i)
        start=full_dates.index(summary['dates'][0]);stop=start+len(summary['dates'])
        if full_dates[start:stop]!=summary['dates']:raise ValueError('segment dates not contiguous')
        for key in ('daily_ic','daily_health','daily_spread'):
            if packet[key][start:stop]!=factor[key]:raise ValueError('segment daily series differs')
        packet['segments'][segment]=dict(slice=[start,stop],period_indexes=indices,distribution=factor['distribution'],
            shape=factor['shape'],details={k:v for k,v in factor['details'].items() if k!='group_diagnostics'})
        restored=dict(metadata=packet['metadata'],diagnostic=False,distribution=factor['distribution'],
            **{k:packet[k][start:stop] for k in ('daily_ic','daily_health','daily_spread')},
            periods=[packet['periods'][i] for i in indices],shape=factor['shape'],
            details={**packet['segments'][segment]['details'],'group_diagnostics':[packet['group_diagnostics'][i] for i in indices]})
        if restored!=factor:raise ValueError('normalized factor does not restore original data')
    return gzip.compress(json.dumps(packet,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode(),compresslevel=6,mtime=0)

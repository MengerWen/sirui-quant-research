"""W2: vendor SDK adapter; reuse N6's measured socket and PIT feature definitions.

No credentials in argv or on disk. The C++ 378-column learner consumes the
sealed output; only the vendor's Python SDK and its returned frames live here.
"""
from __future__ import annotations

import hashlib
import io
import json
import lzma
from pathlib import Path
import socket
import subprocess
import sys
import time
from collections import defaultdict
import numpy as np
import pandas as pd
import rqdatac as rq
from rqdatac.client import get_client

WORK = Path('/tmp/wangly-w2-ext-factors')
CACHE = Path('/tmp/wangly-w2-ext-shared-cache')
CUTOFF = '2026-10-30'
START = '2023-12-29'  # lag source for first signed 2024-01-02 training day
MIB = 1024**2
CAP = 198 * MIB  # reserve 2 MiB for the successful bounded preflight
wire = {'sent': 0, 'recv': 0}
original = socket.socket
call_end = CAP
settled = {}


class BudgetStop(OSError):
    pass


class MeteredSocket(original):
    # Same boundary as N6, but zero-wire SDK cache successes are valid.
    def permitted(self, n):
        room = min(CAP,call_end) - sum(wire.values())
        if room <= 0:
            raise BudgetStop('RQData hard wire cap reached')
        return min(n, room)

    def recv(self, bufsize, flags=0):
        data = super().recv(self.permitted(bufsize), flags)
        wire['recv'] += len(data)
        return data

    def recv_into(self, buffer, nbytes=0, flags=0):
        n = super().recv_into(buffer, self.permitted(nbytes or memoryview(buffer).nbytes), flags)
        wire['recv'] += n
        return n

    def send(self, data, flags=0):
        if not data:
            return 0
        n = super().send(memoryview(data)[:self.permitted(len(data))], flags)
        wire['sent'] += n
        return n

    def sendall(self, data, flags=0):
        view = memoryview(data)
        while view:
            n = self.send(view, flags)
            if not n:
                raise ConnectionError('short send')
            view = view[n:]


def dump(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False)+'\n', encoding='utf-8')


def rec(job, token, old, status, rows=None, error=None, **extra):
    row = {'job': job, 'token': token, 'status': status,
           'sent': wire['sent']-old['sent'], 'recv': wire['recv']-old['recv'], 'rows': rows}
    if error:
        row['error_type'] = error
    row.update(extra)
    with (WORK/'rq-wire.jsonl').open('a', encoding='utf-8') as f:
        f.write(json.dumps(row)+'\n')


def call(job, token, fn, reserve=64*1024):
    global call_end
    path=WORK/'rq-checkpoints'/job/(token+'.parquet')
    if (job,token) in settled:
        prior=settled[job,token]
        assert path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest()==prior['sha256']
        return pd.read_parquet(path)
    if CAP-sum(wire.values()) < reserve:
        raise BudgetStop(f'Insufficient wire reservation for {job}')
    old = wire.copy()
    # Write-ahead reservation protects the overall hard cap if a controller dies
    # while a request is in flight. Completed receipts reclaim unused reservation.
    reserved=min(5*MIB,CAP-sum(wire.values()))
    call_end=sum(wire.values())+reserved
    rec(job,token,old,'attempt',reservation=reserved)
    try:
        obj = fn()
        if obj is None:
            frame = pd.DataFrame()
        elif isinstance(obj, pd.DataFrame):
            frame = obj.reset_index(drop=obj.index.nlevels == 1 and obj.index.name is None)
        else:
            frame = pd.DataFrame({'order_book_id': list(obj)})
        if 'date' in frame:
            d = pd.to_datetime(frame.date, errors='raise').dt.strftime('%Y-%m-%d')
            if not d.between(START,CUTOFF).all():
                raise ValueError('unexpected vendor observation date')
            frame['date'] = d
        path.parent.mkdir(parents=True,exist_ok=True)
        tmp=path.with_suffix('.partial')
        frame.to_parquet(tmp,index=False,compression='zstd'); tmp.replace(path)
        rec(job, token, old, 'ok' if len(frame) else 'empty', len(frame),sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        return frame
    except Exception as e:
        rec(job, token, old, 'error', error=type(e).__name__)
        # Never print provider exceptions or the credential.
        raise RuntimeError(f'{job} {token}: {type(e).__name__}') from None
    finally:
        call_end=CAP


def signed_bytes(path, digest):
    prefix = '/home/wangly/hdd-store/'
    key = path.removeprefix(prefix)
    assert key.startswith('outputs/sirui/')
    raw = subprocess.check_output(['mc','cat','sirui-wangly/wangly/'+key])
    assert hashlib.sha256(raw).hexdigest() == digest
    return raw


def get_roster():
    labels = json.loads(signed_bytes('outputs/sirui/szse344-quotes-v3-20261104-01a1a0ce/collection.json',
                                    '75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5'))
    days = labels['dates']
    assert len(days)==683 and days[0]=='2024-01-02' and days[-1]==CUTOFF
    contract = json.loads((WORK/'in/matrix-contract.json').read_text(encoding='utf-8'))['n2']
    objects = min((contract['columns'][i]['source']['objects'] for i in contract['groups']['G2']
                   if contract['columns'][i]['source']['owner']=='wangly'), key=lambda s: sum(x['bytes'] for x in s))
    assert len(objects)==3
    pieces=[]
    for obj in objects:
        frame = pd.read_parquet(io.BytesIO(signed_bytes(obj['path'],obj['sha256'])),columns=['date','code'])
        frame['date'] = pd.to_datetime(frame.date).dt.strftime('%Y-%m-%d')
        assert set(frame.date)<=set(days)
        frame['order_book_id'] = frame.code.astype(str).str.extract(r'(\d{6})',expand=False).str.zfill(6)+'.XSHE'
        assert frame.order_book_id.notna().all()
        pieces.append(frame[['date','order_book_id']])
    sz = pd.concat(pieces,ignore_index=True)
    assert not sz.duplicated().any() and set(sz.date)==set(days)
    # The SSE part is the already-signed CSI2000 PIT roster, not the full SSE universe.
    m = json.loads(lzma.decompress((WORK/'in/membership.json.xz').read_bytes()))
    assert m['dates']==days[117:]
    roster = m['effective_sets']['csi2000']; names=[]; prev=[]
    for d in m['dates']:
        if d in roster:
            prev=[c for c in roster[d] if c.endswith('.XSHG')]
        names.extend((d,c) for c in prev)
    panel = pd.concat([sz,pd.DataFrame(names,columns=['date','order_book_id'])],ignore_index=True)
    assert not panel.duplicated().any()
    panel = panel.sort_values(['date','order_book_id']).reset_index(drop=True)
    source_days=[START,*days]
    # For a day lacking market coverage, do not manufacture zeros. Query the previous
    # session's needed stock set as well so arrivals of entrants need not be lost.
    rosters = {d:set(g.order_book_id) for d,g in panel.groupby('date')}
    rosters[START]=set(rosters[days[0]])
    for a,b in zip(source_days,days):
        rosters[a] |= rosters[b]
    return days, source_days, panel, rosters


def shards(names, n=512):
    names=sorted(names)
    for i in range(0,len(names),n):
        yield i//n,names[i:i+n]


def monthly(source_days):
    for month in sorted({d[:7] for d in source_days}):
        yield month,[d for d in source_days if d.startswith(month)]


def stock_daily(job, source_days, rosters, fn):
    parts=[]
    for month,dates in monthly(source_days):
        a,b=dates[0],dates[-1]
        for j,names in shards(set().union(*(rosters[d] for d in dates))):
            p=call(job,f'{month}-{j}',lambda:fn(names,a,b),256*1024)
            if len(p):
                keep=np.fromiter((c in rosters.get(d,set()) for d,c in zip(p.date,p.order_book_id)),bool,len(p))
                parts.append(p.loc[keep])
        print(job,month,'wire_MiB',round(sum(wire.values())/MIB,2),flush=True)
    return pd.concat(parts,ignore_index=True)


def bonds(source_days,rosters):
    parts=[]; by_month=defaultdict(set)
    for d in source_days:
        p=call('bond_map',d,lambda:rq.convertible.all_instruments(date=d,market='cn'))
        listed=pd.to_datetime(p.listed_date,errors='coerce').dt.strftime('%Y-%m-%d')
        announced=pd.to_datetime(p.list_announcement_date,errors='coerce').dt.strftime('%Y-%m-%d')
        keep=(p.bond_type.astype(str).str.lower().eq('cb') & p.stock_code.isin(rosters[d]) &
              listed.le(d) & announced.le(d))
        q=p.loc[keep,['order_book_id','stock_code']].copy(); q['date']=d
        parts.append(q); by_month[d[:7]].update(q.order_book_id)
    mapping=pd.concat(parts,ignore_index=True); px=[]; prem=[]
    for month,dates in monthly(source_days):
        for j,names in shards(by_month[month],128):
            a,b=dates[0],dates[-1]
            px.append(call('bond_day',f'{month}-{j}',lambda:rq.get_price(names,start_date=a,end_date=b,frequency='1d',
                                    fields=['close','total_turnover'],adjust_type='none',market='cn')))
            prem.append(call('bond_premium',f'{month}-{j}',lambda:rq.convertible.get_indicators(names,start_date=a,end_date=b,
                                    fields=['conversion_premium'])))
    linked=pd.concat(px).merge(pd.concat(prem),on=['date','order_book_id'],validate='one_to_one').merge(
        mapping,on=['date','order_book_id'],validate='one_to_one')
    linked=linked.loc[linked.close.gt(0)&linked.total_turnover.gt(0)&linked.conversion_premium.notna()].copy()
    linked['weighted']=linked.conversion_premium*linked.total_turnover
    g=linked.groupby(['date','stock_code'])[['weighted','total_turnover']].sum()
    return (g.weighted/g.total_turnover).rename('cb_premium_turnover_weighted').reset_index().rename(columns={'stock_code':'order_book_id'})


FIN_FIELDS=['revenue','net_profit','cash_flow_from_operating_activities','total_assets']
FIN_FEATURES=['cash_profit_gap_to_assets','profit_to_assets','revenue_to_assets']


def financial(panel):
    parts=[]
    for j,names in shards(set(panel.order_book_id),128):
        parts.append(call('financial',str(j),lambda:rq.get_pit_financials_ex(names,fields=FIN_FIELDS,
                          start_quarter='2023q3',end_quarter='2026q3',date=CUTOFF,statements='all',market='cn')))
    fin=pd.concat(parts,ignore_index=True)
    info=pd.to_datetime(fin.info_date,errors='coerce'); created=pd.to_datetime(fin.rice_create_tm,errors='coerce')
    if created.dt.tz is not None:
        created=created.dt.tz_convert('Asia/Shanghai').dt.tz_localize(None)
    fin['known']=pd.concat([info.dt.normalize()+pd.Timedelta(days=1),created],axis=1).max(axis=1)
    fin.loc[info.isna()|created.isna(),'known']=pd.NaT
    missing=int(fin.known.isna().sum()); initial=len(fin)
    fin=fin.loc[fin.known.notna() & fin.known.lt(pd.Timestamp(CUTOFF)+pd.Timedelta(days=1))]
    fin=fin.drop_duplicates(['order_book_id','quarter','known',*FIN_FIELDS])
    conflict=fin.duplicated(['order_book_id','quarter','known'],keep=False)
    conflicts=int(conflict.sum())
    fin=fin.loc[~conflict & fin[FIN_FIELDS].notna().all(axis=1)].sort_values(['order_book_id','known','quarter'])
    denominator=fin.total_assets.where(fin.total_assets.gt(0))
    fin[FIN_FEATURES[0]]=(fin.cash_flow_from_operating_activities-fin.net_profit)/denominator
    fin[FIN_FEATURES[1]]=fin.net_profit/denominator; fin[FIN_FEATURES[2]]=fin.revenue/denominator
    for c in FIN_FEATURES: panel[c]=np.nan
    panel['financial_known']=pd.NaT
    grouped={c:g for c,g in fin.groupby('order_book_id',sort=False)}
    for c,g in panel.groupby('order_book_id',sort=False):
        events=grouped.get(c)
        if events is None: continue
        track=[]; current=''
        for q,known,*f in events[['quarter','known',*FIN_FEATURES]].itertuples(index=False,name=None):
            if q>=current:
                track.append((known,*f)); current=q
        targets=pd.to_datetime(g.date)+pd.Timedelta(hours=9,minutes=35)
        ts=pd.DataFrame(track,columns=['known',*FIN_FEATURES]).sort_values('known').drop_duplicates('known',keep='last')
        merged=pd.merge_asof(targets.to_frame('decision'),ts,left_on='decision',right_on='known',allow_exact_matches=False)
        panel.loc[g.index,FIN_FEATURES]=merged[FIN_FEATURES].to_numpy()
        panel.loc[g.index,'financial_known']=merged.known.to_numpy()
    # Independent as-of version probes; identical values/clock identity required.
    names=sorted(set(panel.order_book_id))[30:54]; receipts=[]
    raw=pd.concat(parts,ignore_index=True)
    cols=['order_book_id','quarter','info_date','rice_create_tm','if_adjusted',*FIN_FIELDS]
    def identities(x):
        x=x[cols].copy()
        for k in ['info_date','rice_create_tm']: x[k]=pd.to_datetime(x[k]).astype('datetime64[ns]')
        for k in FIN_FIELDS: x[k]=pd.to_numeric(x[k]).astype('float64')
        x['if_adjusted']=pd.to_numeric(x.if_adjusted).astype('Int64')
        from collections import Counter
        return Counter(int(x) for x in pd.util.hash_pandas_object(x,index=False))
    for d in ['2025-03-31','2025-09-30','2026-06-30']:
        obj=call('financial_asof',d,lambda:rq.get_pit_financials_ex(names,fields=FIN_FIELDS,start_quarter='2023q3',
                   end_quarter='2026q3',date=d,statements='all',market='cn'))
        r=raw.loc[raw.order_book_id.isin(names)]; clock=pd.concat([pd.to_datetime(r.info_date),pd.to_datetime(r.rice_create_tm)],axis=1)
        a=identities(r.loc[clock.notna().all(axis=1)&clock.max(axis=1).lt(pd.Timestamp(d)+pd.Timedelta(days=1))]); b=identities(obj)
        receipts.append({'asof':d,'shared':sum((a&b).values()),'replay_only':sum((a-b).values()),'asof_only':sum((b-a).values())})
    return {'raw_rows':initial,'missing_clock':missing,'conflict_rows':conflicts,'asof_rechecks':receipts}


def seats(source_days,rosters):
    parts=[]
    for month,dates in monthly(source_days):
        a,b=dates[0],dates[-1]
        p=call('dragon_tiger',month,lambda:rq.get_abnormal_stocks(start_date=a,end_date=b,types=None,market='cn'))
        if not len(p): continue
        for d,g in p.groupby('date'):
            names=sorted(set(g.order_book_id)&rosters[d])
            if names:
                parts.append(call('dragon_tiger_seats',d,lambda:rq.get_abnormal_stocks_detail(order_book_ids=names,
                                  start_date=d,end_date=d,sides=None,types=None,market='cn')))
    p=pd.concat(parts,ignore_index=True)
    p=p.loc[p.agency.astype(str).str.contains('机构专用',regex=False)]
    p=p.drop_duplicates(['date','order_book_id','side','rank','agency','buy_value','sell_value'])
    g=p.groupby(['date','order_book_id'])[['buy_value','sell_value']].sum(min_count=1)
    return ((g.buy_value-g.sell_value)/(g.buy_value+g.sell_value).where(g.buy_value+g.sell_value>0)).rename('institution_seat_signed_share').reset_index()


def margin(source_days,rosters):
    eligible=[]
    for d in source_days:
        p=call('margin_eligibility',d,lambda:rq.get_margin_stocks(date=d,exchange=None,margin_type='cash',market='cn'))
        eligible.append(pd.DataFrame({'date':d,'order_book_id':sorted(set(p.order_book_id)&rosters[d])}))
    e=pd.concat(eligible,ignore_index=True); e['margin_eligible']=1.
    p=stock_daily('margin',source_days,rosters,lambda c,a,b:rq.get_securities_margin(c,a,b,
                  fields=['margin_balance','buy_on_margin_value','margin_repayment'],expect_df=True,market='cn'))
    p['margin_net_over_balance']=(p.buy_on_margin_value-p.margin_repayment)/p.margin_balance.where(p.margin_balance.gt(0))
    return e.merge(p[['date','order_book_id','margin_net_over_balance']],on=['date','order_book_id'],how='left',validate='one_to_one')


def main():
    global call_end
    assert not CACHE.exists(), 'Cache path must be exclusive and new'
    journal=WORK/'rq-wire.jsonl'
    if journal.exists():
        incomplete={}
        for line in journal.read_text(encoding='utf-8').splitlines():
            r=json.loads(line); key=(r['job'],r['token'])
            if r['status']=='attempt': incomplete[key]=r['reservation']; continue
            incomplete.pop(key,None)
            wire['sent']+=r['sent']; wire['recv']+=r['recv']
            if r['status'] in {'ok','empty'} and r.get('sha256'): settled[key]=r
        for (job,token),reserve in incomplete.items():
            old=wire.copy(); wire['recv']+=reserve
            rec(job,token,old,'aborted_unknown_wire_conservative')
        print('resuming',len(settled),'sealed requests; charged MiB',sum(wire.values())/MIB,flush=True)
    days,source_days,panel,rosters=get_roster()
    uri=sys.stdin.readline().strip(); assert uri
    socket.socket=MeteredSocket
    old=wire.copy(); token=f'before-{time.time_ns()}'; reserved=min(MIB,CAP-sum(wire.values())); call_end=sum(wire.values())+reserved
    rec('startup',token,old,'attempt',reservation=reserved)
    rq.init(uri=uri,timeout=25,connect_timeout=8,auto_load_plugins=False)
    quota=get_client().execute('user.get_quota'); rec('startup',token,old,'ok',account_bytes=quota['bytes_used'])
    call_end=CAP
    assert quota['bytes_limit']-quota['bytes_used']>=CAP-sum(wire.values())
    # E1 source family first, before any wider E2 source.
    audit={'financial':financial(panel)}
    prev=dict(zip(source_days,days))
    def join(x):
        nonlocal panel
        x=x.copy(); x['date']=x.date.map(prev); x=x.loc[x.date.notna()]
        assert not x.duplicated(['date','order_book_id']).any()
        panel=panel.merge(x,on=['date','order_book_id'],how='left',validate='one_to_one')
    join(bonds(source_days,rosters)); join(seats(source_days,rosters)); join(margin(source_days,rosters))
    panel['margin_eligible']=panel.margin_eligible.fillna(0.)  # query succeeded on every source day; not net-flow imputation
    p=stock_daily('flow',source_days,rosters,lambda c,a,b:rq.get_capital_flow(c,start_date=a,end_date=b,frequency='1d',market='cn'))
    p['flow_signed_share']=(p.buy_value-p.sell_value)/(p.buy_value+p.sell_value).where(p.buy_value+p.sell_value>0)
    join(p[['date','order_book_id','flow_signed_share']])
    panel['source_date']=panel.date.map(dict(zip(days,source_days)))
    panel['code']=panel.order_book_id.str[:6]; panel['market']=panel.order_book_id.str[-4:].map({'XSHE':'szse','XSHG':'sse'})
    assert panel.source_date.lt(panel.date).all() and panel.date.max()==CUTOFF
    assert (panel.financial_known.dropna()<pd.to_datetime(panel.loc[panel.financial_known.notna(),'date'])+pd.Timedelta(hours=9,minutes=35)).all()
    CACHE.mkdir(mode=0o700)
    files=[]; coverage={}
    columns=['date','code','market','source_date','financial_known','cb_premium_turnover_weighted','institution_seat_signed_share',
             'margin_eligible','margin_net_over_balance','flow_signed_share',*FIN_FEATURES]
    for (market,year),g in panel.groupby(['market',panel.date.str[:4]]):
        out=g[columns].sort_values(['date','code']); path=CACHE/f'{market}-{year}.parquet'
        out.to_parquet(path,index=False,compression='zstd')
        files.append({'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'bytes':path.stat().st_size,'rows':len(out),
                      'first':out.date.min(),'last':out.date.max()})
        coverage[market+'-'+year]={k:int(out[k].notna().sum()) for k in columns}
    old=wire.copy(); end_quota=get_client().execute('user.get_quota'); rec('startup','after',old,'ok',account_bytes=end_quota['bytes_used'])
    schema={'schema':'sirui-w2-external-v1','date':'decision trading date (2024-01-02 through 2026-10-30)',
            'key':['date','code','market'],'columns':columns,'sse_coverage':'signed T6 daily CSI2000 membership only (566 d)',
            'szse_coverage':'signed N2 D24 full stock-day keys (683 d)','diagnostic_only':['cb_premium_turnover_weighted',
            'institution_seat_signed_share','margin_eligible','margin_net_over_balance','flow_signed_share'],
            'daily_source_clock':'previous trading session; no receipt/version clock proof; diagnostic only',
            'financial_clock':'max(next-calendar-day midnight(info_date), rice_create_tm) strictly < date 09:35; same-clock conflicts removed; receipt logs unavailable',
            'financial_definition':'cash-profit gap / positive total assets; other ratios retained for W3',
            'missing':'no event/no vendor value remains null; margin eligibility zero only after successful eligibility request; net never zero-imputed',
            'files':files,'coverage':coverage,'audit':audit,'wire':wire,'wire_mib':sum(wire.values())/MIB,
            'preflight_unmetered_reservation_mib':2,'account_delta_bytes':end_quota['bytes_used']-quota['bytes_used'],
            'data_blind_months_opened':0,'direct_doris_calls':0}
    dump(CACHE/'schema.json',schema); dump(WORK/'source-audit.json',schema)
    print(json.dumps({'stage':'source_sealed','wire_mib':schema['wire_mib'],'files':files}),flush=True)


if __name__=='__main__':
    main()

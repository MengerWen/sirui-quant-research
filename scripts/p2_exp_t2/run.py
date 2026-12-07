from __future__ import annotations
import os, sys, json, hashlib, time, math, gc, traceback, subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd
import pyarrow as pa
from source import T, START, CUTOFF, RESCUE, get, sha, check, leaf, catalog, payload, init_minutes, get_day
import doris_read as dr
sys.path.insert(0,str(T/'repo'))
from research.eval_os.evaluate import evaluate_cross_section, statistics, tradability_mask, _selection, _break_even
from research.eval_os.causality import verify_generator_causality, verify_label_poison
pa.set_cpu_count(1); pa.set_io_thread_count(1)
IDS=['p2-t2-h01-intraday-am-pm-reversal','p2-t2-h02-intraday-rv-lowvol','p2-t2-h03-intraday-signed-vol-imbalance','p2-t2-h04-intraday-vwap-deviation','p2-t2-h05-passive-limit-dip-proxy']
LABELS=['forward_return','tail_1405_to_close','overnight_t_to_t1','intraday_t1_open_to_1405','exec_1d_o2o','exec_5d_1405','c2c_20d']
CUTS=['2024-06-28','2024-12-31','2025-05-30']
STYLES=['liquidity','leverage','earnings_variability','earnings_quality','profitability','investment_quality','book_to_price','earnings_yield','longterm_reversal','growth','momentum','mid_cap','size','beta','residual_volatility','dividend_yield']
RAWS=['open_0931','close_1400','rv_sumsq','up_amount','down_amount','prefix_amount','prefix_volume']
FORMULAS=[
 '-(close_1400/open_0931-1)',
 '-mean_Tminus4_to_T(sqrt(sum_{09:31..14:00}(log(close/previous_close)^2)))',
 '(up_amount-down_amount)/prefix_amount',
 '-(close_1400/(prefix_amount/prefix_volume)-1)',
 'same signal as H-T2-04; limit_price=close_1400*(1-.003); strict traded low<limit on at least one closed minute 14:01..14:55; whole-day down-limit lock prohibits fill; cash if verified unfilled; T+1 14:01..14:05 VWAP exit'
]
BASESHA='4713f0637ca12fb6a03f5ca395a64b4583bfd05c'
def safe(x):
 if isinstance(x,dict):return {str(k):safe(v) for k,v in x.items()}
 if isinstance(x,(list,tuple,np.ndarray)):return [safe(v) for v in x]
 if isinstance(x,np.generic):return safe(x.item())
 if isinstance(x,float) and not math.isfinite(x):return None
 return x
def dump(p,x):
 p=Path(p); tmp=p.with_suffix(p.suffix+'.part');tmp.write_text(json.dumps(safe(x),ensure_ascii=True,allow_nan=False,sort_keys=True,separators=(',',':')),encoding='utf-8');tmp.replace(p)
def emit(event,**x):print(json.dumps(safe(dict(event=event,**x)),ensure_ascii=True,allow_nan=False),flush=True)
def div(a,b):
 a,b=np.asarray(a,dtype=float),np.asarray(b,dtype=float)
 return np.divide(a,b,out=np.full(a.shape,np.nan),where=np.isfinite(a)&np.isfinite(b)&(b>0))
def ret(a,b):return div(a,b)-1
def fstat(a,h=1):return statistics(a,horizon=h,hac_lag=5)
def lag(a,n):
 x=np.full(a.shape,np.nan,dtype=float)
 if n>0:x[n:]=a[:-n]
 elif n<0:x[:n]=a[-n:]
 else:x[:]=a
 return x
def roll_mean(a,n):
 x=np.full(a.shape,np.nan)
 if len(a)>=n:
  w=np.lib.stride_tricks.sliding_window_view(a,n,axis=0)
  x[n-1:]=w.mean(axis=-1)
 return x
def contract(probe):
 c=dict(stage='stage0_probe',wave='phase2-20261207',task='P2-EXP-T2',cutoff=CUTOFF,calendar_start=START,sessions=425,base_sha=BASESHA,
  minute_source=probe['source'],minute_clock='vendor end label Asia/Shanghai naive; 09:31..11:30 and 13:01..15:00; event-time 14:00 closed-bar proxy, not actual delivery timestamp (received_at absent)',
  benchmark='425 Dev sessions only; 2024-2025 rebound / bull-window, not cross-cycle Stage 1',
  price_basis='unadjusted raw prices from signed RQ minutes; VWAP=sum(total_turnover)/sum(volume), CNY per share; raw endpoint price returns exclude cash dividends and adjustment',
  universe='historical SSE/SZSE daily roster; exact S3 suspension, Doris same-day ST (never read S3 is_st); daily_bar + instrument_daily keys; >=60 natural days listed, non-suspended, valid traded prefix, 14:00 close strictly within known limits; unknown fail closed',
  prefix='exact 180 end-labelled bars to 14:00; first RV log close_0931/open_0931, then adjacent closes incl lunch break; H2 complete 5 consecutive exchange trading days; no prior close or future line in the signal',
  enter_exit='strict full 5 end bars 14:01..14:05, aggregate VWAP, traded low strictly below upper limit for buying, traded high strictly above lower limit for selling; no fill/reselection on invalid endpoint; conditional-priced summary plus fixed pick coverage',
  passive='optimistic 1m penetration proxy, not real L2 priority; exact unrounded 30bp below close; traded low strictly below limit on one of 55 end bars. Complete valid window required, full-day one-price down limit no fill; unfilled cash zero (mature label only), unknown or filled but exit unavailable NaN; 5d passive analogue uses identical fill then T+5 window, active 5d also disclosed',
  decompositions='same frozen selection; tail T entry to T close; overnight T close to T+1 open; T+1 intraday open to exit; component pricing aligned to mature main return; passive unfilled cash zero; direct T+1 open/T+2 open contrast and T close/T+20 close; no postselection reranking',
  FWL='T-1 Barra exposure date, industry dummy, 16 nonconstant styles plus log T-1 circulating market cap from PIT panel, T-1 trading day exact; missing fail closed for residual IC',
  causality=dict(cutoffs=CUTS,poison=LABELS,tolerance=1e-12,negative_control='signal=forward_return must fail'),
  gates=['residual IC HAC t > 1.96','main Top10% excess HAC t > 1.96','5d execution excess HAC t > 1.96','central excess >0','central_days excess >0','main excess BE >20bp','net 20bp excess HAC t >1.96'],
  costs='sum absolute change in equal-weight target holdings (buy and sell); excess - .002*turnover. Passive uses identical target-turnover cost proxy (conservative, not queue model); no horizon cost tuning',
  hypotheses=[dict(card_id=x,hypothesis_id=f'H-T2-{i+1:02}',formula=FORMULAS[i],direction='high long',trial_count=1) for i,x in enumerate(IDS)],
  evaluation=dict(top_q=.1,tail_q=.01,winsor=[.01,.99],hac_lag=5,decay_horizons={'exec_1d_o2o':1,'exec_5d_1405':5,'c2c_20d':20}),no_flip_no_search=True)
 dump(T/'contract.json',c);return c,sha((T/'contract.json').read_bytes())
def read_parts(parts,cols,months):
 frames=[]; n=byt=objs=0
 for p in parts:
  if not any(m in p['key'] for m in months):continue
  f=payload(p,cols);f['date']=pd.to_datetime(f.date).dt.strftime('%Y-%m-%d')
  check(f.date.le(CUTOFF).all(),'source date beyond cutoff')
  frames.append(f);n+=len(f);byt+=p['bytes'];objs+=1
 check(bool(frames),'no selected signed source objects')
 return pd.concat(frames,ignore_index=True),dict(rows=n,bytes=byt,objects=objs,sha256_verified=True)
def exact_keys(a,b,msg):
 check(not a.duplicated(['date','order_book_id']).any() and not b.duplicated(['date','order_book_id']).any(),msg+' duplicate')
 check(len(a)==len(b) and pd.MultiIndex.from_frame(a[['date','order_book_id']]).difference(pd.MultiIndex.from_frame(b[['date','order_book_id']])).empty,msg+' key mismatch')
def get_doris_day(d,expected):
 m=dr.get_manifest(d)
 b=dr.select('daily_bar',d,['order_book_id','code','exchange','open','close','high','low','prev_close','limit_up','limit_down','volume','total_turnover'],"code >= '000000' AND code <= '999999'")
 i=dr.select('instrument_daily',d,['order_book_id','code','exchange','listed_date'],"code >= '000000' AND code <= '999999'")
 s=dr.select('st_status',d,['order_book_id','is_st'])
 for table,rows in [('daily_bar',b),('instrument_daily',i),('st_status',s)]:
  check(dr.confirmed(m,table,len(rows)),'Doris daily manifest mismatch '+table+' '+d)
 B,I,S=dr.keyed(b),dr.keyed(i),dr.keyed(s)
 check(set(B)==set(I)==set(S)==set(expected),'Doris key mismatch vs historical roster '+d)
 a=pd.DataFrame(b,columns=['date','order_book_id','code','exchange','open','close','high','low','prev_close','limit_up','limit_down','volume','total_turnover'])
 check((a.order_book_id==a.code+'.'+a.exchange).all() and a.exchange.isin(['XSHE','XSHG']).all(),'Doris identity mismatch')
 for k in ['open','close','high','low','prev_close','limit_up','limit_down','volume','total_turnover']:a[k]=pd.to_numeric(a[k],errors='coerce')
 ins=pd.DataFrame(i,columns=['date','order_book_id','code','exchange','listed_date'])
 check((ins.order_book_id==ins.code+'.'+ins.exchange).all(),'instrument identity mismatch')
 ins['listing_days']=(pd.Timestamp(d)-pd.to_datetime(ins.listed_date,errors='coerce')).dt.days
 check(ins.listing_days.dropna().ge(0).all(),'listing clock after observation')
 st=pd.DataFrame(s,columns=['date','order_book_id','st'])
 st['st']=st.st.str.lower().map({'true':1.,'false':0.,'1':1.,'0':0.})
 check(st.st.notna().all(),'Doris ST unknown')
 a=a.merge(ins[['order_book_id','listing_days']],on='order_book_id',validate='one_to_one').merge(st[['order_book_id','st']],on='order_book_id',validate='one_to_one')
 return a,dict(date=d,source_target_count=len(a),daily_bar=True,instrument_daily=True,st_status=True)
def prepare_refs(days):
 months=sorted(set(d[:7] for d in days));prev_months=sorted(set(months+['2023-12']))
 rr=leaf(RESCUE+'daily_ref/roster/','8220afb588bdfd58ee087b1c667bec63af2fcd0c443623bc177e03cea10ee409')
 roster,rd=read_parts(rr,['date','order_book_id'],prev_months)
 previous=max(d for d in roster.date.unique() if d<START)
 check(previous=='2023-12-29','unexpected prior-session roster')
 refdays=[previous]+days
 roster=roster.loc[roster.date.isin(refdays)].copy()
 check(set(roster.date)==set(refdays) and not roster.duplicated(['date','order_book_id']).any(),'roster calendar or duplicate')
 check(roster.order_book_id.str.endswith(('.XSHE','.XSHG')).all(),'roster non-SSE/SZSE')
 rost=roster.loc[roster.date.isin(days)].copy()
 status_parts=catalog('stock_status','daily_active_status','9ad1f3f144d559839c41eb65f53f133f73d850942580591145d9087bc90cf5ad',months)
 status_parts=[x for x in status_parts if x['key'].endswith('/status.parquet')]
 ss,sd=read_parts(status_parts,['date','order_book_id','is_suspended','is_member'],months)
 ss=ss.loc[ss.date.isin(days)].copy()
 exact_keys(rost,ss,'status')
 check(ss.is_member.eq(True).all() and ss.is_suspended.notna().all(),'unknown roster suspension')
 pools={d:set(g.order_book_id) for d,g in rost.groupby('date')}
 receipts=[];frames=[]
 with ThreadPoolExecutor(max_workers=2) as pool:
  for k,(a,r) in enumerate(pool.map(lambda d:get_doris_day(d,pools[d]),days)):
   frames.append(a);receipts.append(r)
   if (k+1)%100==0:emit('doris_progress',days=k+1)
 l1=pd.concat(frames,ignore_index=True);exact_keys(rost,l1,'daily bar/instrument/ST')
 l1=l1.merge(ss[['date','order_book_id','is_suspended']],on=['date','order_book_id'],validate='one_to_one')
 l1['year']=l1.date.str[:4]
 ST={}
 for (y,ex),g in l1.groupby(['year','exchange']):
  ST[y+'/'+ex]=dict(rows=len(g),st_positive=int(g.st.sum()),st_rate=float(g.st.mean()),unknown=int(g.st.isna().sum()))
 check(set(ST)=={'2024/XSHG','2024/XSHE','2025/XSHG','2025/XSHE'},'ST year/venue coverage')
 emit('st_quality_gate',st=ST)
 check(all(0<x['st_rate']<.10 and x['unknown']==0 for x in ST.values()),'ST quality gate failed')
 barr=catalog('barra_v2','exposure','f501351b6b484068056eb6fafbb6868f2c50b7f436cf93c0f9e0f6153297725d',prev_months)
 exp,ed=read_parts(barr,['date','order_book_id','industry']+STYLES+['comovement'],prev_months)
 exp=exp.loc[exp.date.isin(refdays)]
 exact_keys(roster,exp,'Barra exposure')
 check(exp.comovement.nunique(dropna=True)==1 and all(exp[x].nunique(dropna=True)>1 for x in STYLES),'style variance')
 mp=dict(zip(refdays[:-1],refdays[1:])); exp=exp.loc[exp.date.isin(mp)].copy();exp['date']=exp.date.map(mp)
 # A prior-day exposure must exist at that exact previous session, not be backfilled.
 vals=catalog('pit_financials','daily_pit_panel','55a23c9dfba636a6bbbb81f38814a06927ba83e18519ef2437c5115e3a11cae7',months)
 v,vd=read_parts(vals,['date','order_book_id','valuation_source_date','a_share_market_val_in_circulation'],months)
 v=v.loc[v.date.isin(days)].copy();exact_keys(rost,v,'PIT valuation')
 expected=v.date.map(dict(zip(refdays[1:],refdays[:-1])))
 vs=pd.to_datetime(v.valuation_source_date).dt.strftime('%Y-%m-%d')
 ok=vs.eq(expected)&v.a_share_market_val_in_circulation.gt(0)
 check((vs.dropna()<v.loc[vs.notna(),'date']).all(),'valuation not strictly lagged')
 v['log_float_mcap']=np.log(v.a_share_market_val_in_circulation.where(ok))
 l1=l1.merge(exp[['date','order_book_id','industry']+STYLES],on=['date','order_book_id'],how='left',validate='one_to_one').merge(v[['date','order_book_id','log_float_mcap']],on=['date','order_book_id'],validate='one_to_one')
 audit=dict(roster=rd,stock_status=sd,barra=ed,valuation=vd,previous_session=previous,st=ST,st_source='Doris l1.st_status only',daily_receipts=receipts,doris_queries=dr.STAT,active_rows=len(l1),key_exact=True,valuation_exact_lag=int(ok.sum()),valuation_unknown=int((~ok).sum()),listing_unknown=int(l1.listing_days.isna().sum()),prior_barra_missing=int(l1.industry.isna().sum()))
 return l1,audit
def reduce_minute(day,cv,f,l1):
 codes=pd.Index(l1.order_book_id); n=len(codes)
 check(set(cv.rq_code)==set(codes),'minute coverage roster differs '+day)
 ts=pd.to_datetime(f.timestamp,errors='raise');check(ts.dt.tz is None,'non-naive minute clock')
 check((ts.dt.second==0).all() and (ts.dt.microsecond==0).all(),'non-minute timestamp')
 m=(ts.dt.hour*60+ts.dt.minute).to_numpy()
 good=((m>=571)&(m<=690))|((m>=781)&(m<=900))
 check(good.all(),'off-grid minute row')
 jj=np.where(m<=690,m-571,m-781+120)
 ii=codes.get_indexer(f.rq_code);check((ii>=0).all(),'minute bar outside roster')
 cols=['open','high','low','close','volume','total_turnover']
 a={}
 for k in cols:
  x=np.full((n,240),np.nan,dtype=float);x[ii,jj]=f[k].to_numpy(float);a[k]=x
 o,h,l,c,v,q=(a[k] for k in cols)
 tickok=np.isfinite(o)&np.isfinite(h)&np.isfinite(l)&np.isfinite(c)&(o>0)&(c>0)&(h>=l)&(l>0)&(o>=l-1e-6)&(o<=h+1e-6)&(c>=l-1e-6)&(c<=h+1e-6)
 qtyok=np.isfinite(v)&np.isfinite(q)&(v>=0)&(q>=0)&((v>0)==(q>0))
 traded=qtyok&(v>0)
 mpx=np.divide(q,v,out=np.full_like(v,np.nan),where=traded)
 unit=mpx[traded]/c[traded]
 good_unit=np.isfinite(unit)&(unit>0)
 median=float(np.median(unit[good_unit])) if good_unit.any() else np.nan
 check(.1<median<10,'minute VWAP units failed '+day)
 vrange=(mpx>=l*(1-1e-4)-1e-8)&(mpx<=h*(1+1e-4)+1e-8)
 valid=tickok&qtyok&(~traded|vrange)
 pref=valid[:,:180].all(axis=1)&(v[:,:180].sum(axis=1)>0)
 pc=c[:,:180]; previous=np.column_stack([o[:,0],pc[:,:-1]])
 with np.errstate(invalid='ignore',divide='ignore'):
  rv=(np.log(pc/previous)**2).sum(axis=1)
 pf=dict(open_0931=o[:,0],close_1400=c[:,179],rv_sumsq=rv,up_amount=np.where(c[:,:180]>o[:,:180],q[:,:180],0).sum(axis=1),down_amount=np.where(c[:,:180]<o[:,:180],q[:,:180],0).sum(axis=1),prefix_amount=q[:,:180].sum(axis=1),prefix_volume=v[:,:180].sum(axis=1))
 pf={k:np.where(pref,x,np.nan) for k,x in pf.items()}
 up=l1.limit_up.to_numpy(float);dn=l1.limit_down.to_numpy(float)
 band=np.isfinite(up)&np.isfinite(dn)&(up>dn)&(dn>0)
 # Decision mask uses only T prefix and known reference bound.
 atup=np.where(band&np.isfinite(pf['close_1400']),pf['close_1400']>=up-1e-6,np.nan)
 atdn=np.where(band&np.isfinite(pf['close_1400']),pf['close_1400']<=dn+1e-6,np.nan)
 suspended=l1.is_suspended.to_numpy(bool)
 active=~suspended
 w=slice(180,185)
 wvalid=valid[:,w].all(axis=1)&(v[:,w].sum(axis=1)>0)&band&active
 price=div(q[:,w].sum(axis=1),v[:,w].sum(axis=1))
 buy=wvalid&np.any(traded[:,w]&(l[:,w]<up[:,None]-1e-6),axis=1)
 sell=wvalid&np.any(traded[:,w]&(h[:,w]>dn[:,None]+1e-6),axis=1)
 limit=pf['close_1400']*.997
 w=slice(180,235)
 pvalid=valid[:,w].all(axis=1)&np.isfinite(limit)&band&active
 locked_down=(np.abs(l1.high.to_numpy(float)-dn)<=1e-6)&(np.abs(l1.low.to_numpy(float)-dn)<=1e-6)
 lock_known=np.isfinite(l1.high)&np.isfinite(l1.low)&band
 pvalid &= lock_known.to_numpy() if hasattr(lock_known,'to_numpy') else lock_known
 fill=np.where(pvalid,(np.any(traded[:,w]&(l[:,w]<limit[:,None]),axis=1)&~locked_down).astype(float),np.nan)
 bopen=l1.open.to_numpy(float); bclose=l1.close.to_numpy(float)
 hb=l1.high.to_numpy(float);lb=l1.low.to_numpy(float)
 o_valid=active&band&np.isfinite(bopen)&(bopen>0)&np.isfinite(hb)&np.isfinite(lb)
 open_buy=o_valid&~((np.abs(hb-up)<=1e-6)&(np.abs(lb-up)<=1e-6))
 open_sell=o_valid&~((np.abs(hb-dn)<=1e-6)&(np.abs(lb-dn)<=1e-6))
 close_valid=active&np.isfinite(bclose)&(bclose>0)
 result=pd.DataFrame({'order_book_id':codes,'date':day,**pf,'halted':(~pref)|suspended,'limit_up_mask':atup,'limit_down_mask':atdn,
  'entry':np.where(buy,price,np.nan),'exit':np.where(sell,price,np.nan),'passive_limit':limit,'fill':fill,'open_mark':np.where(o_valid,bopen,np.nan),'open_buy':np.where(open_buy,bopen,np.nan),'open_sell':np.where(open_sell,bopen,np.nan),'close_mark':np.where(close_valid,bclose,np.nan)})
 open_cmp=np.isfinite(o[:,0])&np.isfinite(bopen)
 close_cmp=np.isfinite(c[:,239])&np.isfinite(bclose)
 audit=dict(date=day,rows=len(f),roster=n,rq_doris_open_comparable=int(open_cmp.sum()),rq_doris_open_match=int((open_cmp&np.isclose(o[:,0],bopen,rtol=0,atol=1e-6)).sum()),rq_doris_close_comparable=int(close_cmp.sum()),rq_doris_close_match=int((close_cmp&np.isclose(c[:,239],bclose,rtol=0,atol=1e-6)).sum()),complete_prefix=int(pref.sum()),buyable=int(buy.sum()),sellable=int(sell.sum()),passive_known=int(pvalid.sum()),penetrations=int((fill==1).sum()),unit_ratio=median,traded_bars=int(traded.sum()),vwap_out_of_range=int((traded&~vrange).sum()),invalid_traded_bars=int((traded&~tickok).sum()),min_timestamp=ts.min().strftime('%H:%M'),max_timestamp=ts.max().strftime('%H:%M'))
 return result,audit
def evaluate_panel(ref,mins,days,contract,contract_sha,data_audit):
 panel=ref.merge(mins,on=['date','order_book_id'],validate='one_to_one')
 check(len(panel)==len(ref),'minute reduction exact alignment lost')
 panel=panel.sort_values(['date','order_book_id']).reset_index(drop=True)
 # Complete grid only for label alignment and trailing five sessions. Never fill missing rows.
 assets=pd.Index(sorted(panel.order_book_id.unique())); shape=(len(days),len(assets))
 D=pd.Index(days).get_indexer(panel.date); J=assets.get_indexer(panel.order_book_id)
 check((D>=0).all() and (J>=0).all() and len(panel)==len(set(zip(D,J))),'grid identity')
 def grid(k):
  out=np.full(shape,np.nan);out[D,J]=panel[k].to_numpy(float);return out
 def flatten(a):return a[D,J]
 A={k:grid(k) for k in RAWS+['entry','exit','passive_limit','fill','open_mark','open_buy','open_sell','close_mark']}
 ent=A['entry']; nxt=lag(A['exit'],-1); close=A['close_mark']; no=lag(A['open_mark'],-1)
 r=ret(nxt,ent); r5=ret(lag(A['exit'],-5),ent); oo=ret(lag(A['open_sell'],-2),lag(A['open_buy'],-1));cc=ret(lag(close,-20),close)
 def active_parts(entry,main):
  p=[ret(close,entry),ret(no,close),ret(nxt,no)]
  good=np.isfinite(main)&np.logical_and.reduce([np.isfinite(x) for x in p])
  z=[np.where(good,x,np.nan) for x in p]
  err=float(np.max(np.abs((1+z[0][good])*(1+z[1][good])*(1+z[2][good])-1-main[good]))) if good.any() else None
  check(err is not None and err<1e-12,'path component identity')
  return z,dict(n=int(good.sum()),max_error=err)
 parts,id1=active_parts(ent,r)
 def passive_label(exit_,h):
  fill=A['fill']; out=np.where(fill==0,0.,np.where(fill==1,ret(exit_,A['passive_limit']),np.nan));out[-h:]=np.nan
  return out
 pr=passive_label(nxt,1);pr5=passive_label(lag(A['exit'],-5),5)
 # For filled positions components correspond to the passive entry price; for unfilled mature dates cash earns zero.
 pp,idp=active_parts(A['passive_limit'],np.where(A['fill']==1,pr,np.nan))
 for i in range(len(pp)):pp[i]=np.where((A['fill']==0)&np.isfinite(pr),0.,pp[i])
 active_labels=dict(zip(LABELS,[r,*parts,oo,r5,cc]));passive_labels=dict(zip(LABELS,[pr,*pp,oo,pr5,cc]))
 for h,columns in [(1,LABELS[:4]),(2,['exec_1d_o2o']),(5,['exec_5d_1405']),(20,['c2c_20d'])]:
  for k in columns:
   check(not np.isfinite(active_labels[k][-h:]).any() and not np.isfinite(passive_labels[k][-h:]).any(),'immature forward label priced')
 panel['asset']=J;panel['limit_up']=panel.limit_up_mask;panel['limit_down']=panel.limit_down_mask
 # Raw primitive rows in full chronological rectangular grid support strict causal prefix (including missing).
 datevec=np.repeat(pd.to_datetime(days).to_numpy(),shape[1])
 def generator(ix):
  def g(raw):
   sh=(len(raw)//shape[1],shape[1]);check(sh[0]*sh[1]==len(raw),'prefix grid broken')
   def get(k):return raw[k].to_numpy(float).reshape(sh)
   if ix==0: x=-ret(get('close_1400'),get('open_0931'))
   elif ix==1:x=-roll_mean(np.sqrt(get('rv_sumsq')),5)
   elif ix==2:x=div(get('up_amount')-get('down_amount'),get('prefix_amount'))
   else:x=-ret(get('close_1400'),div(get('prefix_amount'),get('prefix_volume')))
   return pd.Series(x.ravel(),index=raw.index,name='signal')
  return g
 result=dict(stage='stage0_probe',task='P2-EXP-T2',wave='phase2-20261207',contract=contract,contract_sha256=contract_sha,trial_count=5,data_quality=data_audit,identity={'active':id1,'passive_filled':idp},results=[],status='running')
 original_raw=pd.DataFrame({'date':datevec,**{k:A[k].ravel() for k in RAWS}},copy=False)
 daily_results=[]
 for ix,cid in enumerate(IDS):
  t0=time.monotonic();lab=passive_labels if ix==4 else active_labels;gen=generator(ix)
  # Causality uses real minute-derived raw primitives, never a precomputed signal. Every forward label independently poisoned.
  check(verify_generator_causality(gen,original_raw,CUTS,atol=1e-12),'prefix audit')
  raw=original_raw.assign(**{k:v.ravel() for k,v in lab.items()})
  check(verify_label_poison(gen,raw,label_columns=LABELS,atol=1e-12),'poison audit')
  neg=False
  try:verify_label_poison(lambda f:f['forward_return'],raw,label_columns=LABELS,atol=1e-12)
  except ValueError as e:neg='causal_leak' in str(e)
  check(neg,'negative control did not fail')
  signal=gen(original_raw).to_numpy().reshape(shape);del raw;gc.collect()
  b=panel[['date','asset','halted','limit_up','limit_down','st','listing_days','industry','log_float_mcap',*STYLES]].copy();b['date']=pd.to_datetime(b.date)
  b['signal']=flatten(signal)
  for k,a in lab.items():b[k]=flatten(a)
  eligible=tradability_mask(b,exclude_st=True)&np.isfinite(b.signal)
  check(eligible.any(),'empty tradability')
  ev=evaluate_cross_section(b,exclude_st=True,target='forward_return',top_q=.1,industry='industry',styles=STYLES+['log_float_mcap'],overnight='overnight_t_to_t1',intraday='intraday_t1_open_to_1405',tail_q=.01,decay={'exec_1d_o2o':'exec_1d_o2o','exec_5d_1405':'exec_5d_1405','c2c_20d':'c2c_20d','tail_1405_to_close':'tail_1405_to_close'},decay_horizons={'exec_1d_o2o':1,'exec_5d_1405':5,'c2c_20d':20})
  d=ev['daily'];s=ev['summary'];turn=d.turnover.to_numpy();rr=d.top_excess.to_numpy();r5=d['decay.exec_5d_1405.top_excess'].to_numpy()
  be=_break_even(rr,turn);net=fstat(rr-.002*turn)
  def gt(v,x):return v is not None and np.isfinite(v) and v>x
  gates=dict(fwl=gt(s['residual_ic']['hac_t'],1.96),main_t=gt(s['top_excess']['hac_t'],1.96),exec5_t=gt(s['decay.exec_5d_1405.top_excess']['hac_t'],1.96),central=gt(s['central.top_excess']['mean'],0),central_days=gt(s['central_days.top_excess']['mean'],0),be20=gt(be,20),net20_t=gt(net['hac_t'],1.96))
  # Fixed picks: price success never changes the selected identity or denominator for passive cash.
  coverage={k:[0,0] for k in LABELS};passive=[];tails=[]
  for day,g in b.groupby('date',sort=True):
   ii=days.index(day.strftime('%Y-%m-%d'));js=g.asset.to_numpy(int)
   x=g.signal.to_numpy();e=tradability_mask(g,exclude_st=True);ids,top,bottom=_selection(x,e,None,.1)
   for k in LABELS:coverage[k][0]+=len(top);coverage[k][1]+=int(np.isfinite(g[k].to_numpy()[top]).sum())
   if ix==4:
    j=js[top];fill=A['fill'][ii,j];p=pr[ii,j];a=r[ii,j]
    f=fill==1;un=fill==0;known=np.isfinite(fill);matched=np.isfinite(p)&np.isfinite(a)
    def mean(z):return float(z[np.isfinite(z)].mean()) if np.isfinite(z).any() else np.nan
    passive.append(dict(date=day.strftime('%Y-%m-%d'),picks=len(j),known=int(known.sum()),filled=int(f.sum()),unknown=int((~known).sum()),filled_priced=int((f&np.isfinite(p)).sum()),filled_conditional=mean(p[f]),active_filled_subset=mean(a[f]),active_unfilled_subset=mean(a[un]),unfilled_opportunity_cost=mean(a[un]),same_pick_active=mean(a),same_pick_passive=mean(p),matched_passive_minus_active=mean(p[matched]-a[matched]),active_5d_top=mean(active_labels['exec_5d_1405'][ii,j]),active_finite=int(np.isfinite(a).sum()),passive_finite=int(np.isfinite(p).sum())))
  rec=dict(card_id=cid,hypothesis_id=f'H-T2-{ix+1:02}',stage='stage0_probe',formula=FORMULAS[ix],direction='high long',trial_count=1,status='candidate' if all(gates.values()) else 'eliminated',causality=dict(prefix_cutoffs=CUTS,independent_poison=LABELS,negative_forward_return_rejected=True,tolerance=1e-12,passed=True),summary=s,gates=gates,main_excess_break_even_bps=be,net20bp=net,coverage={k:dict(picked=v[0],priced=v[1],fraction=v[1]/v[0] if v[0] else None) for k,v in coverage.items()},eligible_rows=int(eligible.sum()),finite_signal_rows=int(np.isfinite(b.signal).sum()),decision_dates=[x.strftime('%Y-%m-%d') for x in d.index],daily_excess=safe(rr),elapsed_seconds=time.monotonic()-t0)
  np.save(T/(cid+'.npy'),rr.astype(float),allow_pickle=False);rec['returns_sha256']=sha((T/(cid+'.npy')).read_bytes())
  if ix==4:
   pf=pd.DataFrame(passive);mt=pf.filled.sum();den=pf.picks.sum()
   rec['passive']=dict(proxy='optimistic 1m penetration, not queue priority',fill_rate=float(mt/den) if den else None,fill_rate_known=float(mt/pf.known.sum()) if pf.known.sum() else None,filled=int(mt),picks=int(den),unknown=int(pf.unknown.sum()),filled_priced=int(pf.filled_priced.sum()),conditional=fstat(pf.filled_conditional.to_numpy()),active_filled=fstat(pf.active_filled_subset.to_numpy()),active_unfilled=fstat(pf.active_unfilled_subset.to_numpy()),adverse_selection_active_filled_minus_unfilled=fstat((pf.active_filled_subset-pf.active_unfilled_subset).to_numpy()),opportunity_cost=fstat(pf.unfilled_opportunity_cost.to_numpy()),same_pick_difference=fstat((pf.same_pick_passive-pf.same_pick_active).to_numpy()),matched_difference=fstat(pf.matched_passive_minus_active.to_numpy()),daily=safe(pf.to_dict(orient='records')),paired_evaluator_excess_difference=fstat(rr-daily_results[3]))
  daily_results.append(rr)
  result['results'].append(rec);dump(T/'metrics.json',result)
  emit('trial_done',card_id=cid,status=rec['status'],gates=gates,elapsed_seconds=rec['elapsed_seconds'])
  del ev,b,signal;gc.collect()
 result['status']='complete';dump(T/'metrics.json',result)
 return result
def main():
 t=time.monotonic();probe=json.loads((T/'probe.json').read_text());c,cs=contract(probe);emit('contract_frozen',sha256=cs)
 days,paths,src=init_minutes();check(days==probe['calendar'],'source calendar changed')
 ref,audit=prepare_refs(days);dump(T/'quality.json',audit)
 groups={d:g.sort_values('order_book_id').reset_index(drop=True) for d,g in ref.groupby('date')}
 def one(d):
  cv,f,sch,q=get_day(d,paths,src); x,qa=reduce_minute(d,cv,f,groups[d]);return x,qa|q
 frames=[];receipts=[];start=time.monotonic()
 with ThreadPoolExecutor(max_workers=4) as pool:
  for i,(f,r) in enumerate(pool.map(one,days)):
   frames.append(f);receipts.append(r)
   if (i+1)%25==0:emit('minute_progress',days=i+1,elapsed_seconds=time.monotonic()-start)
 mins=pd.concat(frames,ignore_index=True);del frames;gc.collect()
 audit['minute_days']=receipts;audit['minute_wall_seconds']=time.monotonic()-start;audit['minute_total_rows']=sum(x['rows'] for x in receipts);audit['minute_total_bytes']=sum(x['bytes'] for x in receipts)
 result=evaluate_panel(ref,mins,days,c,cs,audit);result['wall_seconds']=time.monotonic()-t
 dump(T/'metrics.json',result);emit('all_done',wall_seconds=result['wall_seconds'],trials=len(result['results']))
if __name__=='__main__':
 try:main()
 except Exception as e:
  emit('failed',kind=type(e).__name__,detail=str(e) if isinstance(e,RuntimeError) else None,locations=[(Path(x.filename).name,x.lineno,x.name) for x in traceback.extract_tb(e.__traceback__)])
  raise SystemExit(2)

import pandas as pd, io
def load(path):
    rows=[];hdr=None
    for line in open(path,encoding='utf-8'):
        line=line.rstrip('\n')
        if line.startswith('dt\t'): hdr=line.split('\t'); continue
        if hdr and line[:4] in('2024','2025','2026'): rows.append(line.split('\t'))
    df=pd.DataFrame(rows,columns=hdr)
    for c in df.columns[2:]: df[c]=pd.to_numeric(df[c])
    return df
import pathlib
base=pathlib.Path(__file__).parent/'results'
s=load(base/'007-result.tsv'); z=load(base/'008-result.tsv')
s['board']=s.code.str[:3].map(lambda x:'STAR' if x=='688' else 'Main')
print('SSE stock-days',len(s))
g=s.groupby('board').sum(numeric_only=True)
g.loc['ALL']=s.sum(numeric_only=True)
g['pop_w']=g.a_born_w+g.ta_w+g.pt_w
g['pt_w_share']=g.pt_w/g.pop_w
g['pt_w_proven_rate']=g.pt_w_proven/g.pt_w
g['amb_single_w_share_pop']=g.pt_w_cleared_single/g.pop_w
g['amb_multi_w_share_pop']=g.pt_w_cleared_multi/g.pop_w
g['pt_all_proven_rate']=g.pt_all_proven/g.pt_all
g['ta_limit_proven_rate']=g.ta_limit_proven/g.ta_all
print(g[['pop_w','a_born_w','ta_w','pt_w','pt_w_share','pt_w_proven','pt_w_proven_rate','pt_w_cleared_single','amb_single_w_share_pop','pt_w_cleared_multi','amb_multi_w_share_pop']].to_string())
print(g[['pt_all','pt_all_proven','pt_all_proven_rate','pt_all_cleared','pt_all_star_buy_lt200','pt_all_star_buy_lt200_in_proven','pt_all_main_buy_oddlot','pt_all_main_buy_oddlot_in_proven','pt_with_cancel','neg_rem']].to_string())
print(g[['ta_all','ta_time_eq','ta_time_ne','ta_limit_proven','ta_limit_proven_rate','ta_at_last_exec','ta_conflict']].to_string())
# per stock-day range of ambiguous share in window
s['pop_w']=s.a_born_w+s.ta_w+s.pt_w
s['amb_w']=(s.pt_w_cleared_single+s.pt_w_cleared_multi)/s.pop_w
s['amb_single_w']=s.pt_w_cleared_single/s.pop_w
print('per stock-day ambiguous single-level share of window pop: min %.4f median %.4f max %.4f'%(s.amb_single_w.min(),s.amb_single_w.median(),s.amb_single_w.max()))
print(s.groupby('code').amb_single_w.mean().sort_values().to_string())
print('\nSZ stock-days',len(z))
t=z.sum(numeric_only=True)
print(t.to_string())
print('cleared filled share',t.cleared_filled/t.cleared_n,'cleared resid_next_cancel',t.cleared_resid_next_cancel/t.cleared_n)
print('exact single-level limit orders with limit beyond execution price', t.exact_single_limit_beyond_p/(t.exact_single_limit_beyond_p+t.exact_single_limit_at_p))
g=z.groupby('code')[['exact_single_limit_beyond_p','exact_single_limit_at_p']].sum()
print((g.exact_single_limit_beyond_p/g.sum(axis=1)).to_string())

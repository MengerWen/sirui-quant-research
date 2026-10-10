"""Compare completed channel roundtrips with the archived formal SZSE panel."""
from pathlib import Path
from collections import Counter
import hashlib
import importlib.util
import json
import sys
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(Path(__file__).parent))
from collect_inputs import sha,write
BASE=Path('/home/wenjie/hdd-store/outputs/sirui/sse-reconstructed-seq-20261010')
ORIGINAL=Path('/home/wenjie/hdd-store/outputs/sirui/sse-adapter-roundtrip-20261008')
E=ROOT/'reports/2026-10/2026-10-08-sse-adapter-roundtrip-evidence'
spec=importlib.util.spec_from_file_location('comparison',E/'compare_panels.py')
cmp=importlib.util.module_from_spec(spec);spec.loader.exec_module(cmp)

def main():
    out=BASE/'comparison';out.mkdir(exist_ok=True)
    old=cmp.load(ORIGINAL/'orig-2026-06-30','2026-06-30')
    original_path=ORIGINAL/'orig-2026-06-30/panel_win0930_0935/shards/date=2026-06-30.parquet'
    assert sha(original_path)=='ede059d87e4c6411fd76df2a6fa655d0547dce2cadd5531e1c25b3c1d180e4fc'
    classes=pd.read_csv(ROOT/'reports/2026-10/2026-10-07-old-factor-sse-visibility-evidence/results/reuse-classification.csv').set_index('column')
    model=classes[classes.model];assert len(model)==258
    table=pd.DataFrame(index=model.index)
    history=pd.read_csv(E/'results/roundtrip-model-columns-2026-06-30.csv').set_index('column')
    table['R1']=history.reindex(model.index)['rt']
    table['R9']=history.reindex(model.index)['rt_tv100ms_v2']
    runs={};nan_mismatches={}
    for mode in ['R10','R10-native']:
        root=BASE/mode;result=json.loads((root/'result.json').read_text());progress=json.loads((root/'progress.json').read_text())
        assert result['passed'] is True and progress['phase']=='complete'
        new=cmp.load(root,'2026-06-30');assert old.index.equals(new.index)
        columns=[c for c in old if c in new and pd.api.types.is_numeric_dtype(old[c]) and pd.api.types.is_numeric_dtype(new[c])]
        comparison=cmp.compare(old,new,columns)
        comparison.to_csv(out/f'{mode}-all-columns.csv',index=False)
        comparison=comparison.set_index('column').reindex(model.index)
        assert not comparison.stocks.isna().any()
        table[mode]=comparison.spearman
        records=[json.loads(x) for x in (root/'roundtrip.jsonl').read_text().splitlines() if x.strip()]
        nan_mismatches[mode]=comparison.loc[comparison.nan_mismatch.gt(0),['nan_mismatch']].reset_index().to_dict('records')
        runs[mode]=dict(stocks=len(new),numeric_columns=len(columns),runner_seconds=progress.get('wall_seconds'),
            roundtrip_statuses=dict(Counter(r['status'] for r in records)),failures=[r for r in records if r['status']!='ok'],
            no_input_codes=sorted(set(old.index.get_level_values('code'))-{r['code'] for r in records}),
            business_revision=result['business_revision'],nan_mismatches=nan_mismatches[mode])
    table['category']=model.category;table.to_csv(out/'model-columns.csv')
    b=table[table.category.str.startswith('B')];assert len(b)==9;b.to_csv(out/'b-columns.csv')
    summaries={}
    for name in ['R1','R9','R10','R10-native']:
        summaries[name]=dict(columns=258,ge099=int((table[name]>=.99).sum()),
            minimum=float(table[name].min()),median=float(table[name].median()),categories={})
        for category,g in table.groupby('category'):
            x=g[name];summaries[name]['categories'][category]=dict(columns=len(x),ge099=int((x>=.99).sum()),minimum=float(x.min()),median=float(x.median()))
    publication=json.loads((BASE/'publication-final/summary.json').read_text())
    write(out/'summary.json',dict(date='2026-06-30',stocks=len(old),runs=runs,comparisons=summaries,
        b_columns=b.reset_index().to_dict('records'),channels=publication['channels'],
        publication_failures=publication['failures'],retransmissions=publication['retransmissions'],actual_codes=len(publication['codes']),
        original_panel_sha256=sha(original_path),szse_budget=json.loads((BASE/'szse-budget.json').read_text()),
        model_comparison_sha256=sha(out/'model-columns.csv'),kappa_enabled=False,
        scientific_sha256=sha(Path(__file__))))
    print(json.dumps(dict(comparisons=summaries,b_columns=b.reset_index().to_dict('records'),runs=runs)),flush=True)

if __name__=='__main__':main()

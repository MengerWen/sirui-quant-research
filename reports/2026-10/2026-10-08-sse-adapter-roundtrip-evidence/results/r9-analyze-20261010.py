from pathlib import Path
import json,hashlib,importlib.util
from collections import Counter
import numpy as np
import pandas as pd
ROOT=Path('/home/wenjie/src/sirui-quant-research')
BASE=Path('/home/wenjie/hdd-store/outputs/sirui/sse-adapter-roundtrip-20261008')
OUT=BASE/'rt-tv100ms-sealed-v2-2026-06-30'
E=ROOT/'reports/2026-10/2026-10-08-sse-adapter-roundtrip-evidence'
spec=importlib.util.spec_from_file_location('cmp',E/'compare_panels.py');cmp=importlib.util.module_from_spec(spec);spec.loader.exec_module(cmp)
progress=json.loads((OUT/'progress.json').read_text());result=json.loads((OUT/'result.json').read_text())
assert progress['phase']=='complete' and result['passed'] is True
old=cmp.load(BASE/'orig-2026-06-30','2026-06-30');new=cmp.load(OUT,'2026-06-30');assert old.index.equals(new.index)
columns=[c for c in old if c in new and pd.api.types.is_numeric_dtype(old[c]) and pd.api.types.is_numeric_dtype(new[c])]
comparison=cmp.compare(old,new,columns).assign(date='2026-06-30',comparison='original_vs_masked')
comparison.to_csv(OUT/'compare-rt-tv100ms-v2-2026-06-30.csv',index=False)
classes=pd.read_csv(ROOT/'reports/2026-10/2026-10-07-old-factor-sse-visibility-evidence/results/reuse-classification.csv').set_index('column')
model=classes[classes.model];assert len(model)==258
runs={}
model_table=pd.DataFrame(index=model.index)
for name,file in [('R7',E/'results/compare-rt-tv-fix10-2026-06-30.csv'),('R8',E/'results/compare-rt-tv100ms-fix1s-2026-06-30.csv'),('R9',OUT/'compare-rt-tv100ms-v2-2026-06-30.csv')]:
 t=pd.read_csv(file);t=t[t.comparison=='original_vs_masked'].set_index('column').reindex(model.index)
 assert len(t)==258 and not t.stocks.isna().any()
 model_table[name]=t.spearman
 d={'columns':len(t),'ge099':int((t.spearman>=.99).sum()),'nan_mismatch':int(t.nan_mismatch.sum()),'categories':{}}
 for category,g in model.groupby('category'):
  x=t.reindex(g.index);d['categories'][category]={'columns':len(x),'ge099':int((x.spearman>=.99).sum()),'minimum':float(x.spearman.min()),'median':float(x.spearman.median()),'nan_mismatch':int(x.nan_mismatch.sum())}
 runs[name]=d
model_table['category']=model.category;model_table.to_csv(OUT/'r7-r8-r9-model-columns.csv')
b=model_table[model_table.category.str.startswith('B')];assert len(b)==9;b.to_csv(OUT/'r7-r8-r9-b-columns.csv')
records=[json.loads(line) for line in (OUT/'roundtrip.jsonl').read_text().splitlines() if line.strip()]
assert len({(r['date'],r['code']) for r in records})==len(records)
ok=[r for r in records if r['status']=='ok'];bad=[r for r in records if r['status']!='ok']
assert all(r['adapter_mapping']=='v2' and r['adapter_node_count']==301 and r['adapter_unit']=='sequence' for r in ok)
old_shard=BASE/'orig-2026-06-30/panel_win0930_0935/shards/date=2026-06-30.parquet'
original_sha=hashlib.sha256(old_shard.read_bytes()).hexdigest();assert original_sha=='ede059d87e4c6411fd76df2a6fa655d0547dce2cadd5531e1c25b3c1d180e4fc'
r0_path=BASE/'run-logs/compare-orig-vs-production-2026-06-30.csv';r0=pd.read_csv(r0_path)
assert len(r0)==2220 and (r0.equal_share==1).all()
summary={'date':'2026-06-30','stocks':len(old),'numeric_columns':len(columns),'runs':runs,'roundtrip':{'rows':len(records),'statuses':dict(Counter(r['status'] for r in records)),'failures':bad,'missing_log_codes':sorted(set(old.index.get_level_values('code'))-{r['code'] for r in records}),'mapping':'v2','nodes':301,'unit':'sequence'},'baseline':{'path':str(old_shard),'sha256':original_sha,'production_equality_columns':len(r0),'comparison_path':str(r0_path),'comparison_sha256':hashlib.sha256(r0_path.read_bytes()).hexdigest()},'runner_wall_seconds':progress.get('wall_seconds'),'business_revision':result['business_revision']}
(OUT/'r9-completion.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
print(json.dumps(summary,ensure_ascii=False))
print(b.to_string())

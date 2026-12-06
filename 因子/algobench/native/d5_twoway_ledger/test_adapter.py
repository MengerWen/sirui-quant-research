"""Small generated-Parquet tests of the D5b input adapter (existing Arrow env)."""
import json
from pathlib import Path
import runpy
import sys
import tempfile

import pandas as pd

work,out=map(Path,sys.argv[1:3])
mod=runpy.run_path(str(Path(__file__).parent/"prepare_scores.py"))
convert,sha=mod["convert"],mod["sha"]
calendar=(work/"calendar.txt").read_text().split()
sz=(work/"codes.txt").read_text().split();sh=(work/"joint-codes.txt").read_text().split()[len(sz):]
with tempfile.TemporaryDirectory(prefix="synthetic-score-contract-",dir=work) as tmp:
    root=Path(tmp);manifest=root/"manifest.json";dest=root/"native.scores"
    files=[]
    for market,codes in (("XSHE",sz),("XSHG",sh)):
        for channel in ("morning","close"):
            path=root/f"{market}-{channel}.parquet"
            pd.DataFrame(dict(date=calendar,code=codes[0],score=.125)).to_parquet(path,index=False)
            files.append(dict(path=str(path.resolve()),sha256=sha(path),market=market,channel=channel,
                              code_namespace="N3_W1_W5_projection_token" if market=="XSHG" else "SZSE_real_six_digit"))
    manifest.write_text(json.dumps({"files":files}),encoding="utf-8")
    convert(work,manifest,dest)
    rows=dest.read_text().splitlines();assert len(rows)==len(calendar)*4 and len(set(rows))==len(rows)
    receipt={"synthetic_two_market_two_channel_rows":len(rows),"valid_contract":True}
    def reject(rs, marker, name):
        manifest.write_text(json.dumps({"files":rs}),encoding="utf-8")
        try:convert(work,manifest,dest)
        except ValueError as e:
            assert marker in str(e);receipt[name]=True
        else:raise AssertionError(name)
    reject([{**files[-1],"code_namespace":"SSE_real_code"}],"projection-token mapping","reject_unverified_sse_namespace")
    path=root/"fake-post-cutoff.parquet"
    pd.DataFrame(dict(date=["2099-01-01"],code=[sz[0]],score=[.1])).to_parquet(path,index=False)
    reject([{**files[0],"path":str(path.resolve()),"sha256":sha(path)}],"Dev input fence","reject_synthetic_post_cutoff_arrow")
    path=root/"fake-duplicate.parquet"
    pd.DataFrame(dict(date=calendar+[calendar[0]],code=sz[0],score=.1)).to_parquet(path,index=False)
    reject([{**files[0],"path":str(path.resolve()),"sha256":sha(path)}],"score key/value","reject_duplicate_score")
(out/"adapter-unit-tests.json").write_text(json.dumps(receipt,indent=2)+"\n",encoding="utf-8")
print(json.dumps(receipt,indent=2))

"""从完整单股 pstats 保存按累计与自身用时排列的函数剖析。"""
import hashlib
import json
from pathlib import Path
import pstats
import sys


root = Path(sys.argv[1])
source = root / "stock_profile.pstats"
stats = pstats.Stats(str(source))
functions = [dict(file=file,line=line,name=name,primitive=cc,calls=nc,self_seconds=tt,cumulative_seconds=ct)
    for (file,line,name),(cc,nc,tt,ct,callers) in stats.stats.items()]
result = dict(scope="complete profiled stock; cumulative function times overlap; diagnostic only",
    source=dict(path=str(source),bytes=source.stat().st_size,sha256=hashlib.sha256(source.read_bytes()).hexdigest()),
    total_seconds=stats.total_tt,total_calls=stats.total_calls,
    functions=sorted(functions,key=lambda row:-row["cumulative_seconds"]),
    self_time_functions=sorted(functions,key=lambda row:-row["self_seconds"])[:60])
(root / "profile_summary.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
print(json.dumps(dict(total_seconds=stats.total_tt,self_time_functions=result["self_time_functions"][:25]),ensure_ascii=False))

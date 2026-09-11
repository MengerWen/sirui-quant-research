"""Summarize completed company stock profiles without copying calculation results."""
import json
from pathlib import Path
import pstats
import sys

root = Path(sys.argv[1])
result = json.loads((root / 'result.json').read_text())
assert result['passed']
stats = pstats.Stats(str(root / 'stock_profile.pstats'))
rows = []
for (filename, line, function), (primitive_calls, calls, own, cumulative, callers) in stats.stats.items():
    rows.append(dict(file=filename, line=line, function=function, calls=calls,
        primitive_calls=primitive_calls, self_seconds=own, cumulative_seconds=cumulative))
record = dict(scope='Function profile; not the full-day performance gate',
    revision=result.get('business_revision'), total_profile_seconds=stats.total_tt,
    cumulative=sorted(rows, key=lambda row: row['cumulative_seconds'], reverse=True)[:50],
    self_time=sorted(rows, key=lambda row: row['self_seconds'], reverse=True)[:50])
(root / 'profile_summary.json').write_text(json.dumps(record, indent=2))
print(json.dumps({**record, 'cumulative':record['cumulative'][:25], 'self_time':record['self_time'][:25]}))

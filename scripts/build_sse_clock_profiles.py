"""Estimate separate SSE channel clocks using bounded pre-09:35 research pages."""
import argparse
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'因子/algobench/src'))
from algobench.sse_clock import DEFAULT_BUCKET_SECONDS, fetch_clock_profiles, save_clock_profiles


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', required=True)
    parser.add_argument('--reference-code', action='append', required=True)
    parser.add_argument('--sse-code', action='append', required=True)
    parser.add_argument('--bucket-seconds', type=float, default=DEFAULT_BUCKET_SECONDS)
    parser.add_argument('--mapping',choices=('v2','v3'),default='v2')
    parser.add_argument('--gap-seconds',type=float,default=.3)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    now = datetime.now(timezone(timedelta(hours=8)))
    if '08:50' <= now.strftime('%H:%M') < '09:35':
        raise ValueError('clock collection must start after the 08:50–09:35 quiet window')
    stop = now.replace(hour=8, minute=50, second=0, microsecond=0)
    # A single-code split may need three 120-second reads per requested stock.
    worst_phase_seconds = 360*(len(args.reference_code)+len(args.sse_code))+60
    if now < stop and (stop-now).total_seconds() <= worst_phase_seconds:
        raise ValueError('clock collection could cross 08:50; start after 09:35')
    telemetry = []
    profiles, evidence = fetch_clock_profiles(args.date, reference_codes=args.reference_code,
        sse_codes=args.sse_code, bucket_seconds=args.bucket_seconds,mapping=args.mapping,gap_seconds=args.gap_seconds,
        telemetry_sink=lambda row:telemetry.append(asdict(row)))
    evidence['query_telemetry'] = telemetry
    args.output.parent.mkdir(parents=True, exist_ok=True)
    save_clock_profiles(args.output, profiles, evidence)
    print(json.dumps(dict(channels=list(profiles), output=str(args.output))))


if __name__ == '__main__':
    main()

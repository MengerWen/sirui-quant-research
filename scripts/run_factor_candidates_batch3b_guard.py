"""Apply the measured server-clock interval to this task's standard guard."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date,datetime,timedelta
import math
from unittest.mock import patch

import check_factor_candidates_batch3b
import sirui_trading_window as window


@contextmanager
def adjusted_quiet_window(server_clock_lead_seconds):
    lead=server_clock_lead_seconds
    if not math.isfinite(lead) or not 0<=lead<=300:
        raise ValueError('fresh nonnegative clock-lead upper bound required')
    start,end=window.QUIET_WINDOW
    shifted=(datetime.combine(date(2000,1,1),end)+timedelta(seconds=math.ceil(lead))).time()
    # The two protected clock intervals overlap; their union starts at the raw start.
    with patch.object(window,'QUIET_WINDOW',(start,shifted)):
        yield


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__,add_help=False)
    parser.add_argument('--server-clock-lead-seconds',type=float,required=True)
    args,remaining=parser.parse_known_args(argv)
    with adjusted_quiet_window(args.server_clock_lead_seconds):
        import run_guarded
        return run_guarded.main(remaining)


if __name__=='__main__':raise SystemExit(main())

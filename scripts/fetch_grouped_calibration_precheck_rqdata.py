"""Fetch frozen precheck inputs, with credentials transported only over SSH stdin."""
from __future__ import annotations
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import sys
import time

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.grouped_calibration_precheck import previous_dates, sha256

STYLES = ["liquidity", "leverage", "earnings_variability", "earnings_quality", "profitability",
          "investment_quality", "book_to_price", "earnings_yield", "longterm_reversal", "growth",
          "momentum", "mid_cap", "size", "beta", "residual_volatility", "dividend_yield",
          "industry_momentum", "sentiment", "seasonality", "shortterm_reversal"]
APIS = ["get_factor_exposure", "get_descriptor_exposure", "get_specific_risk", "get_stock_beta"]


def normalize_response(raw, api, requested_date):
    if raw is None or raw.empty:
        return pd.DataFrame(columns=["rq_date", "code"])
    if api in APIS[:2]:
        f = raw.reset_index().rename(columns={"date": "rq_date", "order_book_id": "code"})
        if not {"rq_date", "code"}.issubset(f.columns):
            raise ValueError("unexpected Ricequant exposure schema")
    else:
        f = raw.rename_axis(index="rq_date", columns="code").stack(future_stack=True).rename(
            "specific_risk" if api == "get_specific_risk" else "raw_beta").reset_index()
    f["rq_date"] = pd.to_datetime(f.rq_date).dt.strftime("%Y-%m-%d")
    if set(f.rq_date) != {requested_date}:
        raise ValueError("Ricequant returned a date different from requested t-1")
    f["code"] = f.code.str.split(".").str[0].str.zfill(6)
    if f.duplicated(["rq_date", "code"]).any():
        raise ValueError("duplicate Ricequant keys")
    return f


def fetch(run_root, days, calendar):
    import rqdatac as rq
    start = time.perf_counter()
    out = run_root / "inputs/rq"
    out.mkdir(parents=True, exist_ok=True)
    # Library diagnostics may contain connection details; only sanitized receipts are persisted.
    init_start = time.perf_counter()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        rq.init()
    initialization_seconds = time.perf_counter() - init_start
    mapping = previous_dates(days, calendar)
    receipts = []
    for day in days:
        day_start = time.perf_counter()
        codes = pd.read_parquet(run_root / "l2/stock_day_medians" / f"date={day}.parquet", columns=["code"]).code.astype(str).str.zfill(6).tolist()
        prior = mapping[day]
        date_root = out / f"date={prior}"
        date_root.mkdir(exist_ok=True)
        merged = pd.DataFrame({"rq_date": prior, "code": codes})
        day_receipts = []
        for api in APIS:
            before = time.perf_counter()
            kwargs = dict(order_book_ids=[code + ".XSHE" for code in codes], start_date=prior, end_date=prior,
                          model="v2trd", industry_mapping="sws_2021")
            if api != "get_specific_risk":
                kwargs["market"] = "cn"
            if api == "get_specific_risk":
                kwargs["horizon"] = "daily"
            if api == "get_stock_beta":
                kwargs["benchmark"] = "000300.XSHG"
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                raw = getattr(rq, api)(**kwargs)
            normalized = normalize_response(raw, api, prior)
            path = date_root / f"{api}.parquet"
            if raw is not None:
                raw.to_parquet(path)
            else:
                pd.DataFrame().to_parquet(path)
            values = [c for c in normalized.columns if c not in ["code", "rq_date"]]
            available = normalized.loc[normalized[values].notna().all(axis=1), "code"].tolist() if values else []
            day_receipts.append({"api": api, "request_date": prior, "returned_dates": sorted(normalized.rq_date.unique()),
                                 "date_verified": True, "requested_stocks": len(codes), "returned_stocks": len(normalized),
                                 "complete_stocks": len(available), "coverage": len(available) / len(codes),
                                 "missing_codes": sorted(set(codes) - set(available)), "columns": values,
                                 "seconds": time.perf_counter() - before, "path": str(path), "sha256": sha256(path)})
            if api == "get_factor_exposure":
                missing = set(STYLES) - set(values)
                if missing:
                    raise ValueError(f"missing frozen v2trd styles: {sorted(missing)}")
                industries = [c for c in values if c not in STYLES + ["comovement"]]
                one_hot = normalized[industries].eq(1)
                normalized["rq_industry"] = one_hot.idxmax(axis=1).where(one_hot.sum(axis=1) == 1)
            normalized = normalized.rename(columns={c: "rq_" + c for c in values if api in APIS[:2]})
            merged = merged.merge(normalized, on=["rq_date", "code"], how="left", validate="one_to_one")
        merged.to_parquet(date_root / "normalized.parquet", index=False)
        receipts.append({"date": day, "t1": prior, "queries": day_receipts,
                         "normalized_sha256": sha256(date_root / "normalized.parquet"),
                         "seconds": time.perf_counter() - day_start})
        (out / "rq_fetch_manifest.json").write_text(json.dumps({"status": "running", "dates": receipts}, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"date": day, "completed": len(receipts), "total": len(days)}), flush=True)
    manifest = {"status": "complete", "date_count": len(days), "model": "v2trd", "industry_mapping": "sws_2021",
                "market": "cn", "styles": STYLES, "dates": receipts, "seconds": time.perf_counter() - start,
                "initialization_seconds": initialization_seconds,
                "credential_transport": "SSH stdin to foreground process memory; no persisted credentials",
                "python_bytecode_cache": os.environ.get("PYTHONPYCACHEPREFIX")}
    (out / "rq_fetch_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-root", type=Path, required=True)
    p.add_argument("--calendar", type=Path, required=True)
    p.add_argument("--days", nargs="+", required=True)
    p.add_argument("--ssh", action="store_true")
    p.add_argument("--pycache-prefix", type=Path)
    args = p.parse_args()
    if args.ssh:
        conf = os.environ.get("RQDATAC_CONF")
        if not conf:
            raise SystemExit("RQDATAC_CONF is unavailable")
        remote = "import json,os,sys,runpy; p=json.load(sys.stdin); os.environ['RQDATAC_CONF']=p.pop('conf'); sys.argv=p['argv']; runpy.run_path(sys.argv[0],run_name='__main__')"
        argv = ["/home/wangly/src/sirui-quant-research/scripts/" + Path(__file__).name,
                "--run-root", args.run_root.as_posix(), "--calendar", args.calendar.as_posix(), "--days", *args.days]
        prefix = ""
        if args.pycache_prefix:
            cache = args.pycache_prefix.as_posix()
            if not cache.startswith("/tmp/wangly-") or ".." in Path(cache).parts:
                raise SystemExit("bytecode cache must be a task-owned /tmp/wangly-* path")
            prefix = "PYTHONPYCACHEPREFIX=" + shlex.quote(cache) + " "
        transport_start = time.perf_counter()
        result = subprocess.run(["ssh", "-o", "BatchMode=yes", "sirui-server-wangly",
                                 "runtime=$(/usr/bin/python3.14 -I -S /home/wangly/src/sirui-quant-research/scripts/prepare_server_environment.py --ensure) && "
                                 + prefix + '"$runtime/bin/python" -c ' + shlex.quote(remote)],
                                input=json.dumps({"conf": conf, "argv": argv}), text=True,
                                encoding="utf-8", capture_output=True)
        # Raw stdout/stderr stay in memory even on a vendor authentication failure.
        receipt = {"ssh_exit_code": result.returncode, "run_root": str(args.run_root),
                   "ssh_wall_seconds": time.perf_counter() - transport_start}
        if result.returncode:
            for line in result.stdout.splitlines():
                try:
                    failure = json.loads(line)
                except ValueError:
                    continue
                if isinstance(failure, dict) and str(failure.get("exception_type", "")).isidentifier():
                    receipt["exception_type"] = failure["exception_type"]
        print(json.dumps(receipt))
        return result.returncode
    try:
        fetch(args.run_root, args.days, pd.read_parquet(args.calendar).date.astype(str).tolist())
    except Exception as exc:
        print(json.dumps({"status": "failed", "exception_type": type(exc).__name__}), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

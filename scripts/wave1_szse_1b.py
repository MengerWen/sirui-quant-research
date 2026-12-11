"""Guarded 601-day 344/G2 target and architecture comparison."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
import pandas as pd
import pyarrow as pa

from wave1_szse_1b_core import HORIZONS, require, target_for_fold, residual_labels, evaluate_day, summarize_daily
from wave1_szse_1b_data import SignedReader, FROZEN, SOURCES, atomic_json, file_sha, prepare, load_prepared, digest
from wave1_szse_1b_engine import (
    Fit, SEEDS, array_sha, json_sha, column_set, members_for, rounds_for, selected_members,
    member_key, run_fits, prediction_mean,
)

WORK = Path("/tmp/wangly-wave1-szse-1b")
BASE_OLD = "Anchor-344"
BASE_NEW = "Anchor-344-NewTarget"
MAIN_ARMS = (BASE_OLD, "Arm-00", "Arm-10", "Arm-01r", "Arm-11r", "Arm-01s", "Arm-11s",
             "Sell-D1-OldTarget", "Sell-D1-NewTarget")
BALANCED_ARMS = ("Arm-01", "Arm-11", "Sell-D1-NewTarget-Balanced")
OLD_REVISION = "7a2d1620342507a7fe00541e71044e3c82e9f2c8"
DIRECT = (
    ("Arm-00", "old", "joint"),
    ("Arm-10", "new", "joint"),
    ("Sell-D1-OldTarget", "sell-old", "joint"),
    ("Sell-D1-NewTarget", "sell-new", "joint"),
    ("Arm-01", "old", "balanced"),
    ("Arm-11", "new", "balanced"),
    ("Sell-D1-NewTarget-Balanced", "sell-new", "balanced"),
)
DEPENDENT = {
    "old": ("Arm-01r", "Arm-01s"),
    "new": ("Arm-11r", "Arm-11s"),
}


def month_folds(dates, min_month):
    months = sorted({d[:7] for d in dates if d[:7] >= min_month})
    return [(month, dates.index(next(d for d in dates if d.startswith(month))),
             max(i for i, d in enumerate(dates) if d.startswith(month)) + 1) for month in months]


def scope_assert():
    require(os.environ.get("HOME") == "/home/wangly", "Wrong execution account")
    scope = Path("/sys/fs/cgroup") / Path(Path("/proc/self/cgroup").read_text().splitlines()[0].split(":")[-1]).relative_to("/")
    quota, period = map(int, (scope / "cpu.max").read_text().split())
    require(quota == 16 * period and int((scope / "memory.max").read_text()) == 100 * 1024 ** 3 and
            int((scope / "memory.swap.max").read_text()) == 0 and "guard-wave1-szse-1b" in str(scope),
            "Task requires exact project guard resource contract")
    return scope


def scope_usage(scope):
    fields = dict(line.split() for line in (scope / "cpu.stat").read_text().splitlines())
    return dict(cpu_seconds=int(fields["usage_usec"]) / 1e6,
                memory_current=int((scope / "memory.current").read_text()),
                memory_peak=int((scope / "memory.peak").read_text()),
                swap_current=int((scope / "memory.swap.current").read_text()),
                events={k: int(v) for k, v in (line.split() for line in (scope / "memory.events").read_text().splitlines())})


def admission(scope):
    require(scope_usage(scope)["memory_current"] < 80 * 1024 ** 3, "80-GiB admission failed")


def make_targets(slots, pool, sigma, first, horizon):
    buy, sell = slots[horizon, "buy"], slots[horizon, "sell"]
    return {
        "old": target_for_fold(buy.gross, buy.maturity, pool, sigma, first, False),
        "new": target_for_fold(buy.gross, buy.maturity, pool, sigma, first, True),
        "sell-old": target_for_fold(sell.actual, sell.maturity, pool, sigma, first, False),
        "sell-new": target_for_fold(sell.actual, sell.maturity, pool, sigma, first, True),
    }


def stacking_inputs(X, target, base_oof, provenance, sigma, cost, cutoff, last):
    """Full base OOF + G2 + two strictly lagged state variables.

    Every training base score is sourced from a prior monthly prediction,
    while current test scores are from the current strictly mature fit.
    """
    require(X.shape[:2] == target.shape == base_oof.shape == sigma.shape == cost.shape,
            "Stacking key grid mismatch")
    residual = residual_labels(target, (base_oof, provenance), cutoff)
    labels = np.where(np.isfinite(residual), target, np.nan)
    features = np.full((*target.shape, 37), np.nan, dtype=np.float32)
    features[:last, :, 0] = base_oof[:last]
    features[:last, :, 1:35] = X[:last, :, 344:378]
    features[:last, :, 35] = sigma[:last]
    features[:last, :, 36] = cost[:last]
    return features, labels


def base_name(target):
    return BASE_OLD if target == "old" else BASE_NEW


def make_base_fits(X, targets, members, arms, seed_count, month, directory, prepared_id):
    """Complete base OOF is a fixed dependency of residual and stacking arms.

    A stage-one arm exposes five first-seed members, but dependent fits
    always consume the same complete 25-member base. Otherwise adding seeds
    would change their training features / labels and invalidate signed
    first-seed predictions. Internal base dependencies are cached as well.
    """
    fits = []
    for h in HORIZONS:
        for target, (residual, stack) in DEPENDENT.items():
            depends = residual in arms or stack in arms
            is_anchor = month >= "2024-07" and target == "old" and BASE_OLD in arms
            if not (depends or is_anchor):
                continue
            full = month >= "2024-07" or stack in arms
            if not full:
                # A complete-base warmup from a previous stage also serves
                # the half-capacity consumer, so never recompute its prefix.
                full = any((directory / (member_key(h, base_name(target), m) + ".json")).is_file()
                           for m in members[h])
            member_count = 5 if depends else seed_count
            arm = base_name(target) if full else "WarmHalf-" + base_name(target)
            fits.append(Fit(h, arm, X, targets[h][target], prepared_id, "base",
                            "full" if full else "basehalf",
                            selected_members(members[h], member_count), half=full))
    return fits


def output_selection(values, fit, seed_count):
    return [v for (_, member), v in zip(fit.members, values, strict=True)
            if member["seed"] in SEEDS[:seed_count]]


def read_runtime(work):
    import lightgbm as lgb
    started = time.perf_counter()
    prep = work / "prepared" / "manifest.json"
    require(prep.is_file(), "Existing signed prepared panel required")
    freeze = SignedReader().json(FROZEN)
    members = {h: members_for(freeze, h) for h in HORIZONS}
    manifest, X, pool, sigma, slots, costs = load_prepared(work)
    require(manifest["sources"] == SOURCES, "Prepared source identity differs")
    dates = manifest["dates"]
    folds = month_folds(dates, "2024-07")
    require(len(folds) == 24 and folds[0][1] == 117 and len(dates) - folds[0][1] == 484 and
            sum(d <= "2025-09-30" for d in dates[117:]) == 308, "Wrong OOF calendar")
    library = file_sha(Path(lgb.basic._LIB._name))
    prepared_id = file_sha(prep)
    identity = json_sha(dict(prepared=prepared_id, frozen=SOURCES[FROZEN],
                             lightgbm=lgb.__version__, library=library))
    return dict(manifest=manifest, X=X, pool=pool, sigma=sigma, slots=slots, costs=costs, dates=dates,
                members=members, folds=folds, prepared_id=prepared_id, identity=identity,
                runtime=dict(python=sys.executable, lightgbm=lgb.__version__, library_sha256=library,
                             prepared_sha256=prepared_id, frozen_sha256=SOURCES[FROZEN],
                             load_seconds=time.perf_counter()-started))


def run(work, args, scope, inputs):
    started = time.perf_counter()
    X, pool, sigma, slots, costs, dates, members = (
        inputs[k] for k in ("X", "pool", "sigma", "slots", "costs", "dates", "members"))
    identity, prepared_id = inputs["identity"], inputs["prepared_id"]
    cache = work / args.cache_name
    cache.mkdir(exist_ok=True)
    arms = tuple(args.arms or MAIN_ARMS)
    require(len(arms) == len(set(arms)) and set(arms) <= set(MAIN_ARMS + BALANCED_ARMS), "Unknown/duplicate arm")
    # Economic evaluation has named paired comparator contracts. The bench
    # mode never enters evaluation, so an arbitrary engineering subset is OK.
    if args.mode != "bench":
        require({BASE_OLD, "Arm-00"} <= set(arms), "Evaluation requires both paired buy/sell comparators")
    chosen = (["2024-07"] if args.mode == "bench" else
              [m for m, _, _ in inputs["folds"][:2 if args.mode == "smoke" else 24]])
    inner_folds = [(m, a, b) for m, a, b in month_folds(dates, "2024-04") if m <= chosen[-1]]
    if args.mode == "bench":
        require(chosen == ["2024-07"] and all(m <= "2024-07" for m, _, _ in inner_folds),
                "Engineering bench is restricted to July plus prior initialization")
    half_oof = {(h, t): np.full(pool.shape, np.nan) for h in HORIZONS for t in DEPENDENT}
    full_oof = {k: np.full(pool.shape, np.nan) for k in half_oof}
    provenance = {k: np.full(len(dates), -1, dtype=int) for k in half_oof}
    receipts, daily_frames = [], []
    for month, first, last in inner_folds:
        warmup = month not in chosen
        if warmup and month >= "2024-07":
            continue
        before = scope_usage(scope)
        begin = time.perf_counter()
        admission(scope)
        directory = cache / month
        directory.mkdir(exist_ok=True)
        targets = {h: make_targets(slots, pool, sigma, first, h) for h in HORIZONS}
        base_fits = make_base_fits(X, targets, members, arms, args.seed_count, month, directory, prepared_id)
        independent = list(base_fits)
        if not warmup:
            for h in HORIZONS:
                for arm, target, arch in DIRECT:
                    if arm in arms:
                        independent.append(Fit(h, arm, X, targets[h][target], prepared_id, arch,
                                               "full", selected_members(members[h], args.seed_count)))
        preds = {h: {} for h in HORIZONS}
        phases = []
        if independent:
            results, test, rec = run_fits(independent, pool, first, last, directory, identity,
                                         backend=args.backend, admit=lambda: admission(scope), hot_root=cache)
            phases.append(rec)
            for fit in independent:
                values = results[fit.horizon, fit.arm]
                if any(fit is base for base in base_fits):
                    target = "old" if fit.arm.endswith(BASE_OLD) else "new"
                    key = (fit.horizon, target)
                    # A standalone anchor with one seed is not a dependent
                    # base and its partial ensemble never feeds second stage.
                    depends = any(a in arms for a in DEPENDENT[target])
                    if depends:
                        require(len(values) == 25, "Incomplete fixed base dependency")
                        half_oof[key][first:last] = prediction_mean(
                            values, test, first, last, pool.shape[1], 1 if fit.half else 0)
                        if fit.half:
                            full_oof[key][first:last] = prediction_mean(values, test, first, last, pool.shape[1])
                        provenance[key][first:last] = first
                    if not warmup and fit.arm == BASE_OLD and BASE_OLD in arms:
                        preds[fit.horizon][BASE_OLD] = prediction_mean(
                            output_selection(values, fit, args.seed_count), test, first, last, pool.shape[1])
                elif not warmup:
                    preds[fit.horizon][fit.arm] = prediction_mean(values, test, first, last, pool.shape[1])
        dependent = []
        if not warmup:
            for h in HORIZONS:
                for target, (residual, stack) in DEPENDENT.items():
                    y = targets[h][target]
                    key = (h, target)
                    if residual in arms:
                        ry = residual_labels(y, (half_oof[key], provenance[key]), first)
                        dependent.append(Fit(h, residual, X, ry, prepared_id, "g2",
                                             "residualhalf", selected_members(members[h], args.seed_count)))
                    if stack in arms:
                        matrix, sy = stacking_inputs(X, y, full_oof[key], provenance[key], sigma,
                                                     costs[h, "buy"], first, last)
                        feature_id = json_sha(dict(prepared=prepared_id, horizon=h, target=target,
                                                   full_oof=array_sha(full_oof[key][:last]), stack_version=1))
                        dependent.append(Fit(h, stack, matrix, sy, feature_id, "stack",
                                             "full", selected_members(members[h], args.seed_count)))
            if dependent:
                results, test, rec = run_fits(dependent, pool, first, last, directory, identity,
                                             backend=args.backend, admit=lambda: admission(scope), hot_root=cache)
                phases.append(rec)
                for fit in dependent:
                    p = prediction_mean(results[fit.horizon, fit.arm], test, first, last, pool.shape[1])
                    if fit.arch == "g2":
                        target = "old" if fit.arm == "Arm-01r" else "new"
                        p = half_oof[fit.horizon, target][first:last] + p
                    preds[fit.horizon][fit.arm] = p
        # Bench mode deliberately has no economic result read, evaluation,
        # ranking or export path. Member predictions remain on this account.
        if args.mode != "bench" and not warmup:
            rows = []
            for h in HORIZONS:
                buy = {a: p for a, p in preds[h].items() if not a.startswith("Sell-")}
                sell = {a: p for a, p in preds[h].items() if a.startswith("Sell-")}
                sell.update({"Sell-OldSym": -buy["Arm-00"], "Sell-AnchorSym": -buy[BASE_OLD]})
                for side, models in (("buy", buy), ("sell", sell)):
                    for label, p in models.items():
                        rankings = {"direct": p}
                        if label in ("Arm-10", "Arm-11", "Arm-11r", "Arm-11s"):
                            rankings["expected_net"] = p * sigma[first:last] - costs[h, side][first:last]
                        for rank, score in rankings.items():
                            for t in range(first, last):
                                for row in evaluate_day(score[t-first], slots[h, side], t, pool[t]):
                                    rows.append(dict(date=dates[t], horizon=h, side=side, arm=label, ranking=rank, **row))
            daily_frames.append(pd.DataFrame(rows))
        after = scope_usage(scope)
        elapsed = time.perf_counter() - begin
        receipt = dict(month=month, warmup=warmup, seed_count=args.seed_count, arms=list(arms),
                       elapsed_seconds=elapsed, effective_cores=(after["cpu_seconds"]-before["cpu_seconds"])/elapsed,
                       scope_before=before, scope_after=after, phases=phases)
        receipts.append(receipt)
        atomic_json(cache / f"{args.run_tag}-{month}.json", receipt)
        print(f"{month} {'warmup' if warmup else 'fold'}: {elapsed:.2f}s, "
              f"new={sum(p['new_members'] for p in phases)}, cached={sum(p['cache_hits'] for p in phases)}, "
              f"effective cores={receipt['effective_cores']:.2f}", flush=True)
    summary = dict(schema="wave1-szse-1b-engine-v2", mode=args.mode, run_tag=args.run_tag,
                   identity=identity, git_sha=args.revision, arms=list(arms), seed_count=args.seed_count,
                   backend=args.backend, runtime=inputs["runtime"], folds=chosen, receipts=receipts,
                   elapsed_seconds=time.perf_counter()-started, scope=scope_usage(scope))
    if args.mode != "bench":
        daily = pd.concat(daily_frames, ignore_index=True)
        expected = sorted(d for m, a, b in inputs["folds"] if m in chosen for d in dates[a:b])
        require(sorted(daily.date.unique()) == expected, "Fold export coverage differs")
        export = cache / args.run_tag
        export.mkdir(exist_ok=False)
        result = summarize_daily(daily)
        result.to_csv(export / "carrot.csv", index=False)
        result.to_json(export / "carrot.json", orient="records", indent=2)
        daily.to_csv(export / "daily-aggregate.csv", index=False)
        summary["exports"] = {p.name: file_sha(p) for p in export.iterdir() if p.is_file()}
        atomic_json(export / "metrics.json", summary)
    else:
        atomic_json(cache / f"{args.run_tag}-engineering.json", summary)
    return summary


def compare_members(a, b):
    require(len(a) == len(b) and len(a), "Comparison member support differs")
    exact, maximum, min_corr = 0, 0., 1.
    components = a[0].shape[0]
    for x, y in zip(a, b, strict=True):
        require(x.shape == y.shape and x.dtype == y.dtype == np.float32, "Prediction precision differs")
        for i in range(components):
            u, v = x[i], y[i]
            if np.array_equal(u.view(np.uint32), v.view(np.uint32)):
                exact += 1
            else:
                maximum = max(maximum, float(np.max(np.abs(u.astype(float) - v.astype(float)))))
                corr = float(np.corrcoef(u, v)[0, 1]) if np.ptp(u) and np.ptp(v) else 0.
                min_corr = min(min_corr, corr)
    return dict(members=len(a), components=components, exact_components=exact,
                total_components=len(a)*components, max_abs_error=maximum, min_correlation=min_corr)


def run_probe(work, args, scope, inputs):
    """Only July predictions and engineering differences, never economic labels evaluation."""
    X, pool, sigma, slots, members = (inputs[k] for k in ("X", "pool", "sigma", "slots", "members"))
    month, first, last = inputs["folds"][0]
    require(month == "2024-07", "Probe fold differs")
    targets = {h: make_targets(slots, pool, sigma, first, h) for h in HORIZONS}
    identity, prepared_id = inputs["identity"], inputs["prepared_id"]
    root = work / args.cache_name
    production = root / month
    probe_root = root / args.run_tag
    probe_root.mkdir(exist_ok=False)
    def fit(h, arm, target, arch, count=5, half=False):
        return Fit(h, arm, X, targets[h][target], prepared_id, arch, "full",
                   selected_members(members[h], count), half=half)

    def execute(fits, label, backend="lpt", share=False, cache_only=False):
        path = production if cache_only else probe_root / label
        return run_fits(fits, pool, first, last, path, identity, backend=backend, shared_seed=share,
                        admit=lambda: admission(scope), hot_root=probe_root, cache_only=cache_only)

    before = scope_usage(scope)
    start = time.perf_counter()
    if args.probe == "reference":
        fits = [fit(h, BASE_OLD, "old", "base", half=True) for h in HORIZONS]
        # New target prefix and full base are also checked against the old
        # separately fitted, signed half-capacity ensemble below.
        for h in HORIZONS:
            for arm, target, arch in DIRECT[:3]:
                fits.append(fit(h, arm, target, arch))
        observed, _, cached = execute(fits, "observed", cache_only=True)
        expected, _, measured = execute(fits, "reference", backend="reference3")
        comparison = {f"{h}/{arm}": compare_members(observed[h, arm], expected[h, arm])
                      for h, arm in observed}
        import lightgbm as lgb
        old_identity = digest((prepared_id + OLD_REVISION + lgb.__version__ + inputs["runtime"]["library_sha256"]).encode())
        base_fits = [fit(h, arm, target, "base", half=True)
                     for h in HORIZONS for arm, target in ((BASE_OLD, "old"), (BASE_NEW, "new"))]
        bases, test, _ = execute(base_fits, "base", cache_only=True)
        old_half = {}
        for h in HORIZONS:
            for arm, target in ((BASE_OLD, "old"), (BASE_NEW, "new")):
                prefix = work / "folds" / f"inner-{h}-{target}-{month}"
                cert = json.loads(prefix.with_suffix(".json").read_text())
                path = prefix.with_suffix(".npy")
                require(cert["identity"] == old_identity and cert["start"] == first and cert["end"] == last
                        and cert["sha256"] == file_sha(path), "Old inner OOF receipt differs")
                x = np.load(path, allow_pickle=False)
                y = prediction_mean(bases[h, arm], test, first, last, pool.shape[1], component=1)
                a, b = x[np.isfinite(x)], y[np.isfinite(y)]
                require(np.array_equal(np.isfinite(x), np.isfinite(y)), "Old inner support differs")
                old_half[f"{h}/{target}"] = dict(
                    exact=bool(np.array_equal(a.view(np.uint64), b.view(np.uint64))),
                    max_abs_error=float(np.max(np.abs(a-b))), correlation=float(np.corrcoef(a,b)[0,1]))
        data = dict(reference=measured, observed_cache=cached, comparison=comparison, signed_old_half=old_half)
    elif args.probe == "topology":
        fits = [fit(h, arm, target, arch, 1, half=arm == BASE_OLD)
                for h in HORIZONS for arm, target, arch in (
                    (BASE_OLD, "old", "base"), ("Arm-00", "old", "joint"),
                    ("Arm-10", "new", "joint"), ("Sell-D1-OldTarget", "sell-old", "joint"))]
        a, _, ar = execute(fits, "lpt")
        middle = scope_usage(scope)
        b, _, br = execute(fits, "serial", backend="serial16")
        data = dict(lpt=ar, serial16=br, scope_after_lpt=middle,
                    comparison={f"{h}/{arm}": compare_members(a[h,arm], b[h,arm]) for h,arm in a})
    elif args.probe == "seed-share":
        fits = [fit(h, BASE_OLD, "old", "base", half=True) for h in HORIZONS]
        a, _, ar = execute(fits, "independent")
        b, _, br = execute(fits, "shared", share=True)
        data = dict(independent=ar, shared=br,
                    comparison={f"{h}/{arm}": compare_members(a[h,arm], b[h,arm]) for h,arm in a})
    elif args.probe == "gpu":
        h = "morning"
        candidate = fit(h, BASE_OLD, "old", "base", 1)
        candidate.members = [next((i, m) for i, m in candidate.members if m["effective_parameters"]["max_bin"] == 63)]
        fits = [candidate]
        a, _, ar = execute(fits, "cpu", backend="serial16")
        b, _, br = execute(fits, "gpu", backend="gpu")
        data = dict(cpu=ar, gpu=br, comparison=compare_members(a[h,BASE_OLD], b[h,BASE_OLD]))
    else:
        raise ValueError("Unknown engineering probe")
    elapsed = time.perf_counter()-start
    after = scope_usage(scope)
    receipt = dict(probe=args.probe, month=month, runtime=inputs["runtime"], revision=args.revision,
                   elapsed_seconds=elapsed, effective_cores=(after["cpu_seconds"]-before["cpu_seconds"])/elapsed,
                   scope_before=before, scope_after=after, **data)
    atomic_json(root / f"{args.run_tag}-engineering.json", receipt)
    print(f"Engineering probe {args.probe} complete: {elapsed:.2f}s", flush=True)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("bench", "smoke", "full"))
    parser.add_argument("--revision", required=True)
    parser.add_argument("--fold", choices=("2024-07",))
    parser.add_argument("--seed-count", type=int, choices=(1, 5), default=5)
    parser.add_argument("--arms", nargs="+", choices=MAIN_ARMS+BALANCED_ARMS)
    parser.add_argument("--cache-name", default="folds_v2")
    parser.add_argument("--run-tag", required=True)
    parser.add_argument("--backend", choices=("lpt", "serial16"), default="lpt")
    parser.add_argument("--probe", choices=("reference", "topology", "seed-share", "gpu"))
    args = parser.parse_args()
    require((args.mode == "bench") == (args.fold == "2024-07") and (not args.probe or args.mode == "bench"),
            "Bench/probe requires explicit July fold; other modes cannot take a fold")
    for name in (args.cache_name, args.run_tag):
        require(name and all(c.isalnum() or c in "-_" for c in name), "Invalid isolated cache name")
    require(args.cache_name.startswith("folds_v2"), "Original signed folds and prepared cannot be overwritten")
    require(Path.cwd().resolve() == WORK/"repo" and WORK.resolve() == WORK and WORK.owner() == "wangly",
            "Not the task-owned repository")
    require(subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == args.revision,
            "Git revision mismatch")
    require(os.environ.get("PYTHONDONTWRITEBYTECODE") == "1", "No-write import environment required")
    pa.set_cpu_count(1)
    pa.set_io_thread_count(4)
    scope = scope_assert()
    if args.mode != "bench" and not (WORK/"prepared"/"manifest.json").is_file():
        prepare(WORK, SignedReader())
    inputs = read_runtime(WORK)
    if args.probe:
        run_probe(WORK, args, scope, inputs)
    else:
        run(WORK, args, scope, inputs)


if __name__ == "__main__":
    main()

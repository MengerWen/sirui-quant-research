"""Fold-local native LightGBM engine and immutable member prediction receipts."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import dataclass
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from time import perf_counter

# Import the native library before Arrow/pandas in spawned Windows workers.
import lightgbm as lgb
import numpy as np

from wave1_szse_1b_core import require
from wave1_szse_1b_data import atomic_json, file_sha

# Execution topology is not part of the scientific identity. Changes to inputs,
# feature construction, training parameters or prediction precision are.
CACHE_CONTRACT = "wave1-szse-1b-member-v2"
SEEDS = (20260918, 20260919, 20260920, 20260921, 20260922)
BOOLS = ("feature_pre_filter", "zero_as_missing", "use_missing", "enable_bundle",
         "is_enable_sparse", "deterministic", "force_col_wise", "force_row_wise",
         "use_quantized_grad", "boost_from_average")
DATASET_KEYS = ("max_bin", "data_random_seed", "device_type", "num_threads",
                "bin_construct_sample_cnt", "min_data_in_bin", "verbosity",
                "feature_pre_filter", "zero_as_missing", "use_missing",
                "enable_bundle", "is_enable_sparse")
MODEL_KEYS = ("learning_rate", "num_leaves", "max_depth", "min_data_in_leaf",
              "feature_fraction", "bagging_fraction", "bagging_freq", "lambda_l1",
              "lambda_l2", "objective", "seed", "bagging_seed", "feature_fraction_seed",
              "boosting", "deterministic", "force_col_wise", "force_row_wise",
              "use_quantized_grad", "boost_from_average")


def params_for(member, threads):
    p = member["effective_parameters"]
    b = {k: p[k] for k in DATASET_KEYS + MODEL_KEYS}
    for k in BOOLS:
        require(b[k] in (0, 1, True, False), "Non-boolean frozen flag")
        b[k] = "true" if b[k] else "false"
    require(b["feature_pre_filter"] == "false" and b["zero_as_missing"] == "false",
            "Frozen missingness contract")
    b["num_threads"] = threads
    b["metric"] = "None"
    return b


def members_for(freeze, horizon):
    require(freeze["status"] == "frozen" and len(freeze["models"]) == 50,
            "Bad signed D24 model ensemble")
    members = [v for v in freeze["models"] if v["horizon"] == horizon]
    groups, rounds = defaultdict(set), defaultdict(set)
    for v in members:
        groups[v["tree_id"]].add(v["seed"])
        rounds[v["tree_id"]].add(v["iteration"])
        require(v["actual_trees"] == v["iteration"] and v["iteration"] > 48,
                "D24 capacity mismatch")
    require(len(members) == 25 and len(groups) == 5 and
            all(v == set(SEEDS) for v in groups.values()) and
            all(len(r) == 1 for r in rounds.values()),
            "D24 five-config five-seed identity differs")
    return members


def column_set(arch, member_index):
    if arch == "base":
        return tuple(range(344))
    if arch == "joint":
        return tuple(range(378))
    if arch == "g2":
        return tuple(range(344, 378))
    if arch == "stack":
        return tuple(range(37))
    require(arch == "balanced", "Unknown architecture")
    perm = np.random.default_rng(20261211).permutation(344)
    base = perm[(np.arange(34) + member_index * 34) % 344]
    return tuple(sorted(base.tolist()) + list(range(344, 378)))


def rounds_for(member, budget):
    n = int(member["iteration"])
    if budget == "full":
        return n
    if budget == "basehalf":
        return n // 2
    if budget == "residualhalf":
        return n - n // 2
    raise ValueError("Unknown tree budget")


def array_sha(array):
    a = np.ascontiguousarray(array)
    return hashlib.sha256(memoryview(a).cast("B")).hexdigest()


def json_sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


def selected_members(members, seed_count):
    require(seed_count in (1, 5), "Seed count must be 1 or 5")
    return [(i, m) for i, m in enumerate(members) if m["seed"] in SEEDS[:seed_count]]


def bin_signature(p):
    # Row support and order are independently bound by the projection key.
    # Different random samples or row supports may change bin thresholds/EFB.
    return tuple((k, p[k]) for k in DATASET_KEYS if k != "num_threads")


@dataclass
class Fit:
    horizon: str
    arm: str
    matrix: np.ndarray
    target: np.ndarray
    feature_id: str
    arch: str
    budget: str
    members: list
    half: bool = False


def member_key(horizon, arm, member):
    names = (horizon, arm, member["tree_id"], str(member["seed"]))
    require(all(v and all(c.isalnum() or c in "-_" for c in v) for v in names),
            "Invalid member identity")
    return "--".join(names)


def read_member(directory, key, identity, shape):
    cert = directory / (key + ".json")
    if not cert.is_file():
        return None
    rec = json.loads(cert.read_text(encoding="utf-8"))
    path = directory / (key + ".npy")
    require(rec["identity"] == identity and path.is_file() and
            rec["sha256"] == file_sha(path), "Member receipt identity or SHA mismatch")
    arr = np.load(path, allow_pickle=False)
    require(arr.dtype == np.float32 and arr.shape == shape and np.isfinite(arr).all(),
            "Member prediction shape or precision mismatch")
    return arr


def save_member(directory, key, identity, arr, timing):
    path = directory / (key + ".npy")
    cert = directory / (key + ".json")
    require(not cert.exists(), "Cannot overwrite a signed member")
    tmp = directory / (key + ".partial.npy")
    np.save(tmp, arr, allow_pickle=False)
    os.replace(tmp, path)
    atomic_json(cert, dict(schema=CACHE_CONTRACT, identity=identity, sha256=file_sha(path),
                           shape=list(arr.shape), timing=timing))
    # Revalidate bytes before acknowledging completion.
    return read_member(directory, key, identity, arr.shape)


def prediction_mean(values, test_idx, first, last, nstocks, component=0):
    require(len(values) in (5, 25), "Incomplete ensemble")
    pred = np.mean(np.stack([v[component] for v in values]), axis=0, dtype="float64")
    dest = np.full((last - first, nstocks), np.nan)
    dest.reshape(-1)[test_idx - first * nstocks] = pred
    return dest


def _init_worker(threads):
    lgb.basic._safe_call(lgb.basic._LIB.LGBM_SetMaxThreads(threads))


def _construct(data, target, params, threads):
    ds = lgb.Dataset(data, label=target, params={**dict(params), "num_threads": threads},
                     free_raw_data=True)
    return ds.construct()


def _make_bin(job):
    train_path, bin_path, target, signature, threads = job
    t = perf_counter()
    ds = _construct(np.load(train_path, mmap_mode="r"), target, signature, threads)
    constructed = perf_counter() - t
    t = perf_counter()
    ds.save_binary(str(bin_path))
    return dict(bin_seconds=constructed, binary_seconds=perf_counter() - t,
                binary_bytes=bin_path.stat().st_size)


def _fit_native(ds, job, threads, reference_half=False, device="cpu"):
    key, p, target, rnd, half, test_path = job
    p = {**p, "num_threads": threads, "device_type": device}
    if device == "gpu":
        p["gpu_use_dp"] = True
    t = perf_counter()
    ds.set_label(target)
    booster = lgb.train(p, ds, num_boost_round=rnd, keep_training_booster=True)
    require(booster.current_iteration() == rnd, "Model stopped short of frozen rounds")
    train_seconds = perf_counter() - t
    t = perf_counter()
    test = np.load(test_path, mmap_mode="r")
    predictions = [booster.predict(test, num_iteration=rnd, num_threads=threads).astype("float32")]
    predict_seconds = perf_counter() - t
    if half:
        if reference_half:
            del booster
            half_start = perf_counter()
            booster = lgb.train(p, ds, num_boost_round=rnd // 2, keep_training_booster=True)
            require(booster.current_iteration() == rnd // 2, "Half-capacity reference stopped early")
            train_seconds += perf_counter() - half_start
        t = perf_counter()
        predictions.append(booster.predict(test, num_iteration=rnd // 2,
                                           num_threads=threads).astype("float32"))
        predict_seconds += perf_counter() - t
    arr = np.stack(predictions)
    require(np.isfinite(arr).all(), "Nonfinite model prediction")
    return key, arr, dict(train_seconds=train_seconds, predict_seconds=predict_seconds)


# A worker owns its Dataset metadata and all mutable booster state. It retains
# at most one loaded binary, never shares a mutable label buffer with peers.
_WORKER_BIN = None
_WORKER_DATASET = None


def _fit_binary(item):
    global _WORKER_BIN, _WORKER_DATASET
    bin_path, signature, job = item
    t = perf_counter()
    if _WORKER_BIN != bin_path:
        _WORKER_DATASET = None
        _WORKER_DATASET = _construct(str(bin_path), job[2], signature, 1)
        _WORKER_BIN = bin_path
    load_seconds = perf_counter() - t
    key, arr, timing = _fit_native(_WORKER_DATASET, job, 1)
    timing["binary_load_seconds"] = load_seconds
    return key, arr, timing


def _fit_group(item):
    train_path, signature, jobs, threads, independent_half, device = item
    t = perf_counter()
    ds = _construct(np.load(train_path, mmap_mode="r"), jobs[0][2], signature, threads)
    bin_seconds = perf_counter() - t
    results = [_fit_native(ds, job, threads, independent_half, device) for job in jobs]
    return bin_seconds, results


def _bounded_map(fn, items, workers, threads, admit):
    """At most workers running or queued native tasks, in supplied LPT order."""
    pending = iter(items)
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn"),
                             initializer=_init_worker, initargs=(threads,)) as pool:
        active = set()
        def submit_one():
            admit()
            try:
                item = next(pending)
            except StopIteration:
                return
            active.add(pool.submit(fn, item))
        for _ in range(workers):
            submit_one()
        while active:
            done, active = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                result = future.result()
                yield result
                submit_one()


def run_fits(fits, pool, first, last, directory, identity, *, backend="lpt",
             shared_seed=False, admit=lambda: None, hot_root=None, cache_only=False):
    """Compute exactly the missing member predictions for one dependency layer.

    LPT dispatch spans all independent arms / horizons / trees / seeds in the
    layer. The serialized bin is immutable; each worker owns a native Dataset.
    Reference/serial/GPU backends are explicitly isolated engineering probes.
    """
    require(backend in ("lpt", "serial16", "reference3", "gpu"), "Unknown backend")
    require(not shared_seed or backend != "reference3", "Reference must preserve frozen seed")
    directory.mkdir(parents=True, exist_ok=True)
    started = perf_counter()
    ns = pool.shape[1]
    test_idx = np.flatnonzero(pool[first:last].reshape(-1)) + first * ns
    require(len(test_idx) > 0, "Empty fold prediction support")
    test_sha = array_sha(test_idx)
    results, per_fit, metadata = {}, {}, {}
    groups, projections, tests = defaultdict(list), {}, {}
    receipt = dict(backend=backend, shared_seed=shared_seed, members=0, cache_hits=0,
                   projection_seconds=0., bin_wall_seconds=0., bin_cpu_work_seconds=0.,
                   binary_bytes=0, train_wall_seconds=0., train_member_seconds=0.,
                   predict_member_seconds=0., binary_load_member_seconds=0.,
                   cache_read_seconds=0., cache_write_seconds=0., dataset_groups=0,
                   projection_groups=0, fits=[])
    for fit in fits:
        require(fit.target.shape == pool.shape and fit.matrix.shape[:2] == pool.shape,
                "Fit shape mismatch")
        require(not np.isfinite(fit.target[first:]).any(), "Fold includes future label")
        train_idx = np.flatnonzero(np.isfinite(fit.target).reshape(-1))
        require(len(train_idx) and train_idx.max() < first * ns, "Empty or leaking fold")
        target = fit.target.reshape(-1)[train_idx].astype("float32")
        train_sha, target_sha = array_sha(train_idx), array_sha(target)
        fit_key = (fit.horizon, fit.arm)
        require(fit_key not in per_fit, "Duplicate fit in dependency layer")
        per_fit[fit_key] = []
        fit_receipt = dict(horizon=fit.horizon, arm=fit.arm, train_rows=len(train_idx),
                           prediction_rows=len(test_idx), members=len(fit.members),
                           cache_hits=0, rounds=0, arch=fit.arch)
        receipt["fits"].append(fit_receipt)
        # One fixed bin seed is only an experimental comparator. Frozen runs
        # keep every random sampling seed even if support is below sample cap.
        first_seed = next((m["effective_parameters"]["data_random_seed"] for _, m in fit.members
                           if m["seed"] == SEEDS[0]), None)
        for idx, member in fit.members:
            columns = column_set(fit.arch, idx)
            p = params_for(member, 1)
            if shared_seed:
                require(first_seed is not None, "First common seed absent")
                p["data_random_seed"] = first_seed
            if backend == "gpu":
                p["device_type"] = "gpu"
            signature = bin_signature(p)
            rnd = rounds_for(member, fit.budget)
            fit_receipt["rounds"] += rnd
            key = member_key(fit.horizon, fit.arm, member)
            proof = json_sha(dict(contract=CACHE_CONTRACT, input=identity, feature=fit.feature_id,
                                  member=key, train=train_sha, test=test_sha, target=target_sha,
                                  columns=columns, params=p, rounds=rnd, half=fit.half))
            shape = (2 if fit.half else 1, len(test_idx))
            t = perf_counter()
            saved = read_member(directory, key, proof, shape)
            receipt["cache_read_seconds"] += perf_counter() - t
            receipt["members"] += 1
            per_fit[fit_key].append(key)
            if saved is not None:
                results[key] = saved
                receipt["cache_hits"] += 1
                fit_receipt["cache_hits"] += 1
                continue
            # Identical row support, feature order and bin parameters are the
            # exact reuse boundary. A subset of different support does not
            # recreate the original native bin construction.
            proj = (fit.feature_id, train_sha, columns)
            test = (fit.feature_id, columns)
            projections.setdefault(proj, (fit.matrix, train_idx, columns))
            tests.setdefault(test, (fit.matrix, columns))
            group = (proj, signature, fit_key if backend == "reference3" else None)
            groups[group].append((key, p, target, rnd, fit.half, test))
            metadata[key] = proof
    receipt["dataset_groups"] = len(groups)
    receipt["projection_groups"] = len(projections)

    def store(result):
        key, arr, timing = result
        r = perf_counter()
        results[key] = save_member(directory, key, metadata[key], arr, timing)
        receipt["cache_write_seconds"] += perf_counter() - r
        for k in ("train", "predict", "binary_load"):
            receipt[k + "_member_seconds"] += timing.get(k + "_seconds", 0.)
        admit()

    require(not cache_only or not groups, "Engineering reference requires signed cached members")
    if groups:
        # Account for temporary matrices, serialized bins and worker-local
        # datasets. A separate real cgroup admission callback checks residency.
        projected_bytes = sum(len(idx) * len(cols) * 4
                              for _, idx, cols in projections.values())
        projected_bytes += sum(len(test_idx) * len(cols) * 4 for _, cols in tests.values())
        # Conservative dense uint16 bins plus row metadata.
        def bin_size(proj):
            return len(projections[proj][1]) * (2 * len(proj[2]) + 32)
        bin_bytes = sum(bin_size(g[0]) for g in groups)
        bin_batch_limit = 20 << 30
        require(projected_bytes < 25 << 30 and all(bin_size(g[0]) < bin_batch_limit for g in groups),
                "Fold temporary bin budget exceeded")
        root = directory if hot_root is None else hot_root
        require(shutil.disk_usage(root).free > projected_bytes + min(bin_bytes, bin_batch_limit) + (2 << 30),
                "Insufficient hot storage for fold bins")
        with TemporaryDirectory(prefix="fit-", dir=root) as hot:
            hot = Path(hot)
            t = perf_counter()
            proj_paths = {}
            test_paths = {}
            for i, (k, (matrix, idx, cols)) in enumerate(projections.items()):
                admit()
                arr = np.ascontiguousarray(matrix.reshape(-1, matrix.shape[-1])[np.ix_(idx, cols)])
                path = hot / f"train-{i}.npy"
                np.save(path, arr, allow_pickle=False)
                del arr
                proj_paths[k] = path
            for i, (k, (matrix, cols)) in enumerate(tests.items()):
                admit()
                arr = np.ascontiguousarray(matrix.reshape(-1, matrix.shape[-1])[np.ix_(test_idx, cols)])
                path = hot / f"test-{i}.npy"
                np.save(path, arr, allow_pickle=False)
                del arr
                test_paths[k] = path
            receipt["projection_seconds"] = perf_counter() - t
            # A stable cost proxy puts wide, many-leaf, many-round members
            # first; all jobs share the same 16-core global queue.
            def weight(job, columns):
                return job[3] * len(columns) * job[1]["num_leaves"]
            group_jobs = []
            for i, ((proj, sig, _), jobs) in enumerate(groups.items()):
                jobs = [(*job[:5], test_paths[job[5]]) for job in jobs]
                jobs.sort(key=lambda j: -weight(j, proj[2]))
                group_jobs.append((proj, sig, jobs, hot / f"dataset-{i}.bin"))
            group_jobs.sort(key=lambda g: -sum(weight(j, g[0][2]) for j in g[2]))
            if backend == "lpt":
                # July fits in one global LPT batch. Larger expanding folds
                # may require bounded bin batches; each native bin is built
                # once and released only after its final consumer completes.
                batches, batch, size = [], [], 0
                for group in group_jobs:
                    estimate = bin_size(group[0])
                    if batch and size + estimate > bin_batch_limit:
                        batches.append(batch)
                        batch, size = [], 0
                    batch.append(group)
                    size += estimate
                if batch:
                    batches.append(batch)
                receipt["bin_batches"] = len(batches)
                for batch in batches:
                    t = perf_counter()
                    bin_jobs = [(proj_paths[proj], path, jobs[0][2], sig, 4)
                                for proj, sig, jobs, path in batch]
                    for result in _bounded_map(_make_bin, bin_jobs, min(4, len(bin_jobs)), 4, admit):
                        receipt["bin_cpu_work_seconds"] += result["bin_seconds"]
                        receipt["binary_bytes"] += result["binary_bytes"]
                    receipt["bin_wall_seconds"] += perf_counter() - t
                    flat = [(path, sig, j, weight(j, proj[2])) for proj, sig, jobs, path in batch for j in jobs]
                    flat.sort(key=lambda r: -r[-1])
                    t = perf_counter()
                    for result in _bounded_map(_fit_binary, [r[:3] for r in flat], min(16, len(flat)), 1, admit):
                        store(result)
                    receipt["train_wall_seconds"] += perf_counter() - t
                    for _, _, _, path in batch:
                        path.unlink()
            else:
                threads = 3 if backend == "reference3" else 16
                device = "gpu" if backend == "gpu" else "cpu"
                jobs = [(proj_paths[proj], sig, job_list, threads, backend == "reference3", device)
                        for proj, sig, job_list, _ in group_jobs]
                t = perf_counter()
                workers = min(5, len(jobs)) if backend == "reference3" else 1
                for bin_time, group_results in _bounded_map(_fit_group, jobs, workers, threads, admit):
                    receipt["bin_cpu_work_seconds"] += bin_time
                    for result in group_results:
                        store(result)
                receipt["train_wall_seconds"] = perf_counter() - t
                receipt["bin_wall_seconds"] = (receipt["bin_cpu_work_seconds"] if workers == 1 else None)
    require(set(results) == {key for keys in per_fit.values() for key in keys},
            "Ensemble member coverage mismatch")
    receipt["new_members"] = receipt["members"] - receipt["cache_hits"]
    receipt["elapsed_seconds"] = perf_counter() - started
    return {fit: [results[k] for k in keys] for fit, keys in per_fit.items()}, test_idx, receipt

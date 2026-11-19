"""Compare one real SZSE pair-scoring block with a Python-independent executable."""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import ctypes as ct
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import time
from unittest.mock import patch

import _bootstrap
import numpy as np
import pandas as pd

from algobench.formal_pair_native import (
    FROZEN_FLAGS, NATIVE_SOURCE, PairNativeExecution, _COMPONENTS, _FLOAT_INPUTS,
    _signature_parameter,
)
from algobench.formal_pair_reducers import PairReducerSink, PairScoreSignature
from algobench.formal_pairing import match_candidate_edges
from algobench.formal_exactness import frame_exactness_identity
from algobench.ml.artifacts import atomic_write_json
from benchmark_production_pair_stock import read_matching_stock_input
from benchmark_pair_native_stock import run_szse

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "因子/algobench/experiments/szse344_cpp"
LIBRARY = "libszse344_score_probe.so"
EXECUTABLE = "szse344_score_probe"
KEYS = ("cancel_order_id", "cancel_seq", "replacement_order_id", "replacement_submit_seq")
MAX_ROWS = 262144
REFERENCE_SCORE = PairReducerSink._score_view_signature_arrays
MATH_BACKENDS = {"scalar": 0, "numpy_svml": 1}
SVML_REVISION = "3a713b13018325451c1b939d3914ceff5ec68e19"
SVML_FILES = {
    "LICENSE": "c17011467b4fe6e20fbfbeda4df09e58c2bca5480a063e55735a4000a379aad9",
    "linux/avx512/svml_z0_exp_d_ha.s": "fd6538e25d5f689e34e35b136d3bda0d09b78142e468e15e6b895a889f5b0b60",
    "linux/avx512/svml_z0_pow_d_ha.s": "24282a2d15f708249486a519a47e11a8d2696c14c6437115b0613e21cbf71e01",
}


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def revision():
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()


def dependencies(path):
    output = subprocess.check_output(["ldd", str(path)], text=True)
    if "libpython" in output.lower() or "not found" in output:
        raise ValueError("standalone score probe must resolve its dependencies without libpython")
    return output.splitlines()


def build(root, compiler, svml_source):
    svml_source = svml_source.resolve(strict=True)
    if {name: sha256(svml_source / name) for name in SVML_FILES} != SVML_FILES:
        raise ValueError("SVML sources differ from the NumPy 2.4.6 submodule revision")
    assembly = [str(svml_source / name) for name in SVML_FILES if name.endswith(".s")]
    root.mkdir(parents=True, exist_ok=False)
    lib = root / LIBRARY
    exe = root / EXECUTABLE
    commands = [
        [compiler, *FROZEN_FLAGS, "-o", str(lib), str(NATIVE / "score_probe.cpp"),
         *assembly],
        [compiler, *(flag for flag in FROZEN_FLAGS if flag != "-shared"),
         "-o", str(exe), str(NATIVE / "score_cli.cpp"), "-L", str(root),
         "-lszse344_score_probe", "-Wl,-rpath,$ORIGIN"],
    ]
    started = time.perf_counter()
    for argv in commands:
        subprocess.run(argv, check=True)
    # C resolves the exact same shared object that B opens directly.
    linked = dependencies(exe)
    if not any(line.strip().startswith(LIBRARY + " => " + str(lib)) for line in linked):
        raise ValueError("standalone binary did not resolve the frozen probe library")
    atomic_write_json(root / "BUILD.json", dict(
        revision=revision(), abi="SZSCORE2", compile_wall_seconds=time.perf_counter()-started,
        compiler=subprocess.check_output([compiler, "--version"], text=True).splitlines()[0],
        source_files={str(path.relative_to(ROOT)): sha256(path) for path in (
            NATIVE_SOURCE, NATIVE / "score_probe.hpp", NATIVE / "score_probe.cpp", NATIVE / "score_cli.cpp",
            NATIVE / "svml_score_math.hpp",
        )},
        svml=dict(revision=SVML_REVISION, files=SVML_FILES),
        commands=commands, linked_libraries=linked, library_dependencies=dependencies(lib),
        binary_sha256={p.name: sha256(p) for p in (lib, exe)},
    ))


def compare_scores(expected, actual, expected_winners, actual_winners):
    same_missing = np.isnan(expected) & np.isnan(actual)
    difference = (expected.view(np.uint64) != actual.view(np.uint64)) & ~same_missing
    components = {}
    for name, mask, lhs, rhs in zip(_COMPONENTS, difference, expected, actual, strict=True):
        indices = np.flatnonzero(mask)
        first = int(indices[0]) if len(indices) else None
        components[name] = dict(differences=len(indices), first_row=first,
            reference_bits=None if first is None else f"{lhs.view(np.uint64)[first]:016x}",
            actual_bits=None if first is None else f"{rhs.view(np.uint64)[first]:016x}")
    changes = np.flatnonzero(expected_winners != actual_winners)
    first = int(changes[0]) if len(changes) else None
    return dict(exact=not difference.any() and first is None, components=components,
                winner_differences=len(changes), first_anchor=first,
                reference_winner=None if first is None else int(expected_winners[first]),
                actual_winner=None if first is None else int(actual_winners[first]))


def check_comparison():
    base = np.full((4, 2), .5)
    winners = np.array([0], dtype=np.int64)
    for value in (np.nextafter(.5, 1.), np.nan):
        changed = base.copy()
        changed[1, 0] = value
        different = compare_scores(base, changed, winners, winners)
        if different["exact"] or different["components"]["quantity_similarity"]["differences"] != 1:
            raise ValueError("comparison accepted an injected numerical or missing-value difference")
    if compare_scores(base, base, winners, np.array([1]))["winner_differences"] != 1:
        raise ValueError("comparison accepted an injected winner difference")


def pair_block(columns, signature, build_root, math_backend):
    wall = time.perf_counter()
    inputs = np.ascontiguousarray([columns[name] for name in _FLOAT_INPUTS], dtype="<f8")
    keys = pd.DataFrame({name: np.asarray(columns[name], dtype="<i8") for name in KEYS})
    labels = columns["price_gate_lane"]
    modes = np.ascontiguousarray(np.where(columns["sequence_mode"] == "cancel_first", 1, 2), dtype=np.int8)
    lanes = np.ascontiguousarray(np.where(labels == "limit_tick", 1, 2), dtype=np.int8)
    anchor_key = keys[list(KEYS[:2])]
    _, anchors = np.unique(anchor_key.to_records(index=False), return_inverse=True)
    anchors = np.ascontiguousarray(anchors.reshape(-1), dtype="<i8")
    count = int(anchors.max()) + 1
    size = len(anchors)
    sequence = np.ascontiguousarray(keys[KEYS[3]], dtype="<i8")
    ids = np.ascontiguousarray(keys[KEYS[2]], dtype="<i8")
    param = _signature_parameter(signature)
    float_result = np.empty((4, size), dtype="<f8")
    native_winners = np.empty(count, dtype="<i8")
    lib = ct.CDLL(str(build_root / LIBRARY))
    score = lib.szse344_score_probe
    score.argtypes = [ct.c_int64] * 3 + [ct.c_void_p] * 9
    score.restype = ct.c_int
    backend = MATH_BACKENDS[math_backend]
    packed = struct.pack("<8sqqq", b"SZSCORE2", size, count, backend) + bytes(param)
    arrays = (inputs, lanes, modes, anchors, sequence, ids)
    prep_seconds = time.perf_counter()-wall

    wall = time.perf_counter()
    scored = REFERENCE_SCORE(
        None, None, signature, projected_columns=columns, component_cache={}
    )
    expected = np.ascontiguousarray([scored.array(name) for name in _COMPONENTS], dtype="<f8")
    a_score_seconds = time.perf_counter()-wall
    wall = time.perf_counter()
    frame = keys.assign(edge_score=expected[-1], abs_delta_t_seconds=inputs[0],
                        probe_offset=np.arange(size), probe_anchor=anchors)
    picked = match_candidate_edges(frame, mode="local_best")
    reference = np.full(count, -1, dtype="<i8")
    reference[picked.probe_anchor.to_numpy()] = picked.probe_offset.to_numpy()
    a_reduce_seconds = time.perf_counter()-wall

    wall = time.perf_counter()
    status = score(size, count, backend, ct.byref(param),
                   *(x.ctypes.data for x in (*arrays, float_result, native_winners)))
    b_seconds = time.perf_counter()-wall
    if status:
        raise ValueError(f"shared score probe returned {status}")
    wall = time.perf_counter()
    data = b"".join([packed, *(x.tobytes() for x in arrays)])
    encode_seconds = time.perf_counter()-wall
    wall = time.perf_counter()
    proc = subprocess.run([str(build_root / EXECUTABLE)], input=data, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=True, timeout=60)
    c_seconds = time.perf_counter()-wall
    if len(proc.stdout) != (4*size + count)*8:
        raise ValueError("standalone score probe emitted an invalid byte count")
    standalone = np.frombuffer(proc.stdout, dtype="<f8", count=4*size).reshape(4, size)
    standalone_winners = np.frombuffer(proc.stdout, dtype="<i8", count=count, offset=4*size*8)
    tie_axes = frame.loc[np.isfinite(expected[-1]), ["probe_anchor", "edge_score", "abs_delta_t_seconds"]]
    ties = int(tie_axes.duplicated(keep=False).sum())
    return dict(rows=size, anchors=count, rows_in_score_and_time_ties=ties, math_backend=math_backend,
        signature=str(signature), input_sha256=hashlib.sha256(data).hexdigest(),
        baseline_score_wall_seconds=a_score_seconds, baseline_reduction_wall_seconds=a_reduce_seconds,
        shared_library_wall_seconds=b_seconds, standalone_subprocess_wall_seconds=c_seconds,
        input_preparation_wall_seconds=prep_seconds, standalone_encoding_wall_seconds=encode_seconds,
        shared_against_A=compare_scores(expected, float_result, reference, native_winners),
        standalone_against_A=compare_scores(expected, standalone, reference, standalone_winners),
        standalone_against_shared=compare_scores(float_result, standalone, native_winners, standalone_winners))


def synthetic_columns():
    return dict(
        abs_delta_t_seconds=np.array([.012, .012, .012, .02, .023]),
        abs_delta_event_count=np.array([2, 2, 2, 3, 5]),
        abs_log_qty_ratio_cancelled=np.array([0., 0., 0., .012, .32]),
        abs_log_qty_ratio_residual=np.array([0., 0., 0., .12, .22]),
        qty_log_distance_best=np.array([0., 0., 0., .012, .22]),
        price_gate_distance_ticks=np.array([1., 1., 1., 2., 3.]),
        replacement_marketability=np.full(5, .5),
        special_marketability_tick_gap=np.full(5, .125),
        sequence_mode=np.full(5, "cancel_first"),
        price_gate_lane=np.full(5, "limit_tick"),
        cancel_order_id=np.array([2**53+9]*3 + [2**53+11]*2),
        cancel_seq=np.array([2**53+2]*3 + [2**53+7]*2),
        replacement_order_id=np.array([2**53+17, 2**53+12, 2**53+13, 2**53+15, 2**53+18]),
        replacement_submit_seq=np.array([2**53+3, 2**53+3, 2**53+4, 2**53+8, 2**53+9]),
    )


class BlockProbed(BaseException):
    """End the diagnostic before writing a partial stock as a factor result."""


def real_block(args):
    candidate = []
    input_tables = {}

    def read(*positional, **options):
        item = read_matching_stock_input(*positional, **options)
        input_tables.update({
            table: frame_exactness_identity(getattr(item, table))
            for table in ("order", "trade", "cancel")
        })
        return item

    def observe(self, view, signature, **options):
        columns = options.get("projected_columns")
        if (signature.sequence == "seq_both" and columns is not None
                and 0 < len(columns[_FLOAT_INPUTS[0]]) <= MAX_ROWS):
            candidate.append(pair_block(columns, signature, args.build, args.math_backend))
            raise BlockProbed
        return REFERENCE_SCORE(self, view, signature, **options)

    args.reference_only = True
    args.bounded_python = args.profile_pair = args.counterfactual = False
    with (patch.object(PairReducerSink, "_score_view_signature_arrays", observe),
          patch("benchmark_production_pair_stock.read_matching_stock_input", read),
          redirect_stdout(sys.stderr)):
        try:
            run_szse(args, PairNativeExecution(), None)
        except BlockProbed:
            pass
    if len(candidate) != 1 or len(input_tables) != 3:
        raise ValueError("formal stock did not expose one bounded seq_both scoring batch")
    return {**candidate[0], "input_tables": input_tables}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    compiler = sub.add_parser("build")
    compiler.add_argument("--build", type=Path, required=True)
    compiler.add_argument("--compiler", default="g++")
    compiler.add_argument("--svml-source", type=Path, required=True)
    check = sub.add_parser("compare")
    for name in ("build", "output"):
        check.add_argument("--"+name, type=Path, required=True)
    check.add_argument("--date")
    check.add_argument("--code")
    check.add_argument("--math-backend", choices=MATH_BACKENDS, default="scalar")
    check.add_argument("--synthetic-powered", action="store_true")
    for name in ("runtime", "hot", "parameter-sources"):
        check.add_argument("--"+name, type=Path)
    args = parser.parse_args()
    args.build = args.build.resolve()
    if args.action == "build":
        build(args.build, args.compiler, args.svml_source)
        return
    if args.output.exists():
        raise FileExistsError("comparison output already exists")
    if args.math_backend == "numpy_svml":
        from numpy._core import _multiarray_umath
        if np.__version__ != "2.4.6" or not _multiarray_umath.__cpu_features__.get("AVX512_SKX"):
            raise ValueError("SVML probe requires the frozen NumPy 2.4.6 AVX512_SKX dispatch")
    manifest = json.loads((args.build / "BUILD.json").read_bytes())
    if (manifest["revision"] != revision() or
            manifest["binary_sha256"] != {name: sha256(args.build / name) for name in (LIBRARY, EXECUTABLE)}):
        raise ValueError("score probe build identity differs")
    check_comparison()
    args_dict = dict(date=args.date, code=args.code)
    if any((args.date, args.code, args.runtime, args.hot)):
        if not all((args.date, args.code, args.runtime, args.hot)) or args.hot.exists():
            parser.error("real-stock mode needs --date, --code, --runtime and a new --hot")
        if args.synthetic_powered:
            parser.error("--synthetic-powered applies to the synthetic block")
        from algobench.formal_factor_resources import observe_scope_resources
        observed = observe_scope_resources()
        if observed["cpu_cores"] != 16 or observed["memory_max_bytes"] != 100*1024**3:
            raise ValueError("real-stock page reads require the account's 16-core/100 GiB guard")
        args.hot.mkdir(parents=True)
        args_dict["runtime_sha256"] = sha256(args.runtime)
        comparison = real_block(args)
    else:
        spec = PairScoreSignature("seq_both", .3, 40., .2, 2., 1., 1., 1., 1.)
        if args.synthetic_powered:
            from dataclasses import replace
            spec = replace(spec, p=.7, w_t=.6, w_q=1.2, w_p=.8)
        comparison = pair_block(synthetic_columns(), spec, args.build, args.math_backend)
    atomic_write_json(args.output, dict(
        schema_version="szse344-standalone-score-probe-v1", revision=revision(),
        numpy_version=np.__version__, build_sha256=sha256(args.build / "BUILD.json"),
        input_kind="real_production_candidate_block" if args.date else "synthetic",
        c_dependencies=dependencies(args.build / EXECUTABLE),
        raw_tables_persisted=False, **args_dict, **comparison,
    ))
    return 0 if comparison["standalone_against_A"]["exact"] and comparison["standalone_against_shared"]["exact"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

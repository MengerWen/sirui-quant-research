"""Validate SZSE raw page decoding and canonical event order without writing raw L2."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
from shutil import copyfile
import struct
import subprocess
import time

import _bootstrap
from _numpy_svml_sources import SVML_EXPM1, SVML_FILES, SVML_LOG, SVML_REVISION
from _szse344_cpp_page_core import NativePageCore, NativePageError
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc

from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_exactness import frame_exactness_identity, raw_stock_arrow_identity
from algobench.formal_pair_native import FROZEN_FLAGS
from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE, _dated_query_intervals
from algobench.ml.artifacts import atomic_write_json
from benchmark_production_pair_stock import read_matching_stock_input
from probe_szse344_cpp_score import dependencies, revision, sha256
from snapshot.events import EVENT_COLUMNS, build_event_stream
from snapshot.page_processing import arrow_column_types, stock_page_to_pandas
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "因子/algobench/experiments/szse344_cpp/page_core.cpp"
CLI_SOURCE = SOURCE.with_name("page_cli.cpp")
CLI_STREAM = (SOURCE.with_name("page_stock_stream.cpp"), SOURCE.with_name("page_stock_stream.hpp"))
ABI_HEADER = SOURCE.with_name("page_core.hpp")
REPLAY_SOURCES = (SOURCE.with_name("opening_replay.cpp"), SOURCE.with_name("opening_replay.hpp"))
F40_SOURCES = (SOURCE.with_name("opening_f40.cpp"), SOURCE.with_name("opening_f40.hpp"))
F40_MATCHING_SOURCES = (SOURCE.with_name("opening_f40_matching.cpp"), SOURCE.with_name("opening_f40_matching.hpp"),
                        SOURCE.with_name("opening_scored_orders.cpp"), SOURCE.with_name("opening_scored_orders.hpp"),
                        SOURCE.with_name("opening_attribution.cpp"), SOURCE.with_name("opening_attribution.hpp"))
SCIPY_LSAP_VERSION = "1.18.0"
ORDER_CONTEXT_SVML = SVML_EXPM1
SCIPY_LSAP_FILES = {
    "rectangular_lsap.cpp": "73d78155990732311a116bc04f7f64d874c0f3793172e9aab12a476cb3d15c2c",
    "rectangular_lsap.h": "12127316115bb13a2927e84f532d09428a86a5cbf8f41e9773f0c3e0e1293197",
    "LICENSE.txt": "221e59f5e910fd7f94e44f0dac77436a11338c285c6346232e4a850a50da0e94",
}
DEPTH_SOURCES = (SOURCE.with_name("opening_depth.cpp"), SOURCE.with_name("opening_depth.hpp"),
                 SOURCE.with_name("opening_math.hpp"))
DEPTH_SVML_FILES = {
    "LICENSE": SVML_FILES["LICENSE"],
    "linux/avx512/svml_z0_exp_d_ha.s": SVML_FILES["linux/avx512/svml_z0_exp_d_ha.s"],
    "linux/avx512/svml_z0_exp2_d_ha.s": "c7bee9116061694cc7b85ff6071333b3e36c9e25c6eb64ca9c6b54cbe2902022",
    **SVML_LOG,
}
CANCEL_LIFECYCLE_SOURCES = (SOURCE.with_name("opening_cancel_lifecycle.cpp"),
                            SOURCE.with_name("opening_cancel_lifecycle.hpp"))
PHASE_SOURCES = (SOURCE.with_name("opening_cancel_phase.cpp"), SOURCE.with_name("opening_cancel_phase.hpp"),
                 SOURCE.with_name("opening_window_states.cpp"), SOURCE.with_name("opening_window_states.hpp"))
POCKETFFT_REVISION = "33ae5dc94c9cdc7f1c78346504a85de87cadaa12"
POCKETFFT_FILES = {
    "pocketfft_hdronly.h": "50f4ddbe60432325f560c706b6f1c49f9e0949fc7f20ae6499f2299e37d9790c",
    "LICENSE.md": "a85ca13fdf90160b64a0698215868c13b74d835ad0a4e2ba44713b8c5058a056",
}
CANDIDATE_SOURCES = (SOURCE.with_name("opening_candidates.cpp"), SOURCE.with_name("opening_candidates.hpp"),
                     SOURCE.with_name("score_probe.hpp"),
                     ROOT / "因子/algobench/native/pair_svml_math.hpp", ROOT / "因子/algobench/native/pair_frozen_loop.hpp",
                     ROOT / "因子/algobench/native/pair_engine.cpp",
                     SOURCE.with_name("opening_chains.cpp"), SOURCE.with_name("opening_chains.hpp"),
                     SOURCE.with_name("opening_aggressive.cpp"), SOURCE.with_name("opening_aggressive.hpp"),
                     SOURCE.with_name("opening_impacts.cpp"), SOURCE.with_name("opening_impacts.hpp"),
                     SOURCE.with_name("opening_response_templates.cpp"), SOURCE.with_name("opening_response_templates.hpp"),
                     SOURCE.with_name("opening_numpy_tanh_coefficients.hpp"), SOURCE.with_name("NUMPY-TANH-LICENSE.txt"))
EXE = "szse344_page_probe"
LIBRARY = "libszse344_page_core.so"
TABLES = ("order", "trade", "cancel")
MAX_BYTES = 256 * 1024**2
EVENT_SCHEMA = pa.schema([
    (name, pa.timestamp("ns") if name == "ts"
     else pa.string() if name in ("evtype", "code", "side", "ord_type") else pa.int64())
    for name in EVENT_COLUMNS
])


def bundle_depth_dependencies(output, library, svml_source):
    """Keep the Arrow runtime, notices and frozen math inputs with the depth executable."""
    notices = library.parent.parent / f"pyarrow-{pa.__version__}.dist-info" / "licenses"
    identities = {}
    for name in ("LICENSE.txt", "NOTICE.txt"):
        target = output / ("ARROW-" + name)
        copyfile(notices / name, target)
        identities[target.name] = sha256(target)
    local_library = output / library.name
    copyfile(library, local_library)
    source = output / "numpy-svml"
    for name, digest in DEPTH_SVML_FILES.items():
        target = source / name
        target.parent.mkdir(exist_ok=True, parents=True)
        copyfile(svml_source / name, target)
        if sha256(target) != digest:
            raise ValueError("bundled depth math source identity differs")
    return local_library, source, identities


def build(output, compiler, *, with_candidates=False, svml_source=None, pocketfft_source=None,
          scipy_lsap_source=None, bundle_depth=False):
    if bundle_depth and (svml_source is None or with_candidates or pocketfft_source or scipy_lsap_source):
        raise ValueError("bundled depth requires only the frozen depth math sources")
    output.mkdir(parents=True, exist_ok=False)
    directory = Path(pa.get_library_dirs()[0]).resolve()
    libraries = sorted(directory.glob("libarrow.so.*"))
    if len(libraries) != 1:
        raise ValueError("the installed Arrow development files must include one versioned libarrow")
    library = libraries[0]
    bundled_notices = None
    if bundle_depth:
        library, svml_source, bundled_notices = bundle_depth_dependencies(output, library, svml_source)
    arrow_rpath = "$ORIGIN" if bundle_depth else str(directory)
    exe, core = output / EXE, output / LIBRARY
    argv = [compiler, *FROZEN_FLAGS, str(SOURCE),
            str(REPLAY_SOURCES[0]), str(F40_SOURCES[0]), str(DEPTH_SOURCES[0]), str(CANCEL_LIFECYCLE_SOURCES[0]),
            "-isystem", pa.get_include(), str(library), f"-Wl,-rpath,{arrow_rpath}",
            f"-Wl,-soname,{LIBRARY}", "-o", str(core)]
    if with_candidates:
        argv[1:1] = ["-DSZSE344_OPENING_CANDIDATES", *(str(path) for path in CANDIDATE_SOURCES
                       if path.suffix == ".cpp" and path.parent == SOURCE.parent)]
        copyfile(SOURCE.with_name("NUMPY-TANH-LICENSE.txt"), output / "NUMPY-TANH-LICENSE.txt")
    if pocketfft_source is not None and svml_source is None:
        raise ValueError("cancel phase requires the matching NumPy FFT and SVML dependencies")
    phase = svml = lsap = crypto = None
    if scipy_lsap_source is not None:
        import scipy
        scipy_lsap_source = scipy_lsap_source.resolve(strict=True)
        if (not with_candidates or not svml_source or scipy.__version__ != SCIPY_LSAP_VERSION
                or {name: sha256(scipy_lsap_source / name) for name in SCIPY_LSAP_FILES} != SCIPY_LSAP_FILES):
            raise ValueError("F40 assignment requires the frozen candidate and SciPy LSAP sources")
        argv[1:1] = ["-DSZSE344_F40_MATCHING", *(str(path) for path in F40_MATCHING_SOURCES if path.suffix == ".cpp"),
            "-isystem", str(scipy_lsap_source), str(scipy_lsap_source / "rectangular_lsap.cpp")]
        crypto = Path(subprocess.check_output([compiler, "-print-file-name=libcrypto.so"], text=True).strip()).resolve(strict=True)
        argv.append(str(crypto))
        lsap = dict(version=SCIPY_LSAP_VERSION, source=str(scipy_lsap_source), files=SCIPY_LSAP_FILES,
            sources={path.name: sha256(path) for path in F40_MATCHING_SOURCES})
        copyfile(scipy_lsap_source / "LICENSE.txt", output / "SCIPY-LSAP-LICENSE.txt")
    if svml_source is not None:
        svml_source = svml_source.resolve(strict=True)
        expected_files = dict(DEPTH_SVML_FILES)
        if with_candidates or pocketfft_source is not None:
            expected_files.update(SVML_FILES)
        if with_candidates:
            expected_files.update(ORDER_CONTEXT_SVML)
        files = {name: sha256(svml_source / name) for name in expected_files}
        if files != expected_files:
            raise ValueError("math sources differ from the frozen NumPy SVML inputs")
        argv[1:1] = ["-DSZSE344_DEPTH_SVML", *(str(svml_source / name) for name in files if name.endswith(".s"))]
        svml = dict(revision=SVML_REVISION, source="numpy-svml" if bundle_depth else str(svml_source), files=files)
    if pocketfft_source is not None:
        pocketfft_source = pocketfft_source.resolve(strict=True)
        if {name: sha256(pocketfft_source / name) for name in POCKETFFT_FILES} != POCKETFFT_FILES:
            raise ValueError("PocketFFT sources differ from the NumPy 2.4.6 submodule")
        libraries = sorted((Path(np.__file__).resolve().parents[1] / "numpy.libs").glob("libscipy_openblas64_*.so"))
        if np.__version__ != "2.4.6" or len(libraries) != 1:
            raise ValueError("cancel phase must link the frozen NumPy 2.4.6 OpenBLAS")
        blas = libraries[0]
        argv[1:1] = ["-DSZSE344_OPENING_PHASE", *(str(path) for path in PHASE_SOURCES if path.suffix == ".cpp"),
                     "-isystem", str(pocketfft_source)]
        argv.extend((str(blas), f"-Wl,-rpath,{blas.parent}"))
        phase = dict(source=str(pocketfft_source), revision=POCKETFFT_REVISION, files=POCKETFFT_FILES,
                     blas_path=str(blas), blas_sha256=sha256(blas),
                     cpp_sources={path.name: sha256(path) for path in PHASE_SOURCES})
        copyfile(pocketfft_source / "LICENSE.md", output / "POCKETFFT-LICENSE.md")
    started = time.perf_counter()
    cli_argv = [compiler, *(flag for flag in FROZEN_FLAGS if flag != "-shared"), str(CLI_SOURCE), str(CLI_STREAM[0]),
                str(core), "-Wl,-rpath,$ORIGIN", "-o", str(exe)]
    subprocess.run(argv, check=True)
    subprocess.run(cli_argv, check=True)
    atomic_write_json(output / "BUILD.json", dict(
        commands=[argv, cli_argv], compile_wall_seconds=time.perf_counter()-started,
        revision=revision(), source_sha256=sha256(SOURCE), executable_sha256=sha256(exe),
        library_sha256=sha256(core), cli_source_sha256=sha256(CLI_SOURCE), abi_sha256=sha256(ABI_HEADER),
        cli_stream_sha256={path.name: sha256(path) for path in CLI_STREAM},
        replay_source_sha256={path.name: sha256(path) for path in REPLAY_SOURCES},
        f40_source_sha256={path.name: sha256(path) for path in F40_SOURCES},
        depth_source_sha256={path.name: sha256(path) for path in DEPTH_SOURCES},
        cancel_lifecycle_source_sha256={path.name: sha256(path) for path in CANCEL_LIFECYCLE_SOURCES},
        depth_svml=svml,
        cancel_phase=phase,
        scipy_lsap=lsap,
        attribution_crypto=dict(path=str(crypto), sha256=sha256(crypto)) if crypto else None,
        candidate_source_sha256={path.name: sha256(path) for path in CANDIDATE_SOURCES} if with_candidates else {},
        compiler=subprocess.check_output([compiler, "--version"], text=True).splitlines()[0],
        arrow=dict(version=pa.__version__, path=library.name if bundle_depth else str(library), sha256=sha256(library)),
        **({"bundled_depth_notices": bundled_notices} if bundle_depth else {}),
        dependencies=dependencies(exe), library_dependencies=dependencies(core),
    ))


def run_page(driver, payload, options=(), *, timeout=60):
    if isinstance(driver, NativePageCore):
        return driver.run(payload, options[0], options[1:]) if options else driver.run(payload)
    return subprocess.run([str(driver), *options], input=payload, check=True,
                          stdout=subprocess.PIPE, timeout=timeout).stdout


def check_page_rejection(driver, payload, options=()):
    try:
        run_page(driver, payload, options, timeout=10)
    except NativePageError:
        return
    except subprocess.CalledProcessError as exc:
        if not exc.stdout:
            return
        raise ValueError("native decoder wrote a result before rejecting the page") from exc
    raise ValueError("native decoder accepted an invalid page")


def page_build(build_root, *, allow_ancestor=False):
    build_root = build_root.resolve(strict=True)
    manifest_path = build_root / "BUILD.json"
    manifest = json.loads(manifest_path.read_bytes())
    executable, core = build_root / EXE, build_root / LIBRARY
    candidates = manifest.get("candidate_source_sha256", {})
    if "bundled_depth_notices" in manifest:
        arrow = manifest["arrow"]
        if not re.fullmatch(r"libarrow\.so\.\d+(?:\.\d+)*", arrow["path"]) or manifest["depth_svml"]["source"] != "numpy-svml":
            raise ValueError("bundled depth dependency path differs")
        notices = {name: sha256(build_root / name) for name in ("ARROW-LICENSE.txt", "ARROW-NOTICE.txt")}
        if notices != manifest["bundled_depth_notices"]:
            raise ValueError("bundled Arrow license identity differs")
        arrow["path"] = str(build_root / arrow["path"])
        manifest["depth_svml"]["source"] = str(build_root / "numpy-svml")
        if not any(line.strip().startswith(f"{Path(arrow['path']).name} => {arrow['path']} ")
                   for line in dependencies(core)):
            raise ValueError("depth core must resolve its bundled Arrow runtime")
    current = revision()
    built = manifest["revision"]
    if built != current:
        if (not allow_ancestor or not re.fullmatch("[0-9a-f]{40}", built)
                or subprocess.run(["git", "merge-base", "--is-ancestor", built, current], cwd=ROOT).returncode != 0):
            raise ValueError("page decoder build revision differs")
    if (manifest["executable_sha256"] != sha256(executable)
            or manifest["library_sha256"] != sha256(core) or manifest["abi_sha256"] != sha256(ABI_HEADER)
            or manifest["cli_source_sha256"] != sha256(CLI_SOURCE)
            or manifest["cli_stream_sha256"] != {path.name: sha256(path) for path in CLI_STREAM}
            or manifest["source_sha256"] != sha256(SOURCE)
            or manifest["replay_source_sha256"] != {path.name: sha256(path) for path in REPLAY_SOURCES}
            or manifest["f40_source_sha256"] != {path.name: sha256(path) for path in F40_SOURCES}
            or manifest["depth_source_sha256"] != {path.name: sha256(path) for path in DEPTH_SOURCES}
            or manifest["cancel_lifecycle_source_sha256"] != {path.name: sha256(path) for path in CANCEL_LIFECYCLE_SOURCES}
            or candidates and candidates != {path.name: sha256(path) for path in CANDIDATE_SOURCES}
            or manifest["arrow"]["sha256"] != sha256(manifest["arrow"]["path"])):
        raise ValueError("page decoder build inputs or executable changed")
    cli_dependencies = dependencies(executable)
    if not any(line.strip().startswith(f"{LIBRARY} => {core} ") for line in cli_dependencies):
        raise ValueError("standalone decoder and Python binding must resolve the same shared core")
    return manifest, executable, core, cli_dependencies


def check_auxiliary_dependencies(manifest, *, phase=False):
    svml = manifest["depth_svml"]
    if (not svml or svml["revision"] != SVML_REVISION
            or any(svml["files"].get(name) != val for name, val in DEPTH_SVML_FILES.items())
            or {name: sha256(Path(svml["source"]) / name) for name in svml["files"]} != svml["files"]):
        raise ValueError("factor comparison requires the verified SVML build")
    if phase:
        fft = manifest["cancel_phase"]
        if (not fft or fft["revision"] != POCKETFFT_REVISION or fft["files"] != POCKETFFT_FILES
                or fft["cpp_sources"] != {path.name: sha256(path) for path in PHASE_SOURCES}
                or sha256(fft["blas_path"]) != fft["blas_sha256"]
                or {name: sha256(Path(fft["source"]) / name) for name in POCKETFFT_FILES} != POCKETFFT_FILES):
            raise ValueError("phase comparison requires the verified PocketFFT and OpenBLAS build")


def check_assignment_dependency(manifest):
    import scipy
    crypto = manifest.get("attribution_crypto")
    loaded = [line.split()[2] for line in manifest["library_dependencies"]
              if line.strip().startswith("libcrypto.so.") and " => " in line]
    if (not crypto or len(loaded) != 1 or Path(loaded[0]).resolve() != Path(crypto["path"])
            or sha256(loaded[0]) != crypto["sha256"]):
        raise ValueError("opening attribution requires the verified SHA-256 library")
    lsap = manifest.get("scipy_lsap")
    if (not lsap or lsap["version"] != scipy.__version__ or lsap["version"] != SCIPY_LSAP_VERSION
            or lsap["files"] != SCIPY_LSAP_FILES
            or lsap["sources"] != {path.name: sha256(path) for path in F40_MATCHING_SOURCES}
            or any(manifest["depth_svml"]["files"].get(name) != value for name, value in ORDER_CONTEXT_SVML.items())
            or {name: sha256(Path(lsap["source"]) / name) for name in SCIPY_LSAP_FILES} != SCIPY_LSAP_FILES):
        raise ValueError("F40 assignment comparison requires the verified dense solver")


class PageEnvelopeLimit(MemoryError):
    """The serialized stock exceeds one native page envelope."""


def typed_raw_table(frame, label, *, compact=False):
    names = FORMAL_L2_COLUMNS_BY_TABLE[label]
    fields = frame.column_names if isinstance(frame, pa.Table) else frame.columns
    if compact and label != "order" and "side" not in fields:
        names = tuple(name for name in names if name != "side")
    schema = pa.schema(arrow_column_types(names).items())
    if isinstance(frame, pa.Table):
        if not frame.schema.equals(schema, check_metadata=False):
            raise ValueError("raw Arrow stock schema differs from the native page schema")
        return frame
    return pa.Table.from_pandas(frame, schema=schema, preserve_index=False, nthreads=1)


def envelope(data, day, code, page_rows, *, channel_rows=(), input_multisets=None,
             numeric_hash=None, compact=False, record_identities=True, segments=False):
    from algobench.formal_exactness import frame_input_identities

    if not record_identities and input_multisets is not None:
        raise ValueError("multiset evidence needs stock input identities")
    if compact and channel_rows:
        raise ValueError("compact stock pages use the stock-local replay contract")
    version = b"SZPAGES3" if compact else b"SZPAGES2" if channel_rows else b"SZPAGES1"
    header = struct.pack("<8s6sq", version, code.encode("ascii"), pd.Timestamp(day).value)
    pieces = [header]
    payload_bytes = 0
    pages = {}
    identities = {}
    for kind in TABLES:
        frame = data[kind]
        table = typed_raw_table(frame, kind, compact=compact)
        arrow_identity = None
        if record_identities and isinstance(frame, pa.Table):
            if input_multisets is None:
                arrow_identity = raw_stock_arrow_identity(frame, numeric_hash=numeric_hash, stock_code=code)
            if arrow_identity is None:
                frame = stock_page_to_pandas(frame)
        if compact:
            # Verify stock ownership before omitting the grouping key.
            if len(table) and pc.all(pc.equal(table["code"], code), skip_nulls=False).as_py() is not True:
                raise ValueError("event lies outside the requested stock")
            drop = ["code", "side"] if kind != "order" and "side" in table.column_names else ["code"]
            table = table.drop(drop)
        batches = table.to_batches(max_chunksize=page_rows)
        sink = pa.BufferOutputStream()
        with pa.ipc.new_stream(sink, table.schema) as writer:
            for batch in batches:
                writer.write_batch(batch)
        stream = sink.getvalue()
        payload_bytes += stream.size
        if payload_bytes > MAX_BYTES:
            raise PageEnvelopeLimit("raw page probe exceeds the 256 MiB serialized limit")
        pieces.extend((struct.pack("<q", stream.size), stream))
        pages[kind] = len(batches)
        if not record_identities:
            continue
        if input_multisets is None:
            identities[kind] = arrow_identity if arrow_identity is not None else frame_exactness_identity(frame)
        else:
            identity = frame_input_identities(frame)
            identities[kind], input_multisets[kind] = identity["ordered"], identity["multiset"]
    if channel_rows:
        if payload_bytes + len(channel_rows)*40 > MAX_BYTES:
            raise MemoryError("channel evidence exceeds the serialized limit")
        pieces.extend((struct.pack("<q", len(channel_rows)),
                       *(struct.pack("<5q", *row) for row in channel_rows)))
    payload = tuple(pieces) if segments else b"".join(pieces)
    return payload, pages, identities


def check_frames(expected, actual):
    if not expected.schema.equals(actual.schema) or expected.num_rows != actual.num_rows:
        raise ValueError("native output schema or row count differs")
    for name in expected.column_names:
        left, right = expected[name].combine_chunks(), actual[name].combine_chunks()
        if not left.equals(right):
            first = next(index for index, (lhs, rhs) in enumerate(zip(left, right, strict=True))
                         if not lhs.equals(rhs))
            raise ValueError(f"first different canonical field: row {first}, field {name}")


def compare(exe, day, code, tables, page_rows):
    started = time.perf_counter()
    expected = pa.Table.from_pandas(
        build_event_stream(*(tables[name] for name in TABLES)), schema=EVENT_SCHEMA,
        preserve_index=False, nthreads=1,
    )
    reference_seconds = time.perf_counter()-started

    started = time.perf_counter()
    data, pages, identities = envelope(tables, day, code, page_rows)
    encode_seconds = time.perf_counter()-started

    started = time.perf_counter()
    output = run_page(exe, data)
    process_seconds = time.perf_counter()-started
    with pa.ipc.open_stream(output) as readback:
        actual = readback.read_all()
    check_frames(expected, actual)
    return dict(rows=actual.num_rows, pages=pages, ordered_schema_exact=True, input_tables=identities,
                payload_bytes=len(data), payload_sha256=hashlib.sha256(data).hexdigest(),
                output_sha256=hashlib.sha256(output).hexdigest(),
                reference_wall_seconds=reference_seconds, python_page_packing_seconds=encode_seconds,
                native_wall_seconds=process_seconds, raw_tables_persisted=False)


def synthetic(day, code):
    a = 2**53 + 17
    first = pd.Timestamp(day + " 09:30:00")
    last = pd.Timestamp(day + " 09:35:00")
    order = pd.DataFrame(
        [(a+1, 3, code, 100, 2.00105, first, "B", a+2, "L"),
         (a, 2, code, 10, 2.00115, first, None, a, None),
         (a, 2, code, 10, 2.00115, first, None, a, None),
         (a, 3, code, 100, 2.00105, last, "S", a+1, "L")],
        columns=FORMAL_L2_COLUMNS_BY_TABLE["order"],
    )
    trade = pd.DataFrame([(a, 2, code, 5, 2.00105, first, "S", a, a+1)],
                         columns=FORMAL_L2_COLUMNS_BY_TABLE["trade"])
    cancel = pd.DataFrame([(a, 2, code, 5, first, "B", a)],
                          columns=FORMAL_L2_COLUMNS_BY_TABLE["cancel"])
    return dict(order=order, trade=trade, cancel=cancel)


def stock_day(day, code, *, peers=()):
    from algobench.formal_factor_resources import observe_scope_resources
    resources = observe_scope_resources()
    if resources["cpu_cores"] != 16 or resources["memory_max_bytes"] != 100*1024**3:
        raise ValueError("real page reads require the account's 16-core/100 GiB guard")
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    )
    intervals = specs.consumer_required_time_intervals(["intraday_open5m_vwap0944_0945_v1"], build_labels=False)
    plan = QueryPlan.for_research(day, [code, *peers], tables=TABLES, columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
                                data_time_intervals_by_table=_dated_query_intervals(day, intervals))
    queries = []
    def record(row):
        queries.append(asdict(row))
    if peers:
        target = [item for item in iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=record) if item.code == code]
        if len(target) != 1:
            raise ValueError("bounded grouped query did not deliver exactly one target stock")
        frames, = target
    else:
        frames = read_matching_stock_input(plan, code=code, telemetry_sink=record)
    return {name: getattr(frames, name) for name in TABLES}, queries


def opening_reference_inputs(tables, day, channel_rows):
    from algobench.event_windows import canonicalize_event_block, split_event_windows
    from snapshot.replay.options import ReplayOptions, CUTOFF_REPLAY
    from snapshot.replay.szse import ChannelClosureEvidence, ReplayPlan

    cutoff = pd.Timestamp(day + " 09:35:00")
    raw = [tables[name].loc[tables[name].data_time.lt(cutoff)] for name in TABLES]
    options = ReplayOptions(CUTOFF_REPLAY, True)
    plan = ReplayPlan.from_tables(*raw, day=day, cutoff=cutoff,
        cancel_classification=options.cancel_classification, terminal_closure=options.terminal_closure)
    if channel_rows:
        channel = channel_rows[0][0]
        evidence = ChannelClosureEvidence({channel: np.asarray(
            [(seq, bid, ask) for _, seq, _, bid, ask in channel_rows], dtype=np.int64)},
            dict(source_day=day, cutoff_exclusive=cutoff))
        plan = plan.with_channel_closures(evidence)
    events = build_event_stream(*raw).rename(columns={"evtype": "etype", "price_i": "price_tick"})
    windows = split_event_windows(canonicalize_event_block(events))
    return options, plan, windows


def opening_reference(tables, day, channel_rows):
    from algobench.event_prestate_accel import build_event_prestate_with_depth_accelerated

    options, plan, windows = opening_reference_inputs(tables, day, channel_rows)
    frame = getattr(plan.classifications, "_columnar_frame", None)
    if frame is None:
        frame = pd.DataFrame.from_records([row._asdict() for row in plan.classifications.values()])
    classifications = frame.set_index("order_id")
    orders = plan.orders._columnar_frame.set_index("order_id")
    classes = classifications.loc[orders.index]
    rows = dict(order_id=orders.index.to_numpy())
    for name in ("initial_quantity", "initial_levels", "initial_messages", "initial_end_seq"):
        rows[name] = orders[name].to_numpy(np.int64)
    rows["initial_end_time_ns"] = orders.initial_end_time.to_numpy("datetime64[ns]").view(np.int64)
    rows["initial_block_contiguous"] = orders.initial_block_contiguous.to_numpy(np.int64)
    for name in ("automatic", "uncertain", "terminal_incomplete", "resting_price_tick", "published_remainder"):
        rows[name] = classes[name].to_numpy(np.int64)
    rows["removed_cancel_seq"] = pa.array(classes.removed_cancel_seq, type=pa.int64())
    rows["terminal_price_proof"] = np.asarray([
        {"opposite_empty": 1, "opposite_outside_limit": 2}.get(
            plan.terminal_price_proofs.get(oid, {}).get("reason"), 0) for oid in orders.index], np.int64)
    rows["channel_witness_seq"] = pa.array([plan.closure_proofs.get(oid) for oid in orders.index], type=pa.int64())
    rows["market_price"] = np.asarray([plan.market_prices.get(oid, 0) for oid in orders.index], np.int64)
    rows["label"] = pa.array(classes.label, type=pa.string())

    replay = build_event_prestate_with_depth_accelerated(
        windows, top_n=5, event_prestate_columns=(), emitted_event_legs=(),
        include_future=False, checkpoint_top_n=5, checkpoint_level_counts=True,
        replay_options=options, replay_plan=plan)
    if replay is None:
        raise ValueError("production checkpoint kernel unavailable for the replay sample")
    _, checkpoints = replay
    names = ("best_bid", "best_bid_qty", "second_bid", "best_ask", "best_ask_qty", "second_ask",
             "bid_top5_qty", "ask_top5_qty", "bid_top5_count", "ask_top5_count")
    book = dict(ts_ns=checkpoints.ts_ns, seq=checkpoints.seq)
    book.update(zip(names, checkpoints.values.T, strict=True))
    return {"opening-plan": pa.table(rows), "opening-book": pa.table(book)}


def compare_opening(exe, day, code, tables, page_rows, *, channel_rows=()):
    started = time.perf_counter()
    reference = opening_reference(tables, day, channel_rows)
    reference_seconds = time.perf_counter() - started
    started = time.perf_counter()
    payload, pages, identities = envelope(tables, day, code, page_rows, channel_rows=channel_rows)
    encode_seconds = time.perf_counter() - started
    output = {}
    for name, expected in reference.items():
        started = time.perf_counter()
        encoded = run_page(exe, payload, (name,))
        elapsed = time.perf_counter() - started
        with pa.ipc.open_stream(encoded) as readback:
            actual = readback.read_all()
        check_frames(expected, actual)
        output[name] = dict(rows=actual.num_rows, wall_seconds=elapsed,
                            sha256=hashlib.sha256(encoded).hexdigest())
    return dict(outputs=output, pages=pages, input_tables=identities,
                payload_bytes=len(payload), payload_sha256=hashlib.sha256(payload).hexdigest(),
                reference_wall_seconds=reference_seconds, python_page_packing_seconds=encode_seconds,
                raw_tables_persisted=False, channel_evidence_rows=len(channel_rows))


def synthetic_opening(exe, *, candidate_build=None, check_depth=False, check_phase=False,
                      check_score=False, check_lifecycle=False, check_fifo=False, full_match=False):
    day, code = "2026-03-19", "000001"

    def frames(orders, trades=(), cancels=()):
        schemas = (("seq", "order_id", "side", "qty", "price", "ord_type", "data_time"),
                   ("seq", "bid_id", "ask_id", "qty", "price", "side", "data_time"),
                   ("seq", "order_id", "side", "qty", "data_time"))
        raw = []
        for values, names in zip((orders, trades, cancels), schemas, strict=True):
            frame = pd.DataFrame(values, columns=names).assign(channel_no=1, code=code)
            frame["data_time"] = pd.to_datetime(day + " " + frame.data_time.astype(str), format="mixed")
            for name in set(names) & {"seq", "order_id", "bid_id", "ask_id", "qty"}:
                frame[name] = frame[name].astype(np.int64)
            raw.append(frame)
        return raw

    asks = [(1, 1, "S", 100, 10., "L", "09:29:00"),
            (2, 2, "S", 100, 10.01, "L", "09:29:00")]
    fills = [(4, 10, 1, 100, 10., "N", "09:30:00"),
             (5, 10, 2, 100, 10.01, "N", "09:30:00")]
    sweep = frames([*asks, (3, 10, "B", 300, 10.01, "L", "09:30:00"),
                    (6, 30, "B", 100, 0., "U", "09:30:01")], fills)
    market = frames([*asks, (3, 10, "B", 200, 0., "M", "09:30:00"),
                     (6, 30, "B", 100, 0., "U", "09:30:01")], fills[:1])
    cancelled_market = frames([*asks, (3, 10, "B", 200, 0., "M", "09:30:00")], fills[:1],
                              [(5, 10, "B", 100, "09:30:00")])
    end = [(1, 1, "S", 200, 10., "L", "09:29:00"),
           (2, 10, "B", 200, 10., "L", "09:34:59.900"),
           (4, 100, "S", 200, 10., "L", "09:35:00")]
    fill = [(3, 10, 1, 100, 10., "N", "09:34:59.900")]
    unresolved = frames(end, fill)
    proved_by_price = frames([(1, 1, "S", 100, 10., "L", "09:29:00"), *end[1:]], fill)
    own_best = frames([asks[0], (2, 10, "B", 200, 0., "U", "09:30:00")],
                     cancels=[(3, 10, "B", 200, "09:30:00")])
    replacement = frames([asks[0], (2, 10, "B", 300, 9.98, "L", "09:30:00"),
                          (3, 11, "B", 100, 9.98, "L", "09:30:00.030"),
                          (5, 12, "B", 300, 9.98, "L", "09:30:00.090"),
                          (6, 13, "B", 100, 9.98, "L", "09:30:00.070")],
                         cancels=[(4, 10, "B", 100, "09:30:00.040")])
    cases = {name: compare_opening(exe, day, code, dict(zip(TABLES, source, strict=True)), 1)
             for name, source in (("sweeping_limit", sweep), ("market_residual", market),
                                  ("cancelled_market", cancelled_market), ("cancelled_own_best", own_best),
                                  ("cutoff_unproved", unresolved), ("cutoff_proved_by_price", proved_by_price))}
    evidence = [(1, 4, pd.Timestamp(day + " 09:34:59.950").value, 10, 300),
                (1, 8, pd.Timestamp(day + " 09:34:59.990").value, 0, 0)]
    cases["cutoff_proved_by_channel"] = compare_opening(exe, day, code,
        dict(zip(TABLES, unresolved, strict=True)), 2, channel_rows=evidence)
    for table in unresolved:
        for name in ("seq", "bid_id", "ask_id", "order_id"):
            if name in table:
                table[name] += 2**53
    cases["wide_native_id"] = compare_opening(exe, day, code,
        dict(zip(TABLES, unresolved, strict=True)), 2)
    if check_fifo:
        for name, source in (("market_residual", market), ("sweeping_limit", sweep),
                             ("same_level_cancels", replacement), ("cutoff", unresolved)):
            cases["fifo_" + name] = compare_fifo(exe, day, code, dict(zip(TABLES, source, strict=True)), 2)
    if check_depth:
        match = frames([asks[0], (2, 10, "B", 100, 10., "L", "09:30:00"),
                        (4, 40, "S", 200, 10., "L", "09:31:00"),
                        (5, 11, "B", 200, 10., "L", "09:31:01")],
                       [(3, 10, 1, 100, 10., "N", "09:30:00"),
                        (6, 11, 40, 200, 10., "N", "09:31:01")])
        for name, source in (("matched_across_minutes", match), ("market", market),
                             ("cutoff", unresolved), ("cutoff_closes_by_price", proved_by_price),
                             ("no_visible_orders", own_best)):
            cases["depth_" + name] = compare_depth(exe, day, code, dict(zip(TABLES, source, strict=True)), 2)
    if check_phase or check_lifecycle:
        varied = frames([
            (1, 11, "B", 600, 9.99, "L", "09:30:00"),
            (2, 21, "S", 600, 10.01, "L", "09:30:00"),
            (3, 12, "B", 600, 9.99, "L", "09:30:00.050"),
            (4, 22, "S", 600, 10.01, "L", "09:30:00.100")], cancels=[
            (5, 11, "B", 100, "09:30:01.010"), (6, 21, "S", 100, "09:30:01.500"),
            (7, 12, "B", 100, "09:30:01.650"), (8, 21, "S", 100, "09:30:02.010"),
            (9, 11, "B", 100, "09:30:02.700"), (10, 22, "S", 100, "09:30:03.110")])
        if check_phase:
            for name, source in (("varied_cycles", varied), ("empty_age_window", market)):
                cases["phase_" + name] = compare_phase(exe, day, code, dict(zip(TABLES, source, strict=True)), 2)
        if check_lifecycle:
            late = frames([(1, 71, "B", 200, 9.99, "L", "09:34:59.010")],
                    cancels=[(2, 71, "B", 100, "09:34:59.300")])
            post_fill = frames([*asks, (3, 10, "B", 300, 10.01, "L", "09:30:00")],
                          fills, [(6, 10, "B", 100, "09:30:01.010")])
            for name, source in (("directions", varied), ("right_censored", late), ("post_fill", post_fill)):
                cases["cancel_lifecycle_" + name] = compare_cancel_lifecycle(exe, day, code,
                    dict(zip(TABLES, source, strict=True)), 2, scales=dict(theta_wall_seconds=0.3,
                        theta_events=40.0, theta_marketability_ticks=2.0, theta_bbo_ticks=2.0))

    def reject(source, channel_rows=()):
        payload, _, _ = envelope(dict(zip(TABLES, source, strict=True)), day, code, 1,
                                 channel_rows=channel_rows)
        check_page_rejection(exe, payload, ("opening-book",))

    reject(frames([asks[0], (1, 2, "S", 100, 10.01, "L", "09:29:00")]))
    reject(frames([asks[0]], cancels=[(2, 1, "S", 101, "09:30:00")]))
    reject(proved_by_price, [(2, 8, pd.Timestamp(day + " 09:34:59.990").value, 0, 0)])
    reject(proved_by_price, [(1, 8, pd.Timestamp(day + " 09:35:00").value, 0, 0)])
    if candidate_build is not None:
        from algobench.formal_candidate_gates import CandidateGateConfig
        from algobench.formal_pair_reducers import PairScoreSignature
        signature = (PairScoreSignature("seq_both", 0.3, 40.0, 0.2, 2.0, 0.7, 0.6, 1.2, 0.8,
                         theta_marketability_ticks=2.0) if check_score else None)
        for audit in (True, False):
            result = compare_candidates(exe, day, code, dict(zip(TABLES, replacement, strict=True)), 2,
                gate=CandidateGateConfig(), candidate_build=candidate_build, full_audit=audit,
                signature=signature, full_match=full_match)
            if not result["exhausted"] or not result["rows"]:
                raise ValueError("candidate fixture did not exercise a complete nonempty cursor")
            cases["candidates_full" if audit else "candidates_grouped"] = result
    return cases


def compare_numeric(name, lhs, rhs):
    if lhs.dtype == np.float64 and rhs.dtype == np.float64:
        match = (np.isnan(lhs) & np.isnan(rhs)) | (lhs.view(np.uint64) == rhs.view(np.uint64))
    else:
        match = lhs == rhs
    if not match.all():
        index = int(np.flatnonzero(~match)[0])
        raise ValueError(f"{name} differs at row {index}: {lhs[index]} != {rhs[index]}")


def compare_depth(exe, day, code, tables, page_rows):
    from algobench.depth_match_factors import aggregate_depth_match
    from algobench.depth_match_panel import project_depth_match_events
    from algobench.depth_match_registry import depth_match_columns

    started = time.perf_counter()
    options, plan, windows = opening_reference_inputs(tables, day, ())
    classified = project_depth_match_events(windows.canonical_block.frame, replay_options=options,
        replay_plan=plan, canonical_ordered=True)
    values, audit = aggregate_depth_match(classified)
    reference_seconds = time.perf_counter() - started
    expected = {}
    count_reasons = ("dependency_unknown", "book_unknown", "lag_state_unknown", "adjacent_order_unknown",
                     "initial_execution_unknown", "remainder_cancel_unknown")
    for i, name in enumerate(depth_match_columns()):
        side = name.rsplit("_", 1)[1]
        row = {"factor_index": i, "orders": audit["N"], "side_orders": audit[f"{side}_orders"],
               "observable": audit[f"{name}__observable"],
               **{reason: audit.get(f"{name}__reason__{reason}", 0) for reason in count_reasons},
               "value": values[name], "numerator": audit[f"{name}__numerator"],
               "entropy": audit.get(f"{name}__entropy", np.nan)}
        for field, value in row.items():
            expected.setdefault(field, []).append(value)
    return compare_factor_columns(exe, "opening-depth", day, code, tables, page_rows, expected,
                                  reference_seconds, orders=audit["N"])


def compare_formal_depth(build_root, day, code, tables):
    import os
    from unittest.mock import patch
    from algobench.formal_depth_source import DepthConsumer, QUERY_COLUMNS
    from snapshot.replay.options import ReplayOptions, CUTOFF_REPLAY
    from snapshot.scheduler import CodeDayInput

    item = CodeDayInput(date=day, code=code, **{name: frame.loc[:, list(QUERY_COLUMNS[name])]
                                               for name, frame in tables.items()})
    consumer = DepthConsumer(replay_options=ReplayOptions(CUTOFF_REPLAY, True))
    with patch("algobench.formal_opening_depth_native.opening_depth", return_value=None):
        started = time.perf_counter()
        reference = consumer(item).payload
        ref_time = time.perf_counter() - started
    identities = [frame_exactness_identity(pd.DataFrame([row]).sort_index(axis=1)) for row in reference[:2]]
    seconds = []
    with patch.dict(os.environ, {"SIRUI_SZSE_OPENING_BUILD": str(build_root.resolve())}):
        for _ in range(2):
            started = time.perf_counter()
            actual = consumer(item).payload
            seconds.append(time.perf_counter() - started)
            if actual[2].get("depth_engine") != "szse344_opening_depth":
                raise ValueError("formal consumer did not select the opening depth core")
            for expected, observed in zip(reference[:2], actual[:2], strict=True):
                if set(expected) != set(observed):
                    raise ValueError(f"formal depth fields differ: {set(expected) ^ set(observed)}")
                for name in expected.keys() - {"date", "code"}:
                    compare_numeric(name, np.asarray([expected[name]]), np.asarray([observed[name]]))
            if (actual[2]["input_hash"] != reference[2]["input_hash"]
                    or [frame_exactness_identity(pd.DataFrame([row]).sort_index(axis=1)) for row in actual[:2]] != identities):
                raise ValueError("formal depth input, panel or audit differs")
    return dict(input_rows=reference[2]["event_rows"], input_hash=reference[2]["input_hash"], orders=reference[1]["N"],
                panel_identity=identities[0], audit_identity=identities[1], python_seconds=ref_time,
                native_seconds=seconds, boundary="formal DepthConsumer on one fetched in-memory stock")


def compare_fifo(exe, day, code, tables, page_rows):
    from algobench.event_prestate_accel import build_event_prestate_with_depth_accelerated

    started = time.perf_counter()
    options, plan, windows = opening_reference_inputs(tables, day, ())
    legs = ("order", "trade_bid", "trade_ask", "cancel")
    fields = ("seq", "action_order_id", "event_leg", "qty_ahead_pre")
    prestate, _ = build_event_prestate_with_depth_accelerated(windows, top_n=1,
        event_prestate_columns=fields, emitted_event_legs=legs, include_future=False,
        replay_options=options, replay_plan=plan)
    expected = pa.table(dict(seq=prestate.seq.to_numpy(np.int64),
        action_order_id=prestate.action_order_id.to_numpy(np.int64),
        event_leg=prestate.event_leg.map(dict(zip(legs, range(len(legs)), strict=True))).to_numpy(np.int64),
        qty_ahead_pre=pa.array(prestate.qty_ahead_pre, type=pa.int64(), from_pandas=True)))
    reference_seconds = time.perf_counter() - started
    payload, pages, identities = envelope(tables, day, code, page_rows)
    started = time.perf_counter()
    encoded = run_page(exe, payload, ("opening-fifo",))
    native_seconds = time.perf_counter() - started
    with pa.ipc.open_stream(encoded) as stream:
        actual = stream.read_all()
    check_frames(expected, actual)
    return dict(rows=actual.num_rows, pages=pages, input_tables=identities,
        python_wall_seconds=reference_seconds, native_wall_seconds=native_seconds,
        output_sha256=hashlib.sha256(encoded).hexdigest(), raw_tables_persisted=False)


def compare_phase(exe, day, code, tables, page_rows):
    from types import SimpleNamespace
    from algobench.formal_cancel_source import CancellationConsumer
    from algobench.cancel_phase_registry import cancel_phase_columns
    from snapshot.replay.options import ReplayOptions, CUTOFF_REPLAY

    started = time.perf_counter()
    consumer = CancellationConsumer(replay_options=ReplayOptions(CUTOFF_REPLAY, True))
    reference = consumer(SimpleNamespace(date=day, code=code, **tables)).payload["results"]
    reference_seconds = time.perf_counter() - started
    expected = {}
    counts = ("eligible_orders", "cancel_orders", "cancel_events", "event_pair_weight",
        "cross_order_pair_weight", "nonempty_phase_bins_500ms", "nonempty_cycles_500ms",
        "cross_cycle_pair_weight_500ms", "nonempty_phase_bins_1000ms", "nonempty_cycles_1000ms",
        "cross_cycle_pair_weight_1000ms")
    for direction, side in enumerate(("buy", "sell")):
        factors, audit, _ = reference[side]
        for i, name in enumerate(cancel_phase_columns()):
            row = {"factor_index": i, "direction": direction, **{field: audit[field] for field in counts},
                   "value": factors[name], "n_eff": audit["n_eff"]}
            for field, value in row.items():
                expected.setdefault(field, []).append(value)
    return compare_factor_columns(exe, "opening-phase", day, code, tables, page_rows, expected,
        reference_seconds, events={side: reference[side][1]["cancel_events"] for side in ("buy", "sell")})


def compare_cancel_lifecycle(exe, day, code, tables, page_rows, *, scales):
    from types import SimpleNamespace
    from algobench import formal_scorers as scoring
    from algobench.formal_aggregation import AggregationContext, HorizonSpec, factor_observability
    from algobench.formal_engine import ScoreParameters
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.formal_factor_input import DEFAULT_FACTOR_INPUT_OPTIONS
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench.event_windows import split_event_windows

    started = time.perf_counter()
    options, plan, raw_windows = opening_reference_inputs(tables, day, ())
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    windows = split_event_windows(raw_windows.canonical_block, window_spec=window)
    replay = build_formal_event_replay(windows, mode="fused", replay_options=options, replay_plan=plan)
    prestate, lifecycle = replay.event_prestate, replay.lifecycle
    order_prestate = prestate[prestate.event_leg.eq("order")].set_index("action_order_id")
    quote = resolve_quote_tick_metadata(date=day, code=code)
    artifacts = SimpleNamespace(lifecycle=lifecycle, order_prestate=order_prestate, date=day, code=code,
        input_options=DEFAULT_FACTOR_INPUT_OPTIONS, quote_tick_metadata=quote, pair_stock_context=None)
    context = AggregationContext.from_lifecycle(lifecycle)
    wall = scales["theta_wall_seconds"]
    names = ("cancel_fraction", "cancel_urgency", "subhuman_latency_cancel", "subhuman_latency_cancel",
             "fleeting_unfilled", "near_touch_fleeting", "partial_fill_exit")
    contributions, observable = [], []
    for name, theta in zip(names, (wall, wall, 1., 3., wall, wall, wall), strict=True):
        params = ScoreParameters(theta_wall_seconds=theta, theta_events=scales["theta_events"],
            theta_bbo_ticks=scales["theta_bbo_ticks"],
            theta_marketability_ticks=scales["theta_marketability_ticks"], contract_version=2)
        score = getattr(scoring, "score_" + name)(artifacts, params).to_numpy(np.float64)
        observed = factor_observability(lifecycle.submit_ts, HorizonSpec(name, "submit_ts", theta),
                                         window_spec=window).to_numpy(bool)
        visible = np.isfinite(score) & observed & context.lifecycle_quality_mask
        observable.append(visible)
        contributions.append(np.where(visible, score, 0.0))
    matrix = np.column_stack(contributions)
    mask_matrix = np.column_stack(observable)
    expected = directional_reference(context, matrix, mask_matrix)
    reference_seconds = time.perf_counter() - started
    args = (wall, scales["theta_events"], scales["theta_bbo_ticks"], scales["theta_marketability_ticks"],
            quote.raw_units_per_tick)
    return compare_factor_columns(exe, "cancel-lifecycle", day, code, tables, page_rows, expected, reference_seconds,
                                  mode_args=tuple(map(str, args)), orders=int(context.window_count))


def directional_reference(context, matrix, mask_matrix):
    from algobench.formal_aggregation import reduce_count_directional_matrix

    aggregate = reduce_count_directional_matrix(context, matrix, minimum=-1., maximum=1.)
    expected = {}
    for direction, side, mask in ((0, "buy", context.buy_side_mask), (1, "sell", context.sell_side_mask)):
        mask = mask & context.count_base_mask
        numerator = np.sum(matrix[mask], axis=0, dtype=np.float64)
        known = np.sum(mask_matrix[mask], axis=0)
        for i, value in enumerate(getattr(aggregate, side)):
            row = dict(factor_index=i, direction=direction, denominator=int(context.window_count),
                       side_orders=int(mask.sum()), observable=int(known[i]), value=value, numerator=numerator[i])
            for field, number in row.items():
                expected.setdefault(field, []).append(number)
    return expected


def compare_factor_columns(exe, mode, day, code, tables, page_rows, expected, reference_seconds,
                           *, mode_args=(), metadata=None, **receipt):
    payload, pages, identities = envelope(tables, day, code, page_rows)
    started = time.perf_counter()
    encoded = run_page(exe, payload, (mode, *mode_args))
    native_seconds = time.perf_counter() - started
    with pa.ipc.open_stream(encoded) as decoded:
        actual = decoded.read_all()
    if actual.num_rows != len(expected["value"]) or actual.column_names != list(expected):
        raise ValueError(f"{mode} source schema differs from the frozen contract")
    if metadata is not None and actual.schema.metadata != {k.encode(): str(v).encode() for k, v in metadata.items()}:
        raise ValueError(f"{mode} scientific counts differ from the formal reference")
    for name, column in expected.items():
        compare_numeric(f"{mode} {name}", np.asarray(column), actual[name].combine_chunks().to_numpy())
    return dict(rows=actual.num_rows, pages=pages, input_tables=identities,
                python_wall_seconds=reference_seconds, native_wall_seconds=native_seconds,
                output_sha256=hashlib.sha256(encoded).hexdigest(), raw_tables_persisted=False, **receipt)


def candidate_reference_inputs(tables, day, code):
    from algobench.event_prestate_accel import build_event_prestate_with_depth_accelerated
    from algobench.formal_engine import _prepare_direct_pair_inputs
    from algobench.formal_pairing import _prepare_pair_tick_projection, _prepare_spread_lookup
    from algobench.formal_price_units import resolve_quote_tick_metadata

    options, plan, windows = opening_reference_inputs(tables, day, ())
    prestate, _ = build_event_prestate_with_depth_accelerated(windows, top_n=1,
        event_prestate_columns=("seq", "event_leg", "action_order_id", "best_bid_tick_pre",
            "best_ask_tick_pre", "amount_reference_price_tick_pre", "spread_ticks_pre", "qty"),
        emitted_event_legs=("order", "cancel"), include_future=False, replay_options=options, replay_plan=plan)
    _, prepared = _prepare_direct_pair_inputs(windows, prestate, materialize_lifecycle=False)
    orders, cancels, csr = prepared.orders, prepared.cancels, prepared.child_csr
    spreads = _prepare_spread_lookup(prestate).lookup(cancels.cancel_seq, orders.order_id[cancels.cancel_old_position])
    quote = resolve_quote_tick_metadata(date=day, code=code)
    ticks = _prepare_pair_tick_projection(orders, spreads, quote)
    return orders, cancels, csr, spreads, quote, ticks


def candidate_options(gate, quote, full_audit, limit=4096):
    return [str(gate.pair_horizon_nanoseconds),
        str(gate.event_horizon if gate.event_horizon is not None else -1), str(quote.raw_units_per_tick),
        str(gate.quantity_gate_fraction if gate.quantity_gate_fraction is not None else -1),
        str(gate.limit_price_gate_ticks if gate.limit_price_gate_ticks is not None else -1),
        str(int(full_audit)), str(limit)]


def opening_score_parameters(runtime):
    scales = runtime["parameters"]
    return {**scales, "theta_price": scales["theta_price_ticks"], "contract_version": 2}


def candidate_quantities(orders, cancels, cp, rp, flags):
    qty, cancelled, residual = orders.submit_qty[rp], cancels.cancel_event_qty[cp], cancels.remaining_before[cp]
    return np.stack(((qty + 1e-12) / (cancelled + 1e-12),
        (qty + 1e-12) / (residual + 1e-12), qty / np.where(flags & 1, cancelled, residual)))


def compare_candidates(exe, day, code, tables, page_rows, *, gate, candidate_build, full_audit,
                       signature=None, limit=4096, full_match=False, winner_reference=None):
    from algobench.formal_pair_native import PairNativeExecution, pair_native_execution, _signature_parameter
    from algobench.formal_pair_native_stock import NativeCandidateCursor, VALUE_NAMES, COUNT_NAMES

    started = time.perf_counter()
    orders, cancels, csr, spreads, quote, ticks = candidate_reference_inputs(tables, day, code)
    names = ("old_order_id", "cancel_seq", "new_order_id", "new_order_seq", "flags", "mode", *VALUE_NAMES)
    reference_columns = {name: [] for name in names}
    reference_counts = np.zeros(len(COUNT_NAMES), dtype=np.int64)
    log_inputs = []
    full_winners = {}
    timestamp_by_cancel = dict(zip(cancels.cancel_seq, cancels.cancel_ts_ns, strict=True)) if full_match else {}
    reference_rows = 0
    with pair_native_execution(PairNativeExecution(enabled=True, build_manifest=str(candidate_build))):
        cursor = NativeCandidateCursor(orders, cancels, csr,
            order_segments=np.zeros(len(orders), dtype=np.int64),
            cancel_segments=np.zeros(len(cancels), dtype=np.int64),
            cancel_spreads=spreads, tick_projection=ticks, config=gate,
            full_enumeration_audit=full_audit)
        try:
            while not cursor.finished and (full_match or reference_rows < limit):
                chunk = cursor.next(65536)
                cp, rp = chunk.cancel_positions, chunk.replacement_positions
                reference_counts += chunk.counts
                fields = (orders.order_id[cancels.cancel_old_position[cp]], cancels.cancel_seq[cp],
                          orders.order_id[rp], orders.submit_seq[rp], chunk.gate_flags, chunk.modes, *chunk.values)
                field_map = dict(zip(names, fields, strict=True))
                if signature is not None:
                    ratios = candidate_quantities(orders, cancels, cp, rp, chunk.gate_flags)
                    if full_match and len(cp):
                        observed, picks = reference_pair_scores(field_map, [ratios], signature)
                        for index in picks:
                            seq = field_map["cancel_seq"][index]
                            row = [field_map[k][index] for k in names[:4]]
                            row.extend((timestamp_by_cancel[seq], field_map["abs_delta_t_seconds"][index]))
                            row.extend(array[index] for array in observed.values())
                            rank = (-row[-1], row[5], row[3], row[2])
                            if seq not in full_winners or rank < full_winners[seq][0]:
                                if winner_reference is not None:
                                    row.append(field_map["directed_price_change_ticks"][index])
                                full_winners[seq] = (rank, row)
                        continue
                    log_inputs.append(ratios[:, :limit-reference_rows])
                if not full_match:
                    for name, column in field_map.items():
                        reference_columns[name].append(column[:limit-reference_rows])
                    reference_rows += min(len(cp), limit-reference_rows)
            reference_complete = cursor.finished and (full_match or reference_rows < limit)
        finally:
            cursor.close()
    python_seconds = time.perf_counter() - started

    data, pages, identities = envelope(tables, day, code, page_rows)
    mode = "opening-matched" if full_match else "opening-candidates" if signature is None else "opening-scored"
    command = [mode, *candidate_options(gate, quote, full_audit, limit)]
    if signature is not None:
        command.append(bytes(_signature_parameter(signature)).hex())
    started = time.perf_counter()
    encoded = run_page(exe, data, command, timeout=180 if full_match else 90)
    native_seconds = time.perf_counter() - started
    with pa.ipc.open_stream(encoded) as stream:
        actual = stream.read_all()
    exhausted = actual.schema.metadata[b"exhausted"] == b"1"
    counts = [int(value) for value in actual.schema.metadata[b"counts"].split(b",")]
    if full_match:
        if not exhausted or not reference_complete or not np.array_equal(counts, reference_counts):
            raise ValueError("full candidate window counts differ")
        if actual.num_rows != len(full_winners):
            raise ValueError("full candidate winner coverage differs")
        compare_full_winners(actual, full_winners)
        if winner_reference is not None:
            winner_reference.extend(row for _, row in full_winners.values())
        return dict(rows=actual.num_rows, candidates=counts[13], counts=dict(zip(COUNT_NAMES, counts, strict=True)),
                    exhausted=True, score_values_exact=True, input_tables=identities,
                    full_enumeration_audit=full_audit, output_sha256=hashlib.sha256(encoded).hexdigest(),
                    prepared_reference_wall_seconds=python_seconds, native_wall_seconds=native_seconds,
                    raw_tables_persisted=False)
    if (actual.num_rows != reference_rows or exhausted != reference_complete
            or len(counts) != len(COUNT_NAMES) or exhausted and not np.array_equal(counts, reference_counts)):
        raise ValueError("native candidate coverage or count differs from prepared reference")
    ordered = {name: np.concatenate(blocks) if blocks else np.empty(0) for name, blocks in reference_columns.items()}
    for name, lhs in ordered.items():
        rhs = actual[name].combine_chunks().to_numpy()
        compare_numeric("candidate " + name, lhs, rhs)
    score_receipt = None
    if signature is not None:
        score_receipt = check_scores(ordered, log_inputs, signature, actual)
    return dict(rows=actual.num_rows, exhausted=exhausted, counts=dict(zip(COUNT_NAMES, counts, strict=True)),
                full_enumeration_audit=full_audit, pages=pages, input_tables=identities,
                frozen_gate_hash=gate.config_hash, quote_tick_hash=quote.metadata_hash,
                output_sha256=hashlib.sha256(encoded).hexdigest(),
                prepared_reference_wall_seconds=python_seconds, native_wall_seconds=native_seconds,
                raw_tables_persisted=False, scores=score_receipt)


def reference_pair_score_inputs(columns, log_inputs):
    from algobench.formal_pair_native import _FLOAT_INPUTS
    values = {name: columns[name] for name in _FLOAT_INPUTS}
    ratios = np.concatenate(log_inputs, axis=1) if log_inputs else np.empty((3, 0))
    derived = np.abs(np.log(ratios))
    values.update(zip(_FLOAT_INPUTS[2:5], derived, strict=True))
    values["price_gate_lane"] = np.where(columns["flags"].astype(np.int64) & (1 << 6),
        "limit_tick", "special_or_marketable")
    values["sequence_mode"] = np.where(columns["mode"].astype(np.int64) & 1, "cancel_first", "replace_first")
    return values


def reference_pair_scores(columns, log_inputs, signature):
    from algobench.formal_pair_native import _COMPONENTS
    from algobench.formal_pairing import match_candidate_edges
    from probe_szse344_cpp_score import REFERENCE_SCORE, KEYS

    rows = len(columns["cancel_seq"])
    values = reference_pair_score_inputs(columns, log_inputs)
    expected = REFERENCE_SCORE(None, None, signature, projected_columns=values, component_cache={})
    fields = ("old_order_id", "cancel_seq", "new_order_id", "new_order_seq")
    frame = pd.DataFrame({dst: columns[src] for dst, src in zip(KEYS, fields, strict=True)})
    frame["edge_score"] = expected.array("edge_score")
    frame["abs_delta_t_seconds"] = values["abs_delta_t_seconds"]
    frame["offset"] = np.arange(rows)
    selected = match_candidate_edges(frame, mode="local_best")
    return {name: expected.array(name) for name in _COMPONENTS}, selected.offset.to_numpy(np.int64)


def check_scores(columns, log_inputs, signature, actual):
    rows = actual.num_rows
    scores, selected = reference_pair_scores(columns, log_inputs, signature)
    for name, values in scores.items():
        compare_numeric(name, values, actual[name].combine_chunks().to_numpy())
    winners = np.zeros(rows, dtype=bool)
    winners[selected] = True
    compare_numeric("winner", winners, actual["winner"].combine_chunks().to_numpy(zero_copy_only=False))
    return dict(rows=rows, winners=int(winners.sum()), signature=str(signature), score_values_exact=True)


def compare_full_winners(actual, expected):
    from algobench.formal_pair_native import _COMPONENTS
    keys = ("old_order_id", "cancel_seq", "new_order_id", "new_order_seq", "cancel_ts_ns")
    names = (*keys, "abs_delta_t_seconds", *_COMPONENTS)
    if tuple(actual.column_names) != names:
        raise ValueError("full candidate winner schema differs")
    rows = [expected[seq][1] for seq in sorted(expected)]
    order = np.argsort(actual["cancel_seq"].combine_chunks().to_numpy(), kind="stable")
    for i, name in enumerate(names):
        values = np.fromiter((row[i] for row in rows), dtype=np.int64 if name in keys else np.float64, count=len(rows))
        compare_numeric(name, values, actual[name].combine_chunks().to_numpy()[order])


def compare_f40_episodes(exe, day, code, tables, page_rows, *, runtime, candidate_comparison=False,
                         assignment_budget=0):
    from algobench.event_windows import split_event_windows
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.formal_structural_calibration import build_f40_trade_episodes

    started = time.perf_counter()
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    options, plan, raw = opening_reference_inputs(tables, day, ())
    windows = split_event_windows(raw.canonical_block, window_spec=window)
    replay = build_formal_event_replay(windows, mode="fused", replay_options=options, replay_plan=plan)
    gates = runtime["structural_calibration"]["parameter_groups"]["f40_matching_gates"]["values"]
    wall, event_gap = gates["episode_wall_seconds"], gates["episode_event_gate"]
    episodes, _, _ = build_f40_trade_episodes(replay.lifecycle, canonical_events=windows.canonical_block.frame,
        episode_wall_seconds=wall, episode_event_gap=event_gap)
    reference_seconds = time.perf_counter()-started
    payload, pages, identities = envelope(tables, day, code, page_rows)
    started = time.perf_counter()
    result = run_page(exe, payload, ("opening-f40-episodes", str(wall), str(event_gap)))
    native_seconds = time.perf_counter()-started
    with pa.ipc.open_stream(result) as stream:
        actual = stream.read_all()
    fields = ("episode_id", "order_id", "side", "price_tick", "end_ts", "end_seq", "consumed_qty")
    if actual.num_rows != len(episodes) or actual.column_names != list(fields):
        raise ValueError(f"F40 episodes axes differ: native={actual.num_rows}, reference={len(episodes)}")
    for name in fields:
        if name == "side":
            lhs = episodes[name].map({"B": 1, "S": -1}).to_numpy(np.int64)
        elif name == "end_ts":
            lhs = episodes[name].to_numpy("datetime64[ns]").view(np.int64)
        else:
            lhs = episodes[name].to_numpy(np.float64 if name == "consumed_qty" else np.int64)
        compare_numeric("F40 episode "+name, lhs, actual[name].combine_chunks().to_numpy())
    receipt = dict(rows=actual.num_rows, pages=pages, input_tables=identities,
        native_wall_seconds=native_seconds, python_wall_seconds=reference_seconds,
        output_sha256=hashlib.sha256(result).hexdigest(), episode_wall_seconds=wall, episode_event_gate=event_gap)
    if candidate_comparison:
        receipt["candidates"] = compare_f40_candidates(exe, day, code, payload, replay.lifecycle, episodes, runtime, window,
            assignment_budget=assignment_budget)
    return receipt


def compare_f40_candidates(exe, day, code, payload, lifecycle, episodes, runtime, window, *, assignment_budget):
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench.formal_structural_calibration import StructuralCalibrationParameters, build_f40_candidates

    started = time.perf_counter()
    scales = runtime["parameters"]
    groups = runtime["structural_calibration"]["parameter_groups"]
    gates = groups["f40_matching_gates"]["values"]
    params = StructuralCalibrationParameters(theta_wall_seconds=scales["theta_wall_seconds"],
        theta_events=scales["theta_events"], theta_qty=scales["theta_qty"], theta_price_ticks=scales["theta_price_ticks"],
        p=scales.get("p", 1.0), f40_episode_wall_seconds=gates["episode_wall_seconds"],
        f40_episode_event_gap=gates["episode_event_gate"], f40_search_wall_seconds=gates["search_wall_seconds"],
        f40_search_event_gap=gates["search_event_gate"], f40_price_upper_ticks=gates["price_upper_ticks"],
        lambda40=groups["lambda40"]["values"]["lambda40"])
    if params.p != 1.0:
        raise ValueError("F40 native linear candidate comparison requires frozen p=1")
    units = resolve_quote_tick_metadata(date=day, code=code).raw_units_per_tick
    limit = 4096
    names = ("episode_id", "episode_end_seq", "replacement_order_id", "replacement_submit_seq", "W")
    expected = {name: [] for name in ("side", *names)}
    counts = {}
    for side, label, code_sign in (("B", "buy", 1), ("S", "sell", -1)):
        emitted = 0

        def sample(batch):
            nonlocal emitted
            take = min(limit-emitted, len(batch["W"]))
            if take:
                emitted += take
                expected["side"].append(np.full(take, code_sign, np.int64))
                for name in names:
                    expected[name].append(batch[name][:take].copy())

        records, _ = build_f40_candidates(episodes[episodes.side.eq(side)], lifecycle[lifecycle.side.eq(side)],
            params, raw_units_per_tick=units, minimum_weight=params.lambda40, candidate_sink=sample)
        counts[f"{label}_eligible"] = records.attrs["full_candidate_count"]
        counts[f"{label}_positive"] = records.attrs["streamed_candidate_count"]
    reference_seconds = time.perf_counter()-started
    inputs = tuple(map(str, (params.f40_episode_wall_seconds, params.f40_episode_event_gap,
        int(params.f40_search_wall_seconds*1e9), params.f40_search_event_gap, units, params.f40_price_upper_ticks,
        params.theta_wall_seconds, params.theta_events, params.theta_price_ticks, params.theta_qty, params.lambda40)))
    options = ("opening-f40-candidates", *inputs, str(limit))
    started = time.perf_counter()
    output = run_page(exe, payload, options, timeout=180)
    elapsed = time.perf_counter()-started
    with pa.ipc.open_stream(output) as stream:
        actual = stream.read_all()
    if actual.column_names != list(expected) or actual.schema.metadata != {k.encode(): str(v).encode() for k, v in counts.items()}:
        raise ValueError(f"F40 complete candidate counts differ: native={actual.schema.metadata}, reference={counts}")
    for name, chunks in expected.items():
        observed = actual[name].combine_chunks().to_numpy()
        values = np.concatenate(chunks) if chunks else np.empty(0, observed.dtype)
        if len(values) != len(observed):
            raise ValueError(f"F40 candidate sample coverage differs for {name}")
        compare_numeric("F40 candidate " + name, values, observed)
    receipt = dict(rows=actual.num_rows, counts=counts, positive_prefix_rows_per_side=limit,
        python_wall_seconds=reference_seconds, native_wall_seconds=elapsed, output_sha256=hashlib.sha256(output).hexdigest())
    if assignment_budget:
        receipt["matching"] = compare_f40_matching(exe, payload, episodes, lifecycle, params, units,
            inputs, assignment_budget, window=window, length_scale=gates["theta40_L"])
    return receipt


def compare_f40_matching(exe, payload, episodes, lifecycle, parameters, units, inputs, budget, *, window, length_scale):
    from algobench.formal_aggregation import AggregationContext, HorizonSpec, factor_observability
    from algobench.formal_f40_stages import match_f40_sources, score_f40_paths

    started = time.perf_counter()
    expected, telemetry = match_f40_sources(episodes, lifecycle, parameters, raw_units_per_tick=units)
    scores, evidence = score_f40_paths(expected, episodes, lifecycle.order_id.to_numpy(np.int64), theta_length=length_scale)
    context = AggregationContext.from_lifecycle(lifecycle)
    anchors = lifecycle.set_index("order_id").submit_ts.copy()
    if not evidence.empty:
        evidence["anchor_ts"] = anchors.reindex(evidence.replacement_order_id).to_numpy()
        path_ends = evidence.groupby("path_id", sort=False).anchor_ts.max()
        for name in ("source_order_id", "replacement_order_id"):
            membership = evidence[["path_id", name]].drop_duplicates(name)
            anchors.loc[membership[name]] = path_ends.reindex(membership.path_id).to_numpy()
    horizon = HorizonSpec("f40", "chain_end_ts", parameters.theta_wall_seconds, p=parameters.p)
    visible = (factor_observability(anchors, horizon, window_spec=window).to_numpy(bool)
               & context.lifecycle_quality_mask)
    factors = directional_reference(context, np.where(visible, scores, 0.0)[:, None], visible[:, None])
    reference_seconds = time.perf_counter()-started
    horizon_ns = min(pd.Timedelta(seconds=horizon.horizon_seconds).value, 300_000_000_001)
    started = time.perf_counter()
    result = run_page(exe, payload, ("opening-f40-matching", *inputs, *map(str, (budget, length_scale, horizon_ns))),
                      timeout=240)
    elapsed = time.perf_counter()-started
    with pa.ipc.open_stream(result) as stream:
        packet = stream.read_all()
    if packet.num_rows != 1 or packet.column_names != ["matched", "f40"]:
        raise ValueError("F40 native assignment and factor output envelope differs")
    actual, rows = [pa.RecordBatch.from_struct_array(packet[name][0].values) for name in packet.column_names]
    metadata = {k.decode(): int(v) for k, v in packet.schema.metadata.items()}
    if metadata["eligible"] != telemetry["candidates"] or metadata["positive"] != telemetry["retained_candidates"]:
        raise ValueError("F40 full assignment graph counts differ")
    if len(expected) != actual.num_rows:
        raise ValueError(f"F40 global assignment cardinality differs: native={actual.num_rows}, reference={len(expected)}")
    if actual.column_names != ["episode_id", "episode_end_seq", "replacement_order_id", "replacement_submit_seq", "W"]:
        raise ValueError("F40 matched edge schema differs")
    for name in actual.column_names:
        dtype = np.float64 if name == "W" else np.int64
        compare_numeric("F40 matched " + name, expected[name].to_numpy(dtype), actual[name].to_numpy())
    if metadata["valid_paths"] != evidence.path_id.nunique():
        raise ValueError("F40 valid simple path count differs")
    if rows.num_rows != 2 or rows.column_names != [name for name in factors if name != "factor_index"]:
        raise ValueError("F40 direction output schema differs")
    for name in rows.column_names:
        compare_numeric("F40 direction " + name, np.asarray(factors[name]), rows[name].to_numpy())
    return dict(rows=actual.num_rows, factor_columns=rows.num_rows, graph=metadata, graph_budget_bytes=budget, native_wall_seconds=elapsed,
        python_wall_seconds=reference_seconds, output_sha256=hashlib.sha256(result).hexdigest())


def compare_market_impacts(exe, day, code, tables, page_rows):
    from algobench.event_windows import split_event_windows
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.formal_impacts import build_market_impacts, MARKET_IMPACT_STRENGTH_COLUMNS

    started = time.perf_counter()
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    options, plan, raw = opening_reference_inputs(tables, day, ())
    windows = split_event_windows(raw.canonical_block, window_spec=specs.factor_windows["open5m_v1"])
    replay = build_formal_event_replay(windows, mode="fused", replay_options=options, replay_plan=plan)
    reference = build_market_impacts(replay.event_prestate, replay_plan=plan)
    floats = (*MARKET_IMPACT_STRENGTH_COLUMNS, "normal_trade_qty", "visible_trade_depth", "short_volatility", "normal_volatility")
    ids = reference.trigger_order_ids
    arrays = dict(shock_seq=reference.shock_seq.to_numpy(np.int64),
        shock_ts=reference.shock_ts.to_numpy("datetime64[ns]").view(np.int64),
        shock_event_pos=reference.shock_event_pos.to_numpy(np.int64),
        shock_etype=reference.shock_etype.map({"order": 0, "trade": 1, "cancel": 2}).to_numpy(np.int64),
        response_side=reference.response_side.map({"B": 1, "S": -1}).to_numpy(np.int64),
        trigger_first=np.fromiter((x[0] for x in ids), dtype=np.int64, count=len(ids)),
        trigger_second=np.fromiter((x[1] if len(x) > 1 else 0 for x in ids), dtype=np.int64, count=len(ids)))
    arrays.update((name, reference[name].to_numpy(np.float64)) for name in floats)
    reference_seconds = time.perf_counter()-started
    payload, pages, identities = envelope(tables, day, code, page_rows)
    started = time.perf_counter()
    result = run_page(exe, payload, ("opening-impacts",), timeout=120)
    elapsed = time.perf_counter()-started
    with pa.ipc.open_stream(result) as stream:
        actual = stream.read_all()
    if actual.column_names != list(arrays):
        raise ValueError(f"market impact schema differs: native={actual.column_names}, reference={list(arrays)}")
    if actual.num_rows != len(reference):
        compare_numeric("market impact sequence prefix", arrays["shock_seq"][:actual.num_rows],
                        actual["shock_seq"].combine_chunks().to_numpy()[:len(reference)])
        raise ValueError(f"market impact rows differ: native={actual.num_rows}, reference={len(reference)}")
    for name, values in arrays.items():
        compare_numeric("market impact " + name, values, actual[name].combine_chunks().to_numpy())
    return dict(rows=actual.num_rows, pages=pages, input_tables=identities,
        peak_stream_bytes=len(result), native_wall_seconds=elapsed, python_wall_seconds=reference_seconds,
        output_sha256=hashlib.sha256(result).hexdigest())


def compare_aggressive_factors(exe, day, code, tables, page_rows, *, runtime):
    from types import SimpleNamespace
    from algobench.event_windows import split_event_windows
    from algobench.formal_aggregation import AggregationContext, factor_observability
    from algobench.formal_chains import aggressive_observation_spec
    from algobench.formal_engine import ScoreParameters
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.formal_scorers import _aggressive_cluster_artifact, score_aggressive_burst, score_child_execution_sequence
    from algobench.formal_scoring_workspace import ScoringWorkspace

    started = time.perf_counter()
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    options, plan, raw = opening_reference_inputs(tables, day, ())
    windows = split_event_windows(raw.canonical_block, window_spec=window)
    replay = build_formal_event_replay(windows, mode="fused", replay_options=options, replay_plan=plan)
    lifecycle = replay.lifecycle
    context = AggregationContext.from_lifecycle(lifecycle)
    artifacts = SimpleNamespace(lifecycle=lifecycle, event_prestate=replay.event_prestate, pair_stock_context=None)
    params = ScoreParameters.from_mapping(opening_score_parameters(runtime))
    if params.p != 1.0:
        raise ValueError("the adjacent aggressive cluster factors require frozen p=1")
    contributions, observable = [], []
    with ScoringWorkspace(matrix_scoring=True).activate():
        cluster = _aggressive_cluster_artifact(artifacts, params, specification_id="f26_adjacent_v2")
        for name, scorer in (("f26_adjacent_v2", score_aggressive_burst),
                             ("f27_adjacent_v2", score_child_execution_sequence)):
            output = scorer(artifacts, params, specification_id=name)
            values = output.scores.reindex(lifecycle.order_id).to_numpy(np.float64)
            anchors = output.horizon_anchors.reindex(lifecycle.order_id)
            observed = factor_observability(anchors, aggressive_observation_spec(name, params), window_spec=window)
            visible = np.isfinite(values) & observed.to_numpy(bool) & context.lifecycle_quality_mask
            observable.append(visible)
            contributions.append(np.where(visible, values, 0.0))
    expected = directional_reference(context, np.column_stack(contributions), np.column_stack(observable))
    counts = dict(aggressive_orders=len(cluster.nodes), clusters=len(cluster.clusters))
    mode_args = tuple(map(str, (params.theta_wall_seconds, params.theta_events, params.theta_qty,
                                params.c_depth_consumption, params.c_state_response_ratio, params.theta_chain_length)))
    return compare_factor_columns(exe, "opening-aggressive", day, code, tables, page_rows, expected,
        time.perf_counter()-started, mode_args=mode_args, metadata=counts, cluster_counts=counts)


def compare_window_states(exe, day, code, tables, page_rows, *, runtime):
    from algobench.event_windows import split_event_windows
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench.formal_window_states_v2 import build_window_states_v2

    started = time.perf_counter()
    factor_specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    options, plan, raw = opening_reference_inputs(tables, day, ())
    windows = split_event_windows(raw.canonical_block, window_spec=factor_specs.factor_windows["open5m_v1"])
    replay = build_formal_event_replay(windows, mode="fused", replay_options=options, replay_plan=plan)
    scope = json.loads((ROOT / "因子/algobench/configs/open5m_corrected_344_scope_v3.json").read_bytes())
    inventory = scope["dependency_inventory"]["retained_window_states"]
    tick = resolve_quote_tick_metadata(date=day, code=code).raw_units_per_tick
    lambda_rv = runtime["structural_calibration"]["parameter_groups"]["lambda_RV"]["values"]["lambda_RV"]
    expected = build_window_states_v2(replay.event_prestate, lambda_rv=lambda_rv, bid_depth_scale=None,
        ask_depth_scale=None, raw_units_per_tick=tick, state_ids=inventory)
    reference_time = time.perf_counter() - started
    payload, pages, identities = envelope(tables, day, code, page_rows)
    started = time.perf_counter()
    result = run_page(exe, payload, ("opening-window-states", str(tick), str(lambda_rv)), timeout=120)
    native_time = time.perf_counter() - started
    with pa.ipc.open_stream(result) as stream:
        actual = stream.read_next_batch()
    if actual.column_names != ["value", "observed"] or actual.num_rows != len(inventory):
        raise ValueError("opening window state schema differs from scope v3")
    metadata = {name.decode(): int(value) for name, value in actual.schema.metadata.items()}
    for name, count in metadata.items():
        if count != expected.telemetry.get(name, 0):
            raise ValueError(f"opening window state {name} differs: native={count}, reference={expected.telemetry.get(name, 0)}")
    for i, name in enumerate(inventory):
        compare_numeric(name + " coverage", np.array(expected.coverage[i:i+1]),
                        np.array(actual["observed"][i:i+1].to_pylist(), dtype=bool))
        compare_numeric(name, np.array(expected.values[i:i+1]), actual["value"][i:i+1].to_numpy())
    return dict(rows=len(inventory), values=dict(zip(inventory, expected.values.tolist(), strict=True)),
        observed=dict(zip(inventory, expected.coverage.tolist(), strict=True)), counts=metadata, pages=pages,
        input_tables=identities, native_wall_seconds=native_time, python_wall_seconds=reference_time,
        output_sha256=hashlib.sha256(result).hexdigest())


def compare_order_contexts(exe, day, code, tables, page_rows, *, runtime, candidate_build):
    from dataclasses import replace

    from algobench.event_windows import split_event_windows
    from algobench.formal_aggregation import AggregationContext, HorizonSpec, factor_observability
    from algobench.formal_contexts import build_order_context_matrix
    from algobench.formal_engine import ScoreParameters, SharedArtifacts
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.formal_impacts import build_market_impacts
    from algobench.formal_pair_native import PairNativeExecution, pair_native_execution
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench.formal_response_engine import build_pair_stock_context
    from algobench.formal_scorers import score_depth_consuming, score_instant_fill_fraction, score_multi_level_sweep
    from algobench.formal_scoring_workspace import ScoringWorkspace
    from algobench.formal_structural_binding import resolve_stock_structural_scales, validate_structural_binding

    started = time.perf_counter()
    factor_specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = factor_specs.factor_windows["open5m_v1"]
    options, plan, raw = opening_reference_inputs(tables, day, ())
    windows = split_event_windows(raw.canonical_block, window_spec=window)
    replay = build_formal_event_replay(windows, mode="fused", replay_options=options, replay_plan=plan)
    lifecycle, prestate = replay.lifecycle, replay.event_prestate
    quote = resolve_quote_tick_metadata(date=day, code=code)
    binding = validate_structural_binding(runtime["structural_calibration"])
    if binding["content_sha256"] != runtime["structural_calibration_content_sha256"]:
        raise ValueError("order contexts require the actual frozen structural binding")
    depth = resolve_stock_structural_scales(binding, code, date=day)["depth_scale"]
    params = ScoreParameters.from_mapping(opening_score_parameters(runtime))
    artifacts = SharedArtifacts(code=code, date=day, lifecycle=lifecycle, event_prestate=prestate,
        order_prestate=prestate[prestate.event_leg.eq("order")].set_index("action_order_id"), pair_candidates=None,
        quote_tick_metadata=quote, market_impacts=build_market_impacts(prestate, replay_plan=plan), factor_window_spec=window)
    artifacts = replace(artifacts, pair_stock_context=build_pair_stock_context(artifacts, include_responses=False))
    aggregation = AggregationContext.from_lifecycle(lifecycle)
    horizon = HorizonSpec("order_context_diagnostic", "submit_ts", params.theta_wall_seconds, p=params.p)
    active = (factor_observability(lifecycle.submit_ts, horizon, window_spec=window).to_numpy(bool)
              & aggregation.lifecycle_quality_mask)
    diagnostics = {}
    with ScoringWorkspace(matrix_scoring=True).activate(), pair_native_execution(
            PairNativeExecution(enabled=True, build_manifest=str(candidate_build))):
        for name, scorer in (("f23_instfill_c", score_instant_fill_fraction), ("f24_depth_c", score_depth_consuming),
                             ("f25_sweep_c", score_multi_level_sweep)):
            scores = scorer(artifacts, params).reindex(lifecycle.order_id).to_numpy(np.float64)
            diagnostics[name] = np.where(active & np.isfinite(scores), scores, 0.0)
    expected = build_order_context_matrix(lifecycle, artifacts.order_prestate, prestate,
        market_impacts=artifacts.market_impacts, diagnostic_scores=diagnostics, tick_size=quote.raw_units_per_tick,
        depth_scale=depth, marketability_scale_ticks=params.theta_marketability_ticks,
        book_decay_ticks=params.theta_bbo_ticks, window_spec=window)
    reference_time = time.perf_counter() - started
    config = (quote.raw_units_per_tick, depth, params.theta_marketability_ticks, params.theta_bbo_ticks,
              params.theta_wall_seconds, params.theta_events, params.p, params.c_depth_consumption, params.c_level_span)
    payload, pages, identities = envelope(tables, day, code, page_rows)
    started = time.perf_counter()
    result = run_page(exe, payload, ("opening-order-contexts", *map(str, config)), timeout=180)
    native_time = time.perf_counter() - started
    with pa.ipc.open_stream(result) as stream:
        actual = stream.read_next_batch()
    if actual.num_rows != len(expected.order_ids) or actual.num_columns != 1 + 2 * len(expected.ids):
        raise ValueError("opening order context dimensions differ from the registered matrix")
    compare_numeric("order context order id", expected.order_ids, actual["order_id"].to_numpy())
    for i, name in enumerate(expected.ids):
        observed = np.asarray(actual[f"observed_{i}"].to_numpy(zero_copy_only=False), dtype=bool)
        compare_numeric(name + " coverage", expected.coverage[:, i], observed)
        compare_numeric(name, expected.values[:, i], actual[f"value_{i}"].to_numpy())
    old_result = run_page(exe, payload, ("opening-order-contexts", *map(str, (*config[:2], 1.0, *config[3:]))),
                          timeout=180)
    with pa.ipc.open_stream(old_result) as stream:
        old = stream.read_next_batch()
    compare_numeric("F63 reference scale order id", expected.order_ids, old["order_id"].to_numpy())
    scale = expected.scale_comparison
    passive, aggressive = (expected.ids.index(name) for name in ("x06_passive_neartouch", "x15_aggressive"))
    for version, batch in (("old", old), ("new", actual)):
        context = batch[f"value_{passive}"].to_numpy()
        coverage = batch[f"observed_{passive}"].to_numpy(zero_copy_only=False)
        marketability = batch[f"value_{aggressive}"].to_numpy()
        observed = batch[f"observed_{aggressive}"].to_numpy(zero_copy_only=False)
        compare_numeric(f"F63 {version} context", scale[version + "_context"], context)
        compare_numeric(f"F63 {version} coverage", scale[version + "_coverage"], coverage)
        compare_numeric(f"F63 {version} marketability", scale[version + "_marketability"],
                        np.where(observed, marketability, np.nan))
    return dict(orders=actual.num_rows, context_columns=len(expected.ids), pages=pages, input_tables=identities,
        depth_scale=depth, coverage=expected.telemetry["coverage_by_context"], native_wall_seconds=native_time,
        python_wall_seconds=reference_time, output_sha256=hashlib.sha256(result).hexdigest(),
        f63_scale_comparison=dict(reference_scale=1.0, current_scale=params.theta_marketability_ticks,
            orders=len(expected.order_ids), changed_contexts=int(np.count_nonzero(scale["old_context"] != scale["new_context"])),
            reference_scale_sha256=hashlib.sha256(old_result).hexdigest()))


OPENING_MAXIMUM_GROUPS = ("all", "L", "P", "C", "R")
OPENING_MAXIMUM_SIDES = {1: "buy", -1: "sell", 0: "unknown"}
OPENING_MAXIMUM_FIELDS = ("order_count", "observable_count", "positive_count", "order_winner_sha256")


def decode_opening_attribution(packet):
    rows = pa.RecordBatch.from_struct_array(packet["order_maxima"][0].values).to_pylist()
    if [(row["group"], row["side"]) for row in rows] != [
            (i, side) for i in range(len(OPENING_MAXIMUM_GROUPS)) for side in OPENING_MAXIMUM_SIDES]:
        raise ValueError("opening order maxima schema or order differs")
    return {(OPENING_MAXIMUM_GROUPS[row["group"]], OPENING_MAXIMUM_SIDES[row["side"]]):
        {name: row[name] for name in OPENING_MAXIMUM_FIELDS} for row in rows}


def reference_opening_attribution(directional):
    return {(group, side): {name: row[name] for name in OPENING_MAXIMUM_FIELDS}
        for group, audit in directional.items() for side, row in audit["by_side"].items()}


def compare_opening_attribution(native, expected):
    if native.keys() != expected.keys():
        raise ValueError("native and formal order maxima use different axes")
    return [dict(group=group, side=side, reference=expected[group, side], native=row)
        for (group, side), row in native.items() if row != expected[group, side]]


def explain_scored_orders(day, code, tables, orders, stock, *, runtime_path, gate, window, hot_root, config,
                          order_maxima=None):
    from unittest.mock import patch

    from algobench import formal_engine
    from algobench.config import load_config
    from algobench.formal_corrected344_manifest import CURRENT_METHOD_SCOPE
    from algobench.formal_f40_execution import F40Execution
    from algobench.formal_model328_manifest import load_feature_registry
    from algobench.formal_panel import FormalPanelConsumer
    from algobench.replay_options import CUTOFF_REPLAY, ReplayOptions
    from snapshot.scheduler import CodeDayInput

    collected = {}
    reference_maxima = {}
    original = formal_engine.build_formal_proxy_bank

    def capture(**options):
        if collected:
            raise ValueError("unexpected repeated A stock reduction")
        collected.update(options)
        result = original(**options)
        if order_maxima is not None:
            reference_maxima.update(result.telemetry["mechanism_audit"]["directional_maxima"])
        return result

    consumer = FormalPanelConsumer(cfg=load_config(config), output_root=hot_root / "engine",
        preregister_path=load_feature_registry(CURRENT_METHOD_SCOPE).path,
        feature_manifest_path=CURRENT_METHOD_SCOPE, frozen_parameters_path=runtime_path, phase="evaluation",
        train_artifact_mode="sufficient", pair_scoring_mode="stream", event_replay_mode="fused",
        response_execution_mode="optimized", stock_scoring_mode="matrix", order_audit_storage="summary",
        share_depth_replay=True, derived_scratch_root=hot_root / "derived", derived_run_id="reference-diagnostics",
        window_spec=window, candidate_gate_config=gate.gate, frozen_gate_bundle_hash=gate.bundle_sha256,
        replay_options=ReplayOptions(CUTOFF_REPLAY, True),
        f40_resources=F40Execution(matching_lock=str(hot_root / "matching.lock"), candidate_memory_bytes=1024**3,
                                  business_revision=revision()))
    with patch.object(formal_engine, "build_formal_proxy_bank", capture):
        reference = consumer(CodeDayInput(date=day, code=code, **tables)).payload["row"].iloc[0]
    matrix = collected["scorer_scores"]
    aliases = orders.column_names[4:]
    compare_numeric("A lifecycle order ids", matrix.order_ids, orders["order_id"].to_numpy())
    values = orders.select(aliases).to_pandas().to_numpy(np.float64)
    expected = matrix.contributions[:, [matrix.column_index[name] for name in aliases]]
    low, high = (orders[name].to_numpy() for name in ("observed_low", "observed_high"))
    actual_mask = np.column_stack([((low if i < 64 else high) >> (i % 64)) & 1 for i in range(len(aliases))]).astype(bool)
    expected_mask = matrix.available[:, [matrix.column_index[name] for name in aliases]]
    differences = {}
    for i, name in enumerate(aliases):
        mask_delta = np.flatnonzero(actual_mask[:, i] != expected_mask[:, i])
        value_delta = np.flatnonzero(values[:, i].view(np.uint64) != expected[:, i].view(np.uint64))
        if not len(mask_delta) and not len(value_delta):
            continue
        differences[name] = dict(mask_differences=len(mask_delta), value_differences=len(value_delta), examples=[
            dict(order_id=int(matrix.order_ids[j]), reference=float(expected[j, i]), native=float(values[j, i]),
                 reference_mask=bool(expected_mask[j, i]), native_mask=bool(actual_mask[j, i]))
            for j in np.union1d(mask_delta, value_delta)[:4]])
    old_columns = sorted(set(stock.index) & set(reference.index) - {"date", "code"})
    expected_panel = stock[old_columns].to_numpy(np.float64)
    replayed_panel = reference[old_columns].to_numpy(np.float64)
    panel_same = ((np.isnan(expected_panel) & np.isnan(replayed_panel))
                  | (expected_panel.view(np.uint64) == replayed_panel.view(np.uint64)))
    maxima_differences = None
    if order_maxima is not None:
        maxima_differences = compare_opening_attribution(order_maxima, reference_opening_attribution(reference_maxima))
    return dict(registered_scorers=len(matrix.names), orders=len(matrix.order_ids), per_order_differences=differences,
        order_maxima_differences=maxima_differences,
        reference_panel_columns=len(old_columns), reference_panel_differences=[
            name for name, same in zip(old_columns, panel_same, strict=True) if not same])


def prepare_opening_stock_options(runtime, gate, *, proxies=False, purposes=False, structural_binding=None):
    """Freeze the common option segments for a run and bind only per-stock fields."""
    from dataclasses import replace

    from algobench.formal_aggregation import HorizonSpec
    from algobench.formal_engine import ScoreParameters
    from algobench.formal_pair_native import _signature_parameter
    from algobench.formal_pair_reducers import PairScoreSignature
    from algobench.formal_response_templates import THETA_MARKETABILITY_TICKS, THETA_PRICE_TICKS
    from algobench.formal_structural_binding import resolve_stock_structural_scales, validate_structural_binding


    groups = runtime["structural_calibration"]["parameter_groups"]
    params = ScoreParameters.from_mapping(opening_score_parameters(runtime),
        registered_sequence="seq_both", registered_matching="match_local_best")
    standard = PairScoreSignature.from_parameters(params, include_price=True)
    unpriced = replace(standard, include_price=False)
    cancelled = replace(standard, quantity_component="cancelled", quantity_gate_fraction=.1)
    residual = replace(standard, quantity_component="residual", quantity_gate_fraction=.1)
    packed = [bytes(_signature_parameter(signature)).hex()
              for signature in (standard, cancelled, residual, replace(residual, include_price=False), unpriced)]
    priority = groups["f16_priority_scales"]["values"]
    iceberg = groups["f40_matching_gates"]["values"]
    threshold = groups["f31_bottleneck_threshold"]["values"]["tau_hc"]
    horizon = HorizonSpec("opening", "submit_ts", params.theta_wall_seconds, p=params.p)
    horizon_ns = min(pd.Timedelta(seconds=horizon.horizon_seconds).value, 300_000_000_001)
    before_response_budget = (*packed, *map(str, (
        params.theta_wall_seconds, params.theta_events, params.theta_bbo_ticks, params.theta_marketability_ticks,
        params.theta_qty, params.c_depth_consumption, params.c_state_response_ratio, params.theta_chain_length,
        params.theta_incident_strength, threshold, horizon_ns, params.c_price, params.c_queue_improvement,
        params.c_marketability_gain, params.c_quantity_reduction, round(gate.response_lookback_seconds * 1e9))))
    before_iceberg_budget = tuple(map(str, (
        iceberg["episode_wall_seconds"], iceberg["episode_event_gate"], int(iceberg["search_wall_seconds"] * 1e9),
        iceberg["search_event_gate"], iceberg["price_upper_ticks"], iceberg["theta40_L"],
        groups["lambda40"]["values"]["lambda40"])))
    after_iceberg_budget = tuple(map(str, (params.same_level_theta_ticks, params.c_price,
        priority["c_priceprio"], priority["c_queue"], groups["lambda42"]["values"]["lambda42"],
        THETA_PRICE_TICKS, THETA_MARKETABILITY_TICKS)))
    binding = None
    if proxies or purposes:
        binding = structural_binding if structural_binding is not None else validate_structural_binding(runtime["structural_calibration"])
        if binding["content_sha256"] != runtime["structural_calibration_content_sha256"]:
            raise ValueError("opening proxy columns require the actual frozen structural binding")

    def bind(tick, day, code, *, response_budget=2 * 1024**3, iceberg_budget=1024**3):
        options = [*candidate_options(gate, tick, False)[:5], *before_response_budget, str(response_budget),
                   *before_iceberg_budget, str(iceberg_budget), *after_iceberg_budget]
        if binding is not None:
            scales = resolve_stock_structural_scales(binding, code, date=day)
            options.extend(map(str, (scales["depth_scale"], params.c_level_span, scales["lambda_rv"], params.p)))
            if purposes:
                options.append(str(scales["theta_p03"]))
        return options

    return bind


def opening_stock_options(runtime, gate, tick, day, code, *, proxies=False, purposes=False,
                          response_budget=2 * 1024**3, iceberg_budget=1024**3, structural_binding=None):
    bind = prepare_opening_stock_options(runtime, gate, proxies=proxies, purposes=purposes,
                                         structural_binding=structural_binding)
    return bind(tick, day, code, response_budget=response_budget, iceberg_budget=iceberg_budget)


def native_stock_output_identities(encoded):
    with pa.ipc.open_stream(encoded) as stream:
        packet = stream.read_next_batch()
    expected = ("factors", "proxies", "order_maxima", "matching", "f40_matching_edges", "cancel", "depth")
    if packet.num_rows != 1 or tuple(packet.column_names) != expected:
        raise ValueError("input-order probe requires the full native stock envelope")
    identities = {name: hashlib.sha256(packet.select([name]).serialize()).hexdigest()
                  for name in expected if name != "matching"}
    audit = pa.RecordBatch.from_struct_array(packet["matching"][0].values)
    counts = audit.select([name for name in audit.column_names if not name.endswith("_nanoseconds")])
    identities["matching"] = hashlib.sha256(counts.serialize()).hexdigest()
    return identities


def find_tied_input_order(tables, target, *, maximum_variants=64):
    from itertools import combinations, islice

    from algobench.formal_exactness import identities_sha256

    current = {name: frame_exactness_identity(frame) for name, frame in tables.items()}
    groups = {name: [idx for idx in frame.groupby(["channel_no", "seq"], sort=False, dropna=False).indices.values()
                    if len(idx) > 1] for name, frame in tables.items()}
    alternatives = sum(len(idx) * (len(idx) - 1) // 2 for pairs in groups.values() for idx in pairs)
    receipt = dict(target_sha256=target, original_sha256=identities_sha256(current),
        tied_key_groups={name: len(pairs) for name, pairs in groups.items()},
        possible_single_swaps=alternatives, tested=0, matched=False)
    if receipt["original_sha256"] == target:
        return dict(receipt, matched=True, swap=None), tables
    swaps = ((name, int(i), int(j)) for name, pairs in groups.items() for positions in pairs
             for i, j in combinations(positions, 2))
    for name, i, j in islice(swaps, maximum_variants):
        frame = tables[name]
        positions = np.arange(len(frame))
        positions[i], positions[j] = j, i
        reordered = frame.iloc[positions].reset_index(drop=True)
        candidate = dict(current, **{name: frame_exactness_identity(reordered)})
        receipt["tested"] += 1
        if identities_sha256(candidate) == target:
            return dict(receipt, matched=True, swap=dict(table=name, positions=[i, j])), dict(tables, **{name: reordered})
    return receipt, None


def compare_stock_input_order(exe, day, code, tables, *, peers, runtime_path, order_reference=None):
    from algobench.formal_engine import load_frozen_gate_bundle
    from algobench.formal_exactness import frame_input_identities, identities_sha256
    from algobench.formal_price_units import resolve_quote_tick_metadata

    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    bundle = load_frozen_gate_bundle(runtime_path, window_spec=specs.factor_windows["open5m_v1"])
    tick = resolve_quote_tick_metadata(date=day, code=code)
    options = ("opening-four-sources", *opening_stock_options(
        json.loads(runtime_path.read_bytes()), bundle.gate, tick, day, code, purposes=True))
    reference = {name: frame_input_identities(frame) for name, frame in tables.items()}
    def row_profile(data):
        return {name: dict(duplicate_rows=int(frame.duplicated().sum()),
                           null_counts={column: int(count) for column, count in frame.isna().sum().items()})
                for name, frame in data.items()}
    original, original_pages, _ = envelope(tables, day, code, 65536)
    expected = native_stock_output_identities(run_page(exe, original, options, timeout=240))
    grouped, grouped_queries = stock_day(day, code, peers=peers)
    variants = {}
    cases = [
            ("grouped_gateway", grouped, 65536),
            ("reversed_rows", {name: frame.iloc[::-1].reset_index(drop=True) for name, frame in tables.items()}, 1024)]
    order_search = None
    if order_reference:
        order_search, reordered = find_tied_input_order(tables, order_reference)
        if order_search["matched"]:
            cases.append(("reference_tied_order", reordered, 65536))
    for label, data, page_size in cases:
        identities = {name: frame_input_identities(frame) for name, frame in data.items()}
        delta = {kind: [name for name in TABLES if reference[name][kind] != identities[name][kind]]
                 for kind in ("ordered", "multiset")}
        payload, pages, _ = envelope(data, day, code, page_size)
        output = native_stock_output_identities(run_page(exe, payload, options, timeout=240))
        variant = dict(input_comparison=delta, input_tables=identities,
            input_ordered_sha256=identities_sha256({name: row["ordered"] for name, row in identities.items()}),
            row_profile=row_profile(data), output_sha256=output,
            changed_outputs=[name for name in expected if expected[name] != output[name]], pages=pages)
        variants[label] = variant
    return dict(single_stock_input=reference,
        single_stock_input_ordered_sha256=identities_sha256({name: row["ordered"] for name, row in reference.items()}),
        single_stock_row_profile=row_profile(tables), single_stock_output_sha256=expected,
        single_stock_pages=original_pages, grouped_query_peers=list(peers),
        grouped_queries=grouped_queries, comparisons=variants, tied_order_search=order_search, raw_tables_persisted=False)


def compare_scored_orders(exe, day, code, tables, page_rows, *, runtime_path, reference, hot_root, proxies=False,
                          purposes=False, diagnostic_config=None):
    from algobench.formal_engine import load_frozen_gate_bundle
    from algobench.formal_model328_sources import source_panel_frame
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from build_factor_result_collection import collection_store
    from build_szse_model328_performance_gate import read_reference


    reference_item = json.loads(reference.read_bytes())
    baseline = read_reference(reference_item)
    if baseline["date"] != day or not baseline.get("business_correctness_passed"):
        raise ValueError("scored orders require an accepted A sample for the same day")
    mirror = collection_store(dict(root=baseline["output_root"], object_publication=baseline.get("object_publication")),
                              exchange="XSHE", hot_root=hot_root)
    mirror.hot_root.mkdir(parents=True, exist_ok=False)
    accepted = mirror.load(day, "old")
    artifact = next(item for item in accepted["artifacts"] if item["role"] == "panel")
    expected = source_panel_frame(mirror, artifact)
    selected = expected.loc[(expected.date.astype(str) == day) & expected.code.astype(str).eq(code)]
    if len(selected) != 1:
        raise ValueError("scored orders require exactly one accepted stock row")
    stock = selected.iloc[0]

    runtime = json.loads(runtime_path.read_bytes())
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    bundle = load_frozen_gate_bundle(runtime_path, window_spec=window)
    gate = bundle.gate
    tick = resolve_quote_tick_metadata(date=day, code=code)
    options = opening_stock_options(runtime, gate, tick, day, code, proxies=proxies, purposes=purposes)
    payload, pages, identities = envelope(tables, day, code, page_rows)
    started = time.perf_counter()
    mode = "opening-full-orders" if purposes else "opening-proxy-orders" if proxies else "opening-scored-orders"
    result = run_page(exe, payload, (mode, *options), timeout=240)
    elapsed = time.perf_counter() - started
    with pa.ipc.open_stream(result) as stream:
        packet = stream.read_next_batch()
    outputs = ["orders", "factors"] + (["proxies"] if proxies or purposes else []) + (["order_maxima"] if purposes else [])
    if packet.num_rows != 1 or packet.column_names != outputs:
        raise ValueError("opening scored order output envelope differs")
    orders, factors = [pa.RecordBatch.from_struct_array(packet[name][0].values) for name in outputs[:2]]
    aliases = orders.column_names[4:]
    if orders.column_names[:4] != ["order_id", "side", "observed_low", "observed_high"] or len(set(aliases)) != len(aliases):
        raise ValueError("scored order axis schema differs")
    if factors.num_rows != 2 * len(aliases) or factors.column_names != [
            "factor_index", "side", "denominator", "observable", "numerator", "value"]:
        raise ValueError("scored order direction schema differs")
    if len(np.unique(orders["order_id"].to_numpy())) != orders.num_rows:
        raise ValueError("native raw score order axis repeated an order")
    compare_numeric("scored order denominator", np.full(factors.num_rows, orders.num_rows, dtype=np.int64),
                    factors["denominator"].to_numpy())
    scope = json.loads((ROOT / "因子/algobench/configs/open5m_corrected_344_scope_v3.json").read_bytes())
    retained = {item["original_column"] for item in scope["features"] if item["source"] == "old"}
    suffix = "__den_all_orders__win_0930_0935"
    discrepancies = {}
    matched = set()

    def compare_direction(alias, side, value):
        direction = {1: "buy", -1: "sell"}[side]
        version = "__score_v2" if alias in ("f26_aggburst_c", "f27_childseq_c") else ""
        name = alias + version + "__side_" + direction + suffix
        if name not in retained:
            raise ValueError("unregistered opening source column: " + name)
        if name in matched:
            raise ValueError("opening source column repeated: " + name)
        matched.add(name)
        expected_bit = np.float64(stock[name]).view(np.uint64)
        native_bit = np.float64(value).view(np.uint64)
        if expected_bit != native_bit and not (np.isnan(stock[name]) and np.isnan(value)):
            discrepancies[name] = dict(reference=None if np.isnan(stock[name]) else float(stock[name]),
                native=None if np.isnan(value) else float(value),
                reference_bits=f"{expected_bit:016x}", native_bits=f"{native_bit:016x}")

    for position, side, value in zip(factors["factor_index"].to_numpy(), factors["side"].to_numpy(),
                                     factors["value"].to_numpy(), strict=True):
        if not 0 <= position < len(aliases):
            raise ValueError("unrecognized native scorer index")
        compare_direction(aliases[position], side, value)
    if proxies or purposes:
        projected = pa.RecordBatch.from_struct_array(packet["proxies"][0].values)
        for alias, side, value in zip(projected["alias"].to_pylist(), projected["side"].to_numpy(),
                                      projected["value"].to_numpy(), strict=True):
            compare_direction(alias, side, value)
    if purposes and matched != retained:
        raise ValueError("opening source inventory differs from scope v3: " + repr(sorted(retained - matched)))
    diagnosis = None
    if diagnostic_config is not None:
        order_maxima = decode_opening_attribution(packet) if purposes else None
        diagnosis = explain_scored_orders(day, code, tables, orders, stock, runtime_path=runtime_path,
            gate=bundle, window=window, hot_root=hot_root, config=diagnostic_config, order_maxima=order_maxima)
        if purposes:
            cutoff = pd.Timestamp(day + " 09:35:00")
            variant = {name: table.iloc[::-1].reset_index(drop=True) for name, table in tables.items()}
            since_cutoff = {}
            for name, table in variant.items():
                later = table.head(1).copy()
                later["data_time"] = cutoff
                if not later.empty:
                    later["qty"] = later["qty"] + 100
                since_cutoff[name] = len(later)
                variant[name] = pd.concat([table, later], ignore_index=True)
            variant_payload, variant_pages, _ = envelope(variant, day, code, min(page_rows, 1024))
            paired = run_page(exe, variant_payload, (mode, *options), timeout=240)
            if paired != result:
                raise ValueError("opening scores changed with input row order, page boundaries or post-cutoff rows")
            diagnosis["causal_input_probe"] = dict(reversed_tables=list(tables), alternate_pages=variant_pages,
                cutoff_exclusive=str(cutoff), input_rows_at_cutoff=since_cutoff, encoded_result_exact=True)
    return dict(orders=orders.num_rows, scorers=len(aliases), source_columns=len(matched),
        exact_columns=len(matched) - len(discrepancies), discrepancies=discrepancies,
        input_tables=identities, pages=pages, native_wall_seconds=elapsed,
        output_sha256=hashlib.sha256(result).hexdigest(), reference_panel_sha256=artifact["sha256"],
        reference_receipt_sha256=reference_item["sha256"], diagnosis=diagnosis)


def compare_bbo_matches(exe, day, code, tables, page_rows, *, gate, runtime, candidate_build,
                        production_math=False, budget_mib=2048, workers=1):
    from dataclasses import replace

    from algobench.event_windows import split_event_windows
    from algobench.formal_aggregation import AggregationContext, HorizonSpec, factor_observability
    from algobench.formal_bbo_matching import BboResponseCollector, BboResponseInputs
    from algobench.formal_engine import ScoreParameters, SharedArtifacts, _prepare_direct_pair_inputs
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.formal_pair_native import PairNativeExecution, _signature_parameter, pair_native_execution
    from algobench.formal_pair_native_bbo import NativeBboBundle
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan
    from algobench.formal_pair_reducers import PairReducerSink, PairReductionPlan
    from algobench.formal_pairing import _prepare_pair_tick_projection, _prepare_spread_lookup
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench.formal_response_engine import build_pair_stock_context
    from algobench.formal_pair_stream import produce_pair_candidate_stream

    started = time.perf_counter()
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    options, plan, raw = opening_reference_inputs(tables, day, ())
    windows = split_event_windows(raw.canonical_block, window_spec=window)
    replay = build_formal_event_replay(windows, mode="fused", replay_options=options, replay_plan=plan)
    prestate = replay.event_prestate
    quote = resolve_quote_tick_metadata(date=day, code=code)
    artifacts = SharedArtifacts(code=code, date=day, lifecycle=replay.lifecycle, event_prestate=prestate,
        order_prestate=prestate[prestate.event_leg.eq("order")].set_index("action_order_id"), pair_candidates=None,
        quote_tick_metadata=quote, factor_window_spec=window, response_lookback_seconds=gate.response_lookback_seconds)
    artifacts = replace(artifacts, pair_stock_context=build_pair_stock_context(artifacts))
    _, prepared = _prepare_direct_pair_inputs(windows, prestate, materialize_lifecycle=False)
    orders, cancels, csr = prepared.orders, prepared.cancels, prepared.child_csr
    spreads = _prepare_spread_lookup(prestate).lookup(cancels.cancel_seq, orders.order_id[cancels.cancel_old_position])
    ticks = _prepare_pair_tick_projection(orders, spreads, quote)
    groups = runtime["structural_calibration"]["parameter_groups"]
    params = ScoreParameters.from_mapping({**opening_score_parameters(runtime),
        "lambda42": groups["lambda42"]["values"]["lambda42"],
        "matching": "match_local_best", "sequence": "seq_both"})
    logic = ("best_quote_response_own_bbo", "best_quote_response_opposite_bbo")
    reduction = PairReductionPlan.from_parameter_specs([
        ("best_quote_response", replace(params, registered_logic=name)) for name in logic])
    if len(reduction.signatures) != 1 or len(reduction.bbo_specs) != 2:
        raise ValueError("BBO contract must share one link signature across both specifications")
    inputs = BboResponseInputs(artifacts)
    if production_math:
        sink = PairReducerSink(reduction, response_execution_mode="optimized")
        sink.bind_context(artifacts)
        stream = produce_pair_candidate_stream(replay.lifecycle, prestate, sinks=(sink,),
            candidate_gate_config=gate, max_wall_seconds=gate.pair_horizon_seconds,
            max_event_count=gate.event_horizon, date=day, code=code, quote_tick_metadata=quote,
            full_enumeration_audit=False, prepared_inputs=prepared)
        result, = stream.sink_results
        references = {spec.params.registered_logic: result.bbo_results[spec.identity] for spec in reduction.bbo_specs}
    else:
        collectors = [BboResponseCollector(artifacts, spec.params, inputs=inputs) for spec in reduction.bbo_specs]
        with pair_native_execution(PairNativeExecution(enabled=True, build_manifest=str(candidate_build))):
            cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=np.zeros(len(orders), np.int64),
                cancel_segments=np.zeros(len(cancels), np.int64), cancel_spreads=spreads, tick_projection=ticks,
                config=gate, full_enumeration_audit=False)
            bundle = NativeBboBundle(cursor, reduction.signatures, reduction.bbo_specs, collectors)
            reducer = NativePairReducerPlan(cursor, reduction.signatures, bbos=bundle, state_budget=1024**3)
            try:
                while not cursor.finished:
                    reducer.advance(1 << 24)
                references = dict(zip((item.params.registered_logic for item in reduction.bbo_specs),
                                      reducer.bbo_results(), strict=True))
            finally:
                reducer.close()
                bundle.close()
                cursor.close()
    context = AggregationContext.from_lifecycle(replay.lifecycle)
    horizon = HorizonSpec("bbo_response", "pair_cancel_ts", params.theta_wall_seconds, p=params.p)
    horizon_ns = min(pd.Timedelta(seconds=horizon.horizon_seconds).value, 300_000_000_001)
    expected_matches, expected_orders, edges = [], [], []
    for factor, name in enumerate(logic):
        output = references[name]
        result = output.matches
        edges.append(output.telemetry["matching_graph_edges"])
        expected_matches.append(pd.DataFrame(dict(factor_index=np.full(len(result), factor, np.int64),
            event_sequence=result["episode_end_seq"], side=np.where(result["side"] == "B", 1, -1),
            old_id=result["cancel_order_id"], new_id=result["replacement_order_id"],
            action_time=pd.to_datetime(result["action_ts"]).to_numpy(dtype="datetime64[ns]").view(np.int64),
            action_sequence=result["action_seq"],
            new_time=pd.to_datetime(result["replacement_submit_ts"]).to_numpy(dtype="datetime64[ns]").view(np.int64),
            new_sequence=result["replacement_submit_seq"], score=result["edge_score"])))
        scores = pd.Series(0., index=context.order_id)
        anchors = replay.lifecycle.set_index("order_id")["submit_ts"].reindex(scores.index).copy()
        for role in ("cancel_order_id", "replacement_order_id"):
            best = result.sort_values(["edge_score", "action_ts", "action_seq"],
                                      ascending=[False, True, True], kind="stable").drop_duplicates(role)
            ids = best[role].to_numpy(dtype=np.int64)
            scores.loc[ids] = np.maximum(scores.loc[ids].to_numpy(), best.edge_score.to_numpy())
            anchors.loc[ids] = pd.to_datetime(np.maximum(best.action_ts.to_numpy(), best.replacement_submit_ts.to_numpy()))
        covered = factor_observability(anchors, horizon, window_spec=window).to_numpy(bool) & context.lifecycle_quality_mask
        expected_orders.append(pd.DataFrame(dict(factor_index=np.full(len(scores), factor, np.int64),
            order_id=context.order_id, value=np.where(covered, scores, 0.0), observed=covered)))
    reference_seconds = time.perf_counter() - started
    payload, pages, identities = envelope(tables, day, code, page_rows)
    args = [*candidate_options(gate, quote, False)[:5], bytes(_signature_parameter(reduction.signatures[0])).hex(),
            str(params.c_price), str(params.c_quantity_reduction), str(budget_mib * 1024**2),
            str(params.lambda42), str(horizon_ns)]
    started = time.perf_counter()
    mode = "opening-production-bbo-matches" if production_math else "opening-bbo-matches"
    if workers > 1:
        mode = "opening-production-bbo-matches-parallel"
        args.append(str(workers))
    encoded = run_page(exe, payload, (mode, *args), timeout=240)
    native_seconds = time.perf_counter() - started
    with pa.ipc.open_stream(encoded) as stream:
        packet = stream.read_next_batch()
    if packet.num_rows != 1 or packet.column_names != ["matches", "scores"]:
        raise ValueError("BBO output envelope differs")
    metadata = packet.schema.metadata
    actual_counts = [int(metadata[key]) for key in (b"transitions", b"own_edges", b"opposite_edges")]
    compare_numeric("BBO transitions and graphs", np.array([len(inputs.ts), *edges]), np.array(actual_counts))
    for label, frames, keys in (("matches", expected_matches, ["factor_index", "side", "event_sequence", "new_id"]),
                                ("scores", expected_orders, ["factor_index", "order_id"])):
        got = pa.RecordBatch.from_struct_array(packet[label][0].values).to_pandas().sort_values(keys)
        expected = pd.concat(frames, ignore_index=True).sort_values(keys)
        if list(got) != list(expected) or len(got) != len(expected):
            raise ValueError(f"BBO {label} schema or count differs")
        for column in expected:
            compare_numeric(f"BBO {label} {column}", expected[column].to_numpy(), got[column].to_numpy())
    return dict(transitions=actual_counts[0], retained_edges=edges,
        matched=[len(frame) for frame in expected_matches], scored_orders=len(context.order_id),
        production_math=production_math, budget_mib=budget_mib, worker_budget=workers,
        native_wall_seconds=native_seconds, python_wall_seconds=reference_seconds,
        pages=pages, input_tables=identities, output_sha256=hashlib.sha256(encoded).hexdigest())


def compare_response_templates(exe, day, code, tables, page_rows, *, gate, runtime, candidate_build):
    from algobench.event_windows import split_event_windows
    from algobench.formal_aggregation import AggregationContext, HorizonSpec, factor_observability
    from algobench.formal_engine import ScoreParameters, _prepare_direct_pair_inputs
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.formal_pair_native import PairNativeExecution, _signature_parameter, pair_native_execution
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativeLocalReducerPlan
    from algobench.formal_pair_reducers import PairScoreSignature
    from algobench.formal_pairing import _prepare_pair_tick_projection, _prepare_spread_lookup, _timedelta_total_seconds_abs
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench.formal_response_templates import (
        RESPONSE_TEMPLATE_SPECS, THETA_MARKETABILITY_TICKS, THETA_PRICE_TICKS, _PROFILE_CODE,
        build_response_event_table, build_response_action_table, score_response_factor_bank,
    )

    started = time.perf_counter()
    window = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    options, plan, raw = opening_reference_inputs(tables, day, ())
    windows = split_event_windows(raw.canonical_block, window_spec=window)
    replay = build_formal_event_replay(windows, mode="fused", replay_options=options, replay_plan=plan)
    prestate = replay.event_prestate
    quote = resolve_quote_tick_metadata(date=day, code=code)
    _, prepared = _prepare_direct_pair_inputs(windows, prestate, materialize_lifecycle=False)
    orders, cancels, csr = prepared.orders, prepared.cancels, prepared.child_csr
    spreads = _prepare_spread_lookup(prestate).lookup(cancels.cancel_seq, orders.order_id[cancels.cancel_old_position])
    ticks = _prepare_pair_tick_projection(orders, spreads, quote)
    params = ScoreParameters.from_mapping(opening_score_parameters(runtime), registered_sequence="seq_both",
        registered_matching="match_local_best")
    spec = PairScoreSignature.from_parameters(params, quantity_component="residual", include_price=False)
    with pair_native_execution(PairNativeExecution(enabled=True, build_manifest=str(candidate_build))):
        cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=np.zeros(len(orders), np.int64),
            cancel_segments=np.zeros(len(cancels), np.int64), cancel_spreads=spreads, tick_projection=ticks,
            config=gate, full_enumeration_audit=False)
        reducer = NativeLocalReducerPlan(cursor, (spec,))
        try:
            while not cursor.finished:
                reducer.advance(1 << 24)
            (_, cp, rp), _ = reducer.snapshot()
        finally:
            reducer.close()
            cursor.close()
        old = cancels.cancel_old_position[cp]
        side = orders.side_code[rp]
        new_seq, new_ts = orders.submit_seq[rp], orders.submit_ts_ns[rp]
        prices = ticks["submit_price_tick"]
        edges = pd.DataFrame(dict(cancel_order_id=orders.order_id[old], replacement_order_id=orders.order_id[rp],
            replacement_submit_seq=new_seq, replacement_submit_ts=pd.to_datetime(new_ts),
            side=np.where(side == 1, "B", "S"),
            abs_delta_t_seconds=_timedelta_total_seconds_abs(new_ts - cancels.cancel_ts_ns[cp]),
            abs_delta_event_count=np.maximum(np.abs(new_seq - cancels.cancel_seq[cp]) - 1, 0),
            replacement_submit_qty=orders.submit_qty[rp], cancel_remaining_before=cancels.remaining_before[cp],
            directed_price_change_ticks=np.where((orders.ord_type_code[old] == 1) & (orders.ord_type_code[rp] == 1),
                side * (prices[rp] - prices[old]), np.nan)))
        events = build_response_event_table(prestate, encoded_only=True)
        actions = build_response_action_table(replay.lifecycle, prestate[prestate.event_leg.eq("order")], edges,
            theta_wall_seconds=params.theta_wall_seconds, theta_events=params.theta_events, theta_qty=params.theta_qty,
            theta_price_ticks=THETA_PRICE_TICKS, theta_marketability_ticks=THETA_MARKETABILITY_TICKS, encoded_only=True)
        trace = []
        scores, meta = score_response_factor_bank(replay.lifecycle, events, actions,
            theta_wall_seconds=params.theta_wall_seconds, theta_events=params.theta_events, evidence_sink=trace.append)
    context = AggregationContext.from_lifecycle(replay.lifecycle)
    horizon = HorizonSpec("response_template", "submit_ts", params.theta_wall_seconds, p=params.p)
    horizon_ns = min(pd.Timedelta(seconds=horizon.horizon_seconds).value, 300_000_000_001)
    visible = factor_observability(replay.lifecycle.submit_ts, horizon, window_spec=window).to_numpy(bool) & context.lifecycle_quality_mask
    alias_index = {item.factor_id: i for i, item in enumerate(RESPONSE_TEMPLATE_SPECS)}
    expected_scores = pd.concat([pd.DataFrame(dict(order_id=context.order_id, factor_index=alias_index[name],
            value=np.where(visible, column.to_numpy(), 0.0), observed=visible)) for name, column in scores.items()], ignore_index=True)
    frame = trace[0]
    expected_winners = pd.DataFrame(dict(order_id=frame.response_order_id, factor_index=frame.factor_id.map(alias_index),
        event_sequence=frame.event_seq, action_sequence=frame.action_seq, old_id=frame.old_order_id,
        profile=frame.action_profile.map(_PROFILE_CODE), strength=frame.profile_strength, raw_score=frame.score))
    reference_seconds = time.perf_counter() - started
    payload, pages, identities = envelope(tables, day, code, page_rows)
    args = [*candidate_options(gate, quote, False)[:5], bytes(_signature_parameter(spec)).hex(),
            str(params.theta_wall_seconds), str(params.theta_events), str(THETA_PRICE_TICKS),
            str(THETA_MARKETABILITY_TICKS), str(horizon_ns), str(2 * 1024**3)]
    started = time.perf_counter()
    encoded = run_page(exe, payload, ("opening-response-templates", *args), timeout=240)
    native_seconds = time.perf_counter() - started
    with pa.ipc.open_stream(encoded) as stream:
        packet = stream.read_next_batch()
    if packet.num_rows != 1 or packet.column_names != ["scores", "winners"]:
        raise ValueError("response template output envelope differs")
    event_assignments = int(packet.schema.metadata[b"event_assignments"])
    action_count = int(packet.schema.metadata[b"actions"])
    if event_assignments != np.count_nonzero(events.event_specifications >= 0) or action_count != meta["action_count"]:
        raise ValueError(f"response template inventory differs: assignments {event_assignments} vs "
                         f"{np.count_nonzero(events.event_specifications >= 0)}, actions {action_count} vs {meta['action_count']}")
    for name, expected in (("scores", expected_scores), ("winners", expected_winners)):
        keys = ["order_id", "factor_index"]
        got = pa.RecordBatch.from_struct_array(packet[name][0].values).to_pandas().sort_values(keys)
        expected = expected.sort_values(keys)
        if list(got) != list(expected) or len(got) != len(expected):
            raise ValueError(f"response template {name} schema or count differs: {len(got)} vs {len(expected)}")
        for column in expected:
            compare_numeric(f"response template {name} {column}", expected[column].to_numpy(), got[column].to_numpy())
    return dict(event_assignments=event_assignments, actions=action_count, winner_rows=len(expected_winners),
        scored_orders=len(context.order_id), factors=len(scores), native_wall_seconds=native_seconds,
        python_wall_seconds=reference_seconds, pages=pages, input_tables=identities,
        output_sha256=hashlib.sha256(encoded).hexdigest())


def compare_impact_responses(exe, day, code, tables, page_rows, *, gate, runtime, candidate_build):
    from dataclasses import replace

    from algobench.event_windows import split_event_windows
    from algobench.formal_aggregation import AggregationContext, HorizonSpec, factor_observability
    from algobench.formal_engine import ScoreParameters, SharedArtifacts, _prepare_direct_pair_inputs
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.formal_impacts import build_market_impacts
    from algobench.formal_pair_native import PairNativeExecution, _signature_parameter, pair_native_execution
    from algobench.formal_pair_native_response import NativeResponseBundle
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan
    from algobench.formal_pair_reducers import PairReductionPlan
    from algobench.formal_pairing import _prepare_pair_tick_projection, _prepare_spread_lookup
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench.formal_response_engine import ResponseBatchEvaluator, build_pair_stock_context
    from algobench.formal_scorers import _pair_evidence_output

    started = time.perf_counter()
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    options, plan, raw = opening_reference_inputs(tables, day, ())
    windows = split_event_windows(raw.canonical_block, window_spec=window)
    replay = build_formal_event_replay(windows, mode="fused", replay_options=options, replay_plan=plan)
    lifecycle, prestate = replay.lifecycle, replay.event_prestate
    quote = resolve_quote_tick_metadata(date=day, code=code)
    artifacts = SharedArtifacts(code=code, date=day, lifecycle=lifecycle, event_prestate=prestate,
        order_prestate=prestate[prestate.event_leg.eq("order")].set_index("action_order_id"), pair_candidates=None,
        quote_tick_metadata=quote, market_impacts=build_market_impacts(prestate, replay_plan=plan),
        factor_window_spec=window, response_lookback_seconds=gate.response_lookback_seconds)
    artifacts = replace(artifacts, pair_stock_context=build_pair_stock_context(artifacts))
    _, prepared = _prepare_direct_pair_inputs(windows, prestate, materialize_lifecycle=False)
    orders, cancels, csr = prepared.orders, prepared.cancels, prepared.child_csr
    spreads = _prepare_spread_lookup(prestate).lookup(cancels.cancel_seq, orders.order_id[cancels.cancel_old_position])
    ticks = _prepare_pair_tick_projection(orders, spreads, quote)
    params = ScoreParameters.from_mapping({**opening_score_parameters(runtime),
                                           "matching": "match_local_best", "sequence": "seq_both"})
    factor_logic = (("queue_dilution_response", "queue_dilution_response_formal"),
                    ("depletion_or_large_trade_response", "depletion_or_large_trade_response"),
                    ("spread_regime_response", "spread_narrowing_response"),
                    ("spread_regime_response", "spread_widening_response"),
                    ("imbalance_flip_response", "imbalance_flip_response"),
                    ("volatility_jump_response", "volatility_jump_response"))
    reduction = PairReductionPlan.from_parameter_specs(
        [(name, replace(params, registered_logic=registered)) for name, registered in factor_logic])
    if len(reduction.signatures) != 1:
        raise ValueError("opening impact factors differ in their frozen link signature")
    reference_counts = np.zeros(15, dtype=np.int64)
    with pair_native_execution(PairNativeExecution(enabled=True, build_manifest=str(candidate_build))):
        evaluator = ResponseBatchEvaluator(context=artifacts.pair_stock_context, plan=reduction.response_plan,
                                            execution_mode="optimized")
        cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=np.zeros(len(orders), np.int64),
            cancel_segments=np.zeros(len(cancels), np.int64), cancel_spreads=spreads, tick_projection=ticks,
            config=gate, full_enumeration_audit=False)
        bundle = NativeResponseBundle(cursor, reduction.signatures, evaluator)
        reducer = NativePairReducerPlan(cursor, reduction.signatures, responses=bundle)
        try:
            while not cursor.finished:
                counts, _ = reducer.advance(1 << 24)
                reference_counts += counts
            indices, scores, _ = reducer.response_snapshot()
            groups = tuple(reducer.response_groups)
            labels = np.asarray(reducer.response_source_labels, dtype=object)
        finally:
            reducer.close()
            bundle.close()
            cursor.close()

    context = AggregationContext.from_lifecycle(lifecycle)
    spec = reduction.signatures[0]
    horizon = HorizonSpec("impact_response", "pair_cancel_ts", spec.theta_wall_seconds, p=spec.p)
    contributions, observable, winner_frames = [], [], []
    outputs = {(item.base_logic, item.registered_logic): item for item in reduction.response_plan.outputs}
    for i, logic in enumerate(factor_logic):
        response_spec = outputs[logic]
        group = groups.index(response_spec.compute_group)
        selected = indices[0] == group
        _, cp, rp, source, shock, action = indices[:, selected]
        frame = pd.DataFrame(dict(factor_index=np.full(len(cp), i, np.int64),
            old_id=orders.order_id[cancels.cancel_old_position[cp]], cancel_seq=cancels.cancel_seq[cp],
            new_id=orders.order_id[rp], new_seq=orders.submit_seq[rp], action_ts_ns=action,
            shock_seq=shock, source=labels[source], score=scores[3, selected]))
        winner_frames.append(frame)
        result = _pair_evidence_output(artifacts, "impact_response", frame.rename(columns={
            "old_id": "cancel_order_id", "new_id": "replacement_order_id", "score": "edge_score",
        }).assign(response_action_ts=pd.to_datetime(action)), anchor_column="response_action_ts")
        observed = factor_observability(result.horizon_anchors, horizon, window_spec=window).to_numpy(bool)
        values = result.scores.to_numpy(np.float64)
        visible = np.isfinite(values) & observed & context.lifecycle_quality_mask
        observable.append(visible)
        contributions.append(np.where(visible, values, 0.0))
    expected = directional_reference(context, np.column_stack(contributions), np.column_stack(observable))
    expected_winners = pd.concat(winner_frames, ignore_index=True).sort_values(["factor_index", "cancel_seq"])
    reference_time = time.perf_counter() - started
    payload, pages, identities = envelope(tables, day, code, page_rows)
    args = [*candidate_options(gate, quote, False), bytes(_signature_parameter(spec)).hex(),
            str(params.c_price), str(params.c_quantity_reduction), str(params.c_queue_improvement),
            str(round(gate.response_lookback_seconds * 1e9)), str(2 * 1024**3)]
    started = time.perf_counter()
    encoded = run_page(exe, payload, ("opening-impact-responses", *args), timeout=240)
    native_time = time.perf_counter() - started
    with pa.ipc.open_stream(encoded) as stream:
        packet = stream.read_next_batch()
    if packet.num_rows != 1 or packet.column_names != ["winners", "factors"]:
        raise ValueError("opening impact response output envelope differs")
    actual_winners, factors = [pa.RecordBatch.from_struct_array(packet[name][0].values)
                               for name in packet.column_names]
    if actual_winners.num_rows != len(expected_winners) or actual_winners.column_names != list(expected_winners):
        raise ValueError("opening impact response winners schema or count differs")
    if factors.num_rows != len(expected["value"]) or factors.column_names != list(expected):
        raise ValueError("opening impact responses factor schema or count differs")
    counts = np.array([int(count) for count in packet.schema.metadata[b"counts"].split(b",")], np.int64)
    compare_numeric("opening impact response candidate counts", reference_counts, counts)
    for name in actual_winners.column_names:
        compare_numeric("opening impact winner " + name, expected_winners[name].to_numpy(),
                        np.array(actual_winners[name].to_pylist(), dtype=object) if name == "source"
                        else actual_winners[name].to_numpy())
    for name, column in expected.items():
        compare_numeric("opening impact factor " + name, np.asarray(column), factors[name].to_numpy())
    return dict(rows=factors.num_rows, winners=actual_winners.num_rows,
        positive_winners=int(np.count_nonzero(expected_winners.score.to_numpy() > 0)),
        counts=counts.tolist(), pages=pages, input_tables=identities, native_wall_seconds=native_time,
        python_wall_seconds=reference_time, output_sha256=hashlib.sha256(encoded).hexdigest(),
        direction_value_bits=[f"{bit:016x}" for bit in factors["value"].to_numpy().view(np.uint64)])


def compare_chain_factors(exe, day, code, tables, page_rows, *, gate, signature, runtime, winners, candidate_build):
    from types import SimpleNamespace
    from algobench.event_windows import split_event_windows
    from algobench.formal_aggregation import AggregationContext, HorizonSpec, factor_observability
    from algobench.formal_chains import build_order_chains
    from algobench.formal_engine import ScoreParameters, _prepare_direct_pair_inputs
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.formal_factor_input import DEFAULT_FACTOR_INPUT_OPTIONS
    from algobench.formal_impacts import build_market_impacts
    from algobench.formal_pair_native import PairNativeExecution, _signature_parameter, pair_native_execution
    from algobench.formal_price_units import resolve_quote_tick_metadata
    from algobench.formal_response_engine import build_pair_stock_context
    from algobench import formal_scorers as scorers
    from algobench.formal_scoring_workspace import ScoringWorkspace, chain_cache_key, matching_cache_key, pair_score_key
    from algobench.formal_simple_paths import simple_path_quality

    started = time.perf_counter()
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    options, plan, raw = opening_reference_inputs(tables, day, ())
    windows = split_event_windows(raw.canonical_block, window_spec=window)
    replay = build_formal_event_replay(windows, mode="fused", replay_options=options, replay_plan=plan)
    lifecycle = replay.lifecycle
    context = AggregationContext.from_lifecycle(lifecycle)
    quote = resolve_quote_tick_metadata(date=day, code=code)
    artifacts = SimpleNamespace(lifecycle=lifecycle, pair_stock_context=None, event_prestate=replay.event_prestate,
        order_prestate=replay.event_prestate[replay.event_prestate.event_leg.eq("order")].set_index("action_order_id"),
        code=code, date=day, input_options=DEFAULT_FACTOR_INPUT_OPTIONS, quote_tick_metadata=quote,
        market_impacts=build_market_impacts(replay.event_prestate, replay_plan=plan),
        factor_window_spec=window, response_lookback_seconds=gate.response_lookback_seconds)
    artifacts.pair_stock_context = build_pair_stock_context(artifacts)
    by_side = lifecycle.set_index("order_id").side
    matched = pd.DataFrame(winners, columns=("cancel_order_id", "cancel_seq", "replacement_order_id",
        "replacement_submit_seq", "cancel_ts", "abs_delta_t_seconds", "time_similarity",
        "quantity_similarity", "price_similarity", "edge_score", "directed_price_change_ticks"))
    matched["side"] = matched.cancel_order_id.map(by_side)
    matched["cancel_ts"] = pd.to_datetime(matched.cancel_ts, unit="ns")
    replacement = lifecycle.set_index("order_id").reindex(matched.replacement_order_id)
    matched["replacement_submit_ts"] = replacement.submit_ts.to_numpy()
    matched["replacement_submit_qty"] = replacement.submit_qty.to_numpy(np.float64)
    _, prepared = _prepare_direct_pair_inputs(windows, replay.event_prestate, materialize_lifecycle=False)
    cancel_position = pd.Index(prepared.cancels.cancel_seq).get_indexer(matched.cancel_seq)
    if np.any(cancel_position < 0):
        raise ValueError("chain winner has no formal cancellation input")
    matched["cancel_remaining_before"] = prepared.cancels.remaining_before[cancel_position]
    matched = matched.sort_values(["cancel_order_id", "cancel_seq", "replacement_order_id"], kind="stable")
    matched.attrs["formal_matching_mode"] = "match_local_best"
    chain = build_order_chains(lifecycle, replay.event_prestate, matched, matching="match_local_best")
    threshold = runtime["structural_calibration"]["parameter_groups"]["f31_bottleneck_threshold"]["values"]["tau_hc"]
    params = ScoreParameters.from_mapping({**opening_score_parameters(runtime), "tau_hc": threshold},
        registered_sequence="seq_both", registered_matching="match_local_best")
    score_key = pair_score_key(params, quantity_component="best_of_cancelled_or_residual", include_price=True)
    match_key = matching_cache_key(score_key, matching=params.matching, transform_identity=("identity",))
    cache_key = chain_cache_key(match_key, chain_variant="standard", chain_parameter_signature=("build_order_chains_v1",))
    workspace = ScoringWorkspace(matrix_scoring=True)
    workspace.store("chain", cache_key, chain)
    workspace.store("matching", match_key, matched)
    with workspace.activate(), pair_native_execution(PairNativeExecution(enabled=True, build_manifest=str(candidate_build))):
        outputs = tuple(getattr(scorers, f"score_{name}")(artifacts, params) for name in (
            "soft_run_membership", "long_run_saturation", "high_confidence_run", "repricing_run",
            "queue_optimizing_run", "cost_saving_run", "execution_completing_run", "liquidity_switching_cycle",
            "bbo_following_run", "aggressive_escalation_run", "state_adaptive_run", "reactive_nonperiodic_run",
            "active_revision_cycle"))
    horizon = HorizonSpec("chain", "chain_end_ts", signature.theta_wall_seconds, p=signature.p)
    contributions, observable = [], []
    for output in outputs:
        values = output.scores.reindex(lifecycle.order_id).to_numpy(np.float64)
        observed = factor_observability(output.horizon_anchors.reindex(lifecycle.order_id), horizon, window_spec=window)
        visible = np.isfinite(values) & observed.to_numpy(bool) & context.lifecycle_quality_mask
        observable.append(visible)
        contributions.append(np.where(visible, values, 0.0))
    expected = directional_reference(context, np.column_stack(contributions), np.column_stack(observable))
    counts = dict(components=len(chain.chains), valid_paths=sum(path.valid for path in simple_path_quality(chain.edges)),
                  edges=len(chain.edges))
    horizon_ns = min(pd.Timedelta(seconds=horizon.horizon_seconds).value, 300_000_000_001)
    mode_args = [*candidate_options(gate, quote, False), bytes(_signature_parameter(signature)).hex(),
                 *map(str, (params.theta_incident_strength, params.theta_chain_length, threshold, horizon_ns,
                            params.c_price, params.c_queue_improvement, params.theta_bbo_ticks,
                            params.c_marketability_gain, params.c_quantity_reduction,
                            round(gate.response_lookback_seconds * 1e9), 2 * 1024**3))]
    return compare_factor_columns(exe, "opening-chains", day, code, tables, page_rows, expected,
        time.perf_counter()-started, mode_args=mode_args, metadata=counts, chain_counts=counts)


def compare_repost_factors(exe, day, code, tables, page_rows, *, gate, candidate_build, signature, priority):
    from dataclasses import replace
    from types import SimpleNamespace
    from algobench.event_windows import split_event_windows
    from algobench.formal_aggregation import AggregationContext, HorizonSpec, factor_observability
    from algobench.formal_engine import ScoreParameters
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.formal_factor_input import DEFAULT_FACTOR_INPUT_OPTIONS
    from algobench.formal_pair_native import PairNativeExecution, pair_native_execution, _signature_parameter
    from algobench.formal_pair_native_stock import NativeCandidateCursor
    from algobench.formal_pairing import match_candidate_edges
    from algobench.formal_primitives import exponential_array_exact
    from algobench.formal_response_engine import _response_time_kernel_hybrid_batch, build_pair_stock_context
    from algobench.formal_scorers import _pair_evidence_output, _marketability_by_order, _execution_speed_by_order
    from algobench.formal_structural_calibration import build_f16_priority_primitives
    from probe_szse344_cpp_score import REFERENCE_SCORE

    started = time.perf_counter()
    signatures = (replace(signature, quantity_component="cancelled", quantity_gate_fraction=.1),
        replace(signature, quantity_component="residual", quantity_gate_fraction=.1),
        replace(signature, quantity_component="residual", quantity_gate_fraction=.1, include_price=False))
    refresh_ticks, price_ticks = 1.0, signature.theta_price
    orders, cancels, csr, spreads, quote, ticks = candidate_reference_inputs(tables, day, code)
    specs = load_formal_evaluation_specs(
        ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    options, plan, raw_windows = opening_reference_inputs(tables, day, ())
    windows = split_event_windows(raw_windows.canonical_block, window_spec=window)
    replay = build_formal_event_replay(windows, mode="fused", replay_options=options, replay_plan=plan)
    lifecycle = replay.lifecycle
    context = AggregationContext.from_lifecycle(lifecycle)
    prestate = replay.event_prestate
    artifacts = SimpleNamespace(lifecycle=lifecycle, pair_stock_context=None, code=code, date=day,
        event_prestate=prestate, order_prestate=prestate[prestate.event_leg.eq("order")].set_index("action_order_id"),
        market_impacts=pd.DataFrame(), factor_window_spec=window, quote_tick_metadata=quote,
        input_options=DEFAULT_FACTOR_INPUT_OPTIONS)
    artifacts.pair_stock_context = build_pair_stock_context(artifacts, include_responses=False)
    start, end = (pd.Timestamp(f"{day} {clock}").value
                  for clock in (window.evidence_start, window.evidence_end_exclusive))
    parents = cancels.cancel_old_position
    urgency = _response_time_kernel_hybrid_batch(
        orders.submit_ts_ns[parents], cancels.cancel_ts_ns, orders.submit_seq[parents],
        cancels.cancel_seq, signature.theta_wall_seconds, signature.theta_events, signature.p, start, end)
    winners = [{} for _ in range(10)]
    with pair_native_execution(PairNativeExecution(enabled=True, build_manifest=str(candidate_build))):
        execution = ScoreParameters(theta_wall_seconds=signature.theta_wall_seconds, theta_events=signature.theta_events,
            p=signature.p, theta_marketability_ticks=signature.theta_marketability_ticks, contract_version=2)
        marketability, speed = (np.fromiter((bank.get(int(order), np.nan) for order in orders.order_id),
            dtype=np.float64, count=len(orders.order_id)) for bank in
            (_marketability_by_order(artifacts, execution), _execution_speed_by_order(artifacts, execution)))
        cursor = NativeCandidateCursor(orders, cancels, csr,
            order_segments=np.zeros(len(orders), dtype=np.int64),
            cancel_segments=np.zeros(len(cancels), dtype=np.int64),
            cancel_spreads=spreads, tick_projection=ticks, config=gate, full_enumeration_audit=False)
        try:
            while not cursor.finished:
                chunk = cursor.next(65536)
                cp, rp = chunk.cancel_positions, chunk.replacement_positions
                if not len(cp):
                    continue
                columns = chunk.columns()
                columns.update(flags=chunk.gate_flags, mode=chunk.modes)
                ratios = candidate_quantities(orders, cancels, cp, rp, chunk.gate_flags)
                inputs = reference_pair_score_inputs(columns, [ratios])
                scores = [REFERENCE_SCORE(None, None, spec, projected_columns=inputs, component_cache={}).array("edge_score")
                          for spec in signatures]
                directed, base = columns["directed_price_change_ticks"], scores[0]
                cancel_first = (chunk.modes & 1) != 0
                variants = (base, np.where(cancel_first, base, np.nan), np.where(cancel_first, np.nan, base),
                    base * urgency[cp], scores[1], scores[2] * exponential_array_exact(-np.abs(directed) / refresh_ticks),
                    scores[2] * (1.0 - exponential_array_exact(-np.maximum(-directed, 0.) / price_ticks)),
                    scores[2] * (1.0 - exponential_array_exact(-np.maximum(directed, 0.) / price_ticks)), scores[2],
                    np.where(cancel_first, (scores[2] * marketability[rp]) * speed[rp], np.nan))
                frame = pd.DataFrame(dict(cancel_order_id=orders.order_id[parents[cp]], cancel_seq=cancels.cancel_seq[cp],
                    replacement_order_id=orders.order_id[rp], replacement_submit_seq=orders.submit_seq[rp],
                    abs_delta_t_seconds=columns["abs_delta_t_seconds"], cancel_ts=pd.to_datetime(cancels.cancel_ts_ns[cp]),
                    directed_price_change_ticks=directed))
                for retained, values in zip(winners, variants, strict=True):
                    frame["edge_score"] = values
                    picked = match_candidate_edges(frame, mode="local_best")
                    for row in picked.itertuples(index=False):
                        key = row.cancel_seq
                        rank = (-row.edge_score, row.abs_delta_t_seconds, row.replacement_submit_seq, row.replacement_order_id)
                        if key not in retained or rank < retained[key][0]:
                            retained[key] = (rank, row)
        finally:
            cursor.close()

    matched_banks = [pd.DataFrame.from_records([row._asdict() for _, row in bank.values()]) for bank in winners]
    source = matched_banks.pop(8)
    execution_winners = matched_banks.pop()
    priority_price, priority_queue = priority["c_priceprio"], priority["c_queue"]
    primitive = build_f16_priority_primitives(source, prestate[prestate.event_leg.eq("cancel")],
                                               prestate[prestate.event_leg.eq("order")])
    old, new, directed, valid = primitive.old_ahead, primitive.new_ahead, primitive.directed_price_ticks, primitive.observable
    improves = valid & (directed == 0.) & (new < old)
    lower = valid & (directed == 0.) & (new > old)
    raised = valid & (directed > 0.)
    reduced = valid & (directed < 0.)
    multiplier = np.zeros((4, len(source)))
    multiplier[0, improves] = 1. - np.exp(-((old[improves] - new[improves]) / old[improves]) / priority_queue)
    multiplier[1, raised] = 1. - np.exp(-directed[raised] / priority_price)
    multiplier[2, valid & (directed == 0.) & (old <= 0.) & (new <= 0.)] = 1.
    multiplier[3, reduced] = 1. - np.exp(directed[reduced] / priority_price)
    multiplier[3, lower] = 1. - np.exp(-((new[lower] - old[lower]) / new[lower]) / priority_queue)
    for column in multiplier:
        if source.empty:
            matched_banks.append(source)
        else:
            value = np.where(valid, np.clip(source.edge_score.to_numpy() * column, 0., 1.), np.nan)
            matched_banks.append(source.assign(edge_score=value))
    matched_banks.append(execution_winners)
    contributions, observable = [], []
    for matched in matched_banks:
        result = _pair_evidence_output(artifacts, "repost", matched)
        observed = factor_observability(pd.Series(result.horizon_anchors), HorizonSpec("repost", "cancel_ts",
            signature.theta_wall_seconds, p=signature.p), window_spec=window).to_numpy(bool)
        values = result.scores.to_numpy(np.float64)
        visible = np.isfinite(values) & observed & context.lifecycle_quality_mask
        observable.append(visible)
        contributions.append(np.where(visible, values, 0.))
    expected = directional_reference(context, np.column_stack(contributions), np.column_stack(observable))
    reference_seconds = time.perf_counter() - started
    mode_args = [*candidate_options(gate, quote, False), *(bytes(_signature_parameter(x)).hex() for x in signatures),
                 str(refresh_ticks), str(price_ticks), str(priority_price), str(priority_queue)]
    return compare_factor_columns(exe, "opening-repost", day, code, tables, page_rows, expected,
        reference_seconds, mode_args=mode_args, orders=int(context.window_count),
        winners_per_factor=[len(value) for value in matched_banks])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    compiler = modes.add_parser("build")
    compiler.add_argument("--build", type=Path, required=True)
    compiler.add_argument("--compiler", default="g++")
    compiler.add_argument("--with-candidates", action="store_true")
    compiler.add_argument("--svml-source", type=Path)
    compiler.add_argument("--bundle-depth", action="store_true", help="retain Arrow and frozen depth math with the executable")
    compiler.add_argument("--pocketfft-source", type=Path)
    compiler.add_argument("--scipy-lsap-source", type=Path)
    run = modes.add_parser("compare")
    run.add_argument("--build", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--date")
    run.add_argument("--code")
    run.add_argument("--opening-replay", action="store_true")
    run.add_argument("--shared-binding", action="store_true")
    run.add_argument("--opening-depth", action="store_true")
    run.add_argument("--formal-depth", action="store_true")
    run.add_argument("--opening-phase", action="store_true")
    run.add_argument("--opening-fifo", action="store_true")
    run.add_argument("--cancel-lifecycle", action="store_true")
    run.add_argument("--candidate-reference-build", type=Path)
    run.add_argument("--score-candidates", action="store_true")
    run.add_argument("--full-local-match", action="store_true")
    run.add_argument("--repost-factors", action="store_true")
    run.add_argument("--chain-factors", action="store_true")
    run.add_argument("--f40-episodes", action="store_true")
    run.add_argument("--f40-candidates", action="store_true")
    run.add_argument("--aggressive-factors", action="store_true")
    run.add_argument("--opening-impacts", action="store_true")
    run.add_argument("--impact-response-factors", action="store_true")
    run.add_argument("--opening-bbo-matches", action="store_true")
    run.add_argument("--production-bbo-matches", action="store_true")
    run.add_argument("--bbo-budget-mib", type=int, default=2048)
    run.add_argument("--bbo-workers", type=int, default=1)
    run.add_argument("--opening-response-templates", action="store_true")
    run.add_argument("--opening-window-states", action="store_true")
    run.add_argument("--opening-order-contexts", action="store_true")
    run.add_argument("--opening-scored-orders", action="store_true")
    run.add_argument("--opening-proxy-orders", action="store_true")
    run.add_argument("--opening-full-orders", action="store_true")
    run.add_argument("--input-order-peers", nargs="+")
    run.add_argument("--compare-tied-order-to-sha256")
    run.add_argument("--scored-order-reference-config", type=Path)
    run.add_argument("--accepted-reference", type=Path)
    run.add_argument("--reference-hot-root", type=Path)
    run.add_argument("--f40-assignment-budget-mib", type=int, default=0)
    run.add_argument("--runtime", type=Path)
    run.add_argument("--full-candidate-audit", action="store_true")
    args = parser.parse_args()
    args.build = args.build.resolve()
    if args.action == "build":
        build(args.build, args.compiler, with_candidates=args.with_candidates, svml_source=args.svml_source,
              pocketfft_source=args.pocketfft_source, scipy_lsap_source=args.scipy_lsap_source,
              bundle_depth=args.bundle_depth)
        return 0
    if args.output.exists():
        raise FileExistsError("probe receipt already exists")
    manifest, executable, core, cli_dependencies = page_build(args.build)
    candidate_sources = manifest.get("candidate_source_sha256", {})
    exe = NativePageCore(core) if args.shared_binding else executable
    if bool(args.date) != bool(args.code):
        parser.error("--date and --code are required together")
    if args.formal_depth and not (args.date and args.opening_depth):
        parser.error("formal depth comparison requires a real dated opening depth request")
    factor_comparison = args.opening_depth or args.opening_phase or args.cancel_lifecycle or args.opening_window_states
    if (factor_comparison or args.opening_fifo) and not args.opening_replay:
        parser.error("factor and FIFO comparisons require opening replay")
    if (factor_comparison or args.f40_candidates or args.aggressive_factors or args.opening_impacts
            or args.impact_response_factors or args.opening_order_contexts):
        check_auxiliary_dependencies(manifest, phase=args.opening_phase or args.opening_window_states)
    if args.candidate_reference_build and (not candidate_sources or not args.opening_replay
            or bool(args.runtime) != bool(args.date)):
        parser.error("candidate comparison needs a candidate-enabled build and opening replay, with a frozen runtime on real inputs")
    if not args.candidate_reference_build and args.full_candidate_audit:
        parser.error("candidate configuration requires a reference build")
    uses_runtime = (args.cancel_lifecycle or args.candidate_reference_build or args.f40_episodes
                    or args.aggressive_factors or args.opening_window_states or args.opening_scored_orders
                    or args.opening_proxy_orders or args.opening_full_orders or args.input_order_peers)
    if uses_runtime and bool(args.runtime) != bool(args.date):
        parser.error("real factor comparisons require the frozen runtime")
    if args.runtime and not uses_runtime:
        parser.error("the runtime is consumed by the frozen factor comparisons")
    if args.score_candidates and (not args.candidate_reference_build
            or any((manifest.get("depth_svml") or {}).get("files", {}).get(name) != val
                   for name, val in SVML_FILES.items())):
        parser.error("scored candidate comparison requires the matching SVML candidate build")
    if args.full_local_match and not args.score_candidates:
        parser.error("full local matching requires the scored candidate comparison")
    if args.repost_factors and (not args.score_candidates or not args.date):
        parser.error("repost comparison requires a scored real-stock sample")
    if args.chain_factors and (not args.full_local_match or not args.date or args.full_candidate_audit):
        parser.error("chain comparison requires a grouped real-stock full local match")
    if args.f40_episodes and (not args.date or not args.opening_replay):
        parser.error("F40 episodes require a real stock and opening replay")
    if args.f40_candidates and (not args.f40_episodes or not candidate_sources):
        parser.error("F40 candidates require the frozen episode comparison and candidate-enabled build")
    if args.aggressive_factors and (not args.date or not args.opening_replay or not candidate_sources):
        parser.error("aggressive cluster comparison requires a real stock and candidate-enabled opening replay")
    if args.opening_impacts and (not args.date or not args.opening_replay or not candidate_sources):
        parser.error("market impact comparison requires a real stock and candidate-enabled opening replay")
    if args.impact_response_factors and (not args.date or not args.candidate_reference_build):
        parser.error("response factor comparison requires a real stock and an independent pair reference build")
    if args.opening_bbo_matches:
        if not (args.date and args.candidate_reference_build):
            parser.error("BBO matching comparison requires a real stock and an independent pair reference build")
        check_assignment_dependency(manifest)
    if (args.production_bbo_matches and not args.opening_bbo_matches
            or not 0 < args.bbo_budget_mib <= 65536
            or not args.production_bbo_matches and args.bbo_budget_mib != 2048):
        parser.error("alternate BBO budgets require the production comparison")
    if not 1 <= args.bbo_workers <= 16 or args.bbo_workers > 1 and (
            not args.production_bbo_matches or args.bbo_budget_mib <= 2048):
        parser.error("parallel BBO comparison needs the production path, a partitioned graph, and 1..16 workers")
    if args.opening_response_templates and not (args.date and args.candidate_reference_build):
        parser.error("response template comparison requires a real stock and an independent pair reference build")
    if args.opening_window_states and not args.date:
        parser.error("window state comparison requires a real stock")
    if args.opening_order_contexts and (not args.date or not args.candidate_reference_build):
        parser.error("order context comparison requires a real stock and an independent pair reference build")
    if args.opening_scored_orders or args.opening_proxy_orders or args.opening_full_orders:
        if not (args.date and args.opening_replay and args.accepted_reference and args.reference_hot_root):
            parser.error("scored order comparison requires a stock and accepted A source for that date")
        check_assignment_dependency(manifest)
    if args.f40_assignment_budget_mib:
        if not args.f40_candidates or not 0 < args.f40_assignment_budget_mib <= 65536:
            parser.error("F40 matching requires a candidate comparison and a positive graph budget up to 64 GiB")
        check_assignment_dependency(manifest)
    if args.input_order_peers:
        peers = args.input_order_peers
        if (not (args.date and args.opening_replay and candidate_sources) or args.code in peers
                or len(peers) > 8 or len(peers) != len(set(peers))):
            parser.error("input-order comparison needs one stock and up to eight distinct grouped-query peers")
        check_auxiliary_dependencies(manifest, phase=True)
        check_assignment_dependency(manifest)
    if args.compare_tied_order_to_sha256:
        target = args.compare_tied_order_to_sha256
        if not args.input_order_peers or len(target) != 64 or any(ch not in "0123456789abcdef" for ch in target):
            parser.error("tied-order search requires a lowercase SHA-256 digest and a stock input-order comparison")
    if args.date:
        day, code = args.date, args.code
        data, queries = stock_day(day, code)
        compare_stock = compare_opening if args.opening_replay else compare
        cases = {"raw_page_batches": compare_stock(exe, day, code, data, 65536)}
        if args.input_order_peers:
            cases["opening_input_order"] = compare_stock_input_order(exe, day, code, data,
                peers=args.input_order_peers, runtime_path=args.runtime, order_reference=args.compare_tied_order_to_sha256)
        if args.opening_fifo:
            cases["opening_fifo"] = compare_fifo(exe, day, code, data, 65536)
        if args.opening_impacts:
            cases["opening_impacts"] = compare_market_impacts(exe, day, code, data, 65536)
        if args.opening_window_states:
            cases["opening_window_states"] = compare_window_states(exe, day, code, data, 65536,
                runtime=json.loads(args.runtime.read_bytes()))
        if args.opening_scored_orders or args.opening_proxy_orders or args.opening_full_orders:
            cases["opening_scored_orders"] = compare_scored_orders(exe, day, code, data, 65536,
                runtime_path=args.runtime, reference=args.accepted_reference, hot_root=args.reference_hot_root,
                proxies=args.opening_proxy_orders, purposes=args.opening_full_orders,
                diagnostic_config=args.scored_order_reference_config)
        if args.opening_bbo_matches or args.opening_response_templates:
            from algobench.formal_engine import load_frozen_gate_bundle

            specs = load_formal_evaluation_specs(
                ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
            gate = load_frozen_gate_bundle(args.runtime, window_spec=specs.factor_windows["open5m_v1"]).gate
            runtime = json.loads(args.runtime.read_bytes())
            if args.opening_bbo_matches:
                cases["opening_bbo_matches"] = compare_bbo_matches(exe, day, code, data, 65536, gate=gate,
                    runtime=runtime, candidate_build=args.candidate_reference_build,
                    production_math=args.production_bbo_matches, budget_mib=args.bbo_budget_mib, workers=args.bbo_workers)
            if args.opening_response_templates:
                cases["opening_response_templates"] = compare_response_templates(exe, day, code, data, 65536, gate=gate,
                    runtime=runtime, candidate_build=args.candidate_reference_build)
        if args.opening_depth:
            cases["opening_depth"] = compare_depth(exe, day, code, data, 65536)
        if args.formal_depth:
            cases["formal_depth"] = compare_formal_depth(args.build, day, code, data)
        if args.opening_phase:
            cases["opening_phase"] = compare_phase(exe, day, code, data, 65536)
        if args.cancel_lifecycle:
            scales = json.loads(args.runtime.read_bytes())["parameters"]
            cases["cancel_lifecycle"] = compare_cancel_lifecycle(exe, day, code, data, 65536, scales=scales)
        if args.aggressive_factors:
            cases["opening_aggressive"] = compare_aggressive_factors(exe, day, code, data, 65536,
                runtime=json.loads(args.runtime.read_bytes()))
        if args.f40_episodes:
            cases["opening_f40_episodes"] = compare_f40_episodes(exe, day, code, data, 65536,
                runtime=json.loads(args.runtime.read_bytes()), candidate_comparison=args.f40_candidates,
                assignment_budget=args.f40_assignment_budget_mib*1024**2)
        if args.candidate_reference_build:
            from algobench.formal_engine import load_frozen_gate_bundle
            specs = load_formal_evaluation_specs(
                ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
            gate = load_frozen_gate_bundle(args.runtime, window_spec=specs.factor_windows["open5m_v1"]).gate
            signature = None
            if args.score_candidates:
                from algobench.formal_pair_reducers import PairScoreSignature
                scales = json.loads(args.runtime.read_bytes())["parameters"]
                signature = PairScoreSignature("seq_both", scales["theta_wall_seconds"], scales["theta_events"],
                    scales["theta_qty"], scales["theta_price_ticks"], 1., 1., 1., 1.,
                    theta_marketability_ticks=scales["theta_marketability_ticks"])
            winners = [] if args.chain_factors else None
            cases["opening_candidates"] = compare_candidates(exe, day, code, data, 65536,
                gate=gate, candidate_build=args.candidate_reference_build, full_audit=args.full_candidate_audit,
                signature=signature, full_match=args.full_local_match, winner_reference=winners)
            if args.chain_factors:
                cases["opening_chains"] = compare_chain_factors(exe, day, code, data, 65536,
                    gate=gate, signature=signature, winners=winners, runtime=json.loads(args.runtime.read_bytes()),
                    candidate_build=args.candidate_reference_build)
            if args.repost_factors:
                priority = json.loads(args.runtime.read_bytes())["structural_calibration"]["parameter_groups"]["f16_priority_scales"]["values"]
                cases["opening_repost"] = compare_repost_factors(exe, day, code, data, 65536,
                    gate=gate, candidate_build=args.candidate_reference_build, signature=signature, priority=priority)
            if args.impact_response_factors:
                cases["opening_impact_responses"] = compare_impact_responses(exe, day, code, data, 65536,
                    gate=gate, runtime=json.loads(args.runtime.read_bytes()), candidate_build=args.candidate_reference_build)
            if args.opening_order_contexts:
                cases["opening_order_contexts"] = compare_order_contexts(exe, day, code, data, 65536,
                    runtime=json.loads(args.runtime.read_bytes()), candidate_build=args.candidate_reference_build)
    elif args.opening_replay:
        day, code, queries = None, None, []
        cases = synthetic_opening(exe, candidate_build=args.candidate_reference_build,
                                  check_depth=args.opening_depth, check_phase=args.opening_phase,
                                  check_score=args.score_candidates, check_lifecycle=args.cancel_lifecycle,
                                  check_fifo=args.opening_fifo, full_match=args.full_local_match)
    else:
        day, code = "2026-03-19", "000001"
        data = synthetic(day, code)
        queries = []
        cases = {"one_row_pages": compare(exe, day, code, data, 1),
                 "batched_pages": compare(exe, day, code, data, 8192),
                 "empty": compare(exe, day, code, {k: v.iloc[:0] for k, v in data.items()}, 1)}
        assert cases["one_row_pages"]["output_sha256"] == cases["batched_pages"]["output_sha256"]
        payload, _, _ = envelope(data, day, code, 1)
        failure_cases = (payload[:-1], b"badmagic" + payload[8:], payload + b"\0")
        for bad in failure_cases:
            check_page_rejection(exe, bad)
    atomic_write_json(args.output, dict(
        schema_version="szse344-page-core-probe-v1", date=day, code=code,
        driver="python-binding" if args.shared_binding else "standalone",
        library_sha256=manifest["library_sha256"],
        real_stock=args.date is not None, cases=cases, queries=queries,
        candidate_reference_build_sha256=sha256(args.candidate_reference_build) if args.candidate_reference_build else None,
        runtime_sha256=sha256(args.runtime) if args.runtime else None,
        build_sha256=sha256(args.build / "BUILD.json"), cpplib_dependencies=cli_dependencies,
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

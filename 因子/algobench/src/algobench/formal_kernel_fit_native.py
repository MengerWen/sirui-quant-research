"""Run the native stock-day → date → period kernel fit using bounded JSON lines."""
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[4]


def _digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


@lru_cache(maxsize=1)
def parquet_fit_build():
    mode = os.environ.get("SIRUI_KERNEL_FIT_ENGINE", "auto")
    if mode == "python" or os.environ.get("SIRUI_KERNEL_FIT_BINARY"):
        return None
    if mode not in ("auto", "native"):
        raise ValueError("kernel fit engine must be auto, native or python")
    name = "fit_open5m_kernel_parquet" + (".exe" if os.name == "nt" else "")
    explicit = os.environ.get("SIRUI_KERNEL_PARQUET_BINARY")
    path = Path(explicit) if explicit else ROOT / ".local-output/native/bin" / name
    if not explicit and not path.exists():
        return None
    identity = json.loads(subprocess.check_output([str(path), "--identity"], timeout=15))
    native = ROOT / "因子/algobench/native"
    expected = {"abi": 1, "source_sha256": _digest(native / "fit_open5m_kernel_scales.cpp"),
                "parquet_source_sha256": _digest(native / "kernel_fit_parquet.hpp"),
                "json_header_sha256": _digest(ROOT / "third_party/nlohmann-json/json.hpp")}
    if not identity.get("arrow_version") or any(identity.get(k) != v for k, v in expected.items()):
        raise ValueError("Parquet kernel fitter differs from its registered sources")
    return path, {**identity, "binary_sha256": _digest(path)}


@lru_cache(maxsize=1)
def kernel_fit_build():
    mode = os.environ.get("SIRUI_KERNEL_FIT_ENGINE", "auto")
    if mode not in ("auto", "python", "native"):
        raise ValueError("kernel fit engine must be auto, native or python")
    if mode == "python":
        return None
    name = "fit_open5m_kernel_scales" + (".exe" if os.name == "nt" else "")
    explicit = os.environ.get("SIRUI_KERNEL_FIT_BINARY")
    path = Path(explicit).resolve() if explicit else ROOT/".local-output/native/bin"/name
    if not explicit and mode == "auto" and not path.exists():
        return None
    expected = dict(abi=1, source_sha256=_digest(ROOT/"因子/algobench/native/fit_open5m_kernel_scales.cpp"),
                    json_header_sha256=_digest(ROOT/"third_party/nlohmann-json/json.hpp"))
    identity = json.loads(subprocess.check_output([str(path),"--identity"], timeout=15))
    if identity != expected:
        raise ValueError("kernel fit binary differs from its registered sources")
    return path, {**identity, "binary_sha256":_digest(path)}


def fit_rows(binary, summaries, dates, contract, normalize_date):
    names = sorted(contract)
    known_dates = set(dates)
    fields = [(name+"__median", name+"__positive_count", name+"__zero_count", name+"__missing_count")
              for name in names]
    process = subprocess.Popen([str(binary)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE,encoding="utf-8")
    with process:
        try:
            process.stdin.write(json.dumps({"dates":dates,"scale_contract":dict(contract)})+"\n")
            for summary in summaries:
                day = summary.get("date")
                if not isinstance(day,str) or day not in known_dates:
                    day = normalize_date(day,"stock-day date")
                row = [day,str(summary.get("code","")).zfill(6)]
                for median,positive,zero,missing in fields:
                    value = float(summary[median])
                    row.append([value if math.isfinite(value) else None, int(summary[positive]),
                                int(summary[zero]), int(summary[missing])])
                process.stdin.write(json.dumps(row,ensure_ascii=False,separators=(",",":"),allow_nan=False)+"\n")
            process.stdin.close()
        except BrokenPipeError:
            pass
        except BaseException:
            process.kill()
            raise
        finally:
            try:
                process.stdin.close()
            except BrokenPipeError:
                pass
            process.stdin=None
        output, error = process.communicate()
        if process.returncode:
            raise ValueError(error.strip() or "native kernel fit failed")
        return json.loads(output)

"""Audited per-family backend freeze for the performance-v2 runtime."""

from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from .contracts import ContractError


BACKEND_FREEZE_ENV = "ALGOBENCH_ML_BACKEND_FREEZE"
BACKEND_FREEZE_SHA256_ENV = "ALGOBENCH_ML_BACKEND_FREEZE_SHA256"


@lru_cache(maxsize=4)
def _load(path_text: str, expected_sha256: str) -> Mapping[str, str]:
    path = Path(path_text).resolve()
    raw = path.read_bytes()
    if expected_sha256 and hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ContractError("backend-freeze artifact hash differs")
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ContractError("backend-freeze artifact is invalid JSON") from exc
    if (
        not isinstance(document, Mapping)
        or document.get("schema_version") != "intraday_ml_backend_freeze_v1"
        or document.get("status") != "pass"
        or document.get("cross_backend_equivalence_claimed") is not False
    ):
        raise ContractError("backend freeze is not admitted")
    families = document.get("families")
    if not isinstance(families, Mapping):
        raise ContractError("backend freeze family mapping is absent")
    result: dict[str, str] = {}
    for family, row in families.items():
        if not isinstance(row, Mapping) or row.get("backend") not in {
            "cpu", "native_cpu", "cuda", "cuda:0",
        }:
            raise ContractError("backend freeze family row is malformed")
        result[str(family)] = str(row["backend"])
    return MappingProxyType(result)


def family_backend(family: str) -> str:
    path = os.environ.get(BACKEND_FREEZE_ENV, "")
    if not path:
        return "cpu"
    mapping = _load(path, os.environ.get(BACKEND_FREEZE_SHA256_ENV, ""))
    if family not in mapping:
        raise ContractError(f"backend freeze is absent for {family}")
    return mapping[family]


def backend_source_record() -> Mapping[str, str | None]:
    path = os.environ.get(BACKEND_FREEZE_ENV, "")
    return {
        "source": "backend_freeze_v1" if path else "legacy_v1_cpu_default",
        "path": str(Path(path).resolve()) if path else None,
        "sha256": os.environ.get(BACKEND_FREEZE_SHA256_ENV) if path else None,
    }

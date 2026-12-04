"""Offline regression of the versioned native Doris input signature."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shlex
import struct
import subprocess

import pyarrow as pa
import pytest


def canonical_order_digest(envelope):
    offset = 8 + len(b"SHPAGES1" + b"600001") + 8
    size, = struct.unpack_from("<Q", envelope, offset)
    table = pa.ipc.open_stream(envelope[offset + 8:offset + 8 + size]).read_all()
    header = {
        "schema_version": "doris-arrow-row-multiset-v1",
        "rows": len(table),
        "fields": [[field.name, str(field.type)] for field in table.schema],
        "missing": False,
    }
    encoded_rows = []
    for index in range(len(table)):
        encoded = bytearray()
        for column in table.columns:
            cell = column[index]
            encoded.append(int(cell.is_valid))
            if not cell.is_valid:
                continue
            if pa.types.is_string(cell.type):
                data = cell.as_py().encode("utf-8")
                encoded.extend(struct.pack("<Q", len(data)))
                encoded.extend(data)
            elif pa.types.is_timestamp(cell.type):
                encoded.extend(struct.pack("<q", cell.value))
            else:
                fmt = {pa.int32(): "<i", pa.int64(): "<q", pa.float64(): "<d"}
                encoded.extend(struct.pack(fmt[cell.type], cell.as_py()))
        encoded_rows.append(sha256(encoded).digest())
    payload = json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(payload + b"\0" + b"".join(sorted(encoded_rows))).hexdigest()


def test_replay_signs_row_multisets(tmp_path):
    command = os.environ.get("SIRUI_DORIS_STREAM_TEST_COMMAND")
    if not command:
        pytest.skip("set SIRUI_DORIS_STREAM_TEST_COMMAND to the built offline CLI")
    prefix = shlex.split(command)
    fixtures = Path(__file__).resolve().parents[1] / "native/doris_stream/fixtures"
    config = json.loads((fixtures / "sse.json").read_bytes())
    config["replay_tables"] = {name: f"{name}.tsv" for name in config["plan"]["tables"]}
    for name, filename in config["replay_tables"].items():
        if name != "order":
            (tmp_path / filename).write_bytes((fixtures / filename).read_bytes())
    config["audit_input_multiset"] = True
    original = "21\t101\t600001\t12\t10.3\t2024-01-02 09:30:01\tB\t21\tA"
    changed = original.replace("\t12\t", "\t13\t")
    order = tmp_path / "order.tsv"
    path = tmp_path / "replay.json"

    def run(rows):
        order.write_text("\n".join(rows) + "\n", encoding="ascii")
        path.write_text(json.dumps(config), encoding="utf-8")
        argument = path.as_posix()
        if prefix[0].lower() in {"wsl", "wsl.exe"}:
            argument = f"/mnt/{path.drive[0].lower()}/{argument[3:]}"
        result = subprocess.run([*prefix, "replay", argument], capture_output=True, timeout=15)
        messages = [json.loads(line) for line in result.stderr.splitlines()]
        return result, messages[0]

    result, legacy = run([original])
    assert result.returncode == 0, result.stderr
    assert legacy["input_verified"] is True
    assert legacy["input_sha256"] == config.pop("expected_input_sha256")["600001"]
    result, ordered = run([original, changed, original])
    assert result.returncode == 0, result.stderr
    assert ordered["input_multiset_tables"]["order"]["sha256"] == canonical_order_digest(result.stdout)
    digest = ordered["input_multiset_sha256"]
    config["expected_input_multiset_sha256"] = {"600001": digest}
    result, reversed_rows = run([changed, original, original])
    assert result.returncode == 0, result.stderr
    assert reversed_rows["input_sha256"] != ordered["input_sha256"]
    assert reversed_rows["input_multiset_sha256"] == digest
    assert reversed_rows["input_multiset_verified"] is True

    for rows in ([original, changed], [changed, original, changed]):
        result, error = run(rows)
        assert result.returncode == 1 and not result.stdout
        assert "input multiset" in error["error"]

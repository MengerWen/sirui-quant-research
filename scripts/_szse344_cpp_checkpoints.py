"""Writable stock-panel checkpoints for one immutable experimental run identity."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from algobench.formal_model328_manifest import content_hash
from algobench.ml.artifacts import atomic_write_json


def write_packet(path: Path, payload: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, prefix=".packet-", delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            staged.unlink()
            raise
    os.replace(staged, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@dataclass(frozen=True)
class NativeCheckpoints:
    root: Path
    identity: str

    @classmethod
    def initialize(cls, root: Path, contract):
        root = root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        marker = root / "identity.json"
        identity = content_hash(contract)
        expected = dict(schema_version="szse344-native-checkpoints-v1", identity=identity, contract=contract)
        if marker.exists():
            if json.loads(marker.read_bytes()) != expected:
                raise ValueError("native checkpoint identity differs from the requested run")
        else:
            if any(root.iterdir()):
                raise ValueError("native checkpoint root lacks the experiment identity")
            atomic_write_json(marker, expected)
        return cls(root, identity)

    def load(self, code):
        received = self.root / (code + ".json")
        if not received.exists():
            return None
        contract = json.loads(received.read_bytes())
        if contract["identity"] != self.identity or contract["code"] != code:
            raise ValueError(f"native checkpoint receipt identity differs for {code}")
        path = self.root / (code + ".arrow")
        size = path.stat().st_size
        if size != contract["bytes"] or not 0 < size <= 16 * 1024**2:
            raise ValueError(f"native checkpoint payload size differs for {code}")
        payload = path.read_bytes()
        if hashlib.sha256(payload).hexdigest() != contract["sha256"]:
            raise ValueError(f"native checkpoint payload digest differs for {code}")
        return payload, contract["metrics"]

    def save(self, code, encoded, metrics):
        if (self.root / (code + ".json")).exists():
            raise ValueError(f"native checkpoint already exists for {code}")
        payload = bytes(encoded)
        if not 0 < len(payload) <= 16 * 1024**2:
            raise ValueError(f"native checkpoint payload exceeds budget for {code}")
        write_packet(self.root / (code + ".arrow"), payload)
        atomic_write_json(self.root / (code + ".json"), dict(identity=self.identity, code=code, bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(), metrics=metrics))

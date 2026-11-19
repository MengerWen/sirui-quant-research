"""Verify existing Shanghai objects staged for the approved account-to-account transfer."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from run_intraday_r05_attribution import decode_parquet


SHANGHAI_ROOT = Path('/home/wenjie/hdd-store/outputs/sirui')
PREPARE = SHANGHAI_ROOT / 'wenjie-csi2000-base-position-20261116-01a1e30d/prepare'
MAXIMUM_BYTES = 64 << 20


@dataclass(frozen=True)
class TransferredShanghai:
    control: Path

    def read(self, path, digest, size=None):
        path = Path(path)
        path.relative_to(SHANGHAI_ROOT)
        if (len(digest) != 64 or any(char not in '0123456789abcdef' for char in digest)
                or size is not None and not 0 < size <= MAXIMUM_BYTES):
            raise ValueError(f'Invalid signed Shanghai input descriptor: {path}')
        if path.parent == PREPARE:
            filename = 'manifest-wenjie.json' if path.name == 'manifest.json' else path.name
            target = self.control / 'shanghai-import' / filename
        else:
            target = self.control / 'shanghai-sources' / digest
        if target.resolve() != target or not target.is_file():
            raise ValueError(f'Missing canonical transferred object: {path}')
        with target.open('rb') as stream:
            raw = stream.read((size if size is not None else MAXIMUM_BYTES) + 1)
        if (len(raw) > MAXIMUM_BYTES or size is not None and len(raw) != size
                or sha256(raw).hexdigest() != digest):
            raise ValueError(f'Transferred Shanghai object differs: {path}')
        return raw

    def json(self, path, digest):
        return json.loads(self.read(path, digest))

    def frame(self, record, columns=None):
        return decode_parquet(self.read(record['path'], record['sha256'], record.get('bytes')), columns)

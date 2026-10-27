"""验收用的只读证据映射：内容、SHA 与原始引用身份保持不变。"""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path


@contextmanager
def local_compatibility_sources(root):
    if root is None or not (Path(root)/'compatibility-source-map.json').exists():
        yield
        return
    import algobench.formal_calibration_compatibility as compatibility
    import algobench.formal_runtime_corrected344 as runtime
    directory = Path(root).resolve()
    entries = json.loads((directory/'compatibility-source-map.json').read_bytes())
    sources = {}
    for row in entries:
        local = (directory/row['file']).resolve()
        if directory not in local.parents or local.stat().st_size > 8*1024**2:
            raise ValueError('compatibility copy is outside the bounded local source directory')
        if hashlib.sha256(local.read_bytes()).hexdigest() != row['sha256']:
            raise ValueError('compatibility copy SHA differs')
        sources[str(Path(row['path']))] = local,row['sha256']
    original = compatibility.Path,runtime.Path
    class VerifiedPath(type(Path())):
        def read_bytes(self):
            source = sources.get(str(self))
            if source is None: return super().read_bytes()
            local,digest = source
            raw = Path(local).read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest: raise ValueError('compatibility copy SHA differs')
            return raw
    compatibility.Path = runtime.Path = VerifiedPath
    try:
        yield
    finally:
        compatibility.Path,runtime.Path = original

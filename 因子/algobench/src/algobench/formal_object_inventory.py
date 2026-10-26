"""Measure a registered object set with bounded reads and canonical output order."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import stat


def measure_registered_artifacts(objects, root, paths, optional, expected, *, mount, uid, read, workers=8):
    if type(workers) is not int or not 1<=workers<=16:
        raise ValueError('object inventory concurrency must be between one and sixteen')
    root=Path(os.path.abspath(root));mount=Path(os.path.abspath(mount))
    optional={Path(os.path.abspath(v)) for v in optional}
    expected={Path(os.path.abspath(k)):v for k,v in expected.items()}
    selected=[]
    for original in sorted(paths):
        original=Path(original)
        if '..' in original.parts:raise ValueError('registered artifact path has relative segments')
        path=Path(os.path.abspath(original))
        if root not in path.parents:raise ValueError('registered artifact escapes its factor bank')
        selected.append((path,path.relative_to(mount).as_posix()))
    def measure(item):
        path,key=item
        try:identity=read(objects.head,key)
        except Exception as error:
            if path in optional and getattr(error,'status',None)==404:return None
            raise
        if (identity.get('uid')!=str(uid) or not stat.S_ISREG(int(identity.get('mode') or '0'))
                or type(identity.get('bytes')) is not int or identity['bytes']<0
                or path in expected and identity['bytes']!=expected[path]):
            raise ValueError('registered artifact ownership, type or size differs')
        return dict(key=key,bytes=identity['bytes'])
    with ThreadPoolExecutor(max_workers=min(workers,max(1,len(selected)))) as pool:
        rows=[row for row in pool.map(measure,selected) if row is not None]
    return sorted(rows,key=lambda row:row['key'])

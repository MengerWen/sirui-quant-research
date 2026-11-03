"""Measure a registered object set with bounded reads and canonical output order."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import stat


def measure_registered_artifacts(objects, root, paths, optional, expected, *, mount, uid, read, workers=8,
                                 include_identity=False):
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
        from .formal_large_artifact_retention import require_full, accepted_inventory_identity
        require_full(path)
        try:identity=read(objects.head,key)
        except Exception as error:
            if getattr(error,'status',None)!=404:raise
            identity=accepted_inventory_identity(path,objects=objects)
            if identity is None:
                if path in optional:return None
                raise
        if (identity.get('uid')!=str(uid) or not stat.S_ISREG(int(identity.get('mode') or '0'))
                or type(identity.get('bytes')) is not int or identity['bytes']<0
                or path in expected and identity['bytes']!=expected[path]):
            raise ValueError('registered artifact ownership, type or size differs')
        result=dict(key=key,bytes=identity['bytes'])
        if include_identity:
            if (identity.get('key',key)!=key or any(not isinstance(identity.get(name),str)
                    or not identity[name] for name in ('etag','modified'))):
                raise ValueError('registered artifact has no complete native object identity')
            result.update(etag=identity['etag'],modified=identity['modified'],
                uid=identity['uid'],mode=str(identity['mode']))
        return result
    with ThreadPoolExecutor(max_workers=min(workers,max(1,len(selected)))) as pool:
        rows=[row for row in pool.map(measure,selected) if row is not None]
    return sorted(rows,key=lambda row:row['key'])

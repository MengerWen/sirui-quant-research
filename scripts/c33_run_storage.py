"""C3.3 local working files and verified terminal publication."""
from pathlib import Path
import os
import shutil
import subprocess

from prescreen_runtime import publish_file, write_json


def validate_hot_root(path):
    path = Path(path).absolute()
    base = Path('/tmp').resolve()
    resolved = path.resolve(strict=True)
    if path.is_symlink() or resolved.parent != base or not resolved.name.startswith('sirui-c33-'):
        raise ValueError('C3.3 hot root must be an isolated /tmp/sirui-c33-* directory')
    if not resolved.is_dir() or resolved.stat().st_uid != os.getuid():
        raise ValueError('C3.3 hot root must belong to the current user')
    filesystem = subprocess.check_output(['findmnt', '-n', '-o', 'FSTYPE', '-T', str(resolved)], text=True).strip()
    if filesystem not in {'tmpfs', 'ext4', 'xfs', 'btrfs'}:
        raise ValueError(f'C3.3 hot root requires local storage: {filesystem}')
    return resolved


def publish_work_files(work, durable, *, workers=8):
    """Publish closed metadata/reports; large final parts use the bounded sink."""
    from concurrent.futures import ThreadPoolExecutor
    work, durable = Path(work), Path(durable)
    files = sorted(p for p in work.rglob('*') if p.is_file() and not p.name.startswith('.'))
    if any(p.is_symlink() or not p.resolve().is_relative_to(work.resolve()) for p in files):
        raise ValueError('working artifacts must remain inside the local run root')
    directories = {durable / p.relative_to(work).parent for p in files}
    for directory in sorted(directories):
        directory.mkdir(parents=True, exist_ok=True)
    def publish(path):
        relative = path.relative_to(work)
        return relative.as_posix(), publish_file(path, durable / relative, prepare_parent=False)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return dict(pool.map(publish, files))


def finish_hot_run(hot, durable, *, recover=True):
    """Called only after the guard is terminal; preserve diagnostics then free tmp."""
    hot, durable = validate_hot_root(hot), Path(durable)
    published = publish_work_files(hot / 'work', durable) if recover else {}
    files = [p for p in hot.rglob('*') if p.is_file()]
    if any(p.is_symlink() or not p.resolve().is_relative_to(hot) for p in hot.rglob('*')):
        raise ValueError('unexpected symlink in local working directory')
    inventory = {'hot_root': str(hot), 'released_files': len(files),
                 'released_bytes': sum(p.stat().st_size for p in files),
                 'diagnostic_sha256': published, 'raw_l2_disk_cache': False}
    shutil.rmtree(hot)
    inventory['removed'] = not hot.exists()
    write_json(durable / 'hot_cleanup.json', inventory, allow_nan=False)

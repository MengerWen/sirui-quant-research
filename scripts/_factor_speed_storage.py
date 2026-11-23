"""Bounded benchmark accounting, independent of full-period calibration reservations."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from _open5m_t1_storage import local_bytes
from algobench.artifact_io import ObjectPublication
from cleanup_s3_retired_trials import client
from cleanup_wangly_s3 import inventory, mc_inventory, tree_inventory
from inspect_factor_computation_sse_inputs import LEGACY_SSE_CALIBRATION_PREFIX, storage_inventory
from _storage_reads import storage_read
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES

CONTROL = Path('/home/wenjie/.local/state/sirui/factor-speed-20261026')
PERSISTENT_LIMIT = 256*1024**2
CONTROL_LIMIT = 32*1024**2
HOT_LIMIT = 4*1024**3
HOT_ROOT = Path('/tmp/wenjie-factor-speed-20261026')


SZSE_TRIAL = 'szse-cpp-calibration-20261122'
STRUCTURAL_DAY_BYTES = 2 * 1024**3
STRUCTURAL_HOT_BYTES = 8 * 1024**3
# The campaign retains independent candidate and control intervals of up to five days each.
STRUCTURAL_COMPARISON_BYTES = 2 * 5 * STRUCTURAL_DAY_BYTES


def bounded_directory_inventory(objects, prefix, hot_root, *, publication=None):
    # The trial campaign retains derived stock receipts and a directory for each F40 stage.
    flat_pages = {LEGACY_SSE_CALIBRATION_PREFIX: 16, f'outputs/sirui/{SZSE_TRIAL}/':128}.get(prefix)
    max_pages = 1024 if flat_pages is not None else 512
    hot_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='capacity-inventory-', dir=hot_root) as out:
        directory = Path(out)
        summary = None
        if publication is not None:
            directory = directory / 'native'
            summary = mc_inventory(objects, prefix, directory, max_pages=8, seconds=8, page_size=1000,
                                   publication=publication)
        if (summary is None or not summary['complete']) and flat_pages is not None:
            directory = Path(out) / 'flat'
            summary = inventory(objects, prefix, directory, max_pages=flat_pages, seconds=90, page_size=64)
        if summary is None or not summary['complete']:
            directory = Path(out) / 'tree'
            with ThreadPoolExecutor(max_workers=4) as executor:
                summary = tree_inventory(objects, prefix, directory, max_pages=max_pages, seconds=180,
                    page_size=100, page_executor=executor)
        if not summary['complete'] or summary['objects'] > 8000:
            status = {name: summary.get(name) for name in ('pages', 'objects', 'error')}
            status['pending_directories'] = len(summary.get('pending', ()))
            raise ValueError(f'Benchmark directory inventory incomplete or outside its budget: {prefix} {status}')
        sizes = [row['bytes'] for page in directory.glob('page-*.json')
                 for row in json.loads(page.read_bytes())['rows']]
        if len(sizes) != summary['objects'] or any(size < 0 for size in sizes) or sum(sizes) != summary['logical_bytes']:
            raise ValueError('Benchmark directory inventory contains inconsistent object sizes')
        return dict(bytes=summary['logical_bytes'], objects=summary['objects'])


def benchmark_storage(hot, *, campaign='factor-speed-20261026', structural_days=0):
    if campaign not in ('factor-speed-20261026', SZSE_TRIAL):
        raise ValueError('unregistered kernel benchmark namespace')
    if type(structural_days) is not int or not 0 <= structural_days <= 5 or (structural_days and campaign != SZSE_TRIAL):
        raise ValueError('structural budget requires one to five registered Shenzhen trial days')
    # The same Shenzhen prefix retains both scalar kernel summaries and the F40 day supports.
    persistent_limit = PERSISTENT_LIMIT + (STRUCTURAL_COMPARISON_BYTES if campaign == SZSE_TRIAL else 0)
    planned = structural_days * STRUCTURAL_DAY_BYTES if structural_days else PERSISTENT_LIMIT
    hot_limit = STRUCTURAL_HOT_BYTES if structural_days else HOT_LIMIT
    hot_root = HOT_ROOT.with_name('wenjie-'+campaign)
    control_root = CONTROL.with_name(campaign)
    prefix = f'outputs/sirui/{campaign}/'
    if '..' in Path(hot).parts or not Path(hot).is_relative_to(hot_root):
        raise ValueError('benchmark hot root lies outside its registered namespace')
    objects=client('wenjie')
    inventory_options = {}
    if campaign == SZSE_TRIAL:
        publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie', native_control_reads=True)
        def scoped_inventory(prefix):
            return bounded_directory_inventory(objects, prefix, hot_root, publication=publication)
        inventory_options['inventory_prefix'] = scoped_inventory
    base=storage_read(storage_inventory,objects,task_budget=planned,hot_path=hot_root,
        hot_budget=hot_limit,control_budget=100*1024**2,control_within_h2=True,**inventory_options)
    if campaign == SZSE_TRIAL:
        total = scoped_inventory(prefix)['bytes']
    else:
        token=None;tokens=set();seen=set();total=0
        for _ in range(8):
            page=storage_read(objects.page,prefix,token=token)
            for row in page['rows']:
                if row['key'] in seen or row['bytes']<0:
                    raise ValueError('benchmark inventory contains duplicate or invalid objects')
                seen.add(row['key']);total+=row['bytes']
            if page['complete']:break
            token=page['next_token']
            if not token or token in tokens:raise ValueError('benchmark inventory did not advance')
            tokens.add(token)
        else:raise ValueError('benchmark inventory exceeds bounded pages')
    control=local_bytes(control_root)
    required=SYSTEM_FREE_RESERVE_BYTES+max(0,CONTROL_LIMIT-control)
    peak=base['conservative_peak_bytes']+total
    projected = total + planned if campaign == SZSE_TRIAL else total
    return dict(schema_version='factor-speed-storage-v1',source_inventory=base,
        persistent_bytes=total,persistent_limit_bytes=persistent_limit,
        planned_persistent_bytes=planned,projected_campaign_bytes=projected,
        control_bytes=control,control_limit_bytes=CONTROL_LIMIT,
        hot_bytes=base['hot_bytes'],hot_limit_bytes=hot_limit,
        required_system_free_bytes=required,conservative_peak_bytes=peak,
        admitted=(projected<=persistent_limit and control<=CONTROL_LIMIT and base['hot_bytes']<=hot_limit
            and base['system_quota']['available_bytes']>=required
            and peak<=base['account']['details']['quota']['quota']))

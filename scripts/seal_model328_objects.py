"""通过有界对象读取封存已验收的深市因子库。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from result_transfer_contract import (
    ContractError, MANIFEST_NAME, SOURCE_MARKER_NAME, RESERVED_ROOT_NAMES,
    SCHEMA_VERSION, _canonical_json, _manifest_inventory, _validate_relative_path,
)
from cleanup_wangly_s3 import tree_inventory
from algobench.ml.artifacts import atomic_write_json

OBJECT_READ_WORKERS = 8


def collect_subtree(objects_factory, prefix, folder, *, page_size=4, seconds=7200, page_executor=None):
    """目录超时后复用已保存页；只有实际取得新页才能持续重试。"""
    folder = Path(folder)
    state_path = folder / "progress.json"
    before = json.loads(state_path.read_text(encoding="utf-8"))["pages"] if state_path.exists() else 0
    deadline, stalled = time.monotonic() + seconds, 0
    while time.monotonic() < deadline:
        value = tree_inventory(objects_factory(), prefix, folder, max_pages=50000,
                               seconds=min(900, max(1, deadline - time.monotonic())), page_size=page_size,
                               page_executor=page_executor)
        if value["complete"] and not value.get("error"):
            return value
        error = value.get("error")
        if (error and error != "仍有目录请求失败" and not error.startswith("对象请求失败：HTTP 0，")
                or any(not row["error"].startswith("对象请求失败：HTTP 0，")
                       for row in value.get("blocked", []))):
            raise ContractError("subtree inventory failed outside its bounded timeout recovery")
        stalled = stalled + 1 if value["pages"] == before else 0
        if stalled >= 3:
            raise ContractError("subtree inventory made no page progress in three recovery attempts")
        before = value["pages"]
    raise ContractError("subtree inventory exceeded its recovery time budget")


def inventory(objects_factory, prefix, folder, *, page_size=4):
    """复用已验收的目录队列；一级子树互不重叠，最多四路请求。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    top = objects_factory().page(prefix, delimiter="/", limit=32)
    if not top["complete"] or top["next_token"]:
        raise ContractError("factor bank root exceeds the bounded top-level inventory")
    atomic_write_json(folder / "root-page.json", top)

    def one(child):
        relative = child.removeprefix(prefix).removesuffix("/")
        if not child.startswith(prefix) or not relative or "/" in relative:
            raise ContractError("top-level object directory escapes the factor bank")
        return collect_subtree(objects_factory, child, folder / relative, page_size=page_size,
                               page_executor=request_pool)

    with ThreadPoolExecutor(max_workers=4) as request_pool, ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(one, top["children"]))
    if any(not value["complete"] or value.get("error") for value in results):
        raise ContractError("object tree inventory is incomplete; retain its resume records")
    return load_inventory(prefix, folder)


def load_inventory(prefix, folder):
    """从完整分页及目录状态恢复规范对象集合，拒绝遗漏和冲突。"""
    folder = Path(folder)
    top = json.loads((folder / "root-page.json").read_text(encoding="utf-8"))
    if not top.get("complete") or top.get("next_token"):
        raise ContractError("root object page is incomplete")
    rows, directories = list(top["rows"]), set()
    if len(top["children"]) != len(set(top["children"])):
        raise ContractError("duplicate top-level directory")
    for child in top["children"]:
        relative = child.removeprefix(prefix).removesuffix("/")
        if not child.startswith(prefix) or not relative or "/" in relative:
            raise ContractError("top-level directory escapes the factor bank")
        state_root = folder / relative
        state = json.loads((state_root / "progress.json").read_text(encoding="utf-8"))
        if (state.get("prefix") != child or not state.get("complete") or state.get("error")
                or state.get("pending") or state.get("blocked")):
            raise ContractError("subtree object inventory is incomplete")
        directories.update(state["discovered"])
        count = 0
        for index in range(1, state["pages"] + 1):
            page = json.loads((state_root / f"page-{index:05d}.json").read_text(encoding="utf-8"))
            if not page["prefix"].startswith(child):
                raise ContractError("inventory page escapes its subtree")
            rows.extend(page["rows"])
            count += len(page["rows"])
        if count != state["objects"]:
            raise ContractError("object page count differs from its completed state")
    objects = {}
    for row in rows:
        key = row["key"]
        if (not isinstance(key, str) or not key.startswith(prefix) or key in objects
                or type(row.get("bytes")) is not int or row["bytes"] < 0
                or not isinstance(row.get("etag"), str) or not row["etag"]):
            raise ContractError("object key escapes the bank or is duplicated")
        relative = key[len(prefix):]
        if key.endswith("/"):
            if row["bytes"] != 0:
                raise ContractError("directory marker contains a payload")
            if relative:
                directories.add(key)
        elif Path(relative).parent != Path(".") or relative not in RESERVED_ROOT_NAMES:
            _validate_relative_path(relative)
        else:
            continue
        objects[key] = row
    names = []
    for directory in directories:
        if not directory.startswith(prefix) or not directory.endswith("/"):
            raise ContractError("directory key escapes the bank")
        names.append(_validate_relative_path(directory[len(prefix):-1]))
    files = {key[len(prefix):]: row for key, row in objects.items() if not key.endswith("/")}
    if len(files) > 250000 or sum(row["bytes"] for row in files.values()) > 256 * 1024**3:
        raise ContractError("factor bank exceeds its bounded seal inventory")
    if set(names) & set(files):
        raise ContractError("object file conflicts with a directory")
    directory_names = set(names)
    for relative in files:
        if any(parent.as_posix() not in directory_names for parent in Path(relative).parents if parent != Path(".")):
            raise ContractError("object file has an undiscovered parent directory")
    return dict(directories=sorted(set(names)), objects=objects, files=dict(sorted(files.items())))


def signatures(tree):
    return {key: (row["bytes"], row["etag"], row.get("modified"))
            for key, row in tree["objects"].items()}


def inventory_sha256(tree):
    return hashlib.sha256(_canonical_json(dict(directories=tree["directories"],
                                               objects=signatures(tree)))).hexdigest()


def merge_directory_markers(tree, prefix, supplement):
    """合入目录权限补齐的原生列表凭证，原文件集合与身份保持不变。"""
    if (supplement.get("schema") != "model328-directory-markers-v1"
            or supplement.get("complete") is not True or supplement.get("prefix") != prefix
            or supplement.get("inventory_sha256") != inventory_sha256(tree)):
        raise ContractError("directory marker supplement belongs to another complete inventory")
    allowed = {prefix, *(prefix + name + "/" for name in tree["directories"])} - set(tree["objects"])
    rows = {}
    for row in supplement.get("rows", []):
        key = row.get("key")
        if (key not in allowed or key in rows or type(row.get("bytes")) is not int or row["bytes"] != 0
                or not isinstance(row.get("etag"), str) or not row["etag"]):
            raise ContractError("directory marker supplement changes the file or directory contract")
        try:
            modified = datetime.fromisoformat(row["modified"].replace("Z", "+00:00"))
            if modified.tzinfo is None:
                raise ValueError("missing timezone")
        except (KeyError, AttributeError, TypeError, ValueError) as error:
            raise ContractError("directory marker lacks a valid native list timestamp") from error
        rows[key] = row
    if set(rows) != allowed:
        raise ContractError("directory marker supplement does not cover exactly the missing markers")
    return dict(tree, objects={**tree["objects"], **rows})


def check_identity(objects, row, *, directory=False):
    identity = objects.head(row["key"])
    mode = int(identity.get("mode") or "0")
    kind = stat.S_IFMT(mode)
    expected = stat.S_IFDIR if directory else stat.S_IFREG
    if (identity.get("uid") != "1007" or not mode or kind not in (0, expected)
            or identity["bytes"] != row["bytes"] or identity["etag"] != row["etag"]):
        raise ContractError("object owner, type or inventory identity differs")
    return identity


def hash_files(objects_factory, tree, folder, phase, *, expected=None, progress=None):
    """完整 GET 的证明按对象身份保存；两个验收阶段各有独立记录。"""
    folder = Path(folder)
    checkpoint = folder / f"{phase}-hashes.json"
    cache = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.exists() else {}
    results = {}

    def one(item):
        relative, row = item
        objects = objects_factory()
        identity = check_identity(objects, row)
        old = cache.get(relative)
        if old and old.get("identity") == identity:
            digest = old["sha256"]
        else:
            digest = objects.hash(identity)
        if (not isinstance(digest, str) or len(digest) != 64
                or any(character not in "0123456789abcdef" for character in digest)
                or expected is not None and digest != expected[relative]["sha256"]):
            raise ContractError(f"object SHA-256 differs: {relative}")
        return relative, dict(identity=identity, sha256=digest)

    items = list(tree["files"].items())
    saved_at = time.monotonic()
    try:
        with ThreadPoolExecutor(max_workers=OBJECT_READ_WORKERS) as pool:
            for start in range(0, len(items), 32):
                futures = [pool.submit(one, item) for item in items[start:start + 32]]
                for future in as_completed(futures):
                    relative, record = future.result()
                    results[relative] = record
                    cache[relative] = record
                    if progress:
                        progress(phase, len(results), len(items), relative)
                if len(results) % 256 == 0 or time.monotonic() - saved_at >= 30:
                    atomic_write_json(checkpoint, cache)
                    saved_at = time.monotonic()
    finally:
        atomic_write_json(checkpoint, cache)
    return {relative: row["sha256"] for relative, row in results.items()}


def seal_objects(objects_factory, publisher, root, work, initial, *, expected_identity, fresh_inventory,
                 progress=None):
    """沿用 v1 契约，在最后完整回读及树复核通过后发布完成标记。"""
    from algobench.prescreen_runtime import publish_file
    from algobench.formal_artifact_retirement import require_historical_artifact
    root, work = Path(root), Path(work)
    work.mkdir(parents=True, exist_ok=True)
    prefix = publisher.target(root).split("/", 2)[2] + "/"
    for relative in initial["files"]:
        require_historical_artifact(root / relative)
    marker_keys = {prefix, *(prefix + name + "/" for name in initial["directories"])}
    if not marker_keys <= set(initial["objects"]):
        raise ContractError("directory identity requires an explicit object marker")
    markers = [initial["objects"][key] for key in sorted(marker_keys)]
    def check_marker(row):
        return check_identity(objects_factory(), row, directory=True)
    with ThreadPoolExecutor(max_workers=OBJECT_READ_WORKERS) as pool:
        completed = 0
        for start in range(0, len(markers), 32):
            for identity in pool.map(check_marker, markers[start:start + 32]):
                completed += 1
                if progress:
                    progress("directory_identity", completed, len(markers), identity["key"])
    if publisher.read_json(root / "_IMPORT_VERIFIED", optional=True) is not None:
        raise ContractError("source factor bank contains a target import marker")
    marker = publisher.read_json(root / SOURCE_MARKER_NAME, optional=True)
    def check_control(name):
        client = objects_factory()
        check_identity(client, client.head(prefix + name))
    if marker is not None:
        check_control(SOURCE_MARKER_NAME)
    if marker is None:
        hashes = hash_files(objects_factory, initial, work, "publication", progress=progress)
        manifest = dict(schema_version=SCHEMA_VERSION, **expected_identity,
                        generated_at_utc=datetime.now(timezone.utc).isoformat(),
                        directories=initial["directories"],
                        files=[dict(path=name, bytes=row["bytes"], sha256=hashes[name])
                               for name, row in initial["files"].items()])
        _manifest_inventory(manifest)
        local = work / MANIFEST_NAME
        local.write_bytes(_canonical_json(manifest))
        publish_file(local, root / MANIFEST_NAME, object_publication=publisher, prepare_parent=False)
    manifest, manifest_hash = publisher.read_json(root / MANIFEST_NAME, with_sha256=True)
    check_control(MANIFEST_NAME)
    if any(manifest.get(key) != value for key, value in expected_identity.items()):
        raise ContractError("published object manifest belongs to another result identity")
    directories, expected = _manifest_inventory(manifest)
    if directories != initial["directories"] or set(expected) != set(initial["files"]):
        raise ContractError("object manifest file or directory set differs")
    if any(expected[name]["bytes"] != row["bytes"] for name, row in initial["files"].items()):
        raise ContractError("object manifest byte counts differ")
    if marker is not None and (marker.get("schema_version") != SCHEMA_VERSION
                              or marker.get("run_id") != manifest["run_id"]
                              or marker.get("manifest_sha256") != manifest_hash):
        raise ContractError("existing completion marker conflicts with its manifest")
    hash_files(objects_factory, initial, work, "verification", expected=expected, progress=progress)
    final = fresh_inventory()
    if (final["directories"] != initial["directories"] or signatures(final) != signatures(initial)):
        raise ContractError("object tree changed during complete verification")
    if marker is None:
        marker = dict(schema_version=SCHEMA_VERSION, run_id=manifest["run_id"],
                      manifest_sha256=manifest_hash, published_at_utc=datetime.now(timezone.utc).isoformat())
        local = work / SOURCE_MARKER_NAME
        local.write_bytes(_canonical_json(marker))
        publish_file(local, root / SOURCE_MARKER_NAME, object_publication=publisher, prepare_parent=False)
    check_control(SOURCE_MARKER_NAME)
    actual = publisher.read_json(root / SOURCE_MARKER_NAME)
    if actual != marker or publisher.readback_sha256(root / MANIFEST_NAME) != manifest_hash:
        raise ContractError("sealed object controls differ on independent readback")
    return dict(status="sealed", run_root=str(root), **expected_identity,
                manifest_sha256=manifest_hash, file_count=len(expected), directory_count=len(directories),
                total_bytes=sum(row["bytes"] for row in expected.values()),
                direct_object_readback_files=len(expected) + 2)


def require_stopped_production(root):
    """结果提交期间不得仍有同账户生产者写入该目录。"""
    import psutil
    for process in psutil.process_iter(["pid", "cmdline", "status", "uids"]):
        info = process.info
        if info["pid"] == os.getpid() or info["status"] == psutil.STATUS_ZOMBIE:
            continue
        if info["uids"] and info["uids"].real != os.getuid():
            continue
        command = " ".join(info["cmdline"] or [])
        if str(root) in command and "run_szse_model328_factor_recompute.py" in command:
            raise ContractError("factor production still references the result being sealed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--inventory-root", type=Path, required=True)
    parser.add_argument("--final-acceptance-sha256", required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--page-size", type=int, choices=range(3, 65), default=4)
    args = parser.parse_args(argv)
    import subprocess
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip() != args.expected_revision:
        raise ContractError("object sealer source differs from the deployed revision")
    mount = Path("/home/wangly/hdd-store")
    base = mount / "outputs/sirui/published/szse-model328-factor-bank/full-601d-20261012T1420Z"
    if (os.getuid() != 1007 or Path(os.path.abspath(args.run_root)) != base / "factor-bank"
            or not str(args.work_root.resolve()).startswith("/tmp/wangly-")
            or args.work_root.is_symlink() or args.work_root.resolve().is_relative_to(args.run_root)):
        raise ContractError("object seal account or paths differ from the authorized factor run")
    from cleanup_precheck_prediction_exports import VersioningObjects
    from algobench.prescreen_runtime import ObjectPublication, publish_file
    publisher = ObjectPublication(str(mount), "sirui-wangly/wangly", native_control_reads=True)
    final, final_hash = publisher.read_json(args.run_root / "final_acceptance.json", with_sha256=True)
    result, result_hash = publisher.read_json(args.run_root / "FACTOR_BANK_RESULT.json", with_sha256=True)
    if (final_hash != args.final_acceptance_sha256 or result.get("final_acceptance_sha256") != final_hash
            or final.get("status") != "accepted" or result.get("status") != "accepted"
            or not result.get("passed") or not result.get("business_correctness_passed")
            or final.get("unresolved_failures") or result.get("unresolved_failures")
            or result["coverage"]["dates"] != 601 or result["coverage"]["stock_days"] != 1719612
            or result["coverage"]["no_l2_facts"] != 4999 or len(result["columns"]) != 328):
        raise ContractError("complete model328 scientific acceptance is required before object sealing")
    require_stopped_production(args.run_root)
    args.work_root.mkdir(parents=True, exist_ok=True)
    prefix = publisher.target(args.run_root).split("/", 2)[2] + "/"
    initial = load_inventory(prefix, args.inventory_root)
    supplement = args.inventory_root / "directory-markers.json"
    if supplement.exists():
        initial = merge_directory_markers(initial, prefix, json.loads(supplement.read_text(encoding="utf-8")))
    required = {f"day_receipts/{day}/{source}/{name}.json"
                for day in result["identity"]["canonical_dates"]
                for source in ("old", "cancel_buy", "cancel_sell", "depth", "model328")
                for name in ("COMMIT", "receipt")}
    required.update(f"model328/shards/date={day}.parquet" for day in result["identity"]["canonical_dates"])
    if not required <= set(initial["files"]):
        raise ContractError("native tree inventory omits required accepted day artifacts")
    def progress(phase, completed, total, relative):
        atomic_write_json(args.work_root / "progress.json", dict(phase=phase, completed=completed,
                          total=total, path=relative, updated_utc=datetime.now(timezone.utc).isoformat()))
        if completed % 128 == 0 or completed == total:
            print(json.dumps(dict(phase=phase, completed=completed, total=total)), flush=True)
    def fresh_inventory():
        require_stopped_production(args.run_root)
        return inventory(lambda: VersioningObjects(timeout=90), prefix,
                         args.work_root / "verification-tree", page_size=args.page_size)
    receipt = seal_objects(lambda: VersioningObjects(timeout=90), publisher, args.run_root, args.work_root,
        initial, expected_identity=dict(producer="szse-model328-factor-bank", producer_host=socket.gethostname(),
        git_revision=result["identity"]["revision"], run_id=args.run_root.name), progress=progress,
        fresh_inventory=fresh_inventory)
    link = mount / "outputs/sirui/formal-results/szse-model328-factor-bank-grouped-v1"
    if link.exists() and not link.is_symlink():
        raise ContractError("formal factor entry is not a replaceable symbolic link")
    link.parent.mkdir(parents=True, exist_ok=True)
    temporary = link.with_name(link.name + f".objects.{os.getpid()}")
    temporary.symlink_to(args.run_root, target_is_directory=True)
    os.replace(temporary, link)
    if (link.resolve(strict=True) != args.run_root.resolve(strict=True)
            or hashlib.sha256((link / "FACTOR_BANK_RESULT.json").read_bytes()).hexdigest() != result_hash):
        raise ContractError("formal factor link differs from the accepted object result")
    receipt.update(status="sealed_and_published", formal_link=str(link), physical_root=str(args.run_root),
                   execution_revision=args.expected_revision, final_acceptance_sha256=final_hash,
                   sealed_at_utc=datetime.now(timezone.utc).isoformat())
    path = args.work_root / "seal-publication.json"
    atomic_write_json(path, receipt)
    publish_file(path, base / "continuation-20261016/object-seal-publication.json",
                 object_publication=publisher, prepare_parent=False)
    print(json.dumps(receipt), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

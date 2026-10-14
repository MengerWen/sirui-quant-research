"""Clean the audited wangly IDE, exact model328 copies and archived failed staging."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
try:
    import resource
except ImportError:
    resource = None
import shutil
import stat
import subprocess
import tarfile
import time

from cleanup_calibration_storage import checked_stat, digest, no_references, verify_row, write_json

REPO = Path(__file__).resolve().parents[1]
EVIDENCE = Path("/home/wangly/.cache/sirui-model328-cleanup-20261014")
WORK = Path("/tmp/wangly-model328-cleanup-20261014")
PREFIX = "outputs/sirui/published/szse-model328-factor-bank/"
ARCHIVE_PREFIX = "outputs/sirui/cleanup-archives/wangly-model328-20261014/"
BASELINES = ("baseline-20260113-1cca10f9-r01", "baseline-20260422-1cca10f9-r01")
OPTIMIZED = ("optimized-20260422-8a188a19-r01", "optimized-20260422-bb09717e-r01")
HOT = (Path("/tmp/wangly-szse-model328-baseline-20260113-1cca10f9-r01"),
       Path("/tmp/wangly-szse-model328-full-601d-20261012T1345Z"))
IDE = Path("/home/wangly/.vscode-server/cli/servers/Stable-07f806f999227108933c2e30515b26eecc1fda74")
KEEP_IDE = (IDE.parent / "Stable-7baac39ec3ca969dab74ac12c097f6a486e46593",
            IDE.parent / "Stable-2a59476c9bfcb90b3ddc372c36762471b7dfad1c")
METADATA = REPO / "reports/2026-10/2026-10-14-wangly-storage-audit-evidence/duplicate-metadata.json.gz"
WORKERS = 2


def utc():
    return datetime.now(timezone.utc).isoformat()


def save(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".new")
    write_json(temporary, value)
    os.replace(temporary, path)


def progress(stage, **fields):
    print(json.dumps(dict(stage=stage, utc=utc(), **fields)), flush=True)


def object_key(key, *, target=False):
    path = PurePosixPath(key)
    parts = path.parts
    base = PurePosixPath(PREFIX).parts
    if ".." in parts or path.is_absolute() or parts[:len(base)] != base or key.endswith("/"):
        raise ValueError("object outside research scope")
    run = parts[len(base)]
    if run not in (OPTIMIZED if target else BASELINES + OPTIMIZED):
        raise ValueError("object run is protected")
    if target and ("/derived_day_buckets/" not in key or not key.endswith(".parquet")):
        raise ValueError("only derived bucket Parquet copies may be deleted")
    return key


def root_guard(root):
    root = Path(root)
    if root not in (*HOT, IDE) or root.is_symlink() or root.resolve() != root:
        raise ValueError("local root outside exact whitelist")
    info = root.lstat()
    expected_device = (Path("/tmp") if root in HOT else Path("/home/wangly")).stat().st_dev
    if info.st_uid != os.getuid() or info.st_dev != expected_device or not stat.S_ISDIR(info.st_mode):
        raise ValueError("root owner or filesystem changed")
    return root


def tree_snapshot(root):
    root_guard(root)
    files, links, directories = [], [], []
    for base, dirs, names in os.walk(root, followlinks=False):
        for path in [Path(base), *[Path(base) / n for n in sorted(dirs + names)]]:
            info = path.lstat()
            if info.st_uid != os.getuid() or info.st_dev != root.stat().st_dev:
                raise ValueError("tree owner or filesystem changed")
            row = dict(path=str(path), uid=info.st_uid, dev=info.st_dev,
                       mtime_ns=info.st_mtime_ns, mode=info.st_mode,
                       allocated_bytes=info.st_blocks * 512)
            if stat.S_ISLNK(info.st_mode):
                links.append(dict(row, target=os.readlink(path)))
            elif stat.S_ISDIR(info.st_mode):
                directories.append(row)
            elif stat.S_ISREG(info.st_mode):
                if info.st_nlink != 1:
                    raise ValueError("hard-linked file requires separate accounting")
                files.append(dict(path=str(path), root=str(root), mode=info.st_mode,
                                  **checked_stat(path, root)))
            else:
                raise ValueError("special file in cleanup tree")
    def unique(rows):
        return sorted({r["path"]: r for r in rows}.values(), key=lambda r: r["path"])
    return dict(files=unique(files), links=unique(links), directories=unique(directories))


def plain_snapshot(record):
    return {kind: [{k: v for k, v in row.items()
                    if k not in ("sha256", "retained_source", "archive_member")} for row in rows]
            for kind, rows in record.items()}


def verify_tree(root, record):
    root_guard(root)
    if tree_snapshot(root) != plain_snapshot(record):
        raise ValueError("tree changed after inventory")
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(verify_row, record["files"]))
    no_references([root])


class Objects:
    def __init__(self):
        import boto3
        from botocore.config import Config
        alias = json.loads((Path.home() / ".mc/config.json").read_text())["aliases"]["sirui-wangly"]
        self.s3 = boto3.client("s3", endpoint_url=alias["url"],
                              aws_access_key_id=alias["accessKey"], aws_secret_access_key=alias["secretKey"],
                              config=Config(connect_timeout=4, read_timeout=30, retries={"max_attempts": 0},
                                            max_pool_connections=4, s3={"addressing_style": "path"},
                                            request_checksum_calculation="when_required",
                                            response_checksum_validation="when_required"))

    def head(self, key):
        value = self.s3.head_object(Bucket="wangly", Key=key)
        metadata = value.get("Metadata", {})
        if metadata.get("uid") != "1007" or not stat.S_ISREG(int(metadata.get("mode", "0"))):
            raise ValueError("object ownership or regular-file metadata missing")
        return dict(bytes=value["ContentLength"], etag=value["ETag"],
                    modified=value["LastModified"].isoformat(),
                    uid=metadata["uid"], gid=metadata.get("gid"), mode=metadata["mode"])

    def hash(self, row, destination=None):
        before = self.head(row["key"])
        if before["bytes"] != row["bytes"] or before["etag"] != row["etag"]:
            raise ValueError("object differs from audit")
        if "stat" in row and row["stat"] != before:
            raise ValueError("object identity changed")
        value = self.s3.get_object(Bucket="wangly", Key=row["key"], IfMatch=before["etag"])
        body = value["Body"]
        h, size = hashlib.sha256(), 0
        output = Path(destination).open("xb") if destination is not None else None
        try:
            while block := body.read(8 * 1024**2):
                size += len(block)
                if size > row["bytes"]:
                    raise ValueError("object exceeds declared bytes")
                h.update(block)
                if output:
                    output.write(block)
        finally:
            body.close()
            if output:
                output.close()
        if size != row["bytes"] or self.head(row["key"]) != before:
            raise ValueError("object changed during complete read")
        sha = h.hexdigest()
        if "sha256" in row and row["sha256"] != sha:
            raise ValueError("object SHA-256 differs")
        return dict(row, stat=before, sha256=sha)

    def upload(self, local, key):
        local = Path(local)
        if not key.startswith(ARCHIVE_PREFIX):
            raise ValueError("recovery publication outside task prefix")
        with local.open("rb") as handle:
            self.s3.put_object(Bucket="wangly", Key=key, Body=handle,
                               ContentLength=local.stat().st_size, IfNoneMatch="*",
                               Metadata={"uid": str(os.getuid()), "gid": str(os.getgid()), "mode": "33152"})
        head = self.head(key)
        return self.hash(dict(key=key, bytes=local.stat().st_size, etag=head["etag"], sha256=digest(local)))

    def delete(self, row):
        object_key(row["key"], target=True)
        if self.head(row["key"]) != row["stat"]:
            raise ValueError("target changed before conditional delete")
        self.s3.delete_object(Bucket="wangly", Key=row["key"], IfMatch=row["etag"])
        self.absent(row["key"])

    def absent(self, key):
        from botocore.exceptions import ClientError
        try:
            self.s3.head_object(Bucket="wangly", Key=key)
        except ClientError as error:
            if error.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return
            raise
        raise ValueError("deleted object is still present")


def eligible_groups(metadata):
    groups = []
    seen = set()
    for group in metadata["same_etag_size_groups"]:
        sources = [r for r in group if r["run"] in BASELINES]
        targets = [r for r in group if r["run"] in OPTIMIZED
                   and "/derived_day_buckets/" in r["key"] and r["key"].endswith(".parquet")]
        if not sources or not targets:
            continue
        source = sorted(sources, key=lambda r: r["key"])[0]
        object_key(source["key"])
        for row in targets:
            object_key(row["key"], target=True)
            if row["key"] in seen or (row["bytes"], row["etag"]) != (source["bytes"], source["etag"]):
                raise ValueError("duplicate or inconsistent candidate")
            seen.add(row["key"])
        groups.append(dict(source=source, targets=targets))
    return groups


def dedup_plan(objects):
    metadata = json.loads(gzip.decompress(METADATA.read_bytes()))
    groups = eligible_groups(metadata)
    def verify(group):
        source = objects.hash(group["source"])
        targets = [objects.hash(r) for r in group["targets"]]
        if any(r["sha256"] != source["sha256"] for r in targets):
            raise ValueError("same-etag objects have different full content")
        return dict(source=source, targets=targets)
    verified = []
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for group in pool.map(verify, groups):
            verified.append(group)
            if len(verified) % 25 == 0:
                progress("duplicate_hash", groups=len(verified), total=len(groups))
    record = dict(created_utc=utc(), metadata_sha256=digest(METADATA), groups=verified,
                  target_bytes=sum(r["bytes"] for g in verified for r in g["targets"]))
    save(EVIDENCE / "dedup-plan.json", record)
    return record


def dedup_apply(objects, record):
    expected = {(g['source']['key'], r['key']) for g in eligible_groups(
        json.loads(gzip.decompress(METADATA.read_bytes()))) for r in g['targets']}
    actual = {(g['source']['key'], r['key']) for g in record['groups'] for r in g['targets']}
    if record['metadata_sha256'] != digest(METADATA) or actual != expected:
        raise ValueError('deletion plan differs from the audited exact scope')
    roots = ["/home/wangly/hdd-store/" + PREFIX + run for run in BASELINES + OPTIMIZED]
    no_references(roots)
    def verify(group):
        source = objects.hash(group["source"])
        for row in group["targets"]:
            object_key(row["key"], target=True)
            if objects.hash(row)["sha256"] != source["sha256"]:
                raise ValueError("target and retained source differ")
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(verify, record["groups"]))
    restore = [dict(key=r["key"], bytes=r["bytes"], sha256=r["sha256"],
                    retained_key=g["source"]["key"], retained_sha256=g["source"]["sha256"])
               for g in record["groups"] for r in g["targets"]]
    index = dict(schema="model328-exact-duplicate-restore-v1", created_utc=record["created_utc"], restore=restore,
                 instruction="Restore exact keys from retained_key before checking original publication receipts.")
    save(EVIDENCE / "RESTORE-DUPLICATES.json", index)
    if json.loads((EVIDENCE / "RESTORE-DUPLICATES.json").read_text()) != index:
        raise ValueError("durable restore index readback failed")
    no_references(roots)
    receipt = dict(started_utc=utc(), removed=[], complete=False)
    save(EVIDENCE / "dedup-receipt.json", receipt)
    try:
        for group in record["groups"]:
            no_references(roots)
            if objects.head(group["source"]["key"]) != group["source"]["stat"]:
                raise ValueError("retained source changed")
            for row in group["targets"]:
                objects.delete(row)
                receipt["removed"].append(dict(key=row["key"], bytes=row["bytes"], sha256=row["sha256"]))
            if len(receipt["removed"]) % 50 == 0:
                save(EVIDENCE / "dedup-receipt.json", receipt)
                progress("duplicate_delete", files=len(receipt["removed"]))
        for group in record["groups"]:
            objects.hash(group["source"])
        receipt["complete"] = True
    finally:
        receipt["removed_bytes"] = sum(r["bytes"] for r in receipt["removed"])
        save(EVIDENCE / "dedup-receipt.json", receipt)
    return receipt


def remove_ide():
    if not IDE.exists():
        return dict(status="already_absent")
    if not all(p.is_dir() and not p.is_symlink() for p in KEEP_IDE):
        raise ValueError("current or rollback IDE missing")
    no_references([IDE])
    record = tree_snapshot(IDE)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        hashes = list(pool.map(lambda r: digest(r["path"]), record["files"]))
    for row, sha in zip(record["files"], hashes, strict=True):
        row["sha256"] = sha
    save(EVIDENCE / "ide-before.json", record)
    verify_tree(IDE, record)
    if not shutil.rmtree.avoids_symlink_attacks:
        raise ValueError("filesystem deletion lacks descriptor safety")
    allocated = sum(r["allocated_bytes"] for rows in plain_snapshot(record).values() for r in rows)
    shutil.rmtree(IDE)
    if IDE.exists() or IDE.is_symlink() or not all(p.is_dir() for p in KEEP_IDE):
        raise ValueError("IDE removal or retained versions failed")
    result = dict(path=str(IDE), removed=True, allocated_bytes=allocated, preserved=[str(p) for p in KEEP_IDE])
    save(EVIDENCE / "ide-receipt.json", result)
    return result


def retained_hot_parquets(objects, records):
    prefix = PREFIX + BASELINES[0] + "/"
    listing = objects.s3.list_objects_v2(Bucket="wangly", Prefix=prefix, MaxKeys=1000)
    if listing.get("IsTruncated"):
        raise ValueError("baseline source listing incomplete")
    candidates = {}
    for row in listing.get("Contents", []):
        if "/generations/" in row["Key"] and row["Key"].endswith(".parquet"):
            tail = row["Key"].split("/generations/", 1)[1]
            candidates[tail] = dict(key=row["Key"], bytes=row["Size"], etag=row["ETag"])
    rows = []
    for record in records:
        for row in record["files"]:
            marker = "/derived/day-bucket-publication/"
            if marker in row["path"] and row["path"].endswith(".parquet"):
                source = candidates.get(row["path"].split(marker, 1)[1])
                if source and source["bytes"] == row["bytes"]:
                    rows.append((row, source))
    def verify(pair):
        row, source = pair
        source = objects.hash(source)
        if source["sha256"] != row["sha256"]:
            return
        row["retained_source"] = source
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(verify, rows))


def verify_archive(archive, members):
    process = subprocess.Popen(["zstd", "-d", "-q", "-c", str(archive)], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL)
    seen = set()
    try:
        with tarfile.open(fileobj=process.stdout, mode="r|") as bundle:
            for member in bundle:
                if not member.isfile() or member.name not in members or member.name in seen:
                    raise ValueError("unexpected recovery archive member")
                row = members[member.name]
                if member.size != row["bytes"]:
                    raise ValueError("recovery member size differs")
                h = hashlib.sha256()
                with bundle.extractfile(member) as source:
                    for block in iter(lambda: source.read(8 * 1024**2), b""):
                        h.update(block)
                if h.hexdigest() != row["sha256"]:
                    raise ValueError("recovery member content differs")
                seen.add(member.name)
        process.stdout.close()
        if process.wait() or seen != set(members):
            raise ValueError("recovery archive incomplete")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()
    return len(seen)


def archive_hot(objects):
    roots = [r for r in HOT if r.exists()]
    if not roots:
        return dict(status="already_absent")
    no_references(roots)
    records = [tree_snapshot(r) for r in roots]
    for root in roots:
        failure = json.loads((root / "factor-bank/hot-staging-violation.json").read_text())
        if failure.get("reason") != "hot_staging_byte_limit":
            raise ValueError("failed-run evidence changed")
    rows = [row for record in records for row in record["files"]]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for row, sha in zip(rows, pool.map(lambda r: digest(r["path"]), rows), strict=True):
            row["sha256"] = sha
    progress("hot_hashed", files=len(rows), bytes=sum(r["bytes"] for r in rows))
    retained_hot_parquets(objects, records)
    members = {}
    for row in rows:
        if "retained_source" not in row:
            row["archive_member"] = "sha256/" + row["sha256"]
            members.setdefault(row["archive_member"], row)
    plan = dict(created_utc=utc(), roots=[str(r) for r in roots], trees=records,
                files=len(rows), allocated_bytes=sum(r["allocated_bytes"] for r in rows),
                retained_source_files=sum("retained_source" in r for r in rows))
    save(EVIDENCE / "hot-manifest.json", plan)
    archive = WORK / "hot-files.tar.zst"
    verified = WORK / "hot-files-readback.tar.zst"
    if archive.exists() or verified.exists():
        raise ValueError("recovery archive needs fresh task files")
    WORK.mkdir(mode=0o700, parents=True, exist_ok=True)
    with archive.open("xb") as output:
        process = subprocess.Popen(["zstd", "-T2", "-1", "-q", "-c"], stdin=subprocess.PIPE,
                                   stdout=output, stderr=subprocess.DEVNULL)
        try:
            with tarfile.open(fileobj=process.stdin, mode="w|") as bundle:
                for name, row in members.items():
                    bundle.add(row["path"], arcname=name, recursive=False)
            process.stdin.close()
            if process.wait():
                raise ValueError("recovery compression failed")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    progress("hot_archive_built", bytes=archive.stat().st_size, members=len(members),
             retained_source_files=plan["retained_source_files"])
    restore = EVIDENCE / "RESTORE-HOT.md"
    restore.write_text("# Failed model328 staging recovery\n\n"
                       "Verify the archive SHA-256 and hot-manifest.json. Decompress with zstd, then restore "
                       "each archive_member or fully hashed retained_source to a new directory. Original "
                       "file modes, directories and link targets are in trees; remap links before use.\n")
    publication = {}
    try:
        for local in (EVIDENCE / "hot-manifest.json", restore, archive):
            publication[local.name] = objects.upload(local, ARCHIVE_PREFIX + local.name)
        archived = publication[archive.name]
        objects.hash(archived, destination=verified)
        checked_members = verify_archive(verified, members)
        for root, record in zip(roots, records, strict=True):
            verify_tree(root, record)
        unique = {r["retained_source"]["key"]: r["retained_source"] for r in rows if "retained_source" in r}
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            list(pool.map(objects.hash, unique.values()))
        result = dict(started_utc=utc(), publication=publication, checked_members=checked_members,
                      removed=[], complete=False, allocated_bytes=0)
        save(EVIDENCE / "hot-receipt.json", result)
        validation = dict(archive=archived, manifest=publication['hot-manifest.json'],
                          restore=publication[restore.name], checked_members=checked_members,
                          manifest_sha256=digest(EVIDENCE / 'hot-manifest.json'))
        save(EVIDENCE / 'hot-validation.json', validation)
        objects.upload(EVIDENCE / 'hot-validation.json', ARCHIVE_PREFIX + 'hot-validation.json')
        for root, record in zip(roots, records, strict=True):
            verify_tree(root, record)
            shutil.rmtree(root)
            if root.exists() or root.is_symlink():
                raise ValueError("hot root still present")
            result["removed"].append(str(root))
            result["allocated_bytes"] += sum(r["allocated_bytes"] for r in record["files"])
            save(EVIDENCE / "hot-receipt.json", result)
        result["complete"] = True
        save(EVIDENCE / "hot-receipt.json", result)
        return result
    finally:
        archive.unlink(missing_ok=True)
        verified.unlink(missing_ok=True)



def prune_hot_copies(objects):
    roots = [r for r in HOT if r.exists()]
    no_references(roots)
    records = [tree_snapshot(root) for root in roots]
    for root in roots:
        failure = json.loads((root / "factor-bank/hot-staging-violation.json").read_text())
        if failure.get("reason") != "hot_staging_byte_limit":
            raise ValueError("failed-run evidence changed")
    candidates = [row for record in records for row in record["files"]
                  if "/derived/day-bucket-publication/" in row["path"] and row["path"].endswith(".parquet")]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for row, sha in zip(candidates, pool.map(lambda r: digest(r["path"]), candidates), strict=True):
            row["sha256"] = sha
    retained_hot_parquets(objects, records)
    targets = [row for row in candidates if "retained_source" in row]
    plan = dict(created_utc=utc(), targets=targets,
                instruction="Restore each original path from retained_source after full SHA-256 verification.")
    save(EVIDENCE / "RESTORE-HOT-COPIES.json", plan)
    if json.loads((EVIDENCE / "RESTORE-HOT-COPIES.json").read_text()) != plan:
        raise ValueError("hot-copy restore mapping readback failed")
    unique = {r["retained_source"]["key"]: r["retained_source"] for r in targets}
    no_references(roots)
    result = dict(started_utc=utc(), removed=[], complete=False)
    try:
        for row in targets:
            root_guard(Path(row["root"]))
            no_references([row["root"]])
            verify_row(row)
            source = row["retained_source"]
            if objects.head(source["key"]) != source["stat"]:
                raise ValueError("retained hot source changed")
            Path(row["path"]).unlink()
            result["removed"].append(dict(path=row["path"], bytes=row["bytes"],
                                           allocated_bytes=row["allocated_bytes"], sha256=row["sha256"]))
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            list(pool.map(objects.hash, unique.values()))
        result["complete"] = True
    finally:
        result["removed_bytes"] = sum(r["bytes"] for r in result["removed"])
        result["allocated_bytes"] = sum(r["allocated_bytes"] for r in result["removed"])
        save(EVIDENCE / "hot-copies-receipt.json", result)
    return result

def execute(mode):
    if os.name != "posix" or os.getuid() != 1007:
        raise ValueError("cleanup is restricted to wangly UID 1007")
    if EVIDENCE.is_symlink() or EVIDENCE.resolve() != EVIDENCE:
        raise ValueError("evidence path identity changed")
    EVIDENCE.mkdir(parents=True, exist_ok=True, mode=0o700)
    start = time.monotonic()
    before = resource.getrusage(resource.RUSAGE_SELF)
    child_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    try:
        if mode == "ide":
            result = remove_ide()
        elif mode == "dedup-plan":
            result = dedup_plan(Objects())
        elif mode == "dedup-apply":
            result = dedup_apply(Objects(), json.loads((EVIDENCE / "dedup-plan.json").read_text()))
        elif mode == "hot":
            result = archive_hot(Objects())
        elif mode == "hot-copies":
            result = prune_hot_copies(Objects())
        elif mode == "publish-evidence":
            obj = Objects()
            result = {}
            for name in ("RESTORE-DUPLICATES.json", "dedup-plan.json", "dedup-receipt.json",
                         "ide-receipt.json", "hot-receipt.json"):
                path = EVIDENCE / name
                if path.exists():
                    result[name] = obj.upload(path, ARCHIVE_PREFIX + name)
        save(EVIDENCE / (mode + "-result.json"), result)
        progress(mode + "_complete", result_path=str(EVIDENCE / (mode + "-result.json")))
    except Exception as error:
        code = getattr(error, "response", {}).get("Error", {}).get("Code")
        save(EVIDENCE / (mode + "-error.json"), dict(type=type(error).__name__, code=code,
                                                    reason=str(error) if isinstance(error, ValueError) else None))
        progress(mode + "_failed", error_type=type(error).__name__, code=code)
        raise SystemExit(1) from None
    finally:
        after = resource.getrusage(resource.RUSAGE_SELF)
        child_after = resource.getrusage(resource.RUSAGE_CHILDREN)
        wall = time.monotonic() - start
        cpu_self = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
        cpu_child = child_after.ru_utime + child_after.ru_stime - child_before.ru_utime - child_before.ru_stime
        cpu = cpu_self + cpu_child
        save(EVIDENCE / (mode + "-resources.json"), dict(utc=utc(), wall_seconds=wall, cpu_seconds=cpu,
                                                       cpu_self_seconds=cpu_self, cpu_children_seconds=cpu_child,
                                                       effective_cores=cpu / wall,
                                                       peak_rss_kib=after.ru_maxrss,
                                                       child_peak_rss_kib=child_after.ru_maxrss))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("ide", "dedup-plan", "dedup-apply", "hot", "hot-copies", "publish-evidence"))
    execute(parser.parse_args().mode)

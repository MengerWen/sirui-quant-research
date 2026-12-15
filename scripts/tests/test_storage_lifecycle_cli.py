
"""离线验证命令入口、引用门禁及删除断点。"""

import base64
from datetime import datetime, timedelta, timezone
import errno
import hashlib
import json
from pathlib import Path
import stat
from types import SimpleNamespace
import sys
import xml.etree.ElementTree as ET

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import storage_lifecycle_cli as cli


def test_unrelated_regular_file_is_not_a_formal_link_error(tmp_path):
    index = tmp_path / "formal"
    index.mkdir()
    (index / "README.md").write_text("index documentation", encoding="utf-8")
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    assert cli.symlink_refs([index], [candidate]) == {"hits": [], "complete": True}


def test_ide_formal_index_errors_are_advisory_but_hits_still_block(tmp_path, make_dir_link):
    index = tmp_path / "formal"
    index.mkdir()
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    make_dir_link(index / "unrelated-dangling", tmp_path / "gone")
    report = cli.symlink_refs([index], [candidate], advisory_roots=[index])
    assert report["complete"] and not report["hits"] and report["warnings"]
    make_dir_link(index / "direct-hit", candidate)
    report = cli.symlink_refs([index], [candidate], advisory_roots=[index])
    assert report["hits"] == [str(index / "direct-hit")]


def test_ide_alias_check_detects_nested_direct_link(tmp_path, make_dir_link):
    ide = tmp_path / "ide"
    candidate = ide / "cli" / "servers" / "obsolete"
    candidate.mkdir(parents=True)
    nested = ide / "data" / "nested"
    nested.mkdir(parents=True)
    make_dir_link(nested / "target", candidate)
    make_dir_link(candidate / "self", candidate)
    assert cli.ide_alias_refs(candidate, ide) == [str(nested / "target")]


T0 = datetime(2026, 11, 20, tzinfo=timezone.utc)
L0 = "scratch/sirui/ephemeral/demo/"
L1 = "outputs/sirui/trials/demo/"
L2 = "outputs/sirui/published/demo/"


class MemoryS3:
    def __init__(self):
        self.receipts = {}
        self.data = {}
        self.deleted = []
        self.fail_after = None
        self.versioned = False
        self.size = 70
        self.requests = []

    def get(self, key):
        self.requests.append(("get", key))
        return self.data.get(key)

    def create(self, key, value):
        if key in self.data and self.data[key] != value:
            raise ValueError("侧车身份已存在")
        self.data[key] = value

    def head(self, key):
        if key in self.receipts:
            return self.receipts[key]
        if key in self.data:
            return {"key": key, "bytes": len(self.data[key]),
                    "etag": '"' + hashlib.md5(self.data[key], usedforsecurity=False).hexdigest() + '"'}
        return None

    def account(self):
        return {"size": self.size, "objects": 10, "details": {"quota": {"quota": 100}},
                "prefixUsage": {"outputs": self.size}}

    def list_level(self, prefix, limit=1000):
        self.requests.append(("list", prefix))
        direct, children = [], set()
        for key in sorted(self.data.keys() | self.receipts.keys()):
            if key.startswith(prefix):
                name, sep, rest = key[len(prefix):].partition("/")
                if sep and rest:
                    children.add(prefix + name + "/")
                else:
                    direct.append(key)
        return direct, sorted(children), len(direct) + len(children) <= limit

    def require_unversioned(self):
        if self.versioned:
            raise ValueError("桶有版本")

    def delete_objects(self, keys):
        self.deleted.append(list(keys))
        for index, key in enumerate(keys):
            self.receipts.pop(key, None)
            self.data.pop(key, None)
            if self.fail_after == (len(self.deleted), index):
                self.fail_after = None
                raise OSError("模拟响应中断")


@pytest.fixture
def s3(monkeypatch):
    fake = MemoryS3()
    monkeypatch.setattr(cli, "NativeS3", lambda bucket: fake)
    monkeypatch.setattr(cli, "now", lambda: T0 + timedelta(days=20))
    monkeypatch.setattr(cli, "server_control", lambda args: cli.real_path(args.control_dir))
    return fake


def write_args(tmp_path, prefix, *, expires=None, rows=None, publish=False):
    receipts = tmp_path / "r.jsonl"
    if rows is None:
        rows = [
            {"key": prefix + "a.arrow", "bytes": 200_000, "etag": '"' + "b" * 32 + '"'},
            {"key": prefix + "b.arrow", "bytes": 500, "etag": '"' + "a" * 32 + '"'},
        ]
    receipts.write_bytes(b"".join(map(cli.encoded, rows)))
    args = ["write-ledger", "--bucket", "wangly", "--owner-task", "demo",
            "--prefix", prefix, "--git-sha", "a" * 40, "--report-path", "reports/demo.md",
            "--receipts", str(receipts), "--created-at", T0.isoformat()]
    if prefix != L2:
        expires = expires or T0 + timedelta(days=1)
        args.extend(["--expires-at", expires.isoformat()])
    if publish:
        args.extend(["--publish", "--control-dir", str(tmp_path)])
    else:
        args.extend(["--output", str(tmp_path / "out")])
    return args, rows


def seal(s3, tmp_path, prefix=L0, *, expires=None):
    args, rows = write_args(tmp_path, prefix, expires=expires, publish=True)
    s3.receipts.update({row["key"]: row for row in rows})
    assert cli.main(args) == 0
    return rows


@pytest.fixture
def sources(tmp_path, monkeypatch):
    root = tmp_path / "refs"
    root.mkdir()
    repo = root / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    (repo / "AGENT.md").write_text("rules")
    index = root / "formal"
    index.mkdir()
    registry = root / "registry.json"
    registry.write_text("{}")
    config = root / "config.json"
    config.write_bytes(cli.encoded({
        "repo": str(repo), "formal_indexes": [str(index)], "registries": [str(registry)],
    }))
    monkeypatch.setattr(cli, "process_refs", lambda terms, config: [])
    monkeypatch.setattr(cli, "no_worktree", lambda path, args: None)
    return SimpleNamespace(repo=repo, index=index, registry=registry, config=config)


def batch_args(tmp_path, sources, prefix=L0, *mode):
    return ["batch-delete-s3", "--bucket", "wangly", "--prefix", prefix,
            "--refs", str(sources.config), "--control-dir", str(tmp_path),
            "--u-class", "U1", *mode]


def test_write_ledger_local(tmp_path, s3, capsys):
    args, rows = write_args(tmp_path, L0)
    assert cli.main(args) == 0
    ledger = json.loads(capsys.readouterr().out)
    key_file = (tmp_path / "out" / cli.KEYS).read_bytes()
    assert ledger["sealed"] is True
    assert ledger["bytes"] == 200_500
    assert ledger["small_objects"] == 1
    assert ledger["keys_sha256"] == cli.sha256(key_file)
    assert cli.key_rows(cli.gzip.decompress(key_file), L0) == rows
    assert json.loads((tmp_path / "out" / cli.LEDGER).read_bytes()) == ledger


@pytest.mark.parametrize("prefix, delay", [(L0, timedelta(hours=72)), (L1, timedelta(days=14)), (L2, None)])
def test_default_review_time_preserves_published_results(tmp_path, s3, capsys, prefix, delay):
    args, _ = write_args(tmp_path, prefix)
    if "--expires-at" in args:
        index = args.index("--expires-at")
        del args[index:index + 2]
    assert cli.main(args) == 0
    ledger = json.loads(capsys.readouterr().out)
    assert ledger["expires_at"] == ((T0 + delay).isoformat() if delay else None)
    assert not s3.deleted


@pytest.mark.parametrize("bad_key", [L0 + "../x", L0 + "date/x", L0 + cli.LEDGER, L1 + "a"])
def test_write_rejects_keys_outside_leaf(tmp_path, s3, bad_key):
    args, _ = write_args(tmp_path, L0, rows=[
        {"key": bad_key, "bytes": 1, "etag": '"' + "b" * 32 + '"'},
    ])
    assert cli.main(args) == 2
    assert not (tmp_path / "out").exists()


def test_write_rejects_oversize_partition(tmp_path, s3):
    rows = [{"key": L0 + str(i), "bytes": 1, "etag": '"' + "0" * 32 + '"'}
            for i in range(cli.MAX_PAYLOAD_KEYS + 1)]
    args, _ = write_args(tmp_path, L0, rows=rows)
    assert cli.main(args) == 2


@pytest.mark.parametrize("size, ext4, s3_color, ext4_color", [
    (49, 2**30 - 1, "green", "red"), (50, 2**30, "yellow", "yellow"),
    (70, 3 * 2**29, "yellow", "green"), (71, 3 * 2**29, "red", "green"),
])
def test_ledger_audit_discovery_and_watermarks(tmp_path, s3, capsys, size, ext4, s3_color, ext4_color):
    seal(s3, tmp_path, L1)
    capsys.readouterr()
    s3.data["outputs/sirui/trials/old/stale"] = b"stale"
    s3.requests.clear()
    s3.size = size
    args = ["ledger-audit", "--bucket", "wangly", "--discover", "outputs/sirui/trials/",
            "--ext4-free-bytes", str(ext4)]
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["expired"] == [L1]
    assert result["unledgered"] == ["outputs/sirui/trials/old/"]
    assert result["ledger_total"]["objects"] == 4
    assert result["verification"] == {"valid_ledgers": 1, "verified_key_lists": 0,
                                      "payload_heads": 0, "payload_bodies": 0}
    assert result["s3_watermark"] == s3_color
    assert result["ext4_watermark"] == ext4_color
    assert [item for item in s3.requests if item[0] == "list"] == [
        ("list", "outputs/sirui/trials/"),
    ]


def test_ledger_audit_counts_nonempty_legacy_parent_as_unknown(tmp_path, s3, capsys, monkeypatch):
    def timeout(parent):
        raise TimeoutError("模拟自然分区超时")

    monkeypatch.setattr(s3, "list_level", timeout)
    assert cli.main(["ledger-audit", "--bucket", "wangly",
                     "--discover", "outputs/sirui/legacy/"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["discovery"]["outputs/sirui/legacy/"]["complete"] is False
    assert result["unreconciled_objects"] == 10


def test_check_refs_zero_registry_then_repo(sources, capsys):
    args = ["check-refs", "--refs", str(sources.config), "--bucket", "wangly", "--prefix", L0]
    assert cli.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["clear"] and len(report["checks"]) == 4
    sources.registry.write_bytes(cli.encoded({L0 + "a.arrow": {"verified": True}}))
    (sources.repo / "live.txt").write_text(L0)
    assert cli.main(args) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["checks"]["registries"]["hits"] == [str(sources.registry)]
    assert report["checks"]["repo_rg"]["hits"]


def test_authoritative_registry_keys_and_values_are_checked(tmp_path):
    registry = tmp_path / "authoritative"
    registry.mkdir()
    path = registry / "entry.json"
    path.write_bytes(cli.encoded({"first/key": ["second/value"]}))
    roots = [tmp_path / name for name in cli.REGISTRIES if (tmp_path / name).is_dir()]
    for term in ("first/key", "second/value"):
        assert cli.registry_refs(roots, [term]) == [str(path)]


@pytest.mark.parametrize("prefix", ["outputs/sirui/legacy/demo/", "scratch/sirui/legacy/demo/"])
def test_check_refs_mount_path_finds_relative_keys(sources, monkeypatch, capsys, prefix):
    mount = Path("/home/wangly/hdd-store")
    candidate = mount / prefix
    real_path = cli.real_path
    monkeypatch.setattr(cli, "real_path", lambda p: Path(p) if p in (
        candidate, candidate.parent) else real_path(p))
    sources.registry.write_bytes(cli.encoded({"input": prefix.rstrip("/")}))
    repo_ref = sources.repo / "consumer.txt"
    repo_ref.write_text(prefix, encoding="utf-8")
    assert cli.main(["check-refs", "--refs", str(sources.config), "--path", str(candidate)]) == 1
    checks = json.loads(capsys.readouterr().out)["checks"]
    assert checks["registries"] == {"complete": True, "hits": [str(sources.registry)]}
    assert checks["repo_rg"] == {"complete": True, "hits": [str(repo_ref)]}


@pytest.mark.parametrize("prefix", ["outputs/sirui/legacy/demo/", "scratch/sirui/legacy/demo/"])
def test_check_refs_legacy_prefix_expands_mount(sources, monkeypatch, capsys, prefix):
    mount_path = Path("/home/wangly/hdd-store") / prefix
    mounted = mount_path.as_posix()
    monkeypatch.setattr(cli, "process_refs", lambda terms, config: [
        term for term in (prefix, prefix.rstrip("/"), mounted) if term in terms
    ])
    candidates = []
    monkeypatch.setattr(cli, "symlink_refs", lambda roots, paths: candidates.extend(paths))
    sources.registry.write_bytes(cli.encoded({"input": mounted}))
    repo_ref = sources.repo / "consumer.txt"
    repo_ref.write_text(mounted, encoding="utf-8")
    args = ["check-refs", "--refs", str(sources.config), "--bucket", "wangly", "--prefix", prefix]
    assert cli.main(args) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["target"] == prefix
    assert candidates == [mount_path]
    assert report["checks"]["process_and_locks"]["hits"] == [prefix, prefix.rstrip("/"), mounted]
    assert report["checks"]["registries"]["hits"] == [str(sources.registry)]
    assert report["checks"]["repo_rg"]["hits"] == [str(repo_ref)]


@pytest.fixture
def make_dir_link(monkeypatch):
    destinations = {}
    lstat, readlink = Path.lstat, cli.os.readlink

    def create(link, target):
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as error:
            if getattr(error, "winerror", None) != 1314:
                raise
            link.touch()
            destinations[link] = target

    def link_lstat(path):
        if path in destinations:
            return SimpleNamespace(st_mode=stat.S_IFLNK)
        return lstat(path)

    def link_readlink(path, *args, **kwargs):
        if Path(path) in destinations:
            return str(destinations[Path(path)])
        return readlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", link_lstat)
    monkeypatch.setattr(cli.os, "readlink", link_readlink)
    return create


def test_check_refs_scans_nested_formal_links(tmp_path, sources, make_dir_link, capsys):
    outer = tmp_path / "outside"
    candidate = outer / "candidate"
    candidate.mkdir(parents=True)
    (outer / "must-not-be-scanned.txt").touch()
    first = sources.index / "01_formal_results"
    second = sources.index / "02_required_dependencies" / "nested"
    first.mkdir()
    second.mkdir(parents=True)
    make_dir_link(first / "outside", outer)
    make_dir_link(first / "cycle", first)
    make_dir_link(first / "broken", tmp_path / "gone-one")
    make_dir_link(second / "candidate", Path("../../../..") / outer.name / candidate.name)
    make_dir_link(second / "broken", tmp_path / "gone-two")
    assert cli.main(["check-refs", "--refs", str(sources.config), "--path", str(candidate)]) == 1
    formal = json.loads(capsys.readouterr().out)["checks"]["formal_results"]
    assert set(formal["hits"]) == {str(first / "outside"), str(second / "candidate")}
    assert not formal["complete"]
    assert set(formal["error"].splitlines()) == {
        f"正式索引存在断链或循环 {first / 'broken'}",
        f"正式索引存在断链或循环 {second / 'broken'}",
    }


def test_dangling_formal_symlink_blocks_batch(tmp_path, sources, s3, make_dir_link, capsys):
    seal(s3, tmp_path)
    capsys.readouterr()
    make_dir_link(sources.index / "broken", tmp_path / "gone")
    assert cli.main(batch_args(tmp_path, sources, L0, "--apply")) == 2
    assert "断链" in json.loads(capsys.readouterr().err)["error"]
    assert s3.deleted == []


def test_quarantine_moves_same_file_and_records_restore(tmp_path, sources, monkeypatch, capsys):
    active = tmp_path / "active"
    active.mkdir()
    source = active / "candidate"
    source.write_bytes(b"artifact")
    monkeypatch.setattr(cli, "mount_path", lambda path: (tmp_path.anchor, []))
    args = ["quarantine", "--path", str(source), "--active-root", str(active),
            "--u-class", "U0", "--refs", str(sources.config), "--review-event", "旧入口启动验证"]
    assert cli.main(args) == 0
    manifest = json.loads(capsys.readouterr().out)
    assert Path(manifest["quarantined"]).read_bytes() == b"artifact"
    assert not source.exists()
    assert Path(manifest["manifest"]).is_file()
    assert manifest["review_event"] == "旧入口启动验证"
    assert manifest["content"]["files"] == 1
    assert cli.main(["review-quarantine", "--manifest", manifest["manifest"],
                     "--refs", str(sources.config)]) == 0
    import subprocess
    subprocess.run(manifest["restore_argv"], check=True, timeout=10)
    assert source.read_bytes() == b"artifact"


def test_review_quarantine_checks_tree_and_both_paths(tmp_path, sources, monkeypatch, capsys):
    active = tmp_path / "active"
    source = active / "candidate"
    source.mkdir(parents=True)
    (source / "member").write_bytes(b"before")
    monkeypatch.setattr(cli, "mount_path", lambda path: (tmp_path.anchor, []))
    args = ["quarantine", "--path", str(source), "--source-root", str(active),
            "--u-class", "U2", "--refs", str(sources.config), "--review-event"]
    assert cli.main([*args, " "]) == 2
    assert source.is_dir()
    assert cli.main([*args, "恢复演练"]) == 0
    record = json.loads(capsys.readouterr().out)
    review = ["review-quarantine", "--manifest", record["manifest"], "--refs", str(sources.config)]
    payload = Path(record["quarantined"])
    for path in (source, payload):
        sources.registry.write_bytes(cli.encoded({"read": str(path)}))
        assert cli.main(review) == 2
        assert "反查" in json.loads(capsys.readouterr().err)["error"]
    sources.registry.write_bytes(b"{}")
    assert cli.main(review) == 0
    source.mkdir()
    assert cli.main(review) == 2
    source.rmdir()
    (payload / "member").write_bytes(b"change")
    assert cli.main(review) == 2
    assert (payload / "member").read_bytes() == b"change"


def test_quarantine_cross_filesystem(tmp_path, sources, monkeypatch, capsys):
    active = tmp_path / "active"
    active.mkdir()
    source = active / "candidate"
    source.mkdir()
    monkeypatch.setattr(cli, "mount_path", lambda path: ("device-a" if path == source else "device-b", []))
    args = ["quarantine", "--path", str(source), "--active-root", str(active),
            "--u-class", "U0", "--refs", str(sources.config), "--review-event", "恢复演练"]
    assert cli.main(args) == 2
    assert "跨文件系统" in json.loads(capsys.readouterr().err)["error"]
    assert source.is_dir()
    assert not (tmp_path / "_quarantine").exists()


def test_quarantine_excludes_linked_members(tmp_path, sources, monkeypatch, make_dir_link):
    active = tmp_path / "active"
    source = active / "candidate"
    source.mkdir(parents=True)
    other = tmp_path / "external"
    other.mkdir()
    make_dir_link(source / "link", other)
    monkeypatch.setattr(cli, "mount_path", lambda path: (tmp_path.anchor, []))
    assert cli.main(["quarantine", "--path", str(source), "--active-root", str(active),
                     "--u-class", "U0", "--refs", str(sources.config),
                     "--review-event", "恢复演练"]) == 2
    assert source.is_dir() and other.is_dir()
    assert not (tmp_path / "_quarantine").exists()


def test_quarantine_rename_exdev_leaves_source(tmp_path, sources, monkeypatch):
    active = tmp_path / "active"
    active.mkdir()
    source = active / "candidate"
    source.write_bytes(b"a")
    monkeypatch.setattr(cli, "mount_path", lambda path: (tmp_path.anchor, []))

    def rename(*args):
        raise OSError(errno.EXDEV, "cross device")

    monkeypatch.setattr(Path, "rename", rename)
    assert cli.main(["quarantine", "--path", str(source), "--active-root", str(active),
                     "--u-class", "U0", "--refs", str(sources.config),
                     "--review-event", "恢复演练"]) == 2
    assert source.read_bytes() == b"a"


def test_batch_dry_run_then_apply_idempotent(tmp_path, sources, s3, capsys):
    rows = seal(s3, tmp_path)
    capsys.readouterr()
    assert cli.main(batch_args(tmp_path, sources)) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"]
    assert s3.deleted == []
    assert not (tmp_path / "_tombstones").exists()
    assert cli.main(batch_args(tmp_path, sources, L0, "--apply")) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["state"] == "completed"
    assert report["deleted_bytes"] == 200_500
    assert s3.deleted == [[row["key"] for row in rows], [L0 + cli.LEDGER, L0 + cli.KEYS]]
    assert not (s3.data or s3.receipts)
    assert json.loads(Path(report["tombstone"]).read_bytes())["state"] == "completed"
    assert cli.main(batch_args(tmp_path, sources, L0, "--apply")) == 0
    assert len(s3.deleted) == 2


@pytest.mark.parametrize("failure", [(1, 0), (2, 0), (2, 1)])
def test_batch_recovers_partial_payload_or_sidecars(tmp_path, sources, s3, capsys, failure):
    seal(s3, tmp_path)
    capsys.readouterr()
    s3.fail_after = failure
    args = batch_args(tmp_path, sources, L0, "--apply")
    assert cli.main(args) == 2
    assert cli.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["state"] == "completed"
    assert report["deleted_objects"] == 2
    assert not (s3.receipts or s3.data)


@pytest.mark.parametrize("fault", ["registry", "identity", "extra", "version", "log-full", "consumer"])
def test_batch_refuses_preflight_fault(tmp_path, sources, s3, monkeypatch, fault):
    rows = seal(s3, tmp_path)
    if fault == "registry":
        sources.registry.write_bytes(cli.encoded({"input": L0 + "a.arrow"}))
    elif fault == "identity":
        s3.receipts[rows[0]["key"]]["bytes"] += 1
    elif fault == "extra":
        s3.data[L0 + "unexpected"] = b"extra"
    elif fault == "version":
        s3.versioned = True
    elif fault == "log-full":
        logs = tmp_path / "_existing.log"
        with logs.open("wb") as handle:
            handle.truncate(cli.LIMIT)
    else:
        ledger = json.loads(s3.data[L0 + cli.LEDGER])
        s3.data[L0 + cli.LEDGER] = cli.encoded({**ledger, "consumers": ["followup"]})
    assert cli.main(batch_args(tmp_path, sources, L0, "--apply")) == 2
    assert not s3.deleted
    assert not (tmp_path / "_tombstones").exists()


def test_control_budget_includes_atomic_replace_space(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "LIMIT", 50)
    (tmp_path / "existing.log").write_bytes(b"x" * 46)
    cli.check_control_budget(tmp_path, 3)
    with pytest.raises(ValueError, match="50 MiB"):
        cli.check_control_budget(tmp_path, 5)


@pytest.mark.parametrize("prefix", [L2, "outputs/sirui/legacy/demo/", "scratch/sirui/legacy/demo/"])
@pytest.mark.parametrize("mode", ["--dry-run", "--apply"])
def test_batch_refuses_l2_and_legacy_without_s3(tmp_path, sources, s3, prefix, mode):
    args = batch_args(tmp_path, sources, prefix, mode)
    assert cli.main(args) == 2
    assert not s3.requests and not s3.deleted


def test_batch_early_close_only_own_l0(tmp_path, sources, s3, monkeypatch):
    seal(s3, tmp_path)
    monkeypatch.setattr(cli, "now", lambda: T0 + timedelta(hours=3))
    assert cli.main(batch_args(tmp_path, sources)) == 2
    assert cli.main(batch_args(tmp_path, sources, L0, "--close-task", "other")) == 2
    assert cli.main(batch_args(tmp_path, sources, L0, "--close-task", "demo", "--apply")) == 0


def test_deleteobjects_http_payload_signed_md5_and_response(monkeypatch):
    cls = cli.NativeS3
    keys = [L0 + "x&y", L0 + "中文"]
    client = cls.__new__(cls)
    client.bucket = "wangly"

    def request(method, path, *, params, headers, data):
        assert (method, path, params) == ("POST", "/wangly", {"delete": ""})
        assert headers["content-md5"] == base64.b64encode(
            hashlib.md5(data, usedforsecurity=False).digest()).decode()
        sent = ET.fromstring(data)
        assert [item.findtext("Key") for item in sent.findall("Object")] == keys
        return b"<DeleteResult><Error><Code>AccessDenied</Code></Error></DeleteResult>", {}

    monkeypatch.setattr(client, "request", request)
    with pytest.raises(ValueError, match="AccessDenied"):
        client.delete_objects(keys)
    with pytest.raises(ValueError, match="键数"):
        client.delete_objects([L0 + str(i) for i in range(1001)])




def test_batch_refuses_u3_even_in_l0(tmp_path, sources, s3):
    assert cli.main(batch_args(tmp_path, sources, L0, "--u-class", "U3", "--apply")) == 2
    assert not s3.requests and not s3.deleted


def test_consumer_release_must_match_original_ledger(tmp_path, sources, s3, capsys):
    seal(s3, tmp_path)
    capsys.readouterr()
    key = L0 + cli.LEDGER
    s3.data[key] = cli.encoded({**json.loads(s3.data[key]), "consumers": ["followup"]})
    release = tmp_path / "consumer.json"
    report = tmp_path / "closed.md"
    report.write_bytes(b"completed")
    proof = {"ledger_sha256": "0" * 64, "evidence": {"followup": report.name},
             "evidence_sha256": {"followup": cli.sha256(report.read_bytes())}}
    release.write_bytes(cli.encoded(proof))
    args = batch_args(tmp_path, sources, L0, "--consumer-release", str(release), "--apply")
    assert cli.main(args) == 2
    assert not s3.deleted
    proof["ledger_sha256"] = cli.sha256(s3.data[key])
    release.write_bytes(cli.encoded(proof))
    report.write_bytes(b"changed")
    assert cli.main(args) == 2
    assert not s3.deleted
    report.write_bytes(b"completed")
    assert cli.main(args) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["consumer_release_sha256"] == cli.sha256(release.read_bytes())


@pytest.mark.parametrize("change", ["payload", "ledger", "extra"])
def test_batch_rechecks_identities_after_reference_scan(tmp_path, sources, s3, monkeypatch, change):
    rows = seal(s3, tmp_path)

    def change_partition(args):
        if change == "payload":
            s3.receipts[rows[0]["key"]] = {**rows[0], "bytes": 77}
        elif change == "ledger":
            s3.data[L0 + cli.LEDGER] += b" "
        else:
            s3.data[L0 + "unexpected"] = b"new"

    monkeypatch.setattr(cli, "require_clear", change_partition)
    assert cli.main(batch_args(tmp_path, sources, L0, "--apply")) == 2
    assert not s3.deleted




def test_batch_refuses_task_level_consumer_of_date_partition(tmp_path, sources, s3):
    leaf = L0 + "stage/2026-11-20/"
    seal(s3, tmp_path, leaf)
    sources.registry.write_bytes(cli.encoded({"input_root": L0.rstrip("/")}))
    assert cli.main(batch_args(tmp_path, sources, leaf, "--apply")) == 2
    assert not s3.deleted




def test_check_refs_can_find_reference_to_original_path_after_quarantine(tmp_path, sources, capsys):
    original = tmp_path / "gone"
    sources.registry.write_bytes(cli.encoded({"source": str(original)}))
    assert cli.main(["check-refs", "--refs", str(sources.config), "--path", str(original)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["checks"]["registries"]["hits"] == [str(sources.registry)]

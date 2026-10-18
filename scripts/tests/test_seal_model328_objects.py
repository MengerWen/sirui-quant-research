"""原生对象封存与 v1 传输合同的一致性及失败边界。"""
from copy import deepcopy
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import stat
import sys
import threading
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import seal_model328_objects as m
import result_transfer_contract as contract
from cleanup_wangly_s3 import StorageError, tree_inventory

PREFIX = "outputs/sirui/published/model328-test/factor-bank/"
IDENTITY = dict(producer="szse-model328-factor-bank", producer_host="test-host",
                git_revision="a" * 40, run_id="factor-bank")


class Store:
    def __init__(self, root):
        self.root = root
        self.bodies = {PREFIX: b"", PREFIX + "nested/": b"", PREFIX + "nested/empty/": b"",
                       PREFIX + "nested/value.bin": b"factor-values", PREFIX + "zero.bin": b""}
        self.modes = {}
        self.uids = {}
        self.calls = []
        self.fail_once = set()
        self.hash_override = None
        for key, body in self.bodies.items():
            target = root / key[len(PREFIX):]
            if key.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.write_bytes(body)

    def head(self, key):
        body = self.bodies[key]
        return dict(key=key, bytes=len(body), etag='"' + hashlib.md5(body).hexdigest() + '"',
                    modified="2026-10-18T00:00:00Z", uid=self.uids.get(key, "1007"),
                    mode=str(self.modes.get(key, (stat.S_IFDIR | 0o775) if key.endswith("/") else 33152)))

    def hash(self, identity):
        self.calls.append(("hash", identity["key"]))
        assert self.head(identity["key"]) == identity
        return self.hash_override or hashlib.sha256(self.bodies[identity["key"]]).hexdigest()

    def page(self, prefix, *, delimiter, limit, token=None):
        self.calls.append(("page", prefix, token))
        if prefix in self.fail_once:
            self.fail_once.remove(prefix)
            raise StorageError(0, "TimeoutError")
        entries = {}
        for key in self.bodies:
            if not key.startswith(prefix):
                continue
            relative = key[len(prefix):]
            if "/" in relative:
                entries[prefix + relative.split("/", 1)[0] + "/"] = "directory"
            else:
                entries[key] = "file"
        selected = sorted(entries.items())
        start = int(token or 0)
        page = selected[start:start + limit]
        complete = start + len(page) == len(selected)
        return dict(rows=[self.head(key) for key, kind in page if kind == "file"],
                    children=[key for key, kind in page if kind == "directory"],
                    complete=complete, next_token=None if complete else str(start + limit))

    def target(self, path):
        return "test/wangly/" + PREFIX.rstrip("/") + ("/" + Path(path).relative_to(self.root).as_posix()
                    if Path(path) != self.root else "")

    def upload(self, source, target):
        relative = Path(target).relative_to(self.root).as_posix()
        raw = Path(source).read_bytes()
        self.calls.append(("upload", relative))
        self.bodies[PREFIX + relative] = raw
        Path(target).write_bytes(raw)

    def readback_sha256(self, path):
        return self.hash(self.head(PREFIX + Path(path).relative_to(self.root).as_posix()))

    def read_json(self, path, *, optional=False, with_sha256=False):
        key = PREFIX + Path(path).relative_to(self.root).as_posix()
        if optional and key not in self.bodies:
            return None
        raw = self.bodies[key]
        value = json.loads(raw)
        return (value, hashlib.sha256(raw).hexdigest()) if with_sha256 else value


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "factor-bank")


def seal(store, tmp_path, *, initial=None, fresh=None):
    tree = initial or m.inventory(lambda: store, PREFIX, tmp_path / "initial", page_size=3)
    return m.seal_objects(lambda: store, store, store.root, tmp_path / "seal", tree,
                         expected_identity=IDENTITY, fresh_inventory=fresh or (lambda: deepcopy(tree)))


def test_full_readbacks_preserve_empty_directories_and_original_verifier(store, tmp_path):
    result = seal(store, tmp_path)
    assert result["file_count"] == 2
    assert result["directory_count"] == 2
    assert contract.verify(store.root, expected_revision=IDENTITY["git_revision"])["status"] == "verified"
    for relative in ("nested/value.bin", "zero.bin"):
        assert store.calls.count(("hash", PREFIX + relative)) == 2
    writes = [call[1] for call in store.calls if call[0] == "upload"]
    assert writes == [contract.MANIFEST_NAME, contract.SOURCE_MARKER_NAME]


def test_existing_seal_is_verified_without_replacing_completion_marker(store, tmp_path):
    seal(store, tmp_path)
    original = store.bodies[PREFIX + contract.SOURCE_MARKER_NAME]
    store.calls.clear()
    seal(store, tmp_path / "again")
    assert store.bodies[PREFIX + contract.SOURCE_MARKER_NAME] == original
    assert not [call for call in store.calls if call[0] == "upload"]


@pytest.mark.parametrize("name", [contract.MANIFEST_NAME, contract.SOURCE_MARKER_NAME])
def test_sealed_controls_must_retain_regular_object_type(store, tmp_path, name):
    seal(store, tmp_path)
    store.modes[PREFIX + name] = stat.S_IFLNK | 0o777
    with pytest.raises(m.ContractError, match="owner, type"):
        seal(store, tmp_path / "again")


def test_published_completion_marker_owner_is_verified(store, tmp_path):
    original = store.upload
    def foreign_marker(source, target):
        original(source, target)
        if Path(target).name == contract.SOURCE_MARKER_NAME:
            store.uids[PREFIX + contract.SOURCE_MARKER_NAME] = "1008"
    store.upload = foreign_marker
    with pytest.raises(m.ContractError, match="owner, type"):
        seal(store, tmp_path)


def test_changed_tree_never_publishes_success(store, tmp_path):
    tree = m.inventory(lambda: store, PREFIX, tmp_path / "initial", page_size=3)
    changed = deepcopy(tree)
    changed["directories"].append("new-directory")
    with pytest.raises(m.ContractError, match="tree changed"):
        seal(store, tmp_path, initial=tree, fresh=lambda: changed)
    assert PREFIX + contract.SOURCE_MARKER_NAME not in store.bodies


@pytest.mark.parametrize("kind", [stat.S_IFLNK, stat.S_IFIFO])
def test_special_object_modes_are_rejected(store, tmp_path, kind):
    store.modes[PREFIX + "nested/value.bin"] = kind | 0o600
    with pytest.raises(m.ContractError, match="owner, type"):
        seal(store, tmp_path)
    assert PREFIX + contract.SOURCE_MARKER_NAME not in store.bodies


def test_foreign_directory_owner_prevents_publication(store, tmp_path):
    store.uids[PREFIX + "nested/"] = "1008"
    with pytest.raises(m.ContractError, match="owner, type"):
        seal(store, tmp_path)
    assert PREFIX + contract.MANIFEST_NAME not in store.bodies


def test_missing_directory_marker_has_no_verifiable_directory_identity(store, tmp_path):
    del store.bodies[PREFIX + "nested/"]
    with pytest.raises(m.ContractError, match="explicit object marker"):
        seal(store, tmp_path)
    assert PREFIX + contract.SOURCE_MARKER_NAME not in store.bodies


def marker_supplement(store, tmp_path):
    key = PREFIX + "nested/"
    del store.bodies[key]
    initial = m.inventory(lambda: store, PREFIX, tmp_path / "initial", page_size=4)
    store.bodies[key] = b""
    supplement = dict(schema="model328-directory-markers-v1", complete=True, prefix=PREFIX,
                      inventory_sha256=m.inventory_sha256(initial), rows=[store.head(key)])
    return initial, supplement


def test_verified_marker_supplement_seals_the_same_files_and_directories(store, tmp_path):
    initial, supplement = marker_supplement(store, tmp_path)
    combined = m.merge_directory_markers(initial, PREFIX, supplement)
    assert combined["files"] == initial["files"] and combined["directories"] == initial["directories"]
    fresh = lambda: m.inventory(lambda: store, PREFIX, tmp_path / "fresh", page_size=4)
    seal(store, tmp_path, initial=combined, fresh=fresh)
    assert contract.verify(store.root)["status"] == "verified"


@pytest.mark.parametrize("defect", ["payload", "file", "extra", "duplicate", "missing", "identity"])
def test_marker_supplement_cannot_relax_the_original_inventory(store, tmp_path, defect):
    initial, supplement = marker_supplement(store, tmp_path)
    if defect == "payload":
        supplement["rows"][0]["bytes"] = 1
    elif defect == "file":
        supplement["rows"][0]["key"] = PREFIX + "zero.bin"
    elif defect == "extra":
        supplement["rows"][0]["key"] = PREFIX + "unlisted/"
    elif defect == "duplicate":
        supplement["rows"].append(supplement["rows"][0])
    elif defect == "missing":
        supplement["rows"] = []
    else:
        supplement["inventory_sha256"] = "b" * 64
    with pytest.raises(m.ContractError):
        m.merge_directory_markers(initial, PREFIX, supplement)


def test_target_import_marker_is_not_a_publishable_source(store, tmp_path):
    store.bodies[PREFIX + contract.TARGET_MARKER_NAME] = b"{}"
    with pytest.raises(m.ContractError, match="target import marker"):
        seal(store, tmp_path)
    assert PREFIX + contract.SOURCE_MARKER_NAME not in store.bodies


def test_object_identity_must_match_completed_inventory(store, tmp_path):
    tree = m.inventory(lambda: store, PREFIX, tmp_path / "initial", page_size=3)
    store.bodies[PREFIX + "nested/value.bin"] = b"changed-values"
    with pytest.raises(m.ContractError, match="inventory identity"):
        seal(store, tmp_path, initial=tree)


def test_independent_verification_checks_sha256(store, tmp_path):
    tree = m.inventory(lambda: store, PREFIX, tmp_path / "initial", page_size=3)
    original = store.hash
    def wrong_after_manifest(identity):
        if PREFIX + contract.MANIFEST_NAME in store.bodies and identity["key"].endswith("value.bin"):
            return "b" * 64
        return original(identity)
    store.hash = wrong_after_manifest
    with pytest.raises(m.ContractError, match="SHA-256 differs"):
        seal(store, tmp_path, initial=tree)
    assert PREFIX + contract.SOURCE_MARKER_NAME not in store.bodies


def test_resume_hashes_requires_same_full_object_identity(store, tmp_path):
    tree = m.inventory(lambda: store, PREFIX, tmp_path / "initial", page_size=3)
    work = tmp_path / "hashes"
    work.mkdir()
    first = m.hash_files(lambda: store, tree, work, "publication")
    store.calls.clear()
    assert m.hash_files(lambda: store, tree, work, "publication") == first
    assert not store.calls
    key = PREFIX + "nested/value.bin"
    store.bodies[key] = b"equal-length!"
    tree["files"]["nested/value.bin"] = store.head(key)
    second = m.hash_files(lambda: store, tree, work, "publication")
    assert second["nested/value.bin"] != first["nested/value.bin"]
    assert store.calls == [("hash", key)]


def test_invalid_cached_digest_cannot_be_used_as_full_proof(store, tmp_path):
    tree = m.inventory(lambda: store, PREFIX, tmp_path / "initial", page_size=3)
    work = tmp_path / "hashes"
    work.mkdir()
    m.hash_files(lambda: store, tree, work, "publication")
    path = work / "publication-hashes.json"
    cache = json.loads(path.read_text(encoding="utf-8"))
    cache["zero.bin"]["sha256"] = "z" * 64
    path.write_text(json.dumps(cache), encoding="utf-8")
    with pytest.raises(m.ContractError, match="SHA-256 differs"):
        m.hash_files(lambda: store, tree, work, "publication")


def test_incomplete_subtree_is_rejected_and_resumes_saved_pages(store, tmp_path):
    folder = tmp_path / "initial"
    store.fail_once.add(PREFIX + "nested/empty/")
    top = store.page(PREFIX, delimiter="/", limit=32)
    folder.mkdir()
    (folder / "root-page.json").write_text(json.dumps(top), encoding="utf-8")
    tree_inventory(store, PREFIX + "nested/", folder / "nested", page_size=3)
    with pytest.raises(m.ContractError, match="inventory is incomplete"):
        m.load_inventory(PREFIX, folder)
    calls = len([call for call in store.calls if call[:2] == ("page", PREFIX + "nested/")])
    complete = m.inventory(lambda: store, PREFIX, folder, page_size=3)
    assert len(complete["files"]) == 2
    assert len([call for call in store.calls if call[:2] == ("page", PREFIX + "nested/")]) == calls


def test_subtree_retries_transient_timeout_without_repeating_saved_directory_pages(store, tmp_path):
    store.fail_once.add(PREFIX + "nested/empty/")
    value = m.collect_subtree(lambda: store, PREFIX + "nested/", tmp_path / "subtree", page_size=3)
    assert value["complete"]
    assert store.calls.count(("page", PREFIX + "nested/", None)) == 1
    assert store.calls.count(("page", PREFIX + "nested/empty/", None)) == 2


def test_subtree_stops_after_three_timeouts_with_no_page_progress(store, tmp_path):
    class Unavailable:
        def page(self, *args, **kwargs):
            raise StorageError(0, "TimeoutError")
    folder = tmp_path / "subtree"
    with pytest.raises(m.ContractError, match="no page progress in three"):
        m.collect_subtree(Unavailable, PREFIX + "nested/", folder, page_size=3)
    state = json.loads((folder / "progress.json").read_text(encoding="utf-8"))
    assert state["request_failures"][PREFIX + "nested/"] == 3


def test_nontransient_storage_errors_are_not_retried(store, tmp_path):
    class Denied:
        def page(self, *args, **kwargs):
            raise StorageError(403, "AccessDenied")
    with pytest.raises(m.ContractError, match="outside its bounded timeout recovery"):
        m.collect_subtree(Denied, PREFIX + "nested/", tmp_path / "subtree", page_size=3)


def add_wide_directories(store):
    for group in range(4):
        parent = PREFIX + f"wide-{group}/"
        store.bodies[parent] = b""
        for number in range(8):
            leaf = parent + f"leaf-{number}/"
            store.bodies[leaf] = b""
            store.bodies[leaf + "value.bin"] = str(number).encode()


def test_prefetched_inventory_equals_serial_tree_and_consumes_each_page_once(store, tmp_path):
    add_wide_directories(store)
    serial = tmp_path / "serial"
    serial.mkdir()
    top = store.page(PREFIX, delimiter="/", limit=32)
    (serial / "root-page.json").write_text(json.dumps(top), encoding="utf-8")
    for child in top["children"]:
        tree_inventory(store, child, serial / child[len(PREFIX):-1], page_size=4)
    expected = m.load_inventory(PREFIX, serial)
    store.calls.clear()
    actual = m.inventory(lambda: store, PREFIX, tmp_path / "parallel", page_size=4)
    assert actual == expected
    requests = Counter(call for call in store.calls if call[0] == "page")
    assert max(requests.values()) == 1


def test_all_subtrees_share_a_four_request_limit(store, tmp_path):
    add_wide_directories(store)
    original = store.page
    lock = threading.Lock()
    active = peak = 0
    def page(*args, **kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(.015)
            return original(*args, **kwargs)
        finally:
            with lock:
                active -= 1
    store.page = page
    result = m.inventory(lambda: store, PREFIX, tmp_path / "parallel", page_size=4)
    assert len(result["files"]) == 34
    assert peak == 4 and active == 0


def test_complete_object_reads_use_eight_bounded_workers(store, tmp_path):
    add_wide_directories(store)
    tree = m.inventory(lambda: store, PREFIX, tmp_path / "initial", page_size=4)
    original = store.hash
    lock = threading.Lock()
    active = peak = 0
    def digest(identity):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(.02)
            return original(identity)
        finally:
            with lock:
                active -= 1
    store.hash = digest
    folder = tmp_path / "hashes"
    folder.mkdir()
    hashes = m.hash_files(lambda: store, tree, folder, "publication")
    assert hashes == {name: hashlib.sha256(store.bodies[row["key"]]).hexdigest()
                      for name, row in tree["files"].items()}
    assert peak == 8 and active == 0


def test_prefetched_directory_timeout_uses_the_same_resume_contract(store, tmp_path):
    add_wide_directories(store)
    failed = PREFIX + "wide-0/leaf-2/"
    store.fail_once.add(failed)
    with ThreadPoolExecutor(max_workers=4) as executor:
        result = m.collect_subtree(lambda: store, PREFIX + "wide-0/", tmp_path / "subtree",
                                   page_size=4, page_executor=executor)
    assert result["complete"]
    assert result["request_failures"][failed] == 1
    assert store.calls.count(("page", failed, None)) == 2


def test_prefetch_rejects_escaped_pending_directories_before_request(store, tmp_path):
    prefix = PREFIX + "nested/"
    outside = "outputs/sirui/published/another-task/"
    folder = tmp_path / "subtree"
    folder.mkdir()
    state = dict(prefix=prefix, traversal="delimiter", pages=0, objects=0, logical_bytes=0,
                 pending=[prefix, outside], discovered=[prefix], next_token=None, last_key=None,
                 directories_complete=0, complete=False)
    (folder / "progress.json").write_text(json.dumps(state), encoding="utf-8")
    with ThreadPoolExecutor(max_workers=4) as executor:
        result = tree_inventory(store, prefix, folder, page_size=4, page_executor=executor)
    assert not result["complete"]
    assert "越出任务前缀" in result["error"]
    assert not any(call[:2] == ("page", outside) for call in store.calls)


def test_prefetched_inventory_resumes_an_interrupted_page_budget(store, tmp_path):
    add_wide_directories(store)
    prefix = PREFIX + "wide-0/"
    folder = tmp_path / "subtree"
    with ThreadPoolExecutor(max_workers=4) as executor:
        first = tree_inventory(store, prefix, folder, page_size=4, max_pages=4, page_executor=executor)
    assert not first["complete"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        result = m.collect_subtree(lambda: store, prefix, folder, page_size=4, page_executor=executor)
    assert result["complete"]
    rows = []
    for index in range(1, result["pages"] + 1):
        rows.extend(json.loads((folder / f"page-{index:05d}.json").read_text(encoding="utf-8"))["rows"])
    assert len(rows) == len({row["key"] for row in rows})
    assert {row["key"] for row in rows} == {key for key in store.bodies if key.startswith(prefix)}


@pytest.mark.parametrize("defect", ["duplicate", "escape", "parent", "payload_marker"])
def test_saved_inventory_rejects_invalid_object_sets(store, tmp_path, defect):
    folder = tmp_path / "initial"
    m.inventory(lambda: store, PREFIX, folder, page_size=3)
    top = json.loads((folder / "root-page.json").read_text(encoding="utf-8"))
    if defect == "duplicate":
        top["rows"].append(top["rows"][0])
    elif defect == "escape":
        top["rows"].append(dict(key=PREFIX + "../escape", bytes=0))
    elif defect == "parent":
        top["rows"].append(dict(key=PREFIX + "missing/file", bytes=0))
    else:
        top["rows"][0]["bytes"] = 1
    (folder / "root-page.json").write_text(json.dumps(top), encoding="utf-8")
    with pytest.raises(m.ContractError):
        m.load_inventory(PREFIX, folder)


def test_production_reference_blocks_seal(monkeypatch):
    import psutil
    root = Path("/approved/factor-bank")
    process = SimpleNamespace(info=dict(pid=999999, status="running", uids=SimpleNamespace(real=1007),
        cmdline=["python", "run_szse_model328_factor_recompute.py", "--run-root", str(root)]))
    monkeypatch.setattr(psutil, "process_iter", lambda attributes: [process])
    monkeypatch.setattr(m.os, "getuid", lambda: 1007, raising=False)
    with pytest.raises(m.ContractError, match="production still references"):
        m.require_stopped_production(root)

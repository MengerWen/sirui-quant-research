from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil
import json
import hashlib

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPO_ROOT / "scripts" / "result_transfer_contract.py"
SPEC = importlib.util.spec_from_file_location("result_transfer_contract", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
contract = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(contract)

TRANSFER_SCRIPT_PATH = REPO_ROOT / "scripts" / "transfer_wangly_result.py"
TRANSFER_SPEC = importlib.util.spec_from_file_location(
    "transfer_wangly_result", TRANSFER_SCRIPT_PATH
)
assert TRANSFER_SPEC is not None and TRANSFER_SPEC.loader is not None
transfer = importlib.util.module_from_spec(TRANSFER_SPEC)
TRANSFER_SPEC.loader.exec_module(transfer)


def _published_run(tmp_path: Path) -> Path:
    source = tmp_path / "source" / "canary-001"
    (source / "nested" / "empty-directory").mkdir(parents=True)
    (source / "empty.bin").write_bytes(b"")
    (source / "nested" / "unicode 空格.txt").write_text("结果\n", encoding="utf-8")
    (source / "large.bin").write_bytes(bytes(range(256)) * 4096)
    contract.publish(
        source,
        producer="wangly",
        producer_host="dataserver-2",
        git_revision="a" * 40,
    )
    return source


def _copied_run(tmp_path: Path) -> Path:
    source = _published_run(tmp_path)
    target = tmp_path / "target" / source.name
    shutil.copytree(source, target, copy_function=shutil.copy2)
    return target


def test_publish_and_verify_exact_inventory(tmp_path: Path) -> None:
    target = _copied_run(tmp_path)

    result = contract.verify(
        target,
        expected_producer="wangly",
        expected_host="dataserver-2",
        expected_revision="a" * 40,
        expected_run_id="canary-001",
        write_marker=True,
    )

    assert result["status"] == "verified"
    assert result["file_count"] == 3
    assert (target / contract.TARGET_MARKER_NAME).is_file()
    contract.verify(target, write_marker=True)


@pytest.mark.parametrize("failure", ["missing", "extra", "tampered"])
def test_verify_fails_closed_for_inventory_or_content_changes(
    tmp_path: Path, failure: str
) -> None:
    target = _copied_run(tmp_path)
    if failure == "missing":
        (target / "empty.bin").unlink()
    elif failure == "extra":
        (target / "unexpected.txt").write_text("unexpected", encoding="utf-8")
    else:
        (target / "large.bin").write_bytes(b"changed")

    with pytest.raises(contract.ContractError):
        contract.verify(target, write_marker=True)

    assert not (target / contract.TARGET_MARKER_NAME).exists()


def test_verify_rejects_wrong_provenance(tmp_path: Path) -> None:
    target = _copied_run(tmp_path)

    with pytest.raises(contract.ContractError, match="unexpected git_revision"):
        contract.verify(target, expected_revision="b" * 40, write_marker=True)

    assert not (target / contract.TARGET_MARKER_NAME).exists()


def test_publish_rejects_symbolic_links(tmp_path: Path) -> None:
    source = tmp_path / "canary-002"
    source.mkdir()
    payload = source / "payload.txt"
    payload.write_text("payload", encoding="utf-8")
    try:
        (source / "link.txt").symlink_to(payload)
    except OSError:
        pytest.skip("symbolic-link creation is unavailable on this host")

    with pytest.raises(contract.ContractError, match="symbolic links are forbidden"):
        contract.publish(
            source,
            producer="wangly",
            producer_host="dataserver-2",
            git_revision="a" * 40,
        )

    assert not (source / contract.SOURCE_MARKER_NAME).exists()


def test_verify_rejects_symbolic_link_control_file(tmp_path: Path) -> None:
    target = _copied_run(tmp_path)
    manifest = target / contract.MANIFEST_NAME
    replacement = target / "manifest-copy.json"
    manifest.replace(replacement)
    try:
        manifest.symlink_to(replacement)
    except OSError:
        pytest.skip("symbolic-link creation is unavailable on this host")

    with pytest.raises(contract.ContractError, match="control file must be a regular file"):
        contract.verify(target, write_marker=True)

    assert not (target / contract.TARGET_MARKER_NAME).exists()


@pytest.mark.parametrize(
    "value",
    [
        "", "/absolute", "../escape", "a/../escape", "a//b", "a/./b",
        "a\\b", "a/", "a\nb",
    ],
)
def test_transfer_rejects_unsafe_or_noncanonical_run_paths(value: str) -> None:
    with pytest.raises(transfer.TransferError):
        transfer._validate_relative_run(value)


def test_transfer_accepts_nested_ascii_run_path() -> None:
    assert (
        transfer._validate_relative_run("project/2026-09-04-run_01").as_posix()
        == "project/2026-09-04-run_01"
    )


@pytest.mark.parametrize('workers',[1,4])
def test_bounded_hashing_matches_exact_inventory(tmp_path,workers):
    source=tmp_path/'source';source.mkdir()
    for i in range(40):(source/f'{i:02}.bin').write_bytes(bytes([i])*100)
    progress=[]
    published=contract.publish(source,producer='test',producer_host='host',git_revision='a'*40,
        hash_workers=workers,progress=lambda *row:progress.append(row))
    result=contract.verify(source,hash_workers=workers)
    assert result['manifest_sha256']==published['manifest_sha256']
    assert progress[-1]==(40,40,4000,4000)
    (source/'00.bin').write_bytes(b'x'*100)
    with pytest.raises(contract.ContractError,match='SHA-256 mismatch'):contract.verify(source,hash_workers=workers)


def test_parallel_publication_rejects_file_change_during_hash(tmp_path,monkeypatch):
    source=tmp_path/'source';source.mkdir();(source/'payload').write_bytes(b'original')
    original=contract._sha256_file
    def changing(path):
        digest=original(path);path.write_bytes(b'changed content');return digest
    monkeypatch.setattr(contract,'_sha256_file',changing)
    with pytest.raises(contract.ContractError,match='changed while hashing'):
        contract.publish(source,producer='test',producer_host='host',git_revision='a'*40,hash_workers=4)
    assert not (source/'_SUCCESS').exists()


def test_parallel_verification_rechecks_final_inventory(tmp_path):
    source=_published_run(tmp_path)
    def progress(files,total,*unused):
        if files==total:(source/'added').write_bytes(b'extra')
    with pytest.raises(contract.ContractError,match='changed while verifying'):
        contract.verify(source,hash_workers=4,progress=progress,write_marker=True)
    assert not (source/'_IMPORT_VERIFIED').exists()


@pytest.mark.parametrize('ordering',['full_path','path_components','invalid'])
def test_version_one_canonical_orders_with_directory_prefixes(tmp_path,ordering):
    source=tmp_path/'source';source.mkdir()
    for name in ['research','research-runner','review','review-runner']:
        directory=source/name;directory.mkdir();(directory/'payload').write_bytes(name.encode())
    contract.publish(source,producer='test',producer_host='host',git_revision='a'*40,hash_workers=4)
    path=source/'TRANSFER_MANIFEST.json';manifest=json.loads(path.read_text())
    assert [v['path'] for v in manifest['files']]==sorted(v['path'] for v in manifest['files'])
    if ordering=='path_components':manifest['files'].sort(key=lambda v:tuple(v['path'].split('/')))
    elif ordering=='invalid':manifest['files'].reverse()
    content=contract._canonical_json(manifest);path.write_bytes(content)
    marker=json.loads((source/'_SUCCESS').read_text());marker['manifest_sha256']=hashlib.sha256(content).hexdigest()
    (source/'_SUCCESS').write_bytes(contract._canonical_json(marker))
    if ordering=='invalid':
        with pytest.raises(contract.ContractError,match='canonically ordered'):contract.verify(source,hash_workers=4)
    else:assert contract.verify(source,hash_workers=4)['file_count']==4

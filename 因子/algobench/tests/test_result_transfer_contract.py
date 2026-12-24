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

SERVER_SPEC = importlib.util.spec_from_file_location(
    "serve_wangly_result", REPO_ROOT / "scripts/serve_wangly_result.py")
assert SERVER_SPEC is not None and SERVER_SPEC.loader is not None
server = importlib.util.module_from_spec(SERVER_SPEC)
SERVER_SPEC.loader.exec_module(server)


def test_server_reads_token_from_stdin_and_rejects_invalid_value(monkeypatch, capsys):
    import io
    import sys
    args = ["--run-root", "root", "--certificate", "cert", "--private-key", "key",
            "--spki-pin", "pin", "--token-stdin"]
    received = []
    monkeypatch.setattr(server, "serve", lambda **kwargs: received.append(kwargs["token"]) or {"status": "served"})
    monkeypatch.setattr(sys, "stdin", io.StringIO("x" * 43 + "\n"))
    assert server.main(args) == 0
    assert received == ["x" * 43]
    assert "x" * 43 not in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO("bad\n"))
    assert server.main(args) == 1
    assert len(received) == 1
    assert "bad" not in capsys.readouterr().err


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


def test_default_transfer_direction_keeps_existing_paths_and_provenance():
    route = transfer.transfer_route()
    assert route.source_alias == "sirui-server-wangly"
    assert route.target_alias == "sirui-server-wenjie"
    assert route.source_root == transfer.SOURCE_ROOT
    assert route.target_root == transfer.TARGET_ROOT
    args = transfer._verification_arguments(route.target_contract, route.target_root / "sample/run", "run", "a" * 40,
                                              write_marker=True)
    assert args[args.index("--expected-producer") + 1] == "wangly"
    assert args[args.index("--expected-host") + 1] == "dataserver-2"
    assert args[:5] == ["nice", "-n", "19", "ionice", "-c3"]
    assert transfer._parser().parse_args(["sample/run"]).direction == "wangly-to-wenjie"


def test_reverse_transfer_uses_wangly_library_and_actual_wenjie_hostname():
    route = transfer.transfer_route("wenjie-to-wangly", producer_host="actual-wenjie-host")
    assert route.source_alias == "sirui-server-wenjie"
    assert route.target_alias == "sirui-server-wangly"
    assert str(route.target_root) == "/home/wangly/hdd-store/outputs/sirui/imported/wenjie"
    assert str(route.target_contract).startswith("/home/wangly/lib/sirui-result-transfer/")
    assert route.source_ip == "192.168.209.21"
    args = transfer._verification_arguments(route.target_contract, route.target_root / "rqdata-1m/run", "run", "a" * 40,
                                              write_marker=False, route=route)
    assert args[args.index("--expected-producer") + 1] == "wenjie"
    assert args[args.index("--expected-host") + 1] == "actual-wenjie-host"
    with pytest.raises(transfer.TransferError, match="actual source hostname"):
        transfer.transfer_route("wenjie-to-wangly")


def test_contract_direction_rejects_conflicting_producer(tmp_path, capsys):
    assert contract.main(["publish", "--run-root", str(tmp_path), "--producer", "wangly", "--producer-host", "host",
                          "--git-revision", "a" * 40, "--direction", "wenjie-to-wangly"]) == 1
    assert "conflicts" in capsys.readouterr().err
    assert not (tmp_path / "_SUCCESS").exists()


def test_transfer_requires_identical_source_and_target_contracts():
    source = dict(manifest_sha256="a" * 64, file_count=2, directory_count=1, total_bytes=100,
                  run_id="run", producer="wenjie", producer_host="host", git_revision="b" * 40)
    transfer._assert_matching_contracts(source, source.copy())
    with pytest.raises(transfer.TransferError, match="manifest_sha256"):
        transfer._assert_matching_contracts(source, {**source, "manifest_sha256": "c" * 64})


@pytest.mark.parametrize("direction", ["wangly-to-wenjie", "wenjie-to-wangly"])
def test_transfer_routes_single_stream_and_verifies_each_end(monkeypatch, direction):
    from types import SimpleNamespace
    host = "dataserver-2" if direction == "wangly-to-wenjie" else "actual-wenjie-host"
    route = transfer.transfer_route(direction, producer_host=host)
    result = dict(manifest_sha256="a" * 64, file_count=2, directory_count=1, total_bytes=100,
                  run_id="run", producer=route.producer, producer_host=host, git_revision="b" * 40)
    remote_calls, stream_calls = [], []

    def remote(alias, arguments):
        remote_calls.append((alias, arguments))
        return SimpleNamespace(stdout=json.dumps(result))

    server = SimpleNamespace(returncode=0, communicate=lambda timeout: (json.dumps(dict(stream_bytes=1024)), ""),
                             kill=lambda: None)
    monkeypatch.setattr(transfer, "_run_remote", remote)
    monkeypatch.setattr(transfer, "_target_state", lambda target, **kwargs: "absent")
    monkeypatch.setattr(transfer, "_start_server", lambda source, token, **kwargs: (server, dict(port=1234, spki_pin="pin")))
    def download(target, **kwargs):
        stream_calls.append((target, kwargs))
        return 1.0
    monkeypatch.setattr(transfer, "_download_to_target", download)
    received = transfer.transfer("rqdata-1m/run", expected_revision="b" * 40, direction=direction, producer_host=host)
    assert received["status"] == "transferred_and_verified"
    assert [alias for alias, _ in remote_calls] == [route.source_alias, route.target_alias]
    assert "--write-marker" not in remote_calls[0][1]
    assert "--write-marker" in remote_calls[1][1]
    assert len(stream_calls) == 1
    assert stream_calls[0][1]["route"] == route


@pytest.mark.parametrize("direction", ["wangly-to-wenjie", "wenjie-to-wangly"])
def test_shell_entry_starts_through_bash_at_low_priority(monkeypatch, direction):
    from io import StringIO
    import shlex
    from types import SimpleNamespace
    commands = []
    route = transfer.transfer_route(direction, producer_host="source-host")
    ready = dict(status="ready", port=1234, spki_pin="sha256//" + "A" * 43 + "=")
    class Input(StringIO):
        def close(self):
            self.received = self.getvalue()
            super().close()
    token_input = Input()
    process = SimpleNamespace(stdout=StringIO(json.dumps(ready) + "\n"), stderr=StringIO(""),
                              stdin=token_input, kill=lambda: None)
    monkeypatch.setattr(transfer, "_ssh_base", lambda alias: ["ssh", alias])
    def popen(args, **kwargs):
        commands.append(args)
        assert kwargs["stdin"] == transfer.subprocess.PIPE
        return process
    monkeypatch.setattr(transfer.subprocess, "Popen", popen)
    assert transfer._start_server(route.source_root / "project/run", "token", route=route)[1] == ready
    command = shlex.split(commands[0][-1])
    assert command[:6] == ["nice", "-n", "19", "ionice", "-c3", "bash"]
    assert command[6] == str(route.source_scripts / "start_wangly_result_server.sh")
    assert "token" not in command
    assert token_input.received == "token\n"


def test_receiving_pipeline_inherits_low_priority_and_retains_pin(monkeypatch):
    import shlex
    from types import SimpleNamespace
    commands = []
    monkeypatch.setattr(transfer, "_ssh_base", lambda alias: ["ssh", alias])
    def run(args, **kwargs):
        commands.append(args)
        assert kwargs["input"] == 'header = "Authorization: Bearer token"\n'
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(transfer.subprocess, "run", run)
    route = transfer.transfer_route("wenjie-to-wangly", producer_host="source-host")
    transfer._download_to_target(route.target_root / "project/run", port=1234, pin="pin", token="token", route=route)
    command = shlex.split(commands[0][-1])
    assert command[:7] == ["nice", "-n", "19", "ionice", "-c3", "bash", "-c"]
    assert "--pinnedpubkey pin" in command[7]
    assert "--proto '=https'" in command[7]
    assert "--config -" in command[7]
    assert "token" not in command[7]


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


def test_transfer_source_root_override_preserves_default_and_validates(monkeypatch):
    from pathlib import PurePosixPath
    from types import SimpleNamespace

    parsed_default = transfer._parser().parse_args(["t0fp-wave4/run", "a" * 40])
    assert parsed_default.source_root is None
    assert transfer.transfer_route().source_root == transfer.SOURCE_ROOT

    custom_raw = "/tmp/wangly-t0fp-w4-track2-240m/published"
    parsed_custom = transfer._parser().parse_args(["--source-root", custom_raw, "t0fp-wave4/run", "a" * 40])
    assert parsed_custom.source_root == custom_raw

    route_custom = transfer.transfer_route("wangly-to-wenjie", source_root=custom_raw + "/")
    assert route_custom.source_root == PurePosixPath(custom_raw)
    assert route_custom.target_root == transfer.TARGET_ROOT

    for bad_root in ("", "/", "relative/path", "/tmp/../escape", "/tmp//double", "/tmp/./dot", "C:\\tmp\\win", "/tmp/bad\nline"):
        with pytest.raises(transfer.TransferError):
            transfer.transfer_route("wangly-to-wenjie", source_root=bad_root)

    res_doc = dict(
        manifest_sha256="a" * 64,
        file_count=1,
        directory_count=0,
        total_bytes=10,
        run_id="run",
        producer="wangly",
        producer_host="dataserver-2",
        git_revision="b" * 40,
    )
    remote_calls, server_sources, download_targets = [], [], []

    def fake_remote(alias, arguments):
        remote_calls.append((alias, list(arguments)))
        return SimpleNamespace(stdout=json.dumps(res_doc))

    fake_srv = SimpleNamespace(
        returncode=0,
        communicate=lambda timeout: (json.dumps(dict(stream_bytes=512)), ""),
        kill=lambda: None,
    )
    monkeypatch.setattr(transfer, "_run_remote", fake_remote)
    monkeypatch.setattr(transfer, "_target_state", lambda target, **kwargs: "absent")
    monkeypatch.setattr(
        transfer,
        "_start_server",
        lambda source, token, **kwargs: (server_sources.append(source) or (fake_srv, dict(port=2345, spki_pin="pin"))),
    )
    monkeypatch.setattr(
        transfer,
        "_download_to_target",
        lambda target, **kwargs: (download_targets.append(target) or 0.5),
    )

    out = transfer.transfer(
        "t0fp-wave4/run",
        expected_revision="b" * 40,
        source_root=custom_raw,
    )
    assert out["status"] == "transferred_and_verified"
    assert server_sources == [PurePosixPath(f"{custom_raw}/t0fp-wave4/run")]
    assert remote_calls[0][0] == "sirui-server-wangly"
    assert f"{custom_raw}/t0fp-wave4/run" in remote_calls[0][1]
    assert remote_calls[1][0] == "sirui-server-wenjie"
    assert download_targets == [PurePosixPath("/home/wenjie/hdd-store/outputs/sirui/imported/wangly/t0fp-wave4/run")]

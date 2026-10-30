import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import local_artifact_archive as archive


def make_archive(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'one.txt').write_bytes(b'original\r\n')
    (source / 'two.txt').write_bytes(b'original\r\n')
    spec = tmp_path / 'spec.json'
    spec.write_text(json.dumps(dict(root=str(source.resolve()), purpose='fixture', files=['one.txt', 'two.txt'])))
    manifest = tmp_path / 'manifest.json'
    result = archive.prepare(spec, tmp_path / 'payload.zip', manifest)
    return source, manifest, result


def test_archive_deduplicates_and_restores_original_bytes(tmp_path):
    source, manifest, result = make_archive(tmp_path)
    assert result['unique_objects'] == 1
    restored = tmp_path / 'restored'
    archive.restore(manifest, restored)
    for name in ('one.txt', 'two.txt'):
        assert (restored / name).read_bytes() == (source / name).read_bytes()
    archive.verify_sources(result)


def test_archive_verification_rejects_payload_corruption(tmp_path):
    _, manifest, result = make_archive(tmp_path)
    package = Path(result['archive'])
    data = bytearray(package.read_bytes())
    data[40] ^= 1
    package.write_bytes(data)
    with pytest.raises(ValueError, match='SHA-256'):
        archive.verify(manifest)


def test_changed_source_is_not_eligible_for_release(tmp_path):
    source, _, result = make_archive(tmp_path)
    (source / 'one.txt').write_bytes(b'new work')
    with pytest.raises(ValueError, match='Source changed'):
        archive.verify_sources(result)


@pytest.mark.parametrize('name', ['../outside', 'C:/outside', '/outside', 'a\\b', '.git/config', '.GIT/config', 'a:stream', 'a/./b'])
def test_archive_paths_stay_inside_explicit_root(name):
    with pytest.raises(ValueError):
        archive.relative_name(name)


def test_manifest_cannot_redirect_verified_archive(tmp_path):
    _, manifest, _ = make_archive(tmp_path)
    value = json.loads(manifest.read_text())
    value['payload']['root'] = str(tmp_path)
    manifest.write_text(json.dumps(value))
    with pytest.raises(ValueError, match='manifests differ'):
        archive.verify(manifest)


@pytest.mark.skipif(os.name != 'nt', reason='Windows native deletion entrypoint')
@pytest.mark.parametrize('changed', [False, True])
def test_powershell_release_checks_entire_batch_before_deletion(tmp_path, changed):
    source, manifest, _ = make_archive(tmp_path)
    if changed:
        (source / 'two.txt').write_bytes(b'new work')
    result = subprocess.run([
        'powershell.exe', '-NoProfile', '-File',
        str(Path(archive.__file__).with_name('release_local_archive.ps1')),
        '-Manifest', str(manifest), '-ExpectedManifestSha256', archive.digest(manifest),
        '-ExpectedRoot', str(source.resolve()),
    ], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if changed:
        assert result.returncode != 0
        assert (source / 'one.txt').is_file()
        assert (source / 'two.txt').read_bytes() == b'new work'
    else:
        assert result.returncode == 0, result.stderr.decode(errors='replace')
        assert json.loads(result.stdout)['removed_files'] == 2
        assert not list(source.iterdir())


@pytest.mark.skipif(os.name != 'nt', reason='Windows native deletion entrypoint')
def test_powershell_release_can_select_an_exact_manifest_member(tmp_path):
    source, manifest, _ = make_archive(tmp_path)
    command = [
        'powershell.exe', '-NoProfile', '-File',
        str(Path(archive.__file__).with_name('release_local_archive.ps1')),
        '-Manifest', str(manifest), '-ExpectedManifestSha256', archive.digest(manifest),
        '-ExpectedRoot', str(source.resolve()), '-OnlyPath', 'one.txt',
    ]
    result = subprocess.run(command, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    assert result.returncode == 0, result.stderr.decode(errors='replace')
    assert json.loads(result.stdout)['removed_files'] == 1
    assert not (source / 'one.txt').exists()
    assert (source / 'two.txt').read_bytes() == b'original\r\n'

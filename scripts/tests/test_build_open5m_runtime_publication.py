from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

import build_open5m_runtime_parameters as publication


def test_native_document_read_works_without_mount_visibility(tmp_path,monkeypatch):
    path=tmp_path/'invisible.json'
    native=SimpleNamespace(read_json=lambda path,**kwargs:({'accepted':True},'digest'))
    monkeypatch.setattr(publication.ObjectPublication,'for_path',lambda path:native)
    assert not path.exists()
    assert publication.read_document(path)==({'accepted':True},'digest')


def test_verified_parameter_source_reads_native_bytes_without_mount_visibility(tmp_path,monkeypatch):
    from algobench.formal_runtime_corrected344 import read_verified_parameter_source
    path=tmp_path/'invisible.json'
    native=SimpleNamespace(read_json=lambda path,**kwargs:({'accepted':True},'digest'))
    monkeypatch.setattr(publication.ObjectPublication,'for_path',lambda path:native)
    assert read_verified_parameter_source(dict(path=str(path),sha256='digest'))=={'accepted':True}
    with pytest.raises(ValueError,match='source file content'):
        read_verified_parameter_source(dict(path=str(path),sha256='wrong'))


def test_post_guard_acceptance_reads_native_documents_and_presence(tmp_path,monkeypatch):
    import build_open5m_selected_date_calibration_result as acceptance
    path=tmp_path/'invisible.json'
    native=SimpleNamespace(read_json=lambda *a,**k:{'passed':True})
    monkeypatch.setattr(publication.ObjectPublication,'for_path',lambda path:native)
    assert acceptance._mapping_exists(path)
    assert acceptance._load_mapping(path,'acceptance')=={'passed':True}


def test_runtime_validation_uses_local_staging_before_native_publication(tmp_path,monkeypatch):
    import algobench.formal_runtime_v2 as runtime
    import algobench.formal_engine as engine
    import algobench.formal_structural_binding as binding
    kernel=tmp_path/'kernel.json';structural_root=tmp_path/'unmounted';output=structural_root/'runtime_parameters.json'
    structural=dict(parameter_groups={'f85_depth_scale':{'values':{'stock_metadata':{'000001':{}}}}})
    stored={kernel:({'kernel':True},'kernel-sha'),structural_root/'calibration_bundle.json':(structural,'structural-sha')}
    calls=[]
    def read(path,**kwargs):return deepcopy(stored.get(path))
    monkeypatch.setattr(publication.ObjectPublication,'for_path',lambda path:SimpleNamespace(read_json=read))
    monkeypatch.setattr(publication,'load_formal_evaluation_specs',lambda path:SimpleNamespace(factor_windows={'open5m_v1':'window'}))
    def build(kernel,structural,**kwargs):
        assert kwargs['source_files']['structural']['sha256']=='structural-sha'
        return dict(bundle_content_sha256='runtime',execution_policy={})
    monkeypatch.setattr(publication,'build_runtime_parameters',build)
    monkeypatch.setattr(runtime,'validate_runtime_document',lambda *a,**k:None)
    def catalog(path,**kwargs):
        assert kwargs['frozen_parameters_path'].is_file()
        assert not kwargs['frozen_parameters_path'].is_relative_to(structural_root)
        calls.append('validated')
        return SimpleNamespace(specifications=[])
    monkeypatch.setattr(engine.PreregisterCatalog,'from_path',catalog)
    monkeypatch.setattr(binding,'validate_structural_binding',lambda *a,**k:{})
    monkeypatch.setattr(binding,'resolve_stock_structural_scales',lambda *a:None)
    def publish(path,document,staging_root):
        assert calls[0]=='validated' and staging_root.is_dir()
        stored[path]=(deepcopy(document),'published')
        calls.append(path.name)
    monkeypatch.setattr(publication,'publish_document',publish)
    assert publication.main(['--kernel-bundle',str(kernel),'--structural-root',str(structural_root),'--output',str(output)])==0
    assert calls==['validated','runtime_parameters.json','parameter_conformance.json']
    assert not output.exists()
    assert publication.read_document(output)[0]['bundle_content_sha256']=='runtime'
    with pytest.raises(FileExistsError):
        publication.main(['--kernel-bundle',str(kernel),'--structural-root',str(structural_root),'--output',str(output)])

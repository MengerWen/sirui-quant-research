import hashlib
import json
from pathlib import Path

import pytest

from algobench.formal_runtime_corrected344 import local_parameter_sources, _verify_sources


def test_local_sources_preserve_frozen_source_hashes_and_context(tmp_path):
    document={'source_files':{}}
    paths={}
    for name in ('kernel','structural'):
        raw=json.dumps({'component':name}).encode()
        sha=hashlib.sha256(raw).hexdigest()
        path=tmp_path/(name+'.json');path.write_bytes(raw)
        document[name+'_calibration']=json.loads(raw)
        document['source_files'][name]={'path':str(tmp_path/'missing'/path.name),'sha256':sha}
        paths[sha]=path
    original=json.dumps(document,sort_keys=True)
    with pytest.raises(FileNotFoundError):
        _verify_sources(document)
    with local_parameter_sources(paths):
        _verify_sources(document)
        with local_parameter_sources({}):
            with pytest.raises(FileNotFoundError):
                _verify_sources(document)
        _verify_sources(document)
        paths[document['source_files']['kernel']['sha256']].write_bytes(b'{}')
        with pytest.raises(ValueError,match='source file content differs'):
            _verify_sources(document)
    assert json.dumps(document,sort_keys=True)==original
    with pytest.raises(FileNotFoundError):
        _verify_sources(document)

from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _bootstrap
import szse344_d24_bins as bins


def test_bin_worker_uses_frozen_row_and_column_order(tmp_path, monkeypatch):
    source = np.arange(42, dtype=np.float64).reshape(7, 6)
    matrix = tmp_path/'shared-features.npy'
    np.save(matrix, source)
    monkeypatch.setattr(bins, 'FEATURES', None)
    bins._open_shared(matrix)
    assert not bins.FEATURES.flags.writeable

    class Dataset:
        def _update_params(self, params):
            assert params['num_threads'] == 4

        def construct(self):
            assert self.free_raw_data

        def save_binary(self, target):
            Path(target).write_bytes(b'binary')

    def build(spec, features, target, weight, *, group, categorical_feature):
        np.testing.assert_array_equal(features, source[np.ix_([1, 3, 4, 6], [0, 4, 2])])
        np.testing.assert_array_equal(target, [0., 1., 2., 3.])
        assert categorical_feature == (2,)
        assert group is None
        return Dataset()

    monkeypatch.setattr(bins, 'build_dataset', build)
    output = tmp_path/'dataset.bin'
    size = bins._write_bin(output, SimpleNamespace(parameters={'num_threads': 1}),
        [(0, np.array([1, 3])), (4, np.array([0, 2]))], (0, 4, 2),
        np.arange(4.), np.ones(4), None, (2,), 4)
    assert size == output.stat().st_size == 6

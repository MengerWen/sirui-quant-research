import importlib.util
from pathlib import Path

import pandas as pd
import pytest


def benchmark():
    path=Path(__file__).resolve().parents[3]/'scripts/benchmark_sse_original_v2.py'
    spec=importlib.util.spec_from_file_location('sse_performance_benchmark',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module


def test_draw_comparison_preserves_values_across_parquet_lists_and_arrays(tmp_path):
    module=benchmark()
    expected=pd.DataFrame(dict(order_id=[1,2],sample_quantity=[[100,200],[300,400]],
                              type_probability_lower=[[0.,.2],[.1,0.]]))
    path=tmp_path/'orders.parquet';expected.to_parquet(path,index=False)
    actual=pd.read_parquet(path);module.assert_frames(expected,actual)
    actual.at[0,'sample_quantity']=[101,200]
    with pytest.raises(AssertionError,match='discrete list values differ'):
        module.assert_frames(expected,actual)


def test_columnar_draws_use_portable_parquet_list_metadata(tmp_path):
    import numpy as np
    import pyarrow as pa
    from algobench.sse_original_v2 import write_order_page
    module=benchmark();array=pa.FixedSizeListArray.from_arrays(pa.array(np.arange(40)),20)
    current=pd.DataFrame(dict(order_id=[1,2],samples=pd.Series(array,dtype=pd.ArrowDtype(array.type))))
    expected=pd.DataFrame(dict(order_id=[1,2],samples=[list(range(20)),list(range(20,40))]))
    path=tmp_path/'orders.parquet';write_order_page(current,path)
    module.assert_frames(expected,pd.read_parquet(path))


def test_comparison_accepts_chunked_columnar_samples_and_probabilities():
    import pyarrow as pa
    module=benchmark()
    expected=pd.DataFrame(dict(samples=[[1,2],[3,4]],type_probability_lower=[[.1,.2],[.3,.4]]))
    actual=pd.DataFrame({name:pd.Series(pa.chunked_array([pa.array([values[0]]),pa.array([values[1]])]),
                                      dtype=pd.ArrowDtype(pa.list_(pa.float64() if 'probability' in name else pa.int64())))
                         for name,values in expected.to_dict('list').items()})
    module.assert_frames(expected,actual)

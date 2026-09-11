"""在通用枚举路径上复核固定参考实现的时间 dtype 兼容性。"""
import json
import os
from pathlib import Path
import sys
import tempfile

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name]="1"
repo=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(repo/'因子/algobench/src'),str(repo/'因子/algobench/tests')]
import algobench.formal_pairing as pairing
import test_formal_pairing_columnar as tests
pairing.complete_enumeration_counts=lambda *args:None
rows=[]
cases=[tests.test_frozen_reference_matches_bbb9125_random_small_inputs,
    tests.test_columnar_builder_matches_reference_across_multiple_output_batches,
    tests.test_grouped_window_pruning_matches_reference_with_mixed_segments]
for function in cases:
    with tempfile.TemporaryDirectory(prefix='sirui-pair-reference-') as directory:
        try:
            function() if function is cases[0] else function(Path(directory))
            row=dict(test=function.__name__,passed=True)
        except Exception as error:
            row=dict(test=function.__name__,passed=False,error_type=type(error).__name__,error=str(error))
        rows.append(row)
Path(sys.argv[1]).write_text(json.dumps(dict(scope="general enumeration with the new count index disabled",results=rows),indent=2)+'\n')
print(json.dumps(rows))

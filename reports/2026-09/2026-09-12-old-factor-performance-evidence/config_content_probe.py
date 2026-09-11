"""对照完整规则文件的读取和验证；缓存以全部内容为键。"""
import json
import os
from pathlib import Path
import statistics
import sys
import time

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo / "因子/algobench/src"))
from algobench.formal_evaluation_specs import load_formal_evaluation_specs, _parse_formal_evaluation_specs
from algobench.formal_price_units import DEFAULT_RULE_CATALOG, load_quote_tick_rules, _parse_quote_tick_rules
from algobench.paths import DEFAULT_FORMAL_EVALUATION_CONFIG

def evaluation_reference():
    path = DEFAULT_FORMAL_EVALUATION_CONFIG.resolve()
    return _parse_formal_evaluation_specs.__wrapped__(path, path.read_text(encoding="utf-8"))

def quote_reference():
    path = DEFAULT_RULE_CATALOG.resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    return _parse_quote_tick_rules.__wrapped__(path.read_text(encoding="utf-8"))

results = []
for kind, reference, cached in (("evaluation", evaluation_reference, load_formal_evaluation_specs),
        ("quote_rules", quote_reference, load_quote_tick_rules)):
    expected = reference()
    timings = []
    for mode, function in (("parse_every_call", reference), ("content_keyed", cached)):
        samples = []
        for repeat in range(4):
            began = time.perf_counter()
            for _ in range(50):
                actual = function()
            elapsed = time.perf_counter() - began
            assert actual == expected
            if repeat:
                samples.append(elapsed)
        timings.append(dict(mode=mode, calls=50, seconds=samples, median_seconds=statistics.median(samples)))
    results.append(dict(kind=kind, timings=timings))
Path(sys.argv[1]).write_text(json.dumps(dict(scope="immutable rule loads including file reads and complete validation",results=results), indent=2)+"\n")
print(json.dumps(results))

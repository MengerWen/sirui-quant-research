import subprocess
import sys


def test_frozen_kernel_table_lookup_loads_runtime_dependencies():
    code = """
import importlib.abc
import sys
class RuntimeDependencies(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'sklearn' or fullname.startswith('sklearn.'):
            raise ImportError('training library requested during frozen table lookup')
sys.meta_path.insert(0, RuntimeDependencies())
from algobench.formal_grouped_kernel_parameters import StockDayKernelTable, KERNELS
assert len(KERNELS) == 6
"""
    subprocess.run([sys.executable, "-c", code], check=True)

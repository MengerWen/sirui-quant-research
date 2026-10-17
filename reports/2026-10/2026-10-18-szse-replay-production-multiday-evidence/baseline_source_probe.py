import importlib.abc
import importlib.util
import subprocess
import sys
from pathlib import Path
ROOT = Path.cwd()
MODULES = {'algobench.'+name for name in ('formal_engine','event_prestate','event_prestate_accel','formal_event_replay','formal_open5m_observation','formal_window_states_v2','algorithm_purpose_factors','depth_match_panel','cancel_phase_panel','szse_replay')}
REVISION = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
class Baseline(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path, target=None):
        if fullname in MODULES:
            return importlib.util.spec_from_loader(fullname, self, origin=str(ROOT/'因子/algobench/src'/Path(*fullname.split('.'))).removesuffix('.py')+'.py')
    def create_module(self, spec):
        return None
    def exec_module(self, module):
        relative='因子/algobench/src/'+module.__name__.replace('.','/')+'.py'
        source=subprocess.check_output(['git','show',REVISION+':'+relative])
        module.__file__=str(ROOT/relative)
        exec(compile(source,module.__file__,'exec'),module.__dict__)
sys.meta_path.insert(0,Baseline())
print('BASELINE_SOURCE_REVISION='+REVISION,flush=True)

"""正式评价的分组配置与运行入口。"""
from importlib import import_module

__all__ = ("FormalResources", "FormalScope", "FormalExecution", "FormalDependencies",
           "FormalPanelSpec", "FormalRunSpec", "run_panel", "run_windows")


def __getattr__(name):
    if name not in __all__:
        raise AttributeError(name)
    module = ".panel" if name in {"run_panel", "run_windows"} else ".run_spec"
    return getattr(import_module(module, __name__), name)

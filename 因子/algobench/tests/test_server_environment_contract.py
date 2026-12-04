from __future__ import annotations

from pathlib import Path
import tomllib


ROOT = Path(__file__).resolve().parents[3]


def _requirements(name: str) -> list[str]:
    return [
        line.strip()
        for line in (ROOT / "requirements" / name).read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _project_dependencies(relative: str) -> tuple[set[str], dict[str, set[str]]]:
    payload = tomllib.loads((ROOT / relative / "pyproject.toml").read_text(encoding="utf-8"))
    project = payload["project"]
    direct = {item.lower() for item in project["dependencies"]}
    extras = {
        key: {item.lower() for item in values}
        for key, values in project.get("optional-dependencies", {}).items()
    }
    return direct, extras


def test_shared_server_requirements_use_only_external_index_argument_and_pin_ml() -> None:
    for path in (ROOT / "requirements").iterdir():
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8").lower()
        assert "--index-url" not in text
        assert "--extra-index-url" not in text
        assert "download.pytorch.org" not in text
        assert "pypi.org/simple" not in text
    ml = set(_requirements("intraday-ml-py314.in"))
    assert {
        "lightgbm==4.7.0",
        "xgboost-cpu==3.4.0",
        "torch==2.13.0",
        "shap==0.52.0",
    } <= ml
    shared = set(_requirements("server-py314.in"))
    assert {"-r server.in", "-r intraday-ml-py314.in"} <= shared
    locked = _requirements("server-py314.lock")
    assert len({item.casefold().split("==", 1)[0] for item in locked}) == len(locked)
    assert {item for item in shared if not item.startswith("-r ")} <= set(locked)
    assert {
        "cuda-pathfinder==1.6.0",
        "orjson==3.11.9",
        "tabulate==0.9.0",
        "torch==2.13.0",
        "xgboost-cpu==3.4.0",
    } <= set(locked)


def test_subproject_metadata_declares_direct_runtime_imports() -> None:
    snapshot, snapshot_extras = _project_dependencies("lv2_snapshot_workspace")
    assert {"matplotlib", "numpy", "pandas", "pyarrow"} <= snapshot
    assert "rqdatac" in snapshot_extras["data"]

    algobench, algobench_extras = _project_dependencies("因子/algobench")
    assert {"joblib", "numba", "psutil", "scikit-learn", "tabulate", "threadpoolctl"} <= algobench
    assert {"lightgbm", "xgboost-cpu", "torch", "shap"} <= algobench_extras["ml"]
    assert {"akshare", "rqdatac"} <= algobench_extras["data"]
    assert {"ipython", "nbclient", "nbformat"} <= algobench_extras["notebook"]

    clusterlob, _ = _project_dependencies("因子/clusterlob")
    assert {"scikit-learn", "seaborn", "umap-learn"} <= clusterlob


def test_server_installer_is_shared_locked_tsinghua_only_and_audited() -> None:
    installer = (ROOT / "scripts/install-server-environment.sh").read_text(encoding="utf-8")
    assert ".project-environment-install.lock" in installer
    assert 'source "${SCRIPT_DIR}/server-env.sh"' in installer
    assert 'PYTHON="${SIRUI_VENV}/bin/python"' in installer
    assert "venv --seed" in installer and "--default-index" in installer
    assert '"${UV_BIN}" pip install' in installer
    assert "UV_CONCURRENT_DOWNLOADS" in installer
    assert "UV_CONCURRENT_INSTALLS" in installer
    assert "mktemp -d /tmp/sirui-env-install" in installer
    assert "trap cleanup_install_tmp EXIT" in installer
    assert '"${PYTHON}" -m pip install' not in installer
    assert "flock -x" in installer
    assert "--only-binary=:all:" in installer
    assert "--extra-index-url" not in installer
    assert "PIP_EXTRA_INDEX_URL" in installer and "unset" in installer
    assert "--no-build-isolation" in installer
    assert "--no-deps" in installer
    assert "--editable" in installer
    assert "audit_server_environment.py" in installer
    assert "SERVER_ENVIRONMENT.lock" in installer
    assert 'requirements/server-py314.lock' in installer
    assert "PIP_INSPECT.json" in installer and "SHA256SUMS" in installer


def test_server_env_ensures_default_venv_and_exports_tsinghua_index() -> None:
    text = (ROOT / "scripts/server-env.sh").read_text(encoding="utf-8")
    assert "export SIRUI_VENV" in text
    assert '-I -B -S "${SCRIPT_DIR}/prepare_server_environment.py" --ensure' in text
    assert '"/tmp/${HOME##*/}-sirui-server-environment/"*/venv' in text
    assert 'SIRUI_VENV="${HOME}/.venvs/sirui"' not in text
    assert 'SIRUI_OUTPUT_ROOT="${SIRUI_OUTPUT_ROOT:-${HOME}/hdd-store/outputs/sirui}"' in text
    assert 'SIRUI_SCRATCH_ROOT="${SIRUI_SCRATCH_ROOT:-${HOME}/hdd-store/scratch/sirui}"' in text
    assert "/home/wenjie" not in text
    assert "/home/wangly" not in text
    assert "https://pypi.tuna.tsinghua.edu.cn/simple" in text
    assert "export SIRUI_PIP_INDEX_URL" in text

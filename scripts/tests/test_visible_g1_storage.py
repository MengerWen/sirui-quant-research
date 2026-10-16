from pathlib import Path
import os
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from finalize_visible_g1_storage import owned_pytest_alias

pytestmark = pytest.mark.skipif(os.name != 'posix',reason='wenjie POSIX storage ownership')


def test_pytest_alias_resolves_inside_owned_synthetic_root(tmp_path):
    target = tmp_path/'case0'
    target.mkdir()
    alias = tmp_path/'casecurrent'
    alias.symlink_to(target,target_is_directory=True)
    result = owned_pytest_alias(alias,tmp_path)
    assert result['target'] == str(target)
    assert alias.is_symlink() and target.is_dir()


def test_external_alias_target_is_preserved_and_rejected(tmp_path):
    root = tmp_path/'synthetic'
    root.mkdir()
    target = tmp_path/'protected'
    target.mkdir()
    alias = root/'casecurrent'
    alias.symlink_to(target,target_is_directory=True)
    with pytest.raises(ValueError,match='pytest链接不在自有暂存边界'):
        owned_pytest_alias(alias,root)
    assert alias.is_symlink() and target.is_dir()

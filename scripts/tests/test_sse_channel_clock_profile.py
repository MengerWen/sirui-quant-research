from types import SimpleNamespace

import numpy as np
import pytest

from profile_sse_channel_clock import same_index


def index(version='version',*,observed=(1,2),count=2):
    return SimpleNamespace(births=np.array([1],np.int64),residuals=np.array([],np.int64),
        observed=np.array(observed,np.int64),identity=dict(clock='equity',code_version=version,
            content_sha256=version+'-identity',arrays=dict(observed='same'),completeness=dict(observed_messages=count)))


def test_component_equivalence_retains_code_provenance_and_checks_scientific_content():
    same_index(index('reference'),index('candidate'))


@pytest.mark.parametrize('change',['arrays','counts'])
def test_component_equivalence_rejects_index_or_completeness_changes(change):
    right=index(observed=(1,3)) if change=='arrays' else index(count=3)
    with pytest.raises(ValueError):same_index(index(),right)

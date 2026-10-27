import pstats
from pathlib import Path

import pandas as pd
import pytest

from snapshot.scheduler import CodeDayInput, ConsumerOutput, RegisteredConsumer, _call_consumer_with_optional_profile


class PreparedConsumer:
    profile_code = '000001'
    profile_date = '2026-03-19'

    def __init__(self, target):
        self.profile_output = target
        self.events = []

    def prepare_profile(self, item):
        self.events.append('prepare')

    def __call__(self, item):
        self.events.append('compute')
        return ConsumerOutput(payload=item.code)


@pytest.mark.parametrize('code', ['000001', '000002'])
def test_profile_preparation_is_selected_and_outside_sample(tmp_path, code):
    target = tmp_path / 'worker.pstats'
    handler = PreparedConsumer(target)
    empty = pd.DataFrame()
    item = CodeDayInput(date=handler.profile_date, code=code, order=empty, trade=empty, cancel=empty)
    result = _call_consumer_with_optional_profile(RegisteredConsumer('factor', handler), item)
    assert result.payload == code
    if code == handler.profile_code:
        assert handler.events == ['prepare', 'compute']
        functions = {key[2] for key in pstats.Stats(str(target)).stats}
        assert '__call__' in functions and 'prepare_profile' not in functions
    else:
        assert handler.events == ['compute']
        assert not target.exists()

import pandas as pd
import pytest

from snapshot.events import _sse_source_side
from snapshot.order_semantics import is_native_sse_frame, SEMANTICS_KEY, SSE_ADAPTED


@pytest.mark.parametrize('codes', [[], ['000001'] * 20, ['600001.XSHG'] * 20,
    ['000001', '600001.XSHG', None], [600001, 1], [b'600001', b'000001'],
    ['', '.600001', 'SH.600001', '6', '600001.foo.bar']])
def test_market_detection_preserves_code_and_source_side_semantics(codes):
    frame = pd.DataFrame({'code': pd.Series(codes, dtype=object), 'side': 'B'})
    expected = (not frame.empty and
        frame.code.astype(str).str.split('.').str[0].str.startswith('6').any())
    assert is_native_sse_frame(frame) == expected
    from snapshot.events import _decode_series
    source_codes = _decode_series(frame.code).str.split('.').str[0]
    pd.testing.assert_series_equal(_sse_source_side(frame),
        _decode_series(frame.side).fillna('').str.upper().where(source_codes.str.startswith('6'), ''))
    frame.attrs[SEMANTICS_KEY] = SSE_ADAPTED
    assert not is_native_sse_frame(frame)
    assert _sse_source_side(frame).eq('').all()


def test_mixed_order_semantics_still_fail_before_market_detection():
    frame = pd.DataFrame({'code': ['600001', '000001'],
        SEMANTICS_KEY: [SSE_ADAPTED, 'unknown']})
    with pytest.raises(ValueError, match='mixed or unknown'):
        is_native_sse_frame(frame)

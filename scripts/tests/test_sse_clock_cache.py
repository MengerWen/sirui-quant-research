import numpy as np
import pytest

from algobench.sse_channel_sequence import ChannelSequenceIndex,EQUITY_CLOCK
from benchmark_sse_clock_cache import decoded,round_trip


@pytest.mark.parametrize('compressed',[False,True])
def test_derived_clock_codec_preserves_large_integer_positions_and_complete_identity(compressed):
    axis=np.array([2**53+1,2**53+3,2**63-1],np.int64)
    index=ChannelSequenceIndex('2026-06-30',1,axis[:1],axis[1:2],axis,
        dict(cutoff_exclusive='2026-06-30 09:35:00',observed_messages=3),'source','code',clock=EQUITY_CLOCK)
    measured=round_trip(index,compressed=compressed)
    assert measured['bytes']>0 and measured['write_cpu_seconds']>=0 and measured['read_cpu_seconds']>=0
    import io
    buffer=io.BytesIO();np.savez(buffer,births=index.births,residuals=index.residuals,observed=index.observed)
    changed={**index.identity,'completeness':dict(observed_messages=4)}
    with pytest.raises(ValueError,match='complete certified identity'):decoded(buffer.getvalue(),changed)

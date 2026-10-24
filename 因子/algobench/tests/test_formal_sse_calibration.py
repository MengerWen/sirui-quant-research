import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]/'scripts'))

from algobench.formal_sse_calibration import (
    OBSERVED_SCALES, bind_marketability, kernel_config, scope_manifest,
)


def test_sse_scope_has_340_sources_518_identities_and_eight_groups():
    scope = scope_manifest()
    assert len(scope['columns']) == 340
    assert len(scope['registrations']) == 518
    assert len(scope['active_groups']) == 8
    assert scope['excluded_groups'] == {'z12_depth_scales': 'excluded/no_active_consumer'}
    config = kernel_config()
    assert config.market == 'sse'
    assert config.scale_names == OBSERVED_SCALES
    assert config.p == 1 and config.quantity_gate_fraction == .1
    assert config.pair_candidate_window_nanoseconds == 3_110_000_000


def test_sse_sixth_kernel_is_a_source_bound_derived_field():
    observed = dict(zip(OBSERVED_SCALES, [1., 2., 3., 4., 7.]))
    actual, source = bind_marketability(observed, source_sha256='a'*64)
    assert actual['theta_marketability_ticks'] == actual['theta_bbo_ticks'] == 7.
    assert source['independently_estimated'] is False
    assert source['derived_from'] == 'theta_bbo_ticks'
    assert 'theta_marketability_ticks' not in observed
    observed['theta_bbo_ticks'] = 0.
    with pytest.raises(ValueError, match='positive support'):
        bind_marketability(observed, source_sha256='a'*64)


def test_observed_lineage_resolves_the_actual_sse_replay():
    import pandas as pd
    from algobench.formal_calibration_lineage import observed_replay_lineage
    from algobench.replay_options import ReplayOptions, NATIVE_SSE_CUTOFF_REPLAY
    options = ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY, True)
    frame = pd.DataFrame()
    frame.attrs.update(replay_options=options.resolve(is_sse=True).metadata(),
                       trade_price_source='execution-v1')
    expected = options.resolve(is_sse=True)
    if expected.cutoff_truncation is not None:
        frame.attrs['cutoff_truncation_diagnostics'] = {'contract': expected.cutoff_truncation}
    assert observed_replay_lineage(frame, replay_options=options, is_sse=True)['resolved_replay_options'] == expected.metadata()

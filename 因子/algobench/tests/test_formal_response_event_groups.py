import numpy as np
import pytest

from algobench.formal_response_templates import _EncodedResponseEvents, _prepare_response_event_arrays


@pytest.mark.parametrize("rows", [0, 1, 309, 4097])
@pytest.mark.parametrize("seed", range(5))
def test_event_groups_preserve_every_slot_position_and_signed_profile(rows, seed):
    rng = np.random.default_rng(seed)
    specs = rng.integers(-1, 21, (2*rows, 4), dtype=np.int16)[::2]
    profiles = rng.integers(-3, 6, (2*rows, 4), dtype=np.int8)[::2]
    sides = rng.integers(-1, 3, 2*rows, dtype=np.int8)[::2]
    for array in (specs, profiles, sides):
        array.setflags(write=False)
    expected = {}
    for slot in range(specs.shape[1]):
        for side in (0, 1):
            for position in range(rows):
                if specs[position,slot] >= 0 and sides[position] == side:
                    key = int(specs[position,slot]), int(profiles[position,slot]), side
                    expected.setdefault(key, []).append(position)
    events = _EncodedResponseEvents(event_arrays=(), event_specifications=specs,
        event_profiles=profiles, event_sides=sides, trigger_offsets=np.zeros(rows+1, dtype=np.int64),
        trigger_values=np.empty(0,dtype=np.int64))
    actual = _prepare_response_event_arrays(events)[7]
    assert actual.keys() == expected.keys()
    for key, positions in expected.items():
        np.testing.assert_array_equal(actual[key], positions)
        assert actual[key].dtype == np.dtype("int64")
        assert not np.shares_memory(actual[key], specs)

"""深市回放及时间持有合同的显式版本选择。"""
from __future__ import annotations

from dataclasses import asdict, dataclass


ORIGINAL_REPLAY = "original"
LIMIT_EPISODES_REPLAY = "szse-limit-episodes-v2"
MATCHING_EPISODES_REPLAY = "szse-matching-episodes-v2"
POST_EVENT_CONTRACT = "post-event-hold-grid-lag-v1"


@dataclass(frozen=True)
class ReplayOptions:
    version: str = ORIGINAL_REPLAY
    post_event_hold: bool = False

    def __post_init__(self):
        if self.version not in (ORIGINAL_REPLAY, LIMIT_EPISODES_REPLAY, MATCHING_EPISODES_REPLAY):
            raise ValueError(f"unknown SZSE replay version: {self.version}")
        if not isinstance(self.post_event_hold, bool):
            raise TypeError("post_event_hold must be bool")

    @property
    def fix_a(self):
        return self.version != ORIGINAL_REPLAY

    @property
    def fix_c(self):
        return self.version == MATCHING_EPISODES_REPLAY

    @property
    def enabled(self):
        return self.fix_a or self.post_event_hold

    def metadata(self):
        return {**asdict(self), "fix_a": self.fix_a, "fix_c": self.fix_c,
                "temporal_state_contract": POST_EVENT_CONTRACT if self.post_event_hold else "pre-event-hold-v1",
                "terminal_closure_contract": "same-channel-native-successor-v1"}


DEFAULT_REPLAY_OPTIONS = ReplayOptions()


def temporal_quote_frame(frame):
    """仅在显式 B 合同下读取同次回放的后态。"""
    if not frame.attrs.get("szse_post_event_hold", False):
        return None
    holder = frame.attrs.get("szse_post_state_frame")
    if holder is None:
        if frame.empty:
            return frame
        raise ValueError("post-event holding requires post-event quotes")
    return holder.frame


def attach_replay_metadata(frame, options, *, accelerated, plan=None):
    if not isinstance(options, ReplayOptions):
        raise TypeError("replay_options must be ReplayOptions")
    if options.enabled or "szse_post_state_frame" in frame.attrs:
        frame.attrs.update(szse_replay_version=options.version, szse_replay_fix_a=options.fix_a,
            szse_replay_fix_c=options.fix_c, szse_post_event_hold=options.post_event_hold,
            replay_options=options.metadata(), szse_replay_accelerated=bool(accelerated))
        if plan is not None:
            frame.attrs["szse_closure_diagnostics"] = dict(plan.closure_diagnostics)
    return frame

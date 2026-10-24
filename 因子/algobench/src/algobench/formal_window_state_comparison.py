"""Same-input state-version evidence isolated from the formal factor inventory."""

import math
from .formal_contexts import WINDOW_STATE_IDS, build_window_state_vector
from .formal_exactness import identities_sha256
from .formal_window_states_v2 import WINDOW_STATE_IDS_V2


STATE_COMPARISON_PROTOCOL = {
    "schema_version": "open5m-window-state-comparison-v1",
    "reference": "historical event-axis state formulas",
    "current": "frozen wall-clock state formulas",
    "inputs": "same lifecycle, event prestate and event axis",
    "reference_contexts": "x01 and x03 are unchanged between context versions",
    "interaction": "same current algorithm union and all-order buy/sell denominator",
    "missing": "unobserved state remains missing in both raw and projected values",
}


def build_state_version_evidence(lifecycle, event_prestate, contexts, current, attention, *, market_impacts=None):
    tokens = {name.partition("_")[0] for name in current.ids}
    selected = tuple(name for name in WINDOW_STATE_IDS if name.partition("_")[0] in tokens)
    reference = build_window_state_vector(lifecycle, event_prestate, contexts,
        market_impacts=market_impacts, state_ids=selected)
    if set(attention) != {"buy", "sell"} or any(math.isinf(value) or
            (math.isfinite(value) and not 0 <= value <= 1) for value in attention.values()):
        raise ValueError("L4 comparison needs the shared public-denominator buy/sell attention")
    rows = []
    for version, states in (("reference", reference), ("current", current)):
        for name, value, observed in zip(states.ids, states.values, states.coverage, strict=True):
            if not math.isfinite(value):
                raise ValueError("raw state storage must be finite with a separate observation mask")
            rows.append(dict(version=version, state_id=name, token=name.partition("_")[0],
                observed=bool(observed), value=float(value) if observed else None))
    evidence = dict(protocol=STATE_COMPARISON_PROTOCOL, attention={key: float(value) if math.isfinite(value) else None
        for key, value in attention.items()}, states=rows)
    if current.ids != WINDOW_STATE_IDS_V2:
        evidence["state_ids"] = list(current.ids)
    return dict(**evidence, content_sha256=identities_sha256(evidence))


def state_version_rows(evidence, *, date, code, registered_state_ids=None):
    content = {name: value for name, value in evidence.items() if name != "content_sha256"}
    if evidence["protocol"] != STATE_COMPARISON_PROTOCOL or identities_sha256(content) != evidence["content_sha256"]:
        raise ValueError("state comparison protocol or content identity differs")
    keys = [(row["version"], row["token"]) for row in evidence["states"]]
    declared = tuple(evidence.get("state_ids", WINDOW_STATE_IDS_V2))
    retained = tuple(name for name in WINDOW_STATE_IDS_V2 if name.startswith(("z06_", "z07_", "z11_")))
    allowed = (WINDOW_STATE_IDS_V2, retained)
    if registered_state_ids is not None:
        registered = tuple(registered_state_ids)
        if registered != tuple(name for name in WINDOW_STATE_IDS_V2 if name in registered):
            raise ValueError("registered state comparison scope is invalid")
        allowed = (registered,)
    if declared not in allowed:
        raise ValueError("state comparison inventory differs from its registered scope")
    current = {name.partition("_")[0] for name in declared}
    expected = {("current", token) for token in current} | {("reference", name.partition("_")[0])
        for name in WINDOW_STATE_IDS if name.partition("_")[0] in current}
    if len(set(keys)) != len(keys) or set(keys) != expected:
        raise ValueError("state comparison has duplicate or incomplete version/state rows")
    rows = []
    for state in evidence["states"]:
        for projection in ("raw", "buy", "sell"):
            coefficient = 1. if projection == "raw" else evidence["attention"][projection]
            value = state["value"]
            if bool(state["observed"]) != (value is not None):
                raise ValueError("state observation mask and published value differ")
            rows.append({"date": date, "code": code, **state, "projection": projection,
                "value": value * coefficient if value is not None and coefficient is not None else math.nan})
    return rows


def verify_current_state_projections(frame, stock_telemetry, registry):
    columns = dict(zip(registry.window_states, registry.window_state_factor_ids, strict=True))
    panel = frame.set_index("code")
    compared = 0
    for stock in stock_telemetry:
        code = stock["code"]
        rows = state_version_rows(stock["window_state_comparison"], date=str(panel.loc[code, "date"]), code=code,
            registered_state_ids=registry.window_states)
        for row in rows:
            if row["version"] != "current" or row["projection"] == "raw":
                continue
            name = f'{columns[row["state_id"]]}__side_{row["projection"]}__den_all_orders__win_0930_0935'
            actual, expected = float(panel.loc[code, name]), row["value"]
            if not ((math.isnan(actual) and math.isnan(expected)) or actual == expected):
                raise ValueError("current L4 panel differs from shared state-version evidence")
            compared += 1
    return dict(available_stocks=len(stock_telemetry), compared_projections=compared, passed=True)

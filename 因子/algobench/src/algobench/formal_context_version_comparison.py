"""L3 formula versions projected through the same current algorithm union."""

import math
import numpy as np
from .formal_aggregation import reduce_count_directional_matrix
from .formal_exactness import identities_sha256

CONTEXT_COMPARISON_TOKENS = ("x04","x05","x06","x25","x26","x27","x28")
CONTEXT_COMPARISON_PROTOCOL = {
    "schema_version":"open5m-context-comparison-v1",
    "inputs":"same order prestate and lifecycle; same current frozen algorithm union",
    "reference":"historical seven context formulas including the one-tick marketability scale",
    "current":"frozen raw-bank context formulas and bound structural scales",
    "denominator":"all formal orders; each version retains context and joint observation masks",
}


def build_context_version_evidence(contexts, mechanisms, aggregation, registry_hash):
    if contexts.reference_contexts is None:
        raise ValueError("context comparison requires shared historical context values")
    rows = []
    for version, source in (("reference",contexts.reference_contexts),("current",contexts)):
        if not np.array_equal(source.order_ids,aggregation.order_id) or not np.array_equal(source.order_ids,mechanisms.order_ids):
            raise ValueError("context comparison order axes differ")
        indices = [next(i for i,name in enumerate(source.ids) if name.partition("_")[0]==token)
            for token in CONTEXT_COMPARISON_TOKENS]
        observed = source.coverage[:,indices] & mechanisms.observable[:,None]
        contributions = np.where(observed,mechanisms.union[:,None]*source.values[:,indices],0.)
        projected = reduce_count_directional_matrix(aggregation,contributions,minimum=-1.,maximum=1.)
        for side in ("buy","sell"):
            mask = aggregation.count_base_mask & getattr(aggregation,side+"_side_mask")
            for i,index in enumerate(indices):
                value=float(getattr(projected,side)[i])
                rows.append(dict(version=version, context_id=source.ids[index], token=CONTEXT_COMPARISON_TOKENS[i],
                    side=side,value=value if math.isfinite(value) else None, public_orders=int(aggregation.window_count),
                    side_orders=int(mask.sum()), context_observed_orders=int(np.count_nonzero(mask & source.coverage[:,index])),
                    joint_observed_orders=int(np.count_nonzero(mask & observed[:,i]))))
    content = dict(protocol=CONTEXT_COMPARISON_PROTOCOL,registry_hash=registry_hash,values=rows)
    return {**content,"content_sha256":identities_sha256(content)}


def context_version_rows(evidence, *, date, code):
    content={key:value for key,value in evidence.items() if key!="content_sha256"}
    if evidence["protocol"] != CONTEXT_COMPARISON_PROTOCOL or identities_sha256(content)!=evidence["content_sha256"]:
        raise ValueError("context comparison protocol or content identity differs")
    keys=[(row["version"],row["token"],row["side"]) for row in evidence["values"]]
    expected={(version,token,side) for version in ("reference","current") for token in CONTEXT_COMPARISON_TOKENS for side in ("buy","sell")}
    if len(keys)!=len(set(keys)) or set(keys)!=expected:
        raise ValueError("context comparison has incomplete or duplicate projections")
    for row in evidence["values"]:
        if not 0 <= row["joint_observed_orders"] <= row["context_observed_orders"] <= row["side_orders"] <= row["public_orders"]:
            raise ValueError("context comparison coverage exceeds its public order axis")
    return [{"date":date,"code":code,**row,"value":math.nan if row["value"] is None else row["value"]} for row in evidence["values"]]


def verify_current_context_projections(frame, stocks, registry):
    columns=dict(zip(registry.contexts,registry.context_factor_ids,strict=True))
    panel=frame.set_index("code")
    compared=0
    for stock in stocks:
        evidence=stock["context_version_comparison"]
        if evidence["registry_hash"] != registry.registry_hash:
            raise ValueError("context comparison uses another algorithm union registry")
        code=stock["code"]
        for row in context_version_rows(evidence,date=str(panel.loc[code,"date"]),code=code):
            if row["public_orders"] != stock["all_order_denominator"]:
                raise ValueError("context comparison public denominator differs")
            if row["version"] != "current":continue
            name=f'{columns[row["context_id"]]}__side_{row["side"]}__den_all_orders__win_0930_0935'
            actual,expected=float(panel.loc[code,name]),row["value"]
            if not ((math.isnan(actual) and math.isnan(expected)) or actual==expected):
                raise ValueError("current L3 panel differs from shared context comparison")
            compared+=1
    return dict(passed=True,available_stocks=len(stocks),compared_projections=compared)

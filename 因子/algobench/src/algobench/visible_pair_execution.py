"""内存候选的逐边变换复用正式列式数值核。"""
from dataclasses import replace

from .formal_response_engine import ScoredPairArrays, build_pair_stock_context


def build_visible_pair_transform(artifacts, params, *, base_logic):
    from .formal_scorers import build_pair_stream_array_transform
    if base_logic not in ('urgent_repost','same_level_refresh','price_saving_repost',
                          'aggressive_repost','queue_improving_repost','cancel_to_marketable',
                          'queue_dilution_response'):
        return None
    if artifacts.pair_stock_context is None:
        artifacts = replace(artifacts, pair_stock_context=build_pair_stock_context(artifacts))
    evaluate = build_pair_stream_array_transform(artifacts, params, base_logic=base_logic)
    if evaluate is None:
        return None

    def transform(frame):
        arrays = ScoredPairArrays({column:frame[column].to_numpy() for column in frame})
        frame['edge_score'] = evaluate(arrays)
        return frame
    return transform

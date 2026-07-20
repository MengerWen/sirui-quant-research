from __future__ import annotations

import algobench.formal_pairing as pairing


def test_pair_candidate_v2_api_contract_is_exposed():
    expected = {
        "PAIR_CANDIDATE_SCHEMA_VERSION_V1",
        "PAIR_CANDIDATE_BASE_COLUMNS",
        "PAIR_CANDIDATE_DERIVED_COLUMNS",
        "PAIR_CANDIDATE_FILE_METADATA_KEYS",
        "PAIR_CANDIDATE_ARROW_SCHEMA_V1",
        "PAIR_CANDIDATE_ARROW_SCHEMA_V2",
        "PairCandidateBatchConfig",
        "PairCandidateBuildStats",
        "PairCandidateStore",
        "build_pair_candidate_store",
        "read_pair_candidate_store",
        "iter_pair_candidate_batches",
        "derive_pair_candidate_columns",
    }
    assert expected <= set(dir(pairing))

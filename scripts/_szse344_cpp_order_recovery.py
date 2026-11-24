"""Reproduce an accepted order-table row sequence from a verified input multiset."""
import hashlib
import json
import re

import numpy as np

from algobench.formal_exactness import frame_exactness_identity, frame_input_identities, identities_sha256


SCHEMA = "szse344-signed-order-permutation-v1"
MAX_ROWS = 65536
MAX_BYTES = 1024 * 1024


def _canonical_positions(frame):
    channel, sequence = frame["channel_no"].to_numpy(), frame["seq"].to_numpy()
    positions = np.lexsort((sequence, channel))
    sorted_channel, sorted_sequence = channel[positions], sequence[positions]
    if np.any((sorted_channel[:-1] == sorted_channel[1:]) & (sorted_sequence[:-1] == sorted_sequence[1:])):
        raise ValueError("order permutation requires distinct channel and sequence keys")
    return positions


def make_order_permutation(frame, *, date, code, reference_sha256, expected_input_sha256, expected_order):
    if not 0 < len(frame) <= MAX_ROWS:
        raise ValueError("order permutation row count is outside its bounded scope")
    identities = frame_input_identities(frame)
    if identities["ordered"] != expected_order:
        raise ValueError("order table differs from the signed reference")
    canonical = _canonical_positions(frame)
    ranks = np.empty(len(frame), dtype=np.int64)
    ranks[canonical] = np.arange(len(frame))
    return dict(schema_version=SCHEMA, date=date, code=code, reference_sha256=reference_sha256,
        expected_input_sha256=expected_input_sha256, identities=identities, canonical_ranks=ranks.tolist())


def read_order_permutation(path, *, date, reference_sha256, codes):
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("order permutation exceeds its byte limit")
    document = json.loads(raw)
    if (document.get("schema_version") != SCHEMA or document.get("date") != date
            or document.get("reference_sha256") != reference_sha256 or document.get("code") not in codes
            or not re.fullmatch(r"[0-9a-f]{64}", document.get("expected_input_sha256", ""))):
        raise ValueError("order permutation does not belong to the accepted day and stock pool")
    ranks = document["canonical_ranks"]
    identities = document["identities"]
    if (not isinstance(ranks, list) or not 0 < len(ranks) <= MAX_ROWS
            or any(type(rank) is not int for rank in ranks) or sorted(ranks) != list(range(len(ranks)))
            or identities["ordered"]["rows"] != len(ranks) or identities["multiset"]["rows"] != len(ranks)):
        raise ValueError("order permutation does not cover each signed row exactly once")
    document["certificate_sha256"] = hashlib.sha256(raw).hexdigest()
    return document


def restore_order_permutation(frame, document):
    identities = document["identities"]
    if len(frame) != identities["ordered"]["rows"]:
        return None
    if frame_input_identities(frame)["multiset"] != identities["multiset"]:
        return None
    canonical = _canonical_positions(frame)
    restored = frame.take(canonical[document["canonical_ranks"]]).reset_index(drop=True)
    if frame_exactness_identity(restored) != identities["ordered"]:
        raise ValueError("restored order table differs from the signed row sequence")
    return restored


def restore_signed_sequence_order(frame, identities, expected_sha256):
    if frame["seq"].is_monotonic_increasing:
        return None
    ordered = frame.sort_values("seq", kind="stable", ignore_index=True)
    candidate = {**identities, "order": frame_exactness_identity(ordered)}
    return ordered if identities_sha256(candidate) == expected_sha256 else None

"""Scientific registration of queue-residual and economic-order definitions."""
from __future__ import annotations

QUEUE_DEFINITION = 'resting-residual-queue-v2'
DM_DEFINITION = 'v6-economic-order-domain-v2'
HISTORICAL_QUEUE_DEFINITION = 'submission-queue-v1'
HISTORICAL_DM_DEFINITION = 'all-submissions-domain-v1'

# Direct consumers and their union, context, and purpose projections.
QUEUE_FACTOR_NUMBERS = frozenset((38, 41, 43, 51, *range(54, 86), *range(87, 99),
    100, 101, 103, 106, 107, 108, 110, 111, 114, 115, 118, 119, *range(121, 134), 135))


def column_definition(column):
    if column.startswith('dm'):
        return DM_DEFINITION
    head = column.split('_', 1)[0]
    if '_eventmatch_' in column:
        return None
    if head in ('f110','f114') and '__side_sell' in column:
        return None
    if head in ('f111','f115') and '__side_buy' in column:
        return None
    if head.startswith('f') and head[1:].isdigit() and int(head[1:]) in QUEUE_FACTOR_NUMBERS:
        # f43 eventmatch uses ahead changes rather than dilution strength.
        if column.startswith('f43_') and column.split('__')[0]!='f43_qdformal_c':
            return None
        return QUEUE_DEFINITION
    return None


def version_manifest(manifest):
    for row in manifest:
        definition = column_definition(row['factor_id'])
        if definition:
            row['definition_version'] = definition
            row['registration_identity'] = row['factor_id'] + '@' + definition
    return manifest

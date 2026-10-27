"""候选 visitor 内的校准直方图、价格审计与逐行指纹。"""
import ctypes as ct
import weakref

import numpy as np
import pandas as pd

from .formal_pair_native import _I, _P, _pointer, current_pair_native_execution
from .formal_pair_native_stock import VALUE_NAMES


class _Field(ct.Structure):
    _fields_ = [('kind', _I), ('index', _I), ('constant', ct.c_uint64), ('values', _P)]


def _release_audit(cursor, native, handle):
    native.library.pair_audit_destroy(cursor._handle, handle)
    cursor._audit_attached = False


class NativeCandidateAudit:
    def __init__(self, cursor, metadata, *, fingerprint=False, scale_contract=None, state_budget=None):
        self.cursor, self.native = cursor, cursor.native
        self.contract = dict(scale_contract or {})
        self._keep = []
        self.fingerprint = bool(fingerprint)
        fields = self._hash_fields(metadata) if fingerprint else []
        columns = (_Field*len(fields))(*fields)
        self._keep.append(columns)
        value_names = (*VALUE_NAMES, 'abs_price_diff_ticks', 'price_distance_spread_units')
        aliases = {'quantity_distance_fraction': 'qty_gate_distance_fraction',
            'ordinary_price_distance_ticks': 'price_gate_distance_ticks'}
        specifications = []
        for name, (source, lane) in self.contract.items():
            source = 'qty_gate_distance_fraction' if name == 'theta_qty' else aliases.get(source, source)
            specifications.append((value_names.index(source),
                ('all_accepted', 'ordinary_limit_only', 'special_or_marketable_only').index(lane)))
        specs = np.asarray(specifications, np.int64).reshape(-1, 2)
        budget = current_pair_native_execution().maximum_workspace_bytes if state_budget is None else state_budget
        self._handle = _P()
        self.native.check(self.native.library.pair_audit_create(cursor._handle, len(fields), columns,
            len(specs), _pointer(specs), int(metadata['raw_units_per_tick']), int(budget), ct.byref(self._handle)))
        cursor._audit_attached = True
        cursor._audit_owner = weakref.ref(self)
        self._release = weakref.finalize(self, _release_audit, cursor, self.native, self._handle)
        # The audit owns the cursor; a reducer may borrow it independently.
        self._cursor_keep = cursor

    def _hash_fields(self, metadata):
        from .formal_pairing import PAIR_CANDIDATE_CANONICAL_COLUMNS
        from .formal_numeric_hash import hash_array
        orders, cancels = self.cursor.orders, self.cursor.cancels
        fields, prepared = {}, {}

        def prehash(kind, values):
            key = (kind, id(values))
            if key not in prepared:
                hashed = np.ascontiguousarray(hash_array(np.asarray(values)), dtype=np.uint64)
                self._keep.extend((values, hashed))
                prepared[key] = _Field(kind, 0, 0, _pointer(hashed))
            return prepared[key]

        def const(value):
            hashed = pd.util.hash_array(np.asarray([value]), categorize=True)[0]
            return _Field(0, 0, int(hashed), None)

        def numeric(index):
            return _Field(4, index, 0, None)

        for name, attr in [('channel_no', 'channel_no'), ('cancel_order_id', 'order_id')]:
            fields[name] = prehash(1, getattr(orders, attr))
        for name, attr in [('replacement_order_id', 'order_id'), ('replacement_submit_seq', 'submit_seq'),
                ('replacement_submit_ts', 'submit_ts_ns'), ('replacement_submit_qty', 'submit_qty')]:
            fields[name] = prehash(2, getattr(orders, attr))
        for name, attr in [('cancel_seq', 'cancel_seq'), ('cancel_ts', 'cancel_ts_ns'),
                ('cancel_event_qty', 'cancel_event_qty'), ('cancel_remaining_before', 'remaining_before')]:
            fields[name] = prehash(3, getattr(cancels, attr))
        labels = np.asarray(('', 'L', 'M', 'U', 'V'), dtype=object)[orders.ord_type_code]
        fields['cancel_ord_type'], fields['replacement_ord_type'] = prehash(1, labels), prehash(2, labels)
        fields['side'] = prehash(1, np.where(orders.side_code == 1, 'B', 'S'))
        fields['sequence_mode'] = prehash(7, np.asarray(['cancel_first', 'replace_first'], dtype=object))
        fields['price_gate_lane'] = prehash(6, np.asarray(['limit_tick', 'special_or_marketable'], dtype=object))
        fields['qty_reference_selected'] = prehash(5, np.asarray(['cancelled', 'residual'], dtype=object))
        fields['quantity_selected_source'] = fields['qty_reference_selected']
        fields['replacement_best_opponent_tick_pre'] = prehash(2,
            np.where(orders.side_code == 1, orders.pre_best_ask_tick, orders.pre_best_bid_tick))
        fields['replacement_effective_price_tick_pre'] = prehash(2, orders.effective_price_tick_pre)
        for index, name in enumerate(VALUE_NAMES):
            fields[name] = numeric(index)
        fields['quantity_distance_fraction'] = fields['qty_gate_distance_fraction']
        fields['ordinary_price_distance_ticks'] = fields['price_gate_distance_ticks']
        fields['abs_price_diff_ticks'], fields['price_distance_spread_units'] = numeric(13), numeric(14)
        for name in ('schema_version', 'date', 'code', 'candidate_gate_config_hash',
                'candidate_policy_schema_version', 'candidate_policy_hash'):
            fields[name] = const(str(metadata[name]))
        fields['quantity_gate_fraction'] = const(metadata['quantity_gate_fraction'])
        fields['quote_tick_rule_hash'] = const(str(metadata['quote_rule_sha256']))
        fields['price_hard_gate_applied'] = const(bool(metadata['ordinary_price_hard_gate']))
        fields['candidate_accepted_before_overlap'] = fields['overlap_accepted'] = const(True)
        return [fields[name] for name in PAIR_CANDIDATE_CANONICAL_COLUMNS]

    def advance(self, plan, maximum_scanned):
        if maximum_scanned*8 > current_pair_native_execution().maximum_workspace_bytes:
            raise MemoryError('native audit hash output exceeds workspace')
        hashes = np.empty(maximum_scanned, np.uint64) if self.fingerprint else None
        self.native.library.pair_audit_hash_output(self._handle, _pointer(hashes) if hashes is not None else None)
        try:
            counts, emitted = plan.advance(maximum_scanned)
        finally:
            self.native.library.pair_audit_hash_output(self._handle, None)
        return counts, emitted, None if hashes is None else hashes[:emitted]

    def snapshot(self):
        if not self._release.alive:
            raise RuntimeError('native candidate audit is closed')
        replacements = np.empty(len(self.cursor.orders), np.uint8)
        sequence, lanes, price, samples = np.empty(2, np.int64), np.empty(3, np.int64), np.empty((2, 13), np.int64), np.empty(129, np.int64)
        self.native.check(self.native.library.pair_audit_export(self._handle,
            *[_pointer(a) for a in (replacements, sequence, lanes, price, samples)]))
        return replacements, sequence, lanes, price, samples

    def calibration_state(self, empty_state):
        from dataclasses import replace
        sequence = self.snapshot()[1]
        histograms, summaries = {}, {}
        for index, name in enumerate(self.contract):
            size = int(self.native.library.pair_audit_histogram_count(self._handle, index))
            if size*16 > current_pair_native_execution().maximum_workspace_bytes:
                raise MemoryError('native histogram export exceeds workspace')
            values, counts, summary = np.empty(size), np.empty(size, np.int64), np.empty(3, np.int64)
            self.native.check(self.native.library.pair_audit_histogram_export(self._handle, index,
                _pointer(values), _pointer(counts), _pointer(summary)))
            if name == 'theta_qty':
                values = np.log1p(values)
                # Multiple raw distances may round to one log1p value.
                values, inverse = np.unique(values, return_inverse=True)
                merged = np.zeros(len(values), np.int64)
                np.add.at(merged, inverse, counts)
                counts = merged
            order = np.argsort(values, kind='stable')
            histograms[name] = values[order], counts[order]
            summaries[name] = dict(zip(('positive', 'zero', 'missing'), map(int, summary)))
        return replace(empty_state, candidate_count=int(sequence.sum()),
            sequence_counts=dict(zip(('cancel_first', 'replace_first'), map(int, sequence))),
            counts=summaries, histograms=histograms)

    def retained_bytes(self):
        if not self._release.alive:
            return 0
        return int(self.native.library.pair_audit_retained(self._handle))+sum(
            a.nbytes for a in self._keep if isinstance(a, np.ndarray))

    def positive_gap_count(self):
        if not self._release.alive:
            raise RuntimeError('native candidate audit is closed')
        return int(self.native.library.pair_audit_special_positive(self._handle))

    def close(self):
        if self.cursor._borrowers:
            raise RuntimeError('native audit is leased to a reducer')
        self._release()
        self._keep.clear()

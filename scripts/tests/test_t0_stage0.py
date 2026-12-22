"""Synthetic protocol and admission tests. No account, network or market data."""
from datetime import date,timedelta
import json
import sys
from pathlib import Path
from unittest import TestCase, mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import t0_stage0_contracts as c
import t0_stage0_inputs as inputs
import t0_stage0_storage as storage


def calendar():
    stamp = date.fromisoformat(c.FIRST)
    end = date.fromisoformat(c.LAST)
    weekdays = []
    while stamp <= end:
        if stamp.weekday()<5:
            weekdays.append(stamp.isoformat())
        stamp += timedelta(days=1)
    keep = {c.FIRST,c.LAST,*c.PROBES}
    return sorted(keep | set([d for d in weekdays if d not in keep][:c.DAYS-len(keep)]))


class Gate(TestCase):
    def test_calendar(self):
        days = calendar()
        self.assertEqual(c.calendar_check(days),days)
        for bad in (days[:-1],days[1:]+['2025-10-01'],days[:2]+days[1:-1]):
            with self.assertRaises(ValueError):
                c.calendar_check(bad)

    def test_sql_fence_before_import(self):
        for day in ('2025-10-01','2024-02-30','2024-06-03;'):
            with self.assertRaises(ValueError):
                inputs.l1(day,'XSHG','daily_bar')

    def test_guard(self):
        record = dict(mode='systemd',lock_name='heavy_task',git_revision='a',exit_code=0,
                      killed_by_guard=False,scope_empty_after_cleanup=None,memory_swap_max='0',
                      cpu_quota='1600%',memory_max='100G',peak_source='memory.peak',
                      scope_memory_peak_bytes=10<<30,scope={'events_delta':dict(high=0,max=0,oom=0,oom_kill=0)},
                      trading_window=dict(policy='freeze',test_override=None,active_wall_seconds=5,frozen_seconds=5),
                      resource_usage=dict(cpu_usage_seconds=20,wall_seconds=10))
        self.assertEqual(c.guard_check(record,'a')['effective_cores'],4)
        for change in (dict(scope_memory_peak_bytes=20<<30), dict(memory_swap_max='1'),
                       dict(lock_name='other'),dict(peak_source='sampled'),dict(killed_by_guard=True)):
            with self.assertRaises(ValueError):
                c.guard_check(dict(record,**change),'a')

    def test_speed(self):
        def item(seconds):
            return dict(wall_s=seconds,binary_sha256='a'*64,text_sha256='a'*64,bytes=500000,rows=100)
        rows = [dict(day=d,snapshot=item(4),sse=item(8),packed_bytes=1_000_000) for d in c.PROBES]
        self.assertTrue(c.project(rows)['passed'])
        self.assertFalse(c.project(rows,101)['passed'])
        rows[0]['sse']['wall_s'] = 11
        self.assertFalse(c.project(rows)['passed'])
        # Multi-lane Graham bound passes under 3 concurrent lanes with measured skew (e.g. 924 peak day)
        skew = [
            dict(day=c.PROBES[0], snapshot=item(6.5), sse=item(15.8), packed_bytes=1_000_000),
            dict(day=c.PROBES[1], snapshot=item(5.9), sse=item(12.5), packed_bytes=1_000_000),
            dict(day=c.PROBES[2], snapshot=item(6.8), sse=item(29.6), packed_bytes=1_000_000),
        ]
        proj3 = c.project(skew, 1.1, {'snapshot': 8.3, 'sse': 31.0, 'snapshot_aux_s': 0.5, 'sse_aux_s': 0.5}, day_lanes=3)
        self.assertTrue(proj3['passed'])
        self.assertLess(proj3['families']['sse']['projected_s'], 3600)
        rows[0]['sse']['text_sha256'] = 'b'*64
        with self.assertRaises(ValueError):
            c.project(rows)

    def test_pair(self):
        day = c.PROBES[0]
        ref = dict(date=day,science_sha256='b'*64,curve=[[i]*4 for i in range(88)])
        self.assertEqual(c.szse_check(day,ref,ref),ref)
        for n in (87,87.0,86):
            bad = json.loads(c.encode(ref))
            bad['curve'][-1][1]=n
            if type(n) is int and n==87:
                bad['science_sha256']='e'*64
            with self.assertRaises(ValueError):
                c.szse_check(day,bad,ref)

    def test_index_inputs(self):
        with self.assertRaises(ValueError):
            c.membership({'csi500':[],'csi1000':[]})
        sets = {}
        n=0
        for size in (300,500,1000,2000):
            sets['csi'+str(size)] = [f'{i:06d}' for i in range(n,n+size)]
            n += size
        self.assertEqual(len(c.membership(sets)),3800)
        mainland = dict(sets, csi2000=sets['csi2000'][:1979])
        self.assertEqual(len(c.membership(mainland)),3779)
        with self.assertRaises(ValueError):
            c.membership(dict(sets, csi2000=sets['csi2000'][:1949]))
        sets['csi300'][0]=sets['csi2000'][0]
        with self.assertRaises(ValueError):
            c.membership(sets)

    def test_st_by_year(self):
        values = dict(stocks=20,st=1,observed=18,st_observed=1)
        groups = {'XSHG.main.other':values,'XSHE.main.other':values}
        daily = {d:dict(snapshot=dict(groups=groups)) for d in (c.FIRST,c.LAST)}
        self.assertEqual(c.st_coverage(daily)['2024.XSHG']['positive_rate'],0.05)
        values['st'] = 20
        with self.assertRaises(ValueError):
            c.st_coverage(daily)

    def test_l1_masks(self):
        def fake(day,market,table):
            codes = ('600001','688001') if market=='XSHG' else ('000001','300001','301001')
            return {k:(['0'] if table=='st_status' else ['5','110','90']) for k in codes}
        with mock.patch.object(inputs,'l1',fake):
            raw,expected,counts = inputs.prepare(c.PROBES[0],'snapshot',{})
            self.assertEqual(len(expected),4)
            self.assertEqual(len(counts),3)
            self.assertNotIn(b'301001',raw)
            self.assertFalse(any(r['st'] for r in json.loads(raw)['stocks']))

    def test_no_code_and_shape(self):
        c.validate_export({'stock_vector_sha256':'a'*64,'q_yuan':c.Q,'XSHG.main.csi300':300000})
        for bad in ({'ticker':42},{'day':['000001.XSHE']},{'600001':1},{'value':float('nan')}):
            with self.assertRaises(ValueError):
                c.validate_export(bad)
        vector = [0]*(len(c.columns('snapshot'))*90)
        group = dict(stocks=1,observed=1,st=0,st_observed=0,l1_trades=1,sums=vector)
        key = 'XSHG.main.other'
        science = dict(date=c.PROBES[0],cutoffs=c.CUTOFFS,q_yuan=c.Q,columns=c.columns('snapshot'),
                       stock_vector_sha256='a'*64,groups={key:group},
                       latency_upper_ns=[0,1000,10000,100000,1000000,2000000,5000000,10000000,20000000,
                                         50000000,100000000,200000000,500000000,1000000000,2000000000,
                                         5000000000,10000000000,30000000000,60000000000,300000000000,
                                         900000000000,3600000000000,86400000000000])
        validate = lambda: c.validate_science(science,'snapshot',c.PROBES[0],{key:(1,0,1)})
        validate()
        group['code']='600001'
        with self.assertRaises(ValueError):
            validate()
        del group['code']
        vector[science['columns'].index('buy.matched_cost.0')]=2
        with self.assertRaises(ValueError):
            validate()
        vector[science['columns'].index('buy.matched_cost.0')]=0
        result = c.atlas('snapshot',science['groups'],science['latency_upper_ns'])
        self.assertEqual(len(result['book']['groups'][key]['values']),90)
        self.assertNotIn(b'600001',c.encode(result))
        self.assertIsNone(c.ratio(0,0))


class MemoryStore(dict):
    def create(self,key,body):
        if self.setdefault(key,body)!=body:
            raise ValueError('immutable')

    def head(self,key):
        if key in self:
            return dict(key=key,bytes=len(self[key]),etag='fixture')

    def list_level(self,prefix):
        return list(self),[],True


class Recovery(TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.part = storage.Partition(self.store,'v1',c.PROBES)
        self.day = c.PROBES[0]
        self.value = dict(date=self.day,identity='v1',statistic=19)
        self.body = c.encode(self.value)
        self.payload,self.receipt = self.part.keys(self.day)
        self.patch = mock.patch.object(storage,'unpack',lambda data:data)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_partial_and_corrupt(self):
        self.assertIsNone(self.part.read(self.day))
        self.store[self.payload]=self.body
        self.part.inspect()
        self.assertIsNone(self.part.read(self.day))
        self.part.commit(self.day,self.body,self.body)
        again = storage.Partition(self.store,'v1',c.PROBES)
        again.inspect()
        self.assertEqual(again.read(self.day),self.value)
        self.assertIsNone(again.read(c.PROBES[-1]))
        with self.assertRaises(ValueError):
            storage.Partition(self.store,'v2',c.PROBES).read(self.day)
        self.store[self.payload]=self.body[:-1]+b'0'
        with self.assertRaises(ValueError):
            again.read(self.day)

    def test_immutable_orphans(self):
        self.store[self.payload]=b'other data'
        with self.assertRaises(ValueError):
            self.part.commit(self.day,self.body,self.body)
        self.assertNotIn(self.receipt,self.store)
        self.store[c.PREFIX+'unknown']=b'unexpected'
        with self.assertRaises(ValueError):
            self.part.inspect()

    def test_short_coverage(self):
        with self.assertRaises(ValueError):
            self.part.seal(None,'revision')

    def test_resilient_s3_reconnects(self):
        import http.client
        class FlakyConn:
            def __init__(self):
                self.closed = 0
            def close(self):
                self.closed += 1
        class FlakyStore:
            def __init__(self):
                self.connection = FlakyConn()
                self.calls = 0
            def get(self, key):
                self.calls += 1
                if self.calls == 1:
                    raise http.client.RemoteDisconnected('idle keep-alive closed')
                return b'ok:' + key.encode()
        raw = FlakyStore()
        resilient = storage.ResilientS3(raw, idle_reset_s=0.0)
        self.assertEqual(resilient.get('ack.json'), b'ok:ack.json')
        self.assertEqual(raw.calls, 2)
        self.assertGreaterEqual(raw.connection.closed, 1)

    def test_bit_identity_proof_and_compatible_resume(self):
        import run_t0_stage0 as runner
        days = calendar()
        base_exec = dict(
            revision=c.COMPATIBLE_BASE_REVISION,
            binaries={'collect_sse_intraday_workload': '1'*64},
            protocol='t0-physics-v2-split',
            reference_sha256='2'*64,
            supplement_sha256='3'*64,
            threads=6,
            day_lanes=3,
            query_workers=3,
            sql_slots=9,
        )
        cand_rev = 'f'*40
        cand_exec = dict(
            base_exec,
            revision=cand_rev,
            binaries={'collect_sse_intraday_workload': '9'*64},
        )
        self.assertEqual(c.science_execution(base_exec), c.science_execution(cand_exec))
        sci_id = c.science_identity(cand_exec, days)
        self.assertEqual(sci_id, c.science_identity(base_exec, days))
        cand_id = c.sha(c.encode(dict(execution=cand_exec, calendar=days)))

        def day_entry(d):
            fam = dict(
                signed_binary_sha256='a'*64,
                recomputed_binary_sha256='a'*64,
                pilot_binary_sha256='a'*64,
                signed_input_sha256='b'*64,
                recomputed_input_sha256='b'*64,
                wall_s=1.5,
                rows=1000,
            )
            return dict(
                date=d,
                signed_zst_sha256='c'*64,
                recomputed_zst_sha256='c'*64,
                signed_zst_bytes=4096,
                recomputed_zst_bytes=4096,
                signed_body_sha256='d'*64,
                recomputed_body_sha256='d'*64,
                book_cost_monotone=True,
                bit_identical=True,
                snapshot=dict(fam),
                sse=dict(fam),
            )

        proof = dict(
            schema=c.BIT_IDENTITY_PROOF_SCHEMA,
            s3_prefix=c.PREFIX,
            s3_writes_performed=0,
            max_stock_rows_limit=c.MAX_STOCK_ROWS_LIMIT,
            base_revision=c.COMPATIBLE_BASE_REVISION,
            base_identity=c.COMPATIBLE_BASE_IDENTITY,
            base_execution=base_exec,
            candidate_revision=cand_rev,
            candidate_identity=cand_id,
            candidate_execution=cand_exec,
            science_identity=sci_id,
            all_days_bit_identical=True,
            days={d: day_entry(d) for d in c.PROBES},
        )
        compat = c.validate_bit_identity_proof(
            proof, base_execution=base_exec, candidate_execution=cand_exec,
            candidate_identity=cand_id, calendar=days,
        )
        self.assertEqual(compat, (c.COMPATIBLE_BASE_IDENTITY,))

        # Negative controls on proof
        for mutate in (
            lambda p: p.update(max_stock_rows_limit=8_000_000),
            lambda p: p.update(s3_writes_performed=1),
            lambda p: p['days'][c.PROBES[0]].update(recomputed_zst_sha256='e'*64),
            lambda p: p['days'][c.PROBES[1]]['sse'].update(recomputed_binary_sha256='e'*64),
            lambda p: p['days'][c.PROBES[2]].update(book_cost_monotone=False),
            lambda p: p['candidate_execution'].update(protocol='changed'),
            lambda p: p.update(leaked_note='600001'),
        ):
            bad = json.loads(c.encode(proof))
            mutate(bad)
            with self.assertRaises(ValueError):
                c.validate_bit_identity_proof(
                    bad, base_execution=base_exec, candidate_execution=cand_exec,
                    candidate_identity=cand_id, calendar=days,
                )

        # ReadOnlyS3 blocks mutations
        ro = runner.ReadOnlyS3(self.store)
        with self.assertRaises(RuntimeError):
            ro.create('k', b'v')
        with self.assertRaises(RuntimeError):
            ro.delete_objects(['k'])

        # Base partition signs 2 days under COMPATIBLE_BASE_IDENTITY; candidate resumes 3rd day
        store = MemoryStore()
        base_part = storage.Partition(store, c.COMPATIBLE_BASE_IDENTITY, c.PROBES)
        base_part.inspect()
        for d in c.PROBES[:2]:
            val = dict(date=d, identity=c.COMPATIBLE_BASE_IDENTITY, statistic=7)
            raw_b = c.encode(val)
            base_part.commit(d, raw_b, raw_b)

        # Without compatible_identities, candidate Partition rejects base objects fail-closed
        strict_part = storage.Partition(store, cand_id, c.PROBES)
        strict_part.inspect()
        with self.assertRaises(ValueError):
            strict_part.read(c.PROBES[0])

        # With validated compatible_identities, candidate Partition reads 2 base days without overwriting,
        # commits missing 3rd day under cand_id, and blocks seal without dual-commit provenance arguments.
        resumed = storage.Partition(store, cand_id, c.PROBES, compatible_identities=compat)
        resumed.inspect()
        self.assertEqual(resumed.read(c.PROBES[0])['identity'], c.COMPATIBLE_BASE_IDENTITY)
        self.assertEqual(resumed.read(c.PROBES[1])['identity'], c.COMPATIBLE_BASE_IDENTITY)
        self.assertIsNone(resumed.read(c.PROBES[2]))
        with self.assertRaises(ValueError):
            resumed.commit(c.PROBES[0], b'{}', b'{}')
        last_val = dict(date=c.PROBES[2], identity=cand_id, statistic=11)
        last_raw = c.encode(last_val)
        resumed.commit(c.PROBES[2], last_raw, last_raw)
        self.assertEqual(set(resumed.accepted), set(c.PROBES))
        with self.assertRaises(ValueError):
            resumed.seal(Path('.'), cand_rev)

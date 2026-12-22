"""Append-only daily objects. A receipt is only valid after a complete SHA readback."""
from __future__ import annotations

from datetime import datetime, timezone
import gzip
import http.client
import json
from pathlib import Path
import subprocess
import sys
import time

from t0_stage0_contracts import PREFIX, SIZE, day_check, encode, require, sha


class ResilientS3:
    """Proactively refresh idle HTTP keep-alive sockets and retry once on peer disconnect."""

    def __init__(self, store, idle_reset_s: float = 10.0):
        self._store = store
        self._idle_reset_s = idle_reset_s
        self._last_ok = time.monotonic()

    def _reset_conn(self):
        conn = getattr(self._store, 'connection', None)
        if conn is not None:
            conn.close()

    def _call(self, fn, *args, **kwargs):
        now_t = time.monotonic()
        if now_t - self._last_ok > self._idle_reset_s:
            self._reset_conn()
        try:
            out = fn(*args, **kwargs)
            self._last_ok = time.monotonic()
            return out
        except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError):
            self._reset_conn()
            out = fn(*args, **kwargs)
            self._last_ok = time.monotonic()
            return out

    def __getattr__(self, name):
        attr = getattr(self._store, name)
        if not callable(attr):
            return attr
        return lambda *args, **kwargs: self._call(attr, *args, **kwargs)


def pack(raw):
    return subprocess.run(['zstd','-3','-qc'],input=raw,capture_output=True,check=True,timeout=60).stdout


def unpack(blob):
    return subprocess.run(['zstd','-qdc'],input=blob,capture_output=True,check=True,timeout=60).stdout


def capacity(store):
    row = store.account()
    quota, used = row['details']['quota']['quota'],row['size']
    line = subprocess.run(['quota','-w'], capture_output=True,text=True,check=True).stdout.splitlines()
    disk = next(s.split() for s in line if s.lstrip().startswith('/dev/'))
    free = (int(disk[3])-int(disk[1]))*1024
    require(free >= (1536 << 20) and used + SIZE < quota*0.70, 'capacity')
    return dict(ext4_free=free, used=used, quota=quota)


class Partition:
    def __init__(self, store, identity, days):
        self.store = store
        self.identity = identity
        self.days = set(days)
        self.seen = {}
        self.accepted = {}
        self.started = None
        self.sealed = False

    def keys(self, day):
        require(day_check(day) in self.days, 'unexpected day')
        return PREFIX+day+'.zst', PREFIX+day+'.json'

    def inspect(self):
        keys, children, complete = self.store.list_level(PREFIX)
        allowed = {key for d in self.days for key in self.keys(d)}
        require(complete and not children and set(keys) <= allowed | {PREFIX+'_keys.jsonl.gz',PREFIX+'_ledger.json'},
                'unknown object or incomplete listing')
        self.sealed = any(key not in allowed for key in keys)
        for key in keys:
            row = self.store.head(key)
            require(row and row['bytes'] > 0, 'unreadable key')
            self.seen[key] = row
        require(self.size() < SIZE, 'existing payload too large')

    def size(self):
        return sum(r['bytes'] for r in self.seen.values())

    def read(self, day):
        data_key, ack_key = self.keys(day)
        raw = self.store.get(ack_key)
        if raw is None:
            require(not self.sealed and ack_key not in self.seen,'missing accepted day')
            return None
        ack = json.loads(raw)
        require(ack['date']==day and ack['identity']==self.identity, 'receipt identity differs')
        blob = self.store.get(data_key)
        require(blob and sha(blob)==ack['sha256'] and len(blob)==ack['bytes'], 'object SHA mismatch')
        body = unpack(blob)
        require(sha(body)==ack['body_sha256'],'payload SHA mismatch')
        result = json.loads(body)
        require(result['date']==day and result['identity']==self.identity,'payload identity differs')
        self.started = min(self.started or ack['created'], ack['created'])
        self.accepted[day] = ack
        return result

    def commit(self, day, raw, blob):
        data_key, ack_key = self.keys(day)
        require(not self.sealed and day not in self.accepted and ack_key not in self.seen, 'immutable day')
        require(len(blob) < 8 << 20 and self.size()+len(blob)+2_000_000 < SIZE, 'storage budget')
        # An interrupted PUT may have left the object. Reuse only identical content.
        now = datetime.now(timezone.utc).isoformat()
        self.store.create(data_key,blob)
        require(sha(self.store.get(data_key))==sha(blob), 'day readback failed')
        ack = dict(identity=self.identity,date=day,sha256=sha(blob),body_sha256=sha(raw),
                   bytes=len(blob),created=now)
        self.store.create(ack_key,encode(ack))
        for key in (data_key,ack_key):
            self.seen[key] = self.store.head(key)
        require(encode(self.read(day))==raw, 'day transaction differs')

    def seal(self, work, revision):
        require(self.accepted.keys()==self.days, 'cannot seal partial dates')
        receipts = work/'receipts.jsonl'
        keys = [k for d in sorted(self.days) for k in self.keys(d)]
        with receipts.open('xb') as stream:
            for key in keys:
                stream.write(encode(self.seen[key])+b'\n')
        if not self.store.head(PREFIX+'_ledger.json'):
            subprocess.run([sys.executable,'scripts/storage_lifecycle_cli.py','write-ledger',
                '--bucket','wenjie','--prefix',PREFIX,'--owner-task','t0fp-stage0-20261222',
                '--git-sha',revision,'--report-path','PLAN/2026-12-22-dual-market-t0-first-principles-roadmap.md',
                '--consumer','t0-fp-20261222','--created-at',self.started,'--receipts',receipts,
                '--publish','--control-dir',Path.home()/'.local/state/sirui/runs'],check=True)
        from storage_lifecycle_cli import validate_ledger, verify_membership
        body = self.store.get(PREFIX+'_ledger.json')
        ledger = validate_ledger(json.loads(body),'wenjie',PREFIX)
        compressed = self.store.get(PREFIX+'_keys.jsonl.gz')
        require(sha(compressed)==ledger['keys_sha256'] and len(compressed)==ledger['keys_bytes']
                and ledger['git_sha']==revision and ledger['objects']==len(keys), 'ledger binding')
        verify_membership(self.store,PREFIX,[*keys,PREFIX+'_keys.jsonl.gz',PREFIX+'_ledger.json'])
        actual = [json.loads(line) for line in gzip.decompress(compressed).splitlines()]
        require(actual==[self.seen[k] for k in sorted(keys)] and
                sum(row['bytes'] for row in actual)==ledger['bytes'], 'ledger payload differs')
        total = ledger['bytes']+len(body)+len(compressed)
        require(total < SIZE, 'sealed size exceeded')
        return dict(bytes=total,ledger_sha256=sha(body),objects=len(keys),keys_sha256=sha(compressed),
                    daily={day:ack['sha256'] for day,ack in sorted(self.accepted.items())})

"""Run under Linux with the dedicated, synthetic-only native executable."""
import csv
import sys
import time
import gzip
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import assumed as sim
else:
    import assumed as sim


@unittest.skipUnless(sys.platform == "linux" and
                     (Path(os.getenv("TMPDIR","."))/"assumed_fixture").is_file(),
                     "build the Linux synthetic executable under TMPDIR")
class SimulatedClock(unittest.TestCase):
    def setUp(self):
        self.day = "2025-09-30"
        folder = tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"])
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.path = self.tmp/(self.day+".json")
        self.binary = Path(os.environ["TMPDIR"])/"assumed_fixture"
        self.roster = dict(date=self.day, scope="all_preopen_a_shares", received_ns=34000*sim.SEC,
                           available_ns=34100*sim.SEC, source_sha256="a"*64,
                           codes=["000001","300001","600001","688001"])
        self.path.write_text(json.dumps(self.roster))
        self.root = self.tmp/sim.NAME/"synthetic"/self.day

    def invoke(self):
        return sim.run(self.day, self.path, sim.digest(self.path), self.binary, self.tmp, True)

    def rows(self, name):
        with gzip.open(self.root/(name+".csv.gz"), "rt") as stream:
            return list(csv.DictReader(stream))

    def test_two_tables(self):
        doc = self.invoke()
        self.assertEqual(doc, self.invoke())
        self.assertTrue(doc["identity"]["research_only"])
        self.assertFalse(doc["identity"]["trading_eligible"])
        signals, probes = self.rows("signals"), self.rows("probes")
        self.assertEqual((len(signals), len(probes)), (152,152))
        keys = lambda rows: [(r["code"], r["decision_ns"], r["side"]) for r in rows]
        self.assertEqual(keys(signals), keys(probes))
        self.assertEqual(len(set(keys(signals))),152)
        self.assertNotIn("shares", signals[0])
        self.assertNotIn("strength", probes[0])
        for row, leg in zip(signals, probes, strict=True):
            self.assertEqual(int(row["cutoff_ns"]), int(row["decision_ns"])-sim.SEC)
            if row["code"] == "300001":
                self.assertFalse(row["strength"])
                self.assertEqual(leg["reason"], "no_fresh_book")
            else:
                size = 200 if row["code"]=="688001" else 100
                buy = row["side"]=="buy"
                self.assertEqual(int(leg["shares"]), size if buy else 75)
                self.assertEqual(int(leg["fee_1e7"]), ((50000+(size-50)*1001)*9 if buy else 75*999*59))
                self.assertEqual(leg["pending"],leg["shares"])
                self.assertEqual(float(row["strength"])<0, buy)
        data = self.root/"probes.csv.gz"
        data.write_bytes(data.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError,"checkpoint"):
            self.invoke()

    def test_crash_before_release(self):
        original = sim.sign
        def interrupt(path, record):
            original(path, record)
            raise InterruptedError
        with patch.object(sim, "sign", interrupt), self.assertRaises(InterruptedError):
            self.invoke()
        self.assertFalse((self.root/"probes.csv.gz").exists())
        before = (self.root/"signals.csv.gz").stat()
        self.invoke()
        self.assertEqual(before.st_ino,(self.root/"signals.csv.gz").stat().st_ino)
        self.assertEqual(before.st_mtime_ns,(self.root/"signals.csv.gz").stat().st_mtime_ns)
        self.path.write_text(json.dumps(dict(self.roster, available_ns=34101*sim.SEC)))
        with self.assertRaisesRegex(ValueError,"checkpoint"):
            self.invoke()

    def test_firewall(self):
        with self.assertRaisesRegex(ValueError,"development"):
            sim.universe("2025-10-01",self.tmp/"absent","")
        with self.assertRaisesRegex(ValueError,"digest"):
            sim.universe(self.day,self.path,"0"*64)
        for change in (dict(available_ns=34201*sim.SEC),dict(codes=self.roster["codes"][:-1]),
                       dict(codes=self.roster["codes"]*2),dict(future_volume=1)):
            self.path.write_text(json.dumps(dict(self.roster,**change)))
            with self.assertRaises(ValueError):
                self.invoke()
        self.assertFalse(self.root.exists())


def capacity():
    import resource

    work = Path(os.environ["TMPDIR"])
    day = "2025-09-30"
    binary = work/"assumed_fixture"
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        parent = Path(tmp)
        path = parent/(day+".json")
        codes = ([f"00{i:04}" for i in range(3600)] + [f"30{i:04}" for i in range(1000)]
                 + [f"60{i:04}" for i in range(3000)] + [f"688{i:03}" for i in range(592)])
        path.write_text(json.dumps(dict(date=day, scope="all_preopen_a_shares", received_ns=34000*sim.SEC,
                                        available_ns=34100*sim.SEC, source_sha256="a"*64, codes=codes)))
        args = (day, path, sim.digest(path), binary, parent, True)
        doc = sim.run(*args)
        started = time.monotonic()
        sim.require(sim.run(*args) == doc, "resume")
        resume_s = time.monotonic()-started
        root = parent/sim.NAME/"synthetic"/day
        stats = {}
        for name in sim.FIELDS:
            marker = json.loads((root/(name+".json")).read_bytes())
            sim.require(marker["rows"] == 8192*38, "capacity rows")
            stats[name] = {k:marker[k] for k in ("bytes","rows","sha256","reasons")}
        receipt = dict(summary=doc, tables=stats, resume_s=resume_s,
                       rss_kib_python=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                       rss_kib_native=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
                       snapshot_binary=sim.digest(work/"assumed"), native_tests=sim.digest(work/"test_assumed"))
        print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    if sys.argv[1:] == ["--capacity"]:
        capacity()
    else:
        unittest.main(verbosity=2)

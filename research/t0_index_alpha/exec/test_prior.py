"""Synthetic end-to-end acceptance of the prior-session protocol."""
import csv
import gzip
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

if __package__:
    from . import prior_session_reference as prior
else:
    import prior_session_reference as prior

sim = prior.sim
CODES = ["000001","300001","600001","688001"]


def roster(folder, day, codes=CODES):
    path = folder/(day+".json")
    path.write_text(json.dumps(dict(date=day, prior_date=prior.PRIOR[day], source_sha256="a"*64,
                                    scope=prior.SCOPE, codes=codes)))
    return path


def root(folder, day):
    return folder/prior.SCOPE/prior.NAME/"synthetic"/day


@unittest.skipUnless(sys.platform == "linux" and
                     (Path(os.getenv("TMPDIR","."))/"assumed_fixture").is_file(),
                     "use Linux synthetic executable")
class Prior(unittest.TestCase):
    def setUp(self):
        self.work = Path(os.environ["TMPDIR"])
        tmp = tempfile.TemporaryDirectory(dir=self.work)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.day = "2024-09-30"
        self.path = roster(self.folder,self.day)

    def run_day(self, day):
        path = self.folder/(day+".json")
        return prior.run(day,path,sim.digest(path),self.work/"assumed_fixture",self.folder,True)

    def test_four_dates(self):
        for day in prior.PRIOR:
            path = roster(self.folder,day)
            with self.assertRaises(ValueError):
                sim.universe(day,path,sim.digest(path))
            doc = self.run_day(day)
            self.assertEqual(doc, self.run_day(day))
            output = root(self.folder,day)
            check = prior.stats(day,path,sim.digest(path),self.folder,
                                sim.digest(output/"summary.json"),True)
            self.assertEqual(check["quality"],doc["quality"])
            self.assertNotIn("codes",json.dumps(check))
            self.assertIs(doc["identity"]["preopen_verified"],False)
            groups = check["quality"]["by_board_side_group"]
            self.assertEqual(groups["30/buy/anchor"]["status_not_opened"],1)
            self.assertEqual(groups["30/buy/grid"]["entry_no_fresh_book"],18)
            self.assertEqual(groups["60/buy/anchor"]["status_closed"],1)
            self.assertEqual(groups["60/sell/anchor"]["status_closed"],1)
            self.assertEqual(groups["68/buy/anchor"]["pending_partial_shares"],125)
            self.assertEqual(groups["00/sell/anchor"]["pending_odd_lot_shares"],75)
            with gzip.open(output/"exit1120.csv.gz","rt") as f:
                rows=list(csv.DictReader(f))
            self.assertEqual(len(rows),8)
            self.assertTrue(all(r["experiment"]==prior.NAME and
                                int(r["exit_decision_ns"])==prior.EXIT for r in rows))
            self.assertEqual(int(rows[0]["entry_fee_1e7"]), (50*1000+50*1001)*9)
            self.assertEqual(int(rows[0]["exit_fee_1e7"]),75*999*59)
            self.assertEqual(rows[3]["status"],"not_opened")

    def test_pin_and_scope(self):
        with self.assertRaisesRegex(ValueError,"engineering day"):
            prior.universe("2025-10-01",self.folder/"absent","")
        with self.assertRaisesRegex(ValueError,"roster digest"):
            prior.universe(self.day,self.path,"0"*64)
        doc=json.loads(self.path.read_bytes())
        for change in (dict(prior_date="2024-09-29"),dict(scope="all_preopen_a_shares"),
                       dict(received_ns=1),dict(available_ns=2),dict(codes=CODES+CODES),
                       dict(source_sha256="bad"),dict(codes=CODES[1:])):
            self.path.write_text(json.dumps(dict(doc,**change)))
            with self.assertRaises(ValueError):
                self.run_day(self.day)
        self.assertFalse(root(self.folder,self.day).exists())

    def test_restart_and_fees(self):
        save=sim.sign
        def interrupt(path,record):
            doc=save(path,record)
            if path.name=="probes.json":
                raise InterruptedError
            return doc
        dest=root(self.folder,self.day)
        with patch.object(sim,"sign",interrupt), self.assertRaises(InterruptedError):
            self.run_day(self.day)
        self.assertFalse((dest/"exit1120.csv.gz").exists())
        stat=(dest/"probes.csv.gz").stat()
        self.run_day(self.day)
        self.assertEqual((dest/"probes.csv.gz").stat().st_mtime_ns,stat.st_mtime_ns)
        with gzip.open(dest/"probes.csv.gz","rt") as stream:
            entry=next(r for r in csv.reader(stream) if r[6]==str(prior.D))
        path=dest/"exit1120.csv.gz"
        with gzip.open(path,"rt") as stream:
            row=list(csv.reader(stream))[1]
        for k,x in ((8,"0"),(9,"buy"),(13,"100:1000:1|"),(22,"0"),(27,"0"),(28,"closed")):
            changed=row.copy()
            changed[k]=x
            with self.assertRaises(ValueError):
                prior.check_exit(changed,self.day,CODES[0],"buy",entry)
        path.write_bytes(path.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError,"checkpoint"):
            self.run_day(self.day)


def capacity():
    import resource
    work=Path(os.environ["TMPDIR"])
    day="2024-09-30"
    codes=([f"00{i:04}" for i in range(3600)] + [f"30{i:04}" for i in range(1000)]
           + [f"60{i:04}" for i in range(2000)] + [f"603{i:03}" for i in range(1000)]
           + [f"688{i:03}" for i in range(592)])
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        folder=Path(tmp)
        path=roster(folder,day,codes)
        args=day,path,sim.digest(path),work/"assumed_fixture",folder,True
        doc=prior.run(*args)
        start=time.monotonic()
        sim.require(prior.run(*args)==doc,"resume")
        resume_s=time.monotonic()-start
        out=root(folder,day)
        pin=sim.digest(out/"summary.json")
        start=time.monotonic()
        stats=prior.stats(day,path,sim.digest(path),folder,pin,True)
        stats_s=time.monotonic()-start
        sizes={}
        for name in ("signals","probes","exit1120"):
            marker=json.loads((out/(name+".json")).read_bytes())
            sizes[name]={k:marker[k] for k in ("bytes","rows","sha256")}
        print(json.dumps(dict(summary=doc, tables=sizes, resume_s=resume_s, stats_s=stats_s,
                              stats_digest=sim.fingerprint(stats), summary_pin=pin,
                              python_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                              child_rss_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
                              snapshot_binary=sim.digest(work/"assumed")),sort_keys=True))


if __name__ == "__main__":
    if sys.argv[1:]==["--capacity"]:
        capacity()
    else:
        unittest.main(verbosity=2)

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"因子/algobench/src"))
import retire_completed_matching_edges as tool
from algobench import formal_artifact_retirement as retention


class CompletedMatchingTests(unittest.TestCase):
    def row(self,day="2024-01-03"):
        return dict(target=dict(key=tool.PREFIX+"aa/"+"a"*64+".parquet",bytes=1,uid="1005",mode=str(0o100600)),
            sha256="b"*64,classification="obsolete",reason="accepted",proof=dict(date=day))

    def test_reference_dates_and_wrong_account_are_rejected(self):
        plan=dict(bucket="wenjie",allowed_prefixes=[tool.PREFIX])
        tool.validate_entry(self.row(),plan)
        for day in retention.MATCHING_REFERENCE_DATES:
            with self.assertRaises(ValueError):tool.validate_entry(self.row(day),plan)
        for change in ({"uid":"1007"},{"mode":str(0o120777)},
                       {"key":self.row()["target"]["key"].replace(".parquet",".json")}):
            row=self.row();row["target"].update(change)
            with self.assertRaises(ValueError):tool.validate_entry(row,plan)

    def test_expiration_is_bound_to_wenjie_mount_and_preserves_receipts(self):
        entry=self.row();key=entry["target"]["key"]
        row=dict(key=key,bytes=1,sha256="b"*64,date="2024-01-03",category="legacy_matching_edges")
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,SIRUI_ARTIFACT_RETIREMENT_REGISTRY=folder):
            retention.publish_record(tool.PREFIX,[row],plan_sha256="c"*64,revision="rev",reason="accepted")
            with self.assertRaises(retention.HistoricalArtifactRetiredError):retention.require_historical_artifact(tool.MOUNT+key)
            retention.require_historical_artifact(retention.MOUNT+key)
            retention.require_historical_artifact(tool.MOUNT+key.replace(".parquet",".json"))

    def test_certificate_cannot_retire_reference_day(self):
        key=self.row()["target"]["key"]
        for day in retention.MATCHING_REFERENCE_DATES:
            row=dict(key=key,bytes=1,sha256="b"*64,date=day,category="legacy_matching_edges")
            with self.assertRaises(ValueError):retention.publish_record(tool.PREFIX,[row],plan_sha256="c"*64,revision="rev",reason="accepted")

    def test_old_matching_loader_reports_retirement_before_missing_edge(self):
        from algobench import formal_f40_cache as cache
        identity=dict(stock="2024-01-03/000001")
        stem=hashlib.sha256(cache._canonical(identity)).hexdigest()
        key=tool.PREFIX+stem[:2]+"/"+stem+".parquet"
        row=dict(key=key,bytes=1,sha256="b"*64,date="2024-01-03",category="legacy_matching_edges")
        receipt=dict(key=stem,identity=identity,edges_sha256="b"*64)
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,SIRUI_ARTIFACT_RETIREMENT_REGISTRY=folder):
            retention.publish_record(tool.PREFIX,[row],plan_sha256="c"*64,revision="rev",reason="accepted")
            path=Path(tool.MOUNT+key).with_suffix(".json")
            original=type(path).read_text
            def selective_read(target,*args,**kwargs):
                return json.dumps(receipt) if target==path else original(target,*args,**kwargs)
            with patch.object(type(path),"read_text",selective_read):
                with self.assertRaises(retention.HistoricalArtifactRetiredError):cache._load(path,identity)


if __name__=="__main__":unittest.main()

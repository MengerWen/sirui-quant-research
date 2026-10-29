"""核对缺失证券与已覆盖证券在申万一级另一正式接口上的历史分类。"""
from datetime import datetime
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))
import pandas as pd
import pyarrow as pa
from algobench.anchors.rqdata_industry_dataset import SocketBudget, _load_paced_client, assert_industry_download_window
from algobench.durable_control import durable_json
from sirui_trading_window import is_trading_day

pa.set_cpu_count(1)
pa.set_io_thread_count(1)
window = lambda: assert_industry_download_window(datetime.now(ZoneInfo("Asia/Shanghai")), is_trading_day=is_trading_day)
window()
budget = SocketBudget(window=window)
client = _load_paced_client(budget)
base = Path("/home/wenjie/hdd-store/outputs/sirui/published/rqdata-industry/signal-industry-20261029-r01")
manifest = json.loads((base / "manifest.json").read_text())
sample = pd.read_parquet(base / manifest["files"][0]["path"])
selected = pd.concat([sample.loc[sample.industry.isna()].head(6), sample.loc[sample.industry.notna()].head(6)])
codes = (selected.code + ".XSHE").tolist()
result = dict(reference=selected.to_dict("records"), responses=[])
for date in (manifest["files"][0]["date"], datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()):
    window()
    before = dict(client.user.get_quota())
    frame = client.get_instrument_industry(codes, source="sws", level=1, date=date, market="cn")
    after = dict(client.user.get_quota())
    result["responses"].append(dict(date=date, before=before, after=after,
        rows=[] if frame is None else frame.reset_index().to_dict("records")))
result["network_control"] = budget.snapshot()
durable_json(Path("/home/wenjie/hdd-store/outputs/sirui/signal-horizon-decay/signal-followup-20261029-r01/industry-coverage-probe.json"), result)
print(json.dumps(result, ensure_ascii=True))

"""Freeze the design before running: risk rule count is not capacity repetition."""
import json
import sys
from pathlib import Path

work, out = map(Path, sys.argv[1:3])
assert not (out / "trial-design.json").exists()
caps = (20_000_000, 30_000_000, 50_000_000, 100_000_000)
rows = []


def add(name, caps, pool="pre", scope="joint", stock=.95, im=1, reverse=0, reverse_scope=0, consensus=0, liq=0):
    for ch, suffix in (("morning", "am"), ("close", "pm")):
        for cap in caps:
            rows.append([name+"_"+suffix, cap, ch, pool, scope, stock, im, 2, reverse, reverse_scope, consensus, liq, 0, 0])


add("joint_E0", caps, pool="legacy")
add("pre_control", caps[-1:])
add("pre_liq05", caps[-1:], liq=.05)
add("pre_liq10", caps[-1:], liq=.10)
# Engineering port tests only; the input sell scores are -E0, not a newly trained model.
for stock in (.95, .97, .98, 1.):
    add(f"joint_tw{round(stock*100)}", caps, stock=stock, reverse=2, reverse_scope=2)
for stock in (.97, .98):
    add(f"joint_tw{round(stock*100)}_noim", caps, stock=stock, im=0, reverse=2, reverse_scope=2)
    add(f"joint_tw{round(stock*100)}_szsell", caps, stock=stock, reverse=2, reverse_scope=1)
    add(f"sz_tw{round(stock*100)}", caps, scope="sz", stock=stock, reverse=2, reverse_scope=1)
# Exercise both additional widths, consensus, and 100/0 without IM.
add("joint_tw97_sell1", caps[-1:], stock=.97, reverse=1, reverse_scope=2)
add("joint_tw97_sell5_consensus", caps[-1:], stock=.97, reverse=5, reverse_scope=2, consensus=1)
add("joint_tw100_noim", caps[-1:], stock=1., im=0, reverse=2, reverse_scope=2)
design = dict(schema="D5a-v1", max_date="2025-09-30", risk_preregistered_count=8,
    risk_trial_count=4, risk_count_basis="four evaluated risk/pool arms including legacy baseline and pre-pool control; each fixed AM/PM channel is a paired replication, no data-dependent selection; separate engineering smoke configurations are not risk trials",
    risk_rules=[dict(name="joint_E0", role="legacy parity comparator"),
        dict(name="pre_control", role="no within-window eligibility in planner; inherited score availability is not PIT-certified"),
        dict(name="pre_liq05", liquidity_rank_exclude_lte=.05), dict(name="pre_liq10", liquidity_rank_exclude_lte=.10),
        dict(name="down03", side="buy", margin=.03, status="blocked_no_signed_pre_entry_bid"),
        dict(name="down05", side="buy", margin=.05, status="blocked_no_signed_pre_entry_bid"),
        dict(name="up03", side="sell", margin=.03, status="blocked_no_signed_pre_entry_ask"),
        dict(name="up05", side="sell", margin=.05, status="blocked_no_signed_pre_entry_ask")],
    risk_combination="not evaluated: no signed pre-entry price; no post-result rule search",
    engineering_sell="independent -E0 placeholder, no model claim", configs=rows,
    config_fields="name capital channel pool base_scope stock_fraction use_im buy_pct sell_pct sell_scope consensus liquidity_floor down_margin up_margin".split())
(out / "trial-design.json").write_text(json.dumps(design, indent=2)+"\n", encoding="utf-8")
(work / "d5.cfg").write_text("\n".join(" ".join(map(str, row)) for row in rows)+"\n", encoding="ascii")

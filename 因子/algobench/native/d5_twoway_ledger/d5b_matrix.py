"""Freeze the D5b pure-buy comparison grid; build signed B0 input manifest."""
import json
from pathlib import Path
import shutil
import sys


CAPITALS = (20_000_000, 30_000_000, 50_000_000, 100_000_000)
FIELDS = "name capital channel pool base_scope stock_fraction use_im buy_pct sell_pct sell_scope consensus liquidity_floor down_margin up_margin".split()


def freeze(work, receipts):
    designs = {"A": [], "B": []}
    configs = []
    for group, model, scope, pool, widths, noim in (
        ("A", "joint_E0", "joint", "legacy", (1, 2, 5), True),
        ("B", "sz_344_B0", "sz", "pre", (1, 2, 5), False),
        ("B", "joint_sz344B0_shSSEplus", "joint", "pre", (2,), False),
    ):
        for stock in (95, 97, 98):
            for im, width in [(1, w) for w in widths] + ([(0, 2)] if noim else []):
                name = f"{model}_{stock}_{100-stock}_{'IM' if im else 'noIM'}_top{width}"
                configs.append(dict(group=group, model=model, name=name, stock=stock, im=im, width=width, pool=pool, scope=scope))
                for channel, suffix in (("morning", "am"), ("close", "pm")):
                    arm = f"{name}_{suffix}"
                    if model == "joint_E0" and stock == 95 and im and width == 2:
                        arm = f"joint_E0_{suffix}"  # original W5 parity identifier
                    for cap in CAPITALS:
                        designs[group].append([arm, cap, channel, pool, scope, stock / 100, im, width, 0, 0, 0, 0, 0, 0])
    assert len(configs) == 24 and sum(map(len, designs.values())) == 192
    for group, rows in designs.items():
        root = work / group
        root.mkdir()
        (root / "trial-design.json").write_text(json.dumps(dict(config_fields=FIELDS, configs=rows, max_date="2025-09-30"), indent=2) + "\n", encoding="utf-8")
        (root / "config.txt").write_text("\n".join(" ".join(map(str, row)) for row in rows) + "\n", encoding="ascii")
    (work / "d5b-design.json").write_text(json.dumps(dict(trial_count=24, actual_accounts=192, configs=configs, fields=FIELDS, group_configs=designs), indent=2) + "\n", encoding="utf-8")
    signed = json.loads(receipts.read_bytes())
    files = [r for r in signed if r["model_arm"] == "b0"]
    expected = {"morning": "e3da241dbb19bbf4eea66fd11ed7f283d6cfe2bfa78247ca86865ac68fd9714e",
                "close": "194613e48d06ec03afdd09426e436d426e465a57c10159d2cc0f01997c8199ed"}
    assert {r["channel"]: r["sha256"] for r in files} == expected
    assert all(r["market"] == "XSHE" and r["side"] == "buy" and r["days"] == 308 and r["last_date"] == "2025-09-30" for r in files)
    (work / "b0-manifest.json").write_text(json.dumps(dict(files=files), indent=2) + "\n", encoding="utf-8")


def joint_scores(work, sz_scores, dest):
    """Keep the converted SZ scores and identical signed N3 SSE+ token rows."""
    with sz_scores.open("rb") as source, dest.open("xb") as out:
        shutil.copyfileobj(source, out)
        count = 0
        with (work / "buy.scores").open("rb") as baseline:
            for line in baseline:
                if line.split(b" ", 2)[1] == b"XSHG":
                    out.write(line)
                    count += 1
        assert count == 624_506, "SSE+ signed score coverage"


if __name__ == "__main__":
    if sys.argv[1] == "merge":
        joint_scores(*map(Path, sys.argv[2:5]))
    else:
        freeze(Path(sys.argv[1]), Path(sys.argv[2]))

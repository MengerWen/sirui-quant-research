"""冻结 D4b 账户矩阵。名额按当日深市成员中的有分数样本向上取整。"""
import json
from pathlib import Path
import sys

CAPITALS = (20_000_000, 30_000_000, 50_000_000, 100_000_000)
CHANNELS = {"am": "morning", "pm": "close"}


def grid():
    for capital in CAPITALS:
        for name, stock, im in (("base", 1, 0), ("idle", .98, 1)):
            yield [name, capital, "morning", "pre", "sz", stock, im, 2, 0, 0, 0, 0, 0, 0, "inactive"]
        for ch, window in CHANNELS.items():
            for pct in (2, 5):
                policies = ["equal", "normal", "normal_clear0934", "clear0934"]
                if pct == 5:
                    policies.append("priority2")
                for policy in policies:
                    yield [f"{policy}_{pct}_{ch}", capital, window, "pre", "sz", .98, 1, pct,
                           0, 0, 0, 0, 0, 0, policy]


if __name__ == "__main__":
    root = Path(sys.argv[1])
    root.mkdir()
    configs = list(grid())
    (root/"grid.cfg").write_text("".join(" ".join(map(str, row))+"\n" for row in configs))
    design = dict(configs=configs, max_date="2025-09-30", risk_trial_count=4,
                  risk_preregistered_count=4, model_fits=0)
    (root/"trial-design.json").write_text(json.dumps(design, indent=2)+"\n")

"""Independent four-date fixture and hostile mutations."""

import sys
from pathlib import Path

import launch
import pytest


def check(out):
    pin = launch.stage(out)
    launch.install(out, pin)
    from after import compare as c
    from research.t0_index_alpha.ledger.tests.test_close_mark import end

    from research.t0_index_alpha.exec import test_after

    cm = c.cm
    lib = c.pages.library(out / "archive", None)
    test_after.Frozen.lib = lib
    for method in ("test_range", "test_unknown", "test_partial_and_fees"):
        getattr(test_after.Frozen(method), method)()
    for d in c.ac.DAYS:
        rows = {}
        table = {}
        state = {
            "day": d,
            "holdings": {},
            "amounts": {},
            "keys": ["000001"],
            "pages": {"000001": cm.page_hash(d, "000001")},
        }
        for arm in c.ARMS:
            q = 200 if arm == "B" else 100
            code = "000001"
            order = lib.m.order((q + 100) * 10, [1000, 1100])
            first, last = c.ac.TIMES

            def book(time, delay):
                return {
                    "reason": "ok",
                    "e": time + delay,
                    "r": time + 4 * 10**9,
                    "ask": [[1000, 300]],
                    "bid": [[1100, 100]],
                }

            a, b = book(first, 3 * 10**9), book(last, 3 * 10**9)
            frames = {
                "original": [a, b],
                "exit_after": [a, {"reason": "no_frame"}],
                "both_after": [book(first, 3 * 10**9 + 1), book(last, 3 * 10**9 + 1)],
            }
            bundle = {
                mode: {
                    "principal": order["principal"],
                    "order": order,
                    "window": None,
                    "quotes": [{"reason": "ok"}] * 2,
                    "books": books,
                    "result": lib.m.replay(lib.rp, order, books),
                }
                for mode, books in frames.items()
            }
            table[arm] = c.ac.reduce_arm(
                lib, [bundle], lib.r.additional([bundle["original"]])
            )
            row = {
                "day": d,
                "code": code,
                "arm": arm,
                "order": order,
                "results": {m: v["result"] for m, v in bundle.items()},
                "clocks": frames,
            }
            from unittest.mock import patch

            s = c.sealed
            member = s.member(
                d,
                code,
                arm,
                {"tag": arm, "amounts": {arm: order["principal"]}},
                "2024-12-13",
                ("positive", "0.001"),
            )
            prior = {
                "intents": {arm: order},
                "quotes": [
                    {"e": time - 10, "r": time - 1, "price": price, "reason": "ok"}
                    for time, price in zip(c.ac.TIMES, (1000, 1100), strict=True)
                ],
            }
            for frame in frames["original"]:
                for side in ("ask", "bid"):
                    frame[side].extend([[0, 0]] * 9)
            phases = {}
            batch = s.build(
                [member],
                {code: prior},
                {
                    code: {
                        "books": frames["original"],
                        "arms": {arm: row["results"]["original"]},
                    }
                },
                phases.__setitem__,
            )
            with patch.object(
                s,
                "read_phase",
                side_effect=lambda root, manifest, d, k, p, phases=phases: phases[p],
            ):
                assert c.check_phase(out, d, arm, {code: row}) == batch
                phases["entry_report"][0]["simulated"] = False
                with pytest.raises(ValueError, match="frame"):
                    c.check_phase(out, d, arm, {code: row})
            rows[arm] = {code: row}
            state["holdings"][arm], state["amounts"][arm] = cm._arm(
                d, arm, [end(d, arm, code, q)]
            )
        marks, local = c.reduce_day(d, rows, table, state)
        assert local["original"]["coefficients"] == {
            "T-D": {},
            "T-B": {"000001": -100},
            "D-B": {"000001": -100},
        }
        assert marks["original"]["pairs"]["T-D"]["common_shares"] == 100
        assert marks["exit_after"]["unknown_keys"] == 1
        assert marks["both_after"]["arms"]["T"]["common_delta"]["cash"] == 0
        row["clocks"]["both_after"][1]["e"] = last + 3 * 10**9
        with pytest.raises(ValueError, match="arrival"):
            c.cash(row, "both_after")
        row["results"]["original"]["entry"]["fee_1e7"] += 1
        with pytest.raises(ValueError, match="fee"):
            c.cash(row, "original")
    path = out / "checkpoint.json"
    assert c.proof(path, pin, lambda: [1], True) == [1]
    assert c.proof(path, pin, None, False) == [1]
    with pytest.raises(ValueError):
        c.proof(path, "altered", None, False)
    path.write_bytes(path.read_bytes().replace(b"[1]", b"[2]"))
    with pytest.raises(ValueError):
        c.proof(path, pin, None, False)
    raise SystemExit(
        pytest.main(
            [
                str(
                    out / "deps/research/t0_index_alpha/ledger/tests/test_close_mark.py"
                ),
                "-p",
                "no:cacheprovider",
                "--import-mode=importlib",
                "-q",
                "--basetemp",
                str(out / "suite"),
            ]
        )
    )


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())

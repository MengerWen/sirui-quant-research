"""Allow-list for the control plane. No input row, symbol or exception is exported."""

from .launch import DAYS, MODES, require

ARMS = ("T", "D", "B")
PAIRS = ("T-D", "T-B", "D-B")


def numbers(record, fields):
    keys = fields.split()
    require(
        all(record[k] is None or type(record[k]) in (float, int) for k in keys),
        "numeric projection",
    )
    return {k: record[k] for k in keys}


def counters(record, fields):
    return numbers(record, " ".join(k for k in fields.split() if k in record))


def clock(legs):
    return {
        side: counters(
            legs[side],
            "event_equal event_before event_after missing reverse early late right_edge arrival inside empty_page_leg no_after_batch first_after_batches ambiguous_after_batches original_ok original_ok_equal original_ok_before original_ok_after strict_ok strict_ok_after joint_book original_no_frame strict_no_frame original_ambiguous strict_ambiguous",
        )
        for side in ("entry", "exit")
    }


def fills(item):
    totals = item["totals"]
    output = numbers(
        totals,
        "keys submitted_shares entry_filled exit_filled matched_yuan entry_fee_1e7 exit_fee_1e7 pending_shares pending_cost_yuan known_pending_shares fully_resolved_keys entry_limit_loss entry_depth_loss exit_limit_loss exit_depth_loss",
    )
    output.update(
        counters(
            totals,
            "unknown_entry_keys unknown_entry_shares unknown_exit_shares odd_shares unpriced below_lot unopened entry_gross_fen exit_gross_fen",
        )
    )
    output["filled_by_event"] = {
        k: counters(item["filled_by_event"][k], "after equal before")
        for k in ("entry", "exit")
    }
    if "common_vs_original" in item:
        common = item["common_vs_original"]
        output["matched_effects"] = numbers(
            common,
            "common_price_yuan quantity_yuan paired_delta_yuan pending_cost_delta_yuan cash_delta_yuan",
        ) | counters(
            common["counts"],
            "supported excluded_unknown common_sold original_only alternate_only",
        )
    return output


def aggregate(data):
    report = data["report"]
    days = {}
    for d in DAYS:
        day = days[d] = {"clocks": clock(report["clocks"][d])}
        for m in MODES:
            row = data["days"][d][m]
            day[m] = numbers(
                row,
                "arm_rows unique difference_keys new_full new_difference unknown_keys",
            )
            day[m]["pairs"] = {
                k: numbers(
                    row["pairs"][k],
                    "common_shares difference_keys signed_shares absolute_shares cash_difference_1e7 break_even_difference_1e7 unresolved_keys missing_price_and_unknown",
                )
                for k in PAIRS
            }
            for arm in ARMS:
                a = row["arms"][arm]
                values = fills(report["daily"][d][arm][m])
                values.update(
                    numbers(a, "cash_delta_1e7 break_even_terminal_1e7 unresolved")
                )
                if a["common_delta"]:
                    values["common_delta"] = numbers(
                        a["common_delta"],
                        "supported entry_fee exit_fee entry_gross exit_gross cash",
                    )
                day[m][arm] = values
    return {
        "days": days,
        "all": {m: {a: fills(report["arms"][a][m]) for a in ARMS} for m in MODES},
        "counts": numbers(report, "keys requests queries"),
        "account_net": None,
        "formal_days": 0,
    }

"""Compile the signed relay reader with an exact day and a single signed interval."""

import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from .relay_probe import COLUMNS, S
from .seal import require

HERE = Path(__file__).resolve().parent
PINS = {
    "2024-08-07": "1619f84a2c609a090a2485e0507736a6d1fd0be4a45fa2a5b515c67af720c86e",
    "2025-01-03": "1deb76acc6d339e491255a42c860f999c5814e176e203e13712665622ace1fae",
    "2025-06-04": "601f55f4c6753ac8e290bc16710b0261e22b45f620528f25c7a9215b74dedeeb",
    "2025-09-04": "eb6ede676afe8eb07c19486b35ff9b10d680049f52c50ed6f5bf755edc167e69",
}
DAYS = tuple(PINS)
OUT = Path("/tmp/wenjie-t0ia-exec-w25")
BIN = OUT / "pilot_page"
FACTOR = "24a13d49701e148d0a68de60f0a44596a7312090"
PLAN = "1fd083fa28d0e4805ad0f82d00aba3938d9814a9596683868495211e44ca8f82"
PROTOCOL = "a832d759e78830b369fe8952806f9a83ba6b58ad735a53dbf528bc2f680e5e36"
SIGNATURE = "577116a60fcc862b1b17b331dd56854f7f816c3866a968626ab1c5de6ee8ac4e"


def sha(b):
    return sha256(b).hexdigest()


def build(target):
    src = (HERE / "relay_page.cpp").read_bytes().replace(b"\r\n", b"\n")
    require(
        not target.exists()
        and sha(src) == "62d3bf4892257131594aa462e65ef4e5b0e511239ea76edcd0e35cc8ae39f5a4",
        "reader",
    )
    text = src.decode()
    for before, after in [
        ('const std::string day = "2024-09-27";', "std::string day;"),
        ("argc == 4", "argc == 6"),
        (
            'require(d >= 46800*sec && d < 53814*sec && d%sec == 0, "session");',
            r"""
        day=argv[4];
        I stop=integer(argv[5]);
        require(day=="2024-08-07" || day=="2025-01-03" || day=="2025-06-04" || day=="2025-09-04","date");
        require(d%sec==0 && end_of_session(d)>stop && stop-d==(mode=="offline"?6:12)*sec,"bounds");
        """,
        ),
        ("clock_text(d/sec+6)", "clock_text(stop/sec)"),
        (
            'if (mode=="plan")',
            """if(mode=="preflight") {
            doris::ResearchGateway checked("lv2_snapshot_workspace/src/trading_holidays.json",1);
            std::cout<<rendered; return 0;
        }
        if (mode=="plan")""",
        ),
    ]:
        require(text.count(before) == 1, "adapter")
        text = text.replace(before, after)
    n = Path("lv2_snapshot_workspace/native")
    subprocess.run(
        [
            "g++",
            "-std=c++20",
            "-O1",
            "-pthread",
            "-I",
            str(n),
            "-I",
            str(HERE),
            *(
                str(n / (f + ".cpp"))
                for f in ("doris_research_page", "doris_select", "code_page_groups")
            ),
            "-x",
            "c++",
            "-",
            "-Wl,--wrap=bounded_page_read",
            "-o",
            str(target),
        ],
        input=text.encode(),
        check=True,
    )


def invoke(binary, page, mode, raw=b"", decision=None):
    day, c = page["date"], page["code"]
    lo, hi = page["start_inclusive_ns"], page["end_exclusive_ns"]
    require(
        day in PINS
        and hi - lo == 12 * S
        and lo % S == 0
        and (34200 * S <= lo < hi < 41400 * S or 46800 * S <= lo < hi < 53820 * S)
        and len(c) == 6
        and c.isascii()
        and c.isdigit()
        and c[:2] in {"XSHE": ("00", "30"), "XSHG": ("60", "68")}[page["market"]],
        "interval",
    )
    if mode == "offline":
        require(lo <= decision and decision + 6 * S <= hi, "subset")
        lo, hi = decision, decision + 6 * S
    p = subprocess.run(
        [binary, c, str(lo), mode, day, str(hi)],
        input=raw,
        capture_output=True,
        check=True,
        timeout=132,
    )
    if mode in ("plan", "preflight"):
        projection, table, bounds = p.stdout.decode("ascii").splitlines()
        require(
            projection.split(maxsplit=1)[1].split(", ") == COLUMNS
            and table.split()[-1] == "snapshot"
            and bounds.count(day) == 3
            and bounds.count("'" + c + "'") == 2
            and bounds.count("source_event_time") == 2
            and bounds.count(">=") == 2
            and bounds.count("<=") == 1
            and bounds.count(" < ") == 1,
            "projection",
        )
        for t in (lo // S, hi // S):
            require(f"{day} {t // 3600:02}:{t // 60 % 60:02}:{t % 60:02}" in bounds, "window")
    return p.stdout


def decode(binary, page, decision, packet):
    b = json.loads(invoke(binary, page, "offline", packet, decision))
    require(b["rows"] == packet.count(b"\n"), "batch")
    if b["reason"] == "ok":
        for side in ("bid", "ask"):
            levels = b[side]
            require(len(levels) == 10, "levels")
            if any(i and p and not levels[i - 1][0] for i, (p, n) in enumerate(levels)):
                b["reason"] = "gap"
    return b


if __name__ == "__main__":
    build(Path(sys.argv[1]))

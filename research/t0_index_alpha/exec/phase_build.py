"""Compile only the pinned in-memory projection, with the decision supplied per batch."""

import subprocess
import sys
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAIN = r"""
int main() try {
    std::string line;
    while (std::getline(std::cin,line)) {
        auto item = doris::Json::parse(line);
        day = item.at(0).get<std::string>();
        auto d = item.at(1).get<execution::I>();
        auto body = item.at(2).get<std::string>();
        if ((day!="2024-12-16" && day!="2024-12-17" && day!="2024-12-20" && day!="2024-12-25")
            || d%execution::sec || d<40798*execution::sec || d>40800*execution::sec) return 2;
        std::cout << project(body,d,false).dump() << '\n';
    }
} catch (...) { return 1; }
"""


def build(target):
    src = (HERE / "relay_page.cpp").read_bytes().replace(b"\r\n", b"\n")
    if (
        target.exists()
        or sha256(src).hexdigest() != "62d3bf4892257131594aa462e65ef4e5b0e511239ea76edcd0e35cc8ae39f5a4"
    ):
        raise ValueError("projection")
    text = src.decode()
    unit = (
        text[: text.index("struct PageRead;")]
        + text[text.index("namespace {") : text.index("int main(")]
    )
    unit = unit.replace('const std::string day = "2024-09-27";', "std::string day;") + MAIN
    subprocess.run(
        [
            "g++",
            "-std=c++20",
            "-O1",
            "-pthread",
            "-I",
            str(HERE),
            "-I",
            str(HERE.parents[2] / "lv2_snapshot_workspace/native"),
            "-x",
            "c++",
            "-",
            "-o",
            target,
        ],
        input=unit.encode(),
        check=True,
    )


if __name__ == "__main__":
    build(Path(sys.argv[1]))

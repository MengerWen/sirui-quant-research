"""上午账户诊断的单日双流。仅提供研究模拟输入。"""
import argparse
from collections import Counter
import gzip
import hashlib
import io
import json
import math
import re
from pathlib import Path
import subprocess

if __package__:
    from . import prior_session_reference as prior
else:
    import prior_session_reference as prior

sim = prior.sim
require, digest = prior.require, prior.digest
NAME = "agreement_flow_account_am_v1"
DECISIONS = (prior.D, prior.EXIT)
SEC = sim.SEC
OPEN = 34200 * SEC
END = prior.EXIT + 6 * SEC
MAX_QTY = (2**63 - 1) // 1_000_000
HERE = Path(__file__).resolve().parent
SOURCES = ("account_feed.cpp", "account_feed.py", "build_feed.sh", "snapshot_source.hpp",
           "assumed.hpp", "prior.hpp", "evidence.hpp", "replay.hpp", "digest.hpp",
           "assumed.py", "prior_session_reference.py", "seal.py")
COMMON = {"date", "exchange", "code", "decision_ns", "reason"}


def _folder(root, day):
    require(day in prior.PRIOR, "engineering day")
    folder = Path(root) / day
    require(not folder.is_symlink(), "day link")
    return folder


def _bytes(path, limit):
    require(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= limit, "file")
    return path.read_bytes()


def _signed(path, pin):
    require(_sha(pin), "signature format")
    data = _bytes(path, 65536)
    require(hashlib.sha256(data).hexdigest() == pin, "external digest")
    doc = json.loads(data, object_pairs_hook=prior.unique)
    require(type(doc) is dict and doc.pop("seal", None) == sim.fingerprint(doc), "seal")
    return doc


def _validate_book(book, d, post):
    require(type(book) is dict and set(book) == {
        "event_ns", "received_ns", "official", "asks", "bids", "ask_total", "bid_total"
    } and book["official"] is True, "basis")
    e, r = book["event_ns"], book["received_ns"]
    require(type(e) is type(r) is int and OPEN <= e < r and
            (d < e and d + 3*SEC <= r <= d + 6*SEC if post else r <= d-SEC), "clock")
    for side in ("ask", "bid"):
        levels, left = book[side+"s"], book[side+"_total"]
        require(type(levels) is list and len(levels) == 10 and type(left) is int
                and 0 <= left <= MAX_QTY, "total")
        last = None
        for pair in levels:
            require(type(pair) is list and len(pair) == 2 and all(type(v) is int for v in pair), "pair")
            price, qty = pair
            if price == qty == 0:
                continue
            require(0 < price <= 10_000_000 and 0 < qty <= left and
                    (last is None or (price > last if side == "ask" else price < last)), "ladder")
            last = price
            left -= qty
    ask, bid = book["asks"][0][0], book["bids"][0][0]
    require(not ask or not bid or ask > bid, "crossed")


def _rows(stream, day, codes, kind):
    post = kind == "post"
    fields = COMMON | ({"books"} if post else {"book", "strength", "window_sha256"})
    for d in DECISIONS:
        for code in codes:
            line = stream.readline(2049)
            require(len(line) <= 2048 and line.endswith(b"\n"), "native row")
            row = json.loads(line, object_pairs_hook=prior.unique)
            require(set(row) == fields and row["date"] == day and row["code"] == code
                    and type(row["decision_ns"]) is int and row["decision_ns"] == d
                    and row["exchange"] == ("XSHG" if code.startswith("6") else "XSHE"), "feed key")
            reason = row["reason"]
            require(type(reason) is str and reason, "reason")
            if post:
                books = row["books"]
                require(type(books) is list and len(books) == int(reason == "ok"), "candidate")
                if books:
                    _validate_book(books[0], d, True)
            else:
                book = row["book"]
                if book is not None:
                    _validate_book(book, d, False)
                strength, sha = row["strength"], row["window_sha256"]
                if d == prior.D and reason in ("ok", "neutral"):
                    require(book is not None and type(strength) is float and math.isfinite(strength)
                            and abs(strength) <= 1 and (strength == 0) == (reason == "neutral")
                            and type(sha) is str and sim.HEX.fullmatch(sha), "signal")
                else:
                    require(strength is None and sha is None, "unavailable signal")
                    if d == prior.EXIT:
                        require((book is not None) == (reason == "ok"), "exit reference")
            yield row, line


def _read(root, day, pin, kind, identity=None):
    folder = _folder(root, day)
    doc = _signed(folder/(kind+".json"), pin)
    if identity is not None:
        _table_metadata(doc, kind, identity)
    i = doc["identity"]
    require(doc["kind"] == kind and i["day"] == day and i["experiment"] == NAME
            and i["prior_date"] == prior.PRIOR[day] and i["research_only"] is True
            and i["trading_eligible"] is False and i["preopen_verified"] is False
            and i["roster_scope"] == prior.SCOPE and i["cutoff_lag_ns"] == SEC, "identity")
    codes, _ = prior.universe(day, folder/(day+".json"), i["roster_sha256"])
    require(len(codes) == i["stocks"] and doc["rows"] == 2*len(codes), "coverage")
    # 首次 yield 前锁定整份压缩字节，避免两次打开之间被替换。
    data = _bytes(folder/(kind+".jsonl.gz"), 40*1024**2)
    require(len(data) == doc["bytes"] and hashlib.sha256(data).hexdigest() == doc["sha256"], "payload")
    h = hashlib.sha256()
    counts = Counter()
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
        for row, line in _rows(f, day, codes, kind):
            h.update(line)
            counts[row["reason"]] += 1
            yield row
        require(not f.read(1) and h.hexdigest() == doc["stream_sha256"]
                and dict(counts) == doc["reasons"], "stream")


def read_pre(root, day, expected_sha256):
    """只读取已经由外部锁定的事前表。按决策时刻、证券代码升序。"""
    return _published(root, day, expected_sha256, "pre")


def read_post(root, day, expected_sha256):
    """调用方冻结该时点申请后，才消费对应的事后块。"""
    return _published(root, day, expected_sha256, "post")


def _published(root, day, pin, kind):
    summary = _folder(root, day)/"summary.json"
    require(summary.is_file() and not summary.is_symlink(), "incomplete day")
    record = _signed(summary, digest(summary))
    require(record.get(kind) == pin and type(record.get("identity")) is dict, "unpublished table")
    yield from _read(root, day, pin, kind, record["identity"])


def _table(proc, folder, identity, codes, kind):
    final = folder/(kind+".jsonl.gz")
    stage = folder/(kind+".part")
    marker = folder/(kind+".json")
    h = hashlib.sha256()
    counts = Counter()
    with stage.open("wb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb",
                                               compresslevel=1, mtime=0) as out:
        for row, line in _rows(proc.stdout, identity["day"], codes, kind):
            out.write(line)
            h.update(line)
            counts[row["reason"]] += 1
    sha = h.hexdigest()
    require(proc.stdout.readline(80) == f"END {sha}\n".encode(), "native digest")
    if final.exists():
        require(digest(stage) == digest(final), "interrupted payload drift")
        stage.unlink()
    else:
        require(not marker.exists(), "missing signed table")
        stage.replace(final)
    sim.sign(marker, dict(identity=identity, kind=kind, rows=2*len(codes), reasons=dict(counts),
                          bytes=final.stat().st_size, sha256=digest(final), stream_sha256=sha))
    pin = digest(marker)
    for _ in _read(folder.parent, identity["day"], pin, kind):
        pass
    proc.stdin.write((sha+"\n").encode())
    proc.stdin.flush()
    return pin


def _audit(report, day, codes, mode):
    require(report["day"] == day and report["mode"] == mode and report["start_ns"] == OPEN
            and report["end_exclusive_ns"] == END and 0 <= report["max_rows"] <= 1_000_000
            and 0 <= report["max_bytes"] <= 64*1024**2 and 0 <= report["max_stock_rows"] <= 32000,
            "source limits")
    if mode == "snapshot":
        require(report["source"] == "l2.snapshot" and report["queries"] > 0
                and sim.HEX.fullmatch(report["source_sha256"]), "source")
    else:
        require(report["source"] == "synthetic" and report["queries"] == 0
                and report["prefix_comparisons"] == len(codes)*4, "fixture")
    counts = Counter(c[:2] for c in codes)
    clocks = report["clock_by_board"]
    require(set(counts) == set(clocks) and report["rows"] == sum(x["rows"] for x in clocks.values()),
            "clock coverage")
    for board, c in clocks.items():
        require(c["stocks"] == counts[board] and 0 <= c["empty"] <= c["stocks"] and
                c["rows"] == sum(c[k] for k in ("missing_r", "zero_r", "outside", "nonpositive", "causal"))
                and 0 <= c["two_sided"] <= c["books"] <= c["causal"], "raw clock counts")


def reader_revision():
    """账户断点应独立绑定正在使用的读者，生成端源码由外部版本清单锁定。"""
    files = ("account_feed.py", "prior_session_reference.py", "assumed.py", "seal.py")
    return sim.fingerprint({name: digest(HERE/name) for name in files})


def _sha(value):
    return type(value) is str and sim.HEX.fullmatch(value) is not None


def _identity(day, stocks, *, mode, roster, git, binary, sources):
    return dict(experiment=NAME, day=day, prior_date=prior.PRIOR[day], mode=mode,
                research_only=True, trading_eligible=False, preopen_verified=False,
                factor_completion_proven=False, coverage_proven=False, suspension_verified=False,
                roster_assumption="previous_session_known", roster_scope=prior.SCOPE,
                cutoff_lag_ns=SEC, stocks=stocks, roster_sha256=roster,
                binary=binary, sources=sources, git=git)


def _expected(day, expected, stocks):
    fields = {"summary", "pre", "post", "roster", "git", "binary", "sources", "mode"}
    require(type(expected) is dict and set(expected) == fields, "external fields")
    require(all(_sha(expected[k]) for k in ("summary", "pre", "post", "roster", "binary"))
            and expected["pre"] != expected["post"], "external digests")
    mode, git, sources = expected["mode"], expected["git"], expected["sources"]
    require((mode == "snapshot" and type(git) is str and re.fullmatch("[0-9a-f]{40}", git))
            or (mode == "synthetic" and git is None), "producer mode and revision")
    require(type(sources) is dict and set(sources) == set(SOURCES)
            and all(_sha(v) for v in sources.values()), "producer sources")
    return _identity(day, stocks, mode=mode, roster=expected["roster"], git=git,
                     binary=expected["binary"], sources=sources)


def _table_metadata(doc, kind, identity):
    require(set(doc) == {"identity", "kind", "rows", "bytes", "reasons", "sha256", "stream_sha256"}
            and doc["kind"] == kind and sim.fingerprint(doc["identity"]) == sim.fingerprint(identity),
            "table identity")
    rows = 2 * identity["stocks"]
    counts = doc["reasons"]
    require(type(doc["rows"]) is int and doc["rows"] == rows and
            type(doc["bytes"]) is int and 0 < doc["bytes"] <= 40*1024**2
            and all(_sha(doc[k]) for k in ("sha256", "stream_sha256"))
            and type(counts) is dict and all(k and type(v) is int and v > 0 for k,v in counts.items())
            and sum(counts.values()) == rows, "table metadata")


def _audit_metadata(report, day, codes, mode):
    numeric = {"start_ns", "end_exclusive_ns", "rows", "max_stock_rows", "queries",
               "max_bytes", "max_rows"}
    special = "source_sha256" if mode == "snapshot" else "prefix_comparisons"
    require(type(report) is dict and
            set(report) == numeric | {"day", "mode", "clock_by_board", "source", special}
            and all(type(report[k]) is int and report[k] >= 0 for k in numeric)
            and type(report["clock_by_board"]) is dict, "audit fields")
    require(_sha(report[special]) if mode == "snapshot" else type(report[special]) is int,
            "audit source")
    fields = {"stocks", "empty", "rows", "missing_r", "zero_r", "outside", "nonpositive",
              "causal", "bundled", "conflicts", "books", "two_sided", "no_depth"}
    for c in report["clock_by_board"].values():
        require(type(c) is dict and set(c) == fields and
                all(type(v) is int and v >= 0 for v in c.values()), "clock fields")
    _audit(report, day, codes, mode)


def verify_pair(root, day, expected):
    """核对外部签收，只返回版本凭证。行情压缩字节由各自的迭代器在消费时验证。"""
    folder = _folder(root, day)
    require(type(expected) is dict and _sha(expected.get("roster")), "roster pin")
    codes, _ = prior.universe(day, folder/(day+".json"), expected["roster"])
    identity = _expected(day, expected, len(codes))
    summary = _signed(folder/"summary.json", expected["summary"])
    require(set(summary) == {"identity","pre","post","request_sha256","audit_sha256","audit"}
            and sim.fingerprint(summary["identity"]) == sim.fingerprint(identity)
            and all(summary[k] == expected[k] for k in ("pre","post")), "summary binding")
    # JSON 指纹区分 false 与 0，避免 Python 字典相等比较混淆类型。
    request = _signed(folder/"request.json", summary["request_sha256"])
    audit = _signed(folder/"audit.json", summary["audit_sha256"])
    require(sim.fingerprint(request) == sim.fingerprint(dict(identity=identity, mode=identity["mode"])),
            "request binding")
    require(sim.fingerprint(audit) == sim.fingerprint(dict(identity=identity, audit=summary["audit"])),
            "audit binding")
    _audit_metadata(summary["audit"], day, codes, identity["mode"])
    for kind in ("pre", "post"):
        doc = _signed(folder/(kind+".json"), expected[kind])
        _table_metadata(doc, kind, identity)
        data = folder/(kind+".jsonl.gz")
        require(not data.is_symlink() and data.is_file() and data.stat().st_size == doc["bytes"],
                "payload size")
    return dict(day=day, summary=expected["summary"], mode=identity["mode"],
                producer_git=identity["git"], reader_sha256=reader_revision())


def export_day(root, day, roster, roster_sha256, binary, mode="snapshot"):
    """Linux 单写者。完整日片重入只读，不重复发起查询。"""
    import fcntl
    folder = _folder(root, day)
    roster, binary = Path(roster), Path(binary).resolve()
    codes, request = prior.universe(day, roster, roster_sha256)
    require(mode in ("snapshot", "synthetic", "post", "pre", "poison"), "mode")
    snapshot = mode == "snapshot"
    revision = subprocess.check_output(["git","rev-parse","HEAD"], cwd=HERE,
                                       text=True).strip() if snapshot else None
    identity = _identity(day, len(codes), mode="snapshot" if snapshot else "synthetic",
                         roster=roster_sha256, binary=digest(binary), git=revision,
                         sources={n:digest(HERE/n) for n in SOURCES})
    folder.mkdir(parents=True, exist_ok=True)
    require(not any(p.is_symlink() for p in folder.iterdir()), "unsafe link")
    summary = folder/"summary.json"
    with (folder/"writer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        saved = folder/(day+".json")
        if not saved.exists():
            require(not summary.exists(), "missing roster")
            stage = folder/"roster.part"
            stage.write_bytes(_bytes(roster, 256*1024))
            require(digest(stage) == roster_sha256, "input changed")
            stage.replace(saved)
        require(digest(saved) == roster_sha256, "roster changed")
        request_file = folder/"request.json"
        audit_file = folder/"audit.json"
        if summary.exists():
            doc = _signed(summary, digest(summary))
            require(doc["identity"] == identity, "checkpoint version")
            require(_signed(request_file, doc["request_sha256"]) == dict(identity=identity, mode=mode)
                    and _signed(audit_file, doc["audit_sha256"]) == dict(identity=identity, audit=doc["audit"]),
                    "audit binding")
            for k in ("pre", "post"):
                require(_signed(folder/(k+".json"), doc[k])["identity"] == identity, "mixed checkpoint")
                for _ in _read(root, day, doc[k], k):
                    pass
            _audit(doc["audit"], day, codes, mode)
        else:
            sim.sign(request_file, dict(identity=identity, mode=mode))
            with subprocess.Popen([str(binary), day, mode], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE) as proc:
                try:
                    proc.stdin.write(request)
                    proc.stdin.flush()
                    pins = {k:_table(proc, folder, identity, codes, k) for k in ("pre", "post")}
                    proc.stdin.close()
                    audit = json.loads(proc.stdout.readline(8193), object_pairs_hook=prior.unique)
                    require(not proc.stdout.read(1) and proc.wait() == 0, "native failure")
                except BaseException:
                    if proc.poll() is None:
                        proc.kill()
                    raise
            _audit(audit, day, codes, mode)
            sim.sign(audit_file, dict(identity=identity, audit=audit))
            sim.sign(summary, dict(identity=identity, audit=audit, audit_sha256=digest(audit_file),
                                   request_sha256=digest(request_file), **pins))
            doc = _signed(summary, digest(summary))
    return dict(day=day, mode=mode, research_only=True, trading_eligible=False,
                pre_sha256=doc["pre"], post_sha256=doc["post"], audit_sha256=doc["audit_sha256"],
                summary_sha256=digest(summary))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--day", required=True, choices=prior.PRIOR)
    parser.add_argument("--roster", type=Path, required=True)
    parser.add_argument("--roster-sha256", required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--synthetic", action="store_true")
    args = parser.parse_args()
    print(json.dumps(export_day(args.root, args.day, args.roster, args.roster_sha256, args.binary,
                                "synthetic" if args.synthetic else "snapshot"), sort_keys=True))

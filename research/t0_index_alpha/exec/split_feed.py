"""对已验签的上午双表增设独立的窗口和参考盘口资格。"""
import gzip
import hashlib
import io
import json
from pathlib import Path

if __package__:
    from . import account_feed as feed
else:
    import account_feed as feed

require, digest = feed.require, feed.digest
fingerprint = feed.sim.fingerprint
SCHEMA = "am-reference-v2"
# 仅这些原生生成路径可由非空投影反推最后合格时钟批次唯一。
SNAPSHOT = ("98100f04a04cf82f8f4f01ae9d3cea4c501a68d9",
            "12c9a5f5db0134f100af928e1f5755bcf719d09677e9b4be62541921a961392f",
            "288d2a2246593742a173a6210ceb30e55d81c29c13118cd73085f54fefe3f48b")
FIXTURE_SOURCES = "446e4c55f230a7ccec4ce69d8202b592dfe0202fef92a2e834349ad9368c5d73"


def _project(row, max_age_ns):
    """仅供已绑定生成来源的完整原键流调用。"""
    result = row.copy()
    d, book = row["decision_ns"], row["book"]
    legacy = result.pop("reason")
    result["signal_reason"] = legacy if d == feed.prior.D else "not_applicable"
    if book is None:
        # 早盘无盘口时窗口错误可能覆盖真实的盘口拒因。
        reason = "unproven" if d == feed.prior.D else legacy
    else:
        feed._validate_book(book, d, False)
        if d - book["received_ns"] > max_age_ns:
            reason = "stale_receipt"
        elif d - book["event_ns"] > max_age_ns:
            reason = "stale_event"
        elif not (book["asks"][0][1] or book["bids"][0][1]):
            reason = "no_quote"
        else:
            reason = "ok"
    result["book_reason"] = reason
    if reason != "ok":
        result["book"] = None
    for side, ladder in (("buy", "asks"), ("sell", "bids")):
        result[side+"_book_reason"] = (
            "no_quote" if reason == "ok" and not book[ladder][0][1] else reason)
    return result


def _identity(source, day, expected, mode, max_age_ns):
    require(type(max_age_ns) is int and feed.SEC < max_age_ns < 86400*feed.SEC,
            "explicit age from decision in ns")
    pair = feed.verify_pair(source, day, expected)
    require(pair["mode"] == mode, "source mode")
    sources = fingerprint(expected["sources"])
    if mode == "snapshot":
        require((expected["git"], expected["binary"], sources) == SNAPSHOT,
                "unverified reference producer")
    else:
        require(sources == FIXTURE_SOURCES, "fixture sources")
    return dict(schema=SCHEMA, day=day, mode=mode, research_only=True, trading_eligible=False,
                cutoff_lag_ns=feed.SEC, max_age_ns=max_age_ns, source=fingerprint(expected),
                reader=pair["reader_sha256"], projection=digest(Path(__file__)))


def _line(row):
    return (json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False)+"\n").encode()


def _folder(source, out, day):
    base, dest = Path(source).resolve(), Path(out).resolve()
    require(not dest.is_relative_to(base) and not base.is_relative_to(dest), "separate roots")
    return feed._folder(dest, day)


def verify_pair(source, day, expected, out, summary_sha256, *, mode, max_age_ns):
    """两级外部验签。申报前不打开事后载荷。"""
    identity = _identity(source, day, expected, mode, max_age_ns)
    folder = _folder(source, out, day)
    doc = feed._signed(folder/"summary.json", summary_sha256)
    payload = folder/"pre.jsonl.gz"
    require(set(doc) == {"identity", "pre", "post", "bytes"} and
            fingerprint(doc["identity"]) == fingerprint(identity) and
            feed._sha(doc["pre"]) and doc["post"] == expected["post"] and
            type(doc["bytes"]) is int and 0 < doc["bytes"] <= 40*1024**2 and
            payload.is_file() and not payload.is_symlink() and
            payload.stat().st_size == doc["bytes"], "split binding")
    return doc


def read_pre(source, day, expected, out, summary_sha256, *, mode, max_age_ns):
    """按原键逐行比对后释放，不预读下一决策的行。"""
    doc = verify_pair(source, day, expected, out, summary_sha256, mode=mode, max_age_ns=max_age_ns)
    data = feed._bytes(_folder(source, out, day)/"pre.jsonl.gz", 40*1024**2)
    require(hashlib.sha256(data).hexdigest() == doc["pre"], "split payload")
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        for original in feed.read_pre(source, day, expected["pre"]):
            row = _project(original, max_age_ns)
            require(stream.readline(4097) == _line(row), "split row")
            yield row
        require(not stream.read(1), "trailing rows")


def read_post(source, day, expected, out, summary_sha256, *, mode, max_age_ns):
    """仅在冻结相应时点的申请后消费。"""
    doc = verify_pair(source, day, expected, out, summary_sha256, mode=mode, max_age_ns=max_age_ns)
    yield from feed.read_post(source, day, doc["post"])


def export_day(source, day, expected, out, *, mode, max_age_ns):
    """Linux 单写者。派生事前表，事后表沿用原始签收，不重复读行情。"""
    import fcntl
    identity = _identity(source, day, expected, mode, max_age_ns)
    folder = _folder(source, out, day)
    folder.mkdir(parents=True, exist_ok=True)
    allowed = {"writer.lock", "pre.jsonl.gz", "summary.json", "summary.json.part", "pre.part"}
    require(all(p.name in allowed and not p.is_symlink() and p.is_file()
                for p in folder.iterdir()), "foreign split output")
    payload, marker = folder/"pre.jsonl.gz", folder/"summary.json"
    with (folder/"writer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not marker.exists():
            stage = folder/"pre.part"
            with stage.open("wb") as raw:
                with gzip.GzipFile(filename="", fileobj=raw, mode="wb",
                                   compresslevel=1, mtime=0) as stream:
                    for row in feed.read_pre(source, day, expected["pre"]):
                        stream.write(_line(_project(row, max_age_ns)))
            if payload.exists():
                require(digest(payload) == digest(stage), "split interrupted drift")
                stage.unlink()
            else:
                stage.replace(payload)
            feed.sim.sign(marker, dict(identity=identity, pre=digest(payload),
                                       post=expected["post"], bytes=payload.stat().st_size))
        pin = digest(marker)
        for _ in read_pre(source, day, expected, out, pin, mode=mode, max_age_ns=max_age_ns):
            pass
        return dict(day=day, summary_sha256=pin, pre_sha256=digest(payload),
                    post_sha256=expected["post"], identity=identity)

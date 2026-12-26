"""Native invocation by an independent controller only. No grant generator or live CLI."""

import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import continue_priors as core
from . import native_priors as gate
from .lineage import require
from .projection import document

OWNER = "73e56ca3-4db9-440d-a215-b3359b972316"
WORKER = "2417e38f-57d4-441d-8d8c-e8589d9e5bad"
ROOT = Path("/tmp/wenjie-t0ia-capacity-continuation")


def validate(grant, review, review_pin, revision, now):
    require(
        grant["issuer"] == OWNER
        and grant["review"] == review_pin
        and core.gd.fingerprint(review) == review_pin
        and review["reviewer"] not in (WORKER, OWNER, "", None)
        and review["decision"] == "pass"
        and review["independent"] is True
        and review["open_blockers"] == 0
        and review["kind"] == "CLEAN_ROOM_AUDIT"
        and review["commit"] == grant["commit"] == revision
        and grant["gate"] == review["gate"] == core.REPORT
        and grant["remaining"] == review["remaining"] == core.REMAINING,
        "review",
    )
    require(
        grant["server"] == "wenjie"
        and grant["root"] == str(ROOT)
        and grant["lease_owner"] == WORKER
        and grant["lock"] == "heavy_task"
        and grant["execution_authorized"] is True
        and grant["no_new_fees"] is True
        and grant["index"] == core.ds.INDEX
        and grant["method"] == "index_weights_ex"
        and grant["gate_replay"] == core.REG
        and grant["supervised"] is True
        and grant["task"] == "t0-index-alpha-20261226"
        and grant["dispatch"] not in (core.SIGNATURE, gate.DISPATCH)
        and core.ds._digest(grant["dispatch"]),
        "grant",
    )
    require(
        type(grant["prefix"]) is int
        and 0 <= grant["prefix"] < grant["stop"]
        and gate.ds._digest(grant["prefix_sha256"]),
        "checkpoint",
    )
    for k, limit in (("cap", core.TOTAL), ("rate", gate.RATE), ("stop", 190)):
        require(type(grant[k]) is int and 0 < grant[k] <= limit, "limit")
    require(
        datetime.fromisoformat(grant["start"]) <= now
        and now + timedelta(minutes=3) < datetime.fromisoformat(grant["end"]),
        "lease",
    )


def _proof(directory, revision):
    # Trust the external controller's non-writable digest record, never a runtime flag.
    require(os.name == "posix", "native supervisor only")
    anchor = directory / "approved.json"
    require(
        directory.is_absolute() and directory.resolve() == directory, "authority root"
    )
    for path in (directory, anchor):
        require(
            path.stat().st_uid != os.getuid()
            and not path.is_symlink()
            and not os.access(path, os.W_OK),
            "self approval",
        )

    pins = json.loads(
        core.bounded(anchor, 4096).read_bytes(), object_pairs_hook=core.ds._unique
    )
    grant = document(directory / "grant.json", pins["grant"])
    review = document(directory / "review.json", pins["review"])
    validate(grant, review, pins["review"], revision, datetime.now(UTC))
    return grant


def host():
    import fcntl

    home = Path("/home/wenjie")
    conf = (home / ".rqdatac_conf.sh").lstat()
    require(
        Path.home() == home
        and stat.S_ISREG(conf.st_mode)
        and conf.st_uid == os.getuid()
        and stat.S_IMODE(conf.st_mode) == 0o600
        and os.environ.get("RQDATAC_CONF")
        and Path.cwd() == ROOT / "repo"
        and ROOT.resolve() == ROOT
        and ROOT.stat().st_uid == os.getuid()
        and stat.S_IMODE(ROOT.stat().st_mode) == 0o700,
        "account",
    )
    gate.ds._outside_session()
    cg = Path("/sys/fs/cgroup") / Path("/proc/self/cgroup").read_text().strip().split(
        "::"
    )[-1].lstrip("/")
    quota, period = (cg / "cpu.max").read_text().split()
    require(
        cg.name.startswith("guard-t0ia-cap")
        and int(quota) <= 16 * int(period)
        and int((cg / "memory.max").read_text()) <= 100 << 30
        and int((cg / "memory.swap.max").read_text()) == 0
        and int((cg / "memory.swap.current").read_text()) == 0
        and max(
            int((cg / "memory.peak").read_text()),
            int((cg.parent / "memory.current").read_text()),
        )
        < 76 << 30
        and gate.shutil.disk_usage(ROOT).free >= 1 << 30,
        "guard",
    )
    with Path(f"/run/user/{os.getuid()}/sirui-locks/heavy_task.lock").open(
        "rb"
    ) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        raise ValueError("guard lock absent")


class NativeSession:
    root = ROOT

    def __init__(self, directory, revision):
        self.directory = directory
        self.revision = revision
        self.grant = _proof(directory, revision)
        self.check()
        gate.registration(revision)
        gate.sdk_check()
        core.read_gate()
        _, remaining = core.schedule()
        for old in ROOT.parent.glob("wenjie-t0ia-capacity*"):
            if old != ROOT:
                for page in remaining["pages"]:
                    _, markers, files = core._markers(old / "cache", page)
                    require(
                        not files and not any(m.exists() for m in markers),
                        "old attempt",
                    )
        self.cap = self.grant["cap"]
        self.stop = self.grant["stop"]
        self.source = gate.ds.RQSource(ROOT / "cache", self.grant["rate"])

    def check(self):
        require(_proof(self.directory, self.revision) == self.grant, "changed approval")
        host()


def execute(directory, revision):
    session = NativeSession(directory, revision)
    return core.run(
        ROOT,
        session.source,
        synthetic=False,
        authority=session,
        cap=session.cap,
        stop=session.stop,
    )

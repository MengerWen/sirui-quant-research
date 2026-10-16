"""账户级持久空间预算；本地事务与实际发布共用同一准入入口。"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
import json
import os
from pathlib import Path, PurePosixPath
import sqlite3
import stat
import time
from uuid import uuid4

GIB = 1024**3
SCHEMA = "sirui-storage-plan-v1"
POLICY_SCHEMA = "sirui-storage-policy-v1"
MAX_SAMPLE_AGE = 90


class StorageBudgetError(RuntimeError):
    failure_kind = "global_contract"


def _integer(value, label, *, positive=False):
    if type(value) is not int or not int(positive) <= value <= 2**63-1:
        raise StorageBudgetError(f"{label} 必须是{'正' if positive else '非负'}整数")
    return value


def _absolute(value):
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise StorageBudgetError("存储路径必须是没有上级跳转的绝对路径")
    return Path(os.path.abspath(path))


def _object_path(value):
    path = PurePosixPath(str(value))
    if not path.is_absolute() or ".." in path.parts or "\\" in str(value) or "\x00" in str(value):
        raise StorageBudgetError("对象预算路径必须是没有上级跳转的绝对 POSIX 路径")
    return path


@dataclass(frozen=True)
class StoragePlan:
    document: dict

    def __post_init__(self):
        d = self.document
        if d.get("schema") != SCHEMA or d.get("account") not in {"wenjie", "wangly"}:
            raise StorageBudgetError("预算版本或账户不符")
        if any(not isinstance(d.get(k), str) or not d[k].strip()
               for k in ("task_id", "purpose", "consumer", "expires_when", "estimate_evidence")):
            raise StorageBudgetError("预算需要任务、用途、读取方、到期条件与估算依据")
        for key in ("remaining_units", "retained_bytes_per_unit", "working_set_bytes",
                    "migration_bytes", "metadata_bytes", "system_peak_bytes", "hot_peak_bytes"):
            _integer(d.get(key), key)
        if self.peak_bytes <= 0:
            raise StorageBudgetError("写入预算必须大于零")
        _integer(self.peak_bytes, "全期峰值", positive=True)
        roots = d.get("roots")
        if not isinstance(roots, list) or not roots or len(set(roots)) != len(roots):
            raise StorageBudgetError("预算需要唯一的任务路径白名单")
        mount = PurePosixPath("/home") / d["account"] / "hdd-store"
        for value in roots:
            try:
                relative = _object_path(value).relative_to(mount)
            except ValueError:
                raise StorageBudgetError("预算路径越出本账户 hdd-store") from None
            if len(relative.parts) < 4 or relative.parts[:2] not in {("outputs", "sirui"), ("scratch", "sirui")}:
                raise StorageBudgetError("预算须限定具体研究任务目录")
        for a in self.roots:
            if any(a != b and a.is_relative_to(b) for b in self.roots):
                raise StorageBudgetError("预算路径白名单互相包含")

    @property
    def peak_bytes(self):
        d = self.document
        return (d["remaining_units"] * d["retained_bytes_per_unit"] +
                d["working_set_bytes"] + d["migration_bytes"] + d["metadata_bytes"])

    @property
    def roots(self):
        return tuple(_object_path(p) for p in self.document["roots"])

    def contains(self, path):
        path = _object_path(path)
        return any(path.is_relative_to(root) and path != root for root in self.roots)


class CapacityLedger:
    """每次操作独立连接；BEGIN IMMEDIATE 使跨进程预留与发布准入串行化。"""

    def __init__(self, path, account):
        self.path, self.account = _absolute(path), account
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        for p in (self.path.parent, self.path):
            if p.exists() or p.is_symlink():
                st = p.lstat()
                if stat.S_ISLNK(st.st_mode) or (os.name == "posix" and st.st_uid != os.getuid()):
                    raise StorageBudgetError("共享账本归属或链接类型不符")
        with self._transaction() as db:
            statements = """
                CREATE TABLE IF NOT EXISTS metadata (name TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS leases (
                    token TEXT PRIMARY KEY, task TEXT NOT NULL, plan TEXT NOT NULL,
                    peak INTEGER NOT NULL, status TEXT NOT NULL, reason TEXT,
                    pid INTEGER NOT NULL, process_start TEXT NOT NULL, heartbeat REAL NOT NULL,
                    scope TEXT);
                CREATE TABLE IF NOT EXISTS allocations (
                    path TEXT PRIMARY KEY, token TEXT NOT NULL, bytes INTEGER NOT NULL,
                    pending TEXT);
                CREATE INDEX IF NOT EXISTS allocations_token ON allocations(token);
            """
            for statement in statements.split(";"):
                if statement.strip():
                    db.execute(statement)
            existing = self._meta(db, "account")
            if existing is not None and existing != account:
                raise StorageBudgetError("共享账本属于其他账户")
            self._set(db, "account", account)
        if os.name == "posix":
            self.path.chmod(0o600)

    @contextmanager
    def _transaction(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA max_page_count=16384")
            db.execute("BEGIN IMMEDIATE")
            yield db
            if db.in_transaction:
                db.execute("COMMIT")
        except (sqlite3.Error, OSError) as error:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise StorageBudgetError(f"空间账本不可用：{type(error).__name__}") from None
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    @staticmethod
    def _meta(db, key):
        row = db.execute("SELECT value FROM metadata WHERE name=?", (key,)).fetchone()
        return None if row is None else json.loads(row[0])

    @staticmethod
    def _set(db, key, value):
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", (key, json.dumps(value)))

    def refresh(self, *, used_bytes, quota_bytes, system_available_bytes, hot_available_bytes,
                reserve_bytes=0, observed_at=None):
        for k, v in locals().copy().items():
            if k.endswith("_bytes"):
                _integer(v, k, positive=k == "quota_bytes")
        observed_at = time.time() if observed_at is None else observed_at
        if not isinstance(observed_at, (int, float)) or not 0 <= time.time() - observed_at <= MAX_SAMPLE_AGE:
            raise StorageBudgetError("账户容量读数已过期或来自未来")
        with self._transaction() as db:
            if self._meta(db, "baseline") is None:
                self._set(db, "baseline", used_bytes)
            self._set(db, "sample", dict(used=used_bytes, quota=quota_bytes,
                system=system_available_bytes, hot=hot_available_bytes,
                reserve=max((quota_bytes + 4)//5, reserve_bytes), observed_at=observed_at))

    def _snapshot(self, db):
        sample = self._meta(db, "sample")
        if sample is None or not 0 <= time.time() - sample["observed_at"] <= MAX_SAMPLE_AGE:
            raise StorageBudgetError("缺少有效账户容量读数")
        allocated = db.execute("SELECT COALESCE(SUM(bytes),0) FROM allocations").fetchone()[0]
        rows = db.execute("""SELECT l.*, COALESCE(SUM(a.bytes),0) charged FROM leases l
            LEFT JOIN allocations a ON a.token=l.token GROUP BY l.token""").fetchall()
        active = [r for r in rows if r["status"] in {"active", "blocked"}]
        # 后台样本可能尚未计入本地已准入写入；重复计量比漏计安全。
        effective = max(sample["used"], self._meta(db, "baseline")) + allocated
        outstanding = sum(max(0, r["peak"]-r["charged"]) for r in active)
        return dict(sample=sample, effective_used_bytes=effective, allocated_bytes=allocated,
                    outstanding_bytes=outstanding, active_leases=len(active), rows=rows)

    @staticmethod
    def _fits(snapshot, extra=0):
        s = snapshot["sample"]
        return snapshot["effective_used_bytes"] + snapshot["outstanding_bytes"] + extra + s["reserve"] <= s["quota"]

    def reserve(self, plan, *, owner_pid, process_start):
        if plan.document["account"] != self.account:
            raise StorageBudgetError("预算账户与账本不符")
        with self._transaction() as db:
            snap = self._snapshot(db)
            if not self._fits(snap, plan.peak_bytes):
                raise StorageBudgetError("全期峰值与其他任务预留将侵入 S3 安全余量")
            system = plan.document["system_peak_bytes"]
            hot = plan.document["hot_peak_bytes"]
            for row in snap["rows"]:
                if row["status"] not in {"active", "blocked"}:
                    continue
                old = StoragePlan(json.loads(row["plan"]))
                if any(a.is_relative_to(b) or b.is_relative_to(a) for a in plan.roots for b in old.roots):
                    raise StorageBudgetError("任务输出路径与有效租约重叠")
                system += old.document["system_peak_bytes"]
                hot += old.document["hot_peak_bytes"]
            if system + 3*GIB > snap["sample"]["system"] or hot > snap["sample"]["hot"]:
                raise StorageBudgetError("系统盘或热暂存峰值不足")
            token = uuid4().hex
            db.execute("INSERT INTO leases VALUES (?,?,?,?,?,?,?,?,?,?)", (token,
                plan.document["task_id"], json.dumps(plan.document), plan.peak_bytes,
                "active", None, owner_pid, str(process_start), time.time(), None))
            return token

    def heartbeat(self, token, *, scope=None):
        with self._transaction() as db:
            row = db.execute("SELECT * FROM leases WHERE token=?", (token,)).fetchone()
            if row is None or row["status"] != "active":
                raise StorageBudgetError("空间租约已停止")
            snap = self._snapshot(db)
            plans = [StoragePlan(json.loads(r["plan"])) for r in snap["rows"]
                     if r["status"] in {"active", "blocked"}]
            system = sum(p.document["system_peak_bytes"] for p in plans)
            hot = sum(p.document["hot_peak_bytes"] for p in plans)
            if (not self._fits(snap) or snap["sample"]["system"] < 3*GIB + system
                    or snap["sample"]["hot"] < hot):
                db.execute("UPDATE leases SET status='blocked',reason='capacity' WHERE token=?", (token,))
                # 事务提交后再向调用方报告拒绝。
                blocked = True
            else:
                db.execute("UPDATE leases SET heartbeat=?,scope=COALESCE(?,scope) WHERE token=?",
                           (time.time(), scope, token))
                blocked = False
        if blocked:
            raise StorageBudgetError("账户空间已侵入安全余量，停止新写入")

    def begin_write(self, token, path, size):
        path = str(_object_path(path)); _integer(size, "写入字节数")
        with self._transaction() as db:
            row = db.execute("SELECT * FROM leases WHERE token=?", (token,)).fetchone()
            if (row is None or row["status"] != "active" or
                    not 0 <= time.time()-row["heartbeat"] <= MAX_SAMPLE_AGE):
                raise StorageBudgetError("写入没有有效空间租约")
            plan = StoragePlan(json.loads(row["plan"]))
            if not plan.contains(path):
                raise StorageBudgetError("写入路径越出任务预留白名单")
            old = db.execute("SELECT * FROM allocations WHERE path=?", (path,)).fetchone()
            if old is not None and (old["token"] != token or old["pending"]):
                raise StorageBudgetError("目标已有其他发布或未确认写入")
            previous = old["bytes"] if old else 0
            charged = db.execute("SELECT COALESCE(SUM(bytes),0) FROM allocations WHERE token=?", (token,)).fetchone()[0]
            amount = max(previous, size)
            if charged + amount - previous > row["peak"] or not self._fits(self._snapshot(db)):
                raise StorageBudgetError("实际输出超过任务全期空间预算")
            nonce = uuid4().hex
            db.execute("INSERT OR REPLACE INTO allocations VALUES (?,?,?,?)", (path,token,amount,nonce))
            return nonce

    def finish_write(self, token, path, nonce):
        with self._transaction() as db:
            changed = db.execute("UPDATE allocations SET pending=NULL WHERE path=? AND token=? AND pending=?",
                                 (str(_object_path(path)), token, nonce)).rowcount
            if changed != 1:
                raise StorageBudgetError("发布断点身份不一致")

    def confirm_absent(self, path):
        """仅由已经实际确认对象缺失的条件删除入口调用。"""
        with self._transaction() as db:
            row = db.execute("SELECT pending FROM allocations WHERE path=?", (str(_object_path(path)),)).fetchone()
            if row is not None and row["pending"]:
                raise StorageBudgetError("未确认的上传须在运行结束后单独核对缺失")
            db.execute("DELETE FROM allocations WHERE path=?", (str(_object_path(path)),))

    def reconcile_absent(self, path, *, verify_absent):
        path = str(_object_path(path))
        with self._transaction() as db:
            row = db.execute("""SELECT l.status FROM allocations a JOIN leases l ON l.token=a.token
                WHERE a.path=?""", (path,)).fetchone()
            if row is None:
                return
            if row["status"] != "closed" or not verify_absent(path):
                raise StorageBudgetError("只能归还已经结束且远端确认缺失的写入")
            db.execute("DELETE FROM allocations WHERE path=?", (path,))

    def reconcile_dead(self, token, *, owner_is_live, scope_is_empty):
        with self._transaction() as db:
            row = db.execute("SELECT * FROM leases WHERE token=?", (token,)).fetchone()
            if row is None:
                raise StorageBudgetError("租约不存在")
            if row["status"] == "closed":
                return
            if owner_is_live(row["pid"], row["process_start"]) or not row["scope"] or not scope_is_empty(row["scope"]):
                raise StorageBudgetError("租约属主或 scope 退出尚未确认")
            db.execute("UPDATE leases SET status='closed' WHERE token=?", (token,))

    def close(self, token):
        with self._transaction() as db:
            db.execute("UPDATE leases SET status='closed' WHERE token=?", (token,))

    def inspect(self):
        with self._transaction() as db:
            snap = self._snapshot(db)
            return {**{k:v for k,v in snap.items() if k != "rows"},
                    "leases": [dict(r) for r in snap["rows"]]}


def installed_policy():
    if os.name != "posix":
        return None
    import pwd
    account = pwd.getpwuid(os.getuid())
    if account.pw_name not in {"wenjie", "wangly"}:
        return None
    path = Path(account.pw_dir) / ".config/sirui/storage-policy.json"
    if not path.exists():
        raise StorageBudgetError("公司账户容量策略尚未安装，拒绝未保护写入")
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
        raise StorageBudgetError("账户容量策略权限不符")
    data = json.loads(path.read_text())
    if data.get("schema") != POLICY_SCHEMA or data.get("account") != account.pw_name or data.get("uid") != os.getuid():
        raise StorageBudgetError("账户容量策略身份不符")
    expected = Path(account.pw_dir) / ".local/state/sirui/storage-capacity/ledger.sqlite3"
    if data.get("ledger") != str(expected):
        raise StorageBudgetError("容量账本必须使用本账户规范系统盘位置")
    return data


@lru_cache(maxsize=4)
def _ledger(path, account):
    return CapacityLedger(path, account)


@contextmanager
def publication_claim(path, size):
    policy = installed_policy()
    if policy is None:
        yield
        return
    mount = PurePosixPath("/home") / policy["account"] / "hdd-store"
    path = PurePosixPath(str(path))
    if not path.is_relative_to(mount):
        yield
        return
    token = os.environ.get("SIRUI_STORAGE_LEASE", "")
    ledger = _ledger(policy["ledger"], policy["account"])
    nonce = ledger.begin_write(token, path, size)
    yield
    ledger.finish_write(token, path, nonce)


def confirm_deleted(path):
    policy = installed_policy()
    if policy is not None:
        _ledger(policy["ledger"], policy["account"]).confirm_absent(path)

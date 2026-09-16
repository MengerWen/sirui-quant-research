"""Choose daily concurrency from a complete aggregate L2 input inventory."""
import hashlib
import json
from pathlib import Path


SCHEMA = "open5m-day-resource-policy-v1"
HEAVY_SINGLE_STOCK_ROWS = 800000
HEAVY_TOP16_ROWS = 5000000
HEAVY_STOCK_ROWS = 500000
HEAVY_STOCK_COUNT = 4


def load_execution_dates(path, calendar):
    """Select work without changing the frozen business calendar."""
    dates = json.loads(path.read_bytes())
    if (not isinstance(dates, list) or not dates
            or any(not isinstance(day, str) for day in dates)
            or dates != sorted(set(dates)) or not set(dates).issubset(calendar)):
        raise ValueError("execution dates must be a non-empty sorted unique subset of the frozen calendar")
    return dates


def execution_dates_arguments(args, calendar):
    path = getattr(args, "execution_dates_file", None)
    record_root = getattr(args, "execution_record_root", None)
    if path is None:
        if record_root is not None:
            raise ValueError("execution records require an explicit execution dates file")
        return list(calendar)
    if (not args.resume or args.date or args.build_labels or args.diagnostic_stock
            or getattr(args, "profile_stock", None) or record_root is None):
        raise ValueError("date-subset execution requires a factor-only resume and separate execution records")
    if record_root.resolve() in {args.output_root.resolve(), args.scratch_root.resolve()}:
        raise ValueError("execution records must differ from factor output and scratch roots")
    dates = load_execution_dates(path, calendar)
    args._execution_dates = dates
    return dates


def choose_day_workers(input_rows, *, default_workers, memory_bytes, bytes_per_row,
                       worker_overhead_bytes, known_heavy=False):
    rows = sorted((int(value) for value in input_rows), reverse=True)
    if not rows or any(value < 0 for value in rows):
        raise ValueError("day inventory must contain non-negative input row counts")
    if default_workers != 16 or min(memory_bytes, bytes_per_row) <= 0 or worker_overhead_bytes < 0:
        raise ValueError("day resource policy requires 16 default workers and positive memory estimates")
    heavy = (known_heavy or rows[0] >= HEAVY_SINGLE_STOCK_ROWS
        or sum(rows[:16]) >= HEAVY_TOP16_ROWS
        or sum(value >= HEAVY_STOCK_ROWS for value in rows) >= HEAVY_STOCK_COUNT)
    if not heavy:
        budget = memory_bytes - default_workers * worker_overhead_bytes
        if rows[0] * bytes_per_row > budget:
            raise ValueError("even one stock exceeds the compute memory envelope")
        # Sixteen ordinary workers remain available; weighted admission bounds
        # the total reservation when large and small stocks run together.
        return default_workers, min(sum(rows[:16]) * bytes_per_row, budget) + default_workers * worker_overhead_bytes
    candidates = (8, 4, 2, 1)
    for workers in candidates:
        budget = memory_bytes - workers * worker_overhead_bytes
        estimate = min(sum(rows[:workers]) * bytes_per_row, budget) + workers * worker_overhead_bytes
        if rows[0] * bytes_per_row <= budget:
            return workers, estimate
    raise ValueError("even one stock exceeds the compute memory envelope")


def load_day_resource_policy(path):
    payload = path.read_bytes()
    policy = json.loads(payload)
    if policy.get("schema_version") != SCHEMA or policy.get("complete") is not True:
        raise ValueError("daily resource policy requires a complete supported prescan")
    days = policy["days"]
    if not days or len({day["date"] for day in days}) != len(days):
        raise ValueError("daily resource policy has missing or duplicate dates")
    from snapshot.io import validate_date
    for day in days:
        if not {"date", "compute_workers", "compute_memory_budget_bytes"}.issubset(day):
            raise ValueError("daily resource policy is missing required day fields")
        validate_date(day["date"])
        if type(day["compute_workers"]) is not int or day["compute_workers"] not in {1, 2, 4, 8, 12, 16}:
            raise ValueError("daily resource policy has invalid concurrency")
        if type(day["compute_memory_budget_bytes"]) is not int or not 0 < day["compute_memory_budget_bytes"] <= 80 * 1024**3:
            raise ValueError("daily resource policy has invalid memory budget")
    if policy["default_compute_workers"] != 16 or policy["parent_memory_reserve_bytes"] < 24 * 1024**3:
        raise ValueError("daily resource policy must retain 16 ordinary workers and parent memory headroom")
    return policy, hashlib.sha256(payload).hexdigest()


def parent_compute_headroom_bytes(reserve_bytes, *, membership=Path("/proc/self/cgroup"),
                                  cgroup_root=Path("/sys/fs/cgroup")):
    """Reserve non-compute memory below every finite enclosing cgroup limit."""
    relative = next(line.split("::", 1)[1] for line in membership.read_text().splitlines() if "::" in line)
    scope = cgroup_root / relative.lstrip("/")
    scope_current = int(scope.joinpath("memory.current").read_text())
    headrooms = []
    for group in (scope, *scope.parents):
        if not group.is_relative_to(cgroup_root):
            break
        for name in ("memory.high", "memory.max"):
            path = group / name
            if not path.exists():
                continue
            text = path.read_text().strip()
            if text == "max":
                continue
            external = max(0, int(group.joinpath("memory.current").read_text()) - scope_current)
            headrooms.append(int(text) - external - reserve_bytes)
    if not headrooms:
        raise ValueError("daily resource policy requires a guarded scope with finite memory limits")
    return max(0, min(headrooms))

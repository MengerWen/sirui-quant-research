"""Choose daily concurrency from a complete aggregate L2 input inventory."""
import hashlib
import json


SCHEMA = "open5m-day-resource-policy-v1"


def choose_day_workers(input_rows, *, default_workers, memory_bytes, bytes_per_row,
                       worker_overhead_bytes, known_heavy=False):
    rows = sorted((int(value) for value in input_rows), reverse=True)
    if not rows or any(value < 0 for value in rows):
        raise ValueError("day inventory must contain non-negative input row counts")
    if default_workers != 16 or min(memory_bytes, bytes_per_row) <= 0 or worker_overhead_bytes < 0:
        raise ValueError("day resource policy requires 16 default workers and positive memory estimates")
    candidates = (16, 12, 8, 4, 2, 1)
    for workers in candidates:
        estimate = sum(rows[:workers]) * bytes_per_row + workers * worker_overhead_bytes
        if estimate <= memory_bytes and (not known_heavy or workers <= 8):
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
        validate_date(day["date"])
        if type(day["compute_workers"]) is not int or day["compute_workers"] not in {1, 2, 4, 8, 12, 16}:
            raise ValueError("daily resource policy has invalid concurrency")
        if type(day["compute_memory_budget_bytes"]) is not int or not 0 < day["compute_memory_budget_bytes"] <= 80 * 1024**3:
            raise ValueError("daily resource policy has invalid memory budget")
    if policy["default_compute_workers"] != 16 or policy["parent_memory_reserve_bytes"] < 24 * 1024**3:
        raise ValueError("daily resource policy must retain 16 ordinary workers and parent memory headroom")
    return policy, hashlib.sha256(payload).hexdigest()

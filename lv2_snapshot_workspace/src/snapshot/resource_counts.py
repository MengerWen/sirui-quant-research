"""Aggregate-only prescan queries built from the validated raw-input filters."""
import re
import subprocess

from .io import (DorisQuerySpec, DorisQueryError, build_select_sql, _mysql_command,
    _safe_diagnostic, _CODE_RE)
from .paths import DB_LOGIN_PATH, DB_NAME


def build_count_sql(spec: DorisQuerySpec) -> str:
    """Count stock rows with the same validated date, universe and time filters."""
    lines = build_select_sql(spec).splitlines()
    return "\n".join(("SELECT code, COUNT(*)", *lines[1:3],
        "GROUP BY code", "ORDER BY code;"))


def count_rows_by_code(spec: DorisQuerySpec, *, login_path: str = DB_LOGIN_PATH,
                       database: str = DB_NAME, timeout_s: int = 300) -> dict[str, int]:
    """Return aggregate counts without transferring or retaining raw L2 rows."""
    sql = build_count_sql(spec)
    if timeout_s <= 0:
        raise ValueError("count query timeout must be positive")
    try:
        result = subprocess.run(_mysql_command(login_path=login_path, database=database),
            input=sql, text=True, capture_output=True, timeout=timeout_s, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise DorisQueryError("aggregate row-count query could not complete") from exc
    if result.returncode:
        raise DorisQueryError(_safe_diagnostic(result.stderr))
    if len(result.stdout) > 1024 * 1024:
        raise DorisQueryError("aggregate row-count response exceeds its size limit")
    counts = {}
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        if len(fields) != 2 or not _CODE_RE.fullmatch(fields[0]) or not re.fullmatch(r"[0-9]+", fields[1]):
            raise DorisQueryError("aggregate row-count response has invalid stock keys or counts")
        code = fields[0]
        if code in counts or (spec.codes is not None and code not in spec.codes):
            raise DorisQueryError("aggregate row-count response has duplicate or unexpected stocks")
        counts[code] = int(fields[1])
    return counts

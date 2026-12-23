#!/usr/bin/env python3
"""双端通用的安全 DuckDB 2.0.1 包装器（默认 -agent、资源限额与环回 MinIO 凭据隔离）。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

MIN_THREADS = 1
MAX_THREADS = 8
DEFAULT_THREADS = 4
DEFAULT_MEMORY_LIMIT = "8GB"
ALLOWED_MINIO_URLS = frozenset({"http://127.0.0.1:9000", "http://localhost:9000"})
DEFAULT_MC_ALIASES = {"wenjie": "quota", "wangly": "sirui-wangly"}
MEMORY_LIMIT_RE = re.compile(r"^\d+(?:\.\d+)?\s*(?:B|KB|MB|GB|TB|KiB|MiB|GiB|TiB)$")


def find_duckdb_bin() -> str:
    override = os.environ.get("SIRUI_DUCKDB_BIN")
    if override:
        p = Path(override)
        if p.is_file():
            return str(p)
        raise FileNotFoundError(f"SIRUI_DUCKDB_BIN 不存在：{override}")
    found = shutil.which("duckdb")
    if found:
        return found
    for cand in (
        Path.home() / ".local" / "bin" / "duckdb",
        Path(r"D:\DevEnv\Tools\duckdb.exe"),
    ):
        if cand.is_file():
            return str(cand)
    raise FileNotFoundError("未找到 duckdb 可执行文件（请检查 ~/.local/bin/duckdb 或 D:\\DevEnv\\Tools\\duckdb.exe）。")


def validate_limits(threads: int, memory_limit: str) -> tuple[int, str]:
    if not (MIN_THREADS <= threads <= MAX_THREADS):
        raise ValueError(f"threads 必须在 {MIN_THREADS}..{MAX_THREADS} 之间（收到 {threads}）")
    cleaned_mem = memory_limit.strip()
    if not MEMORY_LIMIT_RE.match(cleaned_mem):
        raise ValueError(f"memory_limit 格式无效：{memory_limit!r}")
    return threads, cleaned_mem


def _validate_secret_value(name: str, value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"MinIO 凭据字段缺失：{name}")
    if "'" in value or any(ord(ch) < 32 for ch in value):
        raise ValueError(f"MinIO 凭据字段含非法字符：{name}")
    return value


def load_loopback_minio_creds(
    *,
    mc_config_path: Path | None = None,
    alias: str | None = None,
) -> tuple[str, str]:
    cfg_path = mc_config_path or (Path.home() / ".mc" / "config.json")
    if not cfg_path.is_file():
        raise FileNotFoundError(f"未找到 MinIO 配置：{cfg_path}")
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    aliases = data.get("aliases") or {}
    user = os.environ.get("USER") or os.environ.get("USERNAME") or ""
    chosen = alias or DEFAULT_MC_ALIASES.get(user)
    if not chosen or chosen not in aliases:
        for fallback in ("quota", "sirui-wangly"):
            if fallback in aliases:
                chosen = fallback
                break
    if not chosen or chosen not in aliases:
        raise ValueError(f"在 {cfg_path} 中未找到可用别名（可用：{sorted(aliases)}）")
    entry = aliases[chosen]
    url = str(entry.get("url", "")).rstrip("/")
    if url not in ALLOWED_MINIO_URLS:
        raise ValueError(
            f"安全拦截：sirui-duckdb 仅允许访问环回 MinIO {sorted(ALLOWED_MINIO_URLS)}（收到 {url!r}）"
        )
    access_key = _validate_secret_value("accessKey", entry.get("accessKey"))
    secret_key = _validate_secret_value("secretKey", entry.get("secretKey"))
    return access_key, secret_key


def redact_secrets(text: str, secrets: tuple[str, ...]) -> str:
    out = text
    for sec in secrets:
        if sec:
            out = out.replace(sec, "***REDACTED***")
    return out


def quote_sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_argv(
    duckdb_bin: str,
    *,
    agent: bool = True,
    db: Path | None = None,
    readonly: bool = False,
) -> list[str]:
    argv = [duckdb_bin]
    if agent:
        argv.append("-agent")
    # DuckDB 2.0.1 rejects -readonly on an in-memory database; only allow it with a DB file.
    if db is not None:
        if readonly:
            argv.append("-readonly")
        argv.append(str(db))
    return argv


def build_sql_script(
    user_sql: str,
    *,
    threads: int = DEFAULT_THREADS,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    s3_creds: tuple[str, str] | None = None,
) -> str:
    threads, cleaned_mem = validate_limits(threads, memory_limit)
    lines = [
        f"SET threads = {threads};",
        f"SET memory_limit = {quote_sql_literal(cleaned_mem)};",
        "SET autoinstall_known_extensions = false;",
    ]
    if s3_creds is not None:
        access_key, secret_key = s3_creds
        lines.append("LOAD httpfs;")
        lines.append(
            "CREATE TEMP SECRET sirui_minio ("
            "TYPE s3, "
            f"KEY_ID {quote_sql_literal(access_key)}, "
            f"SECRET {quote_sql_literal(secret_key)}, "
            "ENDPOINT '127.0.0.1:9000', "
            "USE_SSL false, "
            "URL_STYLE 'path', "
            "REGION 'us-east-1'"
            ");"
        )
    sql = user_sql.strip()
    if not sql.endswith(";"):
        sql += ";"
    lines.append(sql)
    return "\n".join(lines) + "\n"


def run_sql(
    user_sql: str,
    *,
    threads: int = DEFAULT_THREADS,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    agent: bool = True,
    db: Path | None = None,
    readonly: bool = False,
    s3: bool = False,
    mc_alias: str | None = None,
    mc_config_path: Path | None = None,
    duckdb_bin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    needs_s3 = s3 or ("s3://" in user_sql.lower())
    s3_creds = (
        load_loopback_minio_creds(mc_config_path=mc_config_path, alias=mc_alias)
        if needs_s3
        else None
    )
    binary = duckdb_bin or find_duckdb_bin()
    argv = build_argv(binary, agent=agent, db=db, readonly=readonly)
    script = build_sql_script(
        user_sql,
        threads=threads,
        memory_limit=memory_limit,
        s3_creds=s3_creds,
    )
    proc = subprocess.run(
        argv,
        input=script,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if s3_creds is not None:
        return subprocess.CompletedProcess(
            proc.args,
            proc.returncode,
            redact_secrets(proc.stdout, s3_creds),
            redact_secrets(proc.stderr, s3_creds),
        )
    return proc


def _add_common_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--threads", type=int, default=DEFAULT_THREADS, help="线程上限（1..8，默认 4）")
    p.add_argument("--memory-limit", default=DEFAULT_MEMORY_LIMIT, help="内存上限（默认 8GB）")
    p.add_argument("--raw", action="store_true", help="关闭 -agent 紧凑输出模式")
    p.add_argument("--s3", action="store_true", help="显式加载环回 MinIO 临时凭据")
    p.add_argument("--mc-alias", default=None, help="覆盖 ~/.mc/config.json 中的 MinIO 别名")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_q = sub.add_parser("query", help="执行只读/无状态 SQL 查询")
    _add_common_flags(p_q)
    p_q.add_argument("--db", type=Path, default=None, help="持久化 .duckdb 文件路径")
    p_q.add_argument("--readonly", action="store_true", help="以只读模式打开 --db（内存库自动忽略）")
    p_q.add_argument("sql", help="要执行的 SQL 语句")

    p_s = sub.add_parser("schema", help="仅读取 Parquet footer 打印列结构")
    _add_common_flags(p_s)
    p_s.add_argument("uri", help="Parquet 路径或 s3:// URI")

    p_i = sub.add_parser("inspect", help="输出总行数与 SUMMARIZE 统计摘要")
    _add_common_flags(p_i)
    p_i.add_argument("uri", help="Parquet 路径或 s3:// URI")

    p_d = sub.add_parser("diff", help="对账两份 Parquet 行数及双向 EXCEPT 差集计数")
    _add_common_flags(p_d)
    p_d.add_argument("left", help="基准 Parquet 路径或 URI")
    p_d.add_argument("right", help="对比 Parquet 路径或 URI")

    args = parser.parse_args(argv)
    db: Path | None = None
    readonly = False
    if args.cmd == "query":
        sql = args.sql
        db = args.db
        readonly = args.readonly
    elif args.cmd == "schema":
        lit = quote_sql_literal(args.uri)
        sql = f"DESCRIBE SELECT * FROM read_parquet({lit});"
    elif args.cmd == "inspect":
        lit = quote_sql_literal(args.uri)
        sql = (
            f"SELECT COUNT(*) AS row_count FROM read_parquet({lit});\n"
            f"SUMMARIZE SELECT * FROM read_parquet({lit});"
        )
    else:
        left_lit = quote_sql_literal(args.left)
        right_lit = quote_sql_literal(args.right)
        sql = (
            f"SELECT 'left_rows' AS metric, COUNT(*) AS value FROM read_parquet({left_lit})\n"
            f"UNION ALL SELECT 'right_rows', COUNT(*) FROM read_parquet({right_lit})\n"
            f"UNION ALL SELECT 'left_minus_right', COUNT(*) FROM (SELECT * FROM read_parquet({left_lit}) EXCEPT SELECT * FROM read_parquet({right_lit}))\n"
            f"UNION ALL SELECT 'right_minus_left', COUNT(*) FROM (SELECT * FROM read_parquet({right_lit}) EXCEPT SELECT * FROM read_parquet({left_lit}));"
        )

    proc = run_sql(
        sql,
        threads=args.threads,
        memory_limit=args.memory_limit,
        agent=not args.raw,
        db=db,
        readonly=readonly,
        s3=args.s3,
        mc_alias=args.mc_alias,
    )
    if proc.stdout:
        sys.stdout.write(proc.stdout)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())

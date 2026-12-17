import os
import statistics
from pathlib import Path

import psycopg
from psycopg import sql as psql

from agent.database.connection import get_connection
from agent.database.explain_service import collect_plan_nodes, explain_query_full
from agent.database.sql_validator import (
    get_allowed_schema_catalog,
    validate_identifier,
    validate_readonly_sql,
)
from models.benchmark_model import (
    BenchmarkComparison,
    BenchmarkRunSample,
    PhaseBenchmarkMetrics,
)
from models.validation_model import ValidationResult

_INIT_SQL_PATH = Path(__file__).resolve().parents[1] / "database" / "init.sql"


def get_sandbox_dbname() -> str:
    """Return the validated isolated sandbox database name, ensuring it differs from primary."""
    primary_db = validate_identifier(os.environ.get("PGDATABASE", "querydoctor"), kind="database").lower()
    sandbox_db = validate_identifier(
        os.environ.get("PGSANDBOX_DATABASE", "querydoctor_sandbox"),
        kind="sandbox database",
    ).lower()
    if sandbox_db == primary_db:
        raise RuntimeError(
            f"Sandbox database '{sandbox_db}' must be distinct from primary database '{primary_db}'."
        )
    return sandbox_db


def _sync_missing_indexes_and_analyze(primary_db: str, sandbox_db: str) -> None:
    """Replicate non-primary-key index definitions from primary_db into sandbox_db and ANALYZE."""
    src_conn = get_connection(dbname=primary_db)
    try:
        with src_conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    c.relname AS table_name,
                    pg_get_indexdef(ix.indexrelid) AS index_def
                FROM pg_index ix
                JOIN pg_class c ON c.oid = ix.indrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND NOT ix.indisprimary
                  AND ix.indisvalid
                """
            )
            index_defs = cur.fetchall()
    finally:
        src_conn.close()

    dst_conn = get_connection(dbname=sandbox_db)
    try:
        with dst_conn.cursor() as cur:
            for row in index_defs:
                idx_sql = row["index_def"].replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1)
                idx_sql = idx_sql.replace("CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ", 1)
                cur.execute(idx_sql)
            cur.execute("ANALYZE")
    finally:
        dst_conn.close()


def ensure_sandbox_database(reset: bool = False) -> str:
    """Provision an isolated PostgreSQL sandbox database with equivalent schema, data, and indexes."""
    primary_db = validate_identifier(os.environ.get("PGDATABASE", "querydoctor"), kind="database").lower()
    sandbox_db = get_sandbox_dbname()

    admin_conn = get_connection(dbname="postgres", autocommit=True)
    try:
        with admin_conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (sandbox_db,))
            exists = cur.fetchone() is not None

            if exists and reset:
                cur.execute(
                    psql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                        psql.Identifier(sandbox_db)
                    )
                )
                exists = False

            if not exists:
                try:
                    cur.execute(
                        psql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                            psql.Identifier(sandbox_db),
                            psql.Identifier(primary_db),
                        )
                    )
                except psycopg.errors.ObjectInUse:
                    # Fallback if another external client is connected to primary_db
                    cur.execute(
                        psql.SQL("CREATE DATABASE {}").format(psql.Identifier(sandbox_db))
                    )
                    sb_conn = get_connection(dbname=sandbox_db)
                    try:
                        with sb_conn.cursor() as sb_cur:
                            sb_cur.execute(_INIT_SQL_PATH.read_text(encoding="utf-8"))
                    finally:
                        sb_conn.close()
                    _sync_missing_indexes_and_analyze(primary_db, sandbox_db)
    finally:
        admin_conn.close()

    # Ensure sandbox has tables and fresh planner statistics
    catalog = get_allowed_schema_catalog(dbname=sandbox_db)
    if not catalog:
        sb_conn = get_connection(dbname=sandbox_db)
        try:
            with sb_conn.cursor() as sb_cur:
                sb_cur.execute(_INIT_SQL_PATH.read_text(encoding="utf-8"))
        finally:
            sb_conn.close()
        _sync_missing_indexes_and_analyze(primary_db, sandbox_db)

    return sandbox_db


def _measure_phase(
    label: str,
    query_sql: str,
    sandbox_db: str,
    num_runs: int,
) -> PhaseBenchmarkMetrics:
    # 1 warm-up execution discarded to reduce cold buffer / plan cache noise
    explain_query_full(
        sql=query_sql,
        analyze=True,
        buffers=True,
        dbname=sandbox_db,
        allow_analyze=True,
        timeout_ms=30_000,
    )

    samples: list[BenchmarkRunSample] = []
    last_node_types: list[str] = []

    for idx in range(1, num_runs + 1):
        res = explain_query_full(
            sql=query_sql,
            analyze=True,
            buffers=True,
            dbname=sandbox_db,
            allow_analyze=True,
            timeout_ms=30_000,
        )
        plan = res["plan"]
        nodes = collect_plan_nodes(plan)
        last_node_types = [n["node_type"] for n in nodes if n.get("node_type")]

        samples.append(
            BenchmarkRunSample(
                run_index=idx,
                planning_time_ms=float(res.get("planning_time_ms") or 0.0),
                execution_time_ms=float(res.get("execution_time_ms") or 0.0),
                shared_hit_blocks=int(plan.get("Shared Hit Blocks") or 0),
                shared_read_blocks=int(plan.get("Shared Read Blocks") or 0),
                temp_read_blocks=int(plan.get("Temp Read Blocks") or 0),
                temp_written_blocks=int(plan.get("Temp Written Blocks") or 0),
                root_node_type=plan.get("Node Type", "Unknown"),
                actual_rows=plan.get("Actual Rows"),
            )
        )

    exec_times = [s.execution_time_ms for s in samples]
    plan_times = [s.planning_time_ms for s in samples]
    hits = [s.shared_hit_blocks for s in samples]
    reads = [s.shared_read_blocks for s in samples]
    totals = [s.shared_hit_blocks + s.shared_read_blocks for s in samples]

    return PhaseBenchmarkMetrics(
        label=label,  # type: ignore[arg-type]
        runs=samples,
        warmup_discarded=True,
        median_planning_time_ms=round(statistics.median(plan_times), 4),
        median_execution_time_ms=round(statistics.median(exec_times), 4),
        min_execution_time_ms=round(min(exec_times), 4),
        max_execution_time_ms=round(max(exec_times), 4),
        median_shared_hit_blocks=float(statistics.median(hits)),
        median_shared_read_blocks=float(statistics.median(reads)),
        median_total_blocks=float(statistics.median(totals)),
        root_node_type=samples[-1].root_node_type,
        plan_node_types=last_node_types,
        actual_rows=samples[-1].actual_rows,
    )


def run_sandbox_benchmark(
    query_sql: str,
    validation: ValidationResult,
    num_runs: int = 5,
    cleanup_index: bool = True,
    reset_sandbox: bool = False,
) -> BenchmarkComparison:
    """Benchmark a validated candidate index in the isolated sandbox database.

    Captures baseline median latency/buffers/plan, creates the validated index in the
    sandbox, runs ANALYZE, measures candidate metrics, and restores the sandbox cleanly.
    """
    if not validation.is_valid or not validation.canonical_sql or not validation.canonical_index_name or not validation.table_name:
        raise ValueError(
            "Cannot benchmark a rejected or incomplete ValidationResult. "
            f"Reasons: {validation.rejection_reasons}"
        )

    parsed_query = validate_readonly_sql(query_sql)
    safe_runs = max(3, min(int(num_runs), 15))
    sandbox_db = ensure_sandbox_database(reset=reset_sandbox)

    safe_table = validate_identifier(validation.table_name, kind="table name").lower()
    safe_index = validate_identifier(validation.canonical_index_name, kind="index name").lower()

    conn = get_connection(dbname=sandbox_db, autocommit=True)
    try:
        with conn.cursor() as cur:
            # Ensure clean baseline without candidate index
            cur.execute(
                psql.SQL("DROP INDEX IF EXISTS public.{}").format(psql.Identifier(safe_index))
            )
            cur.execute(psql.SQL("ANALYZE public.{}").format(psql.Identifier(safe_table)))
    finally:
        conn.close()

    baseline = _measure_phase("baseline", parsed_query.normalized_sql, sandbox_db, safe_runs)

    conn = get_connection(dbname=sandbox_db, autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute(validation.canonical_sql)
            cur.execute(psql.SQL("ANALYZE public.{}").format(psql.Identifier(safe_table)))

        candidate_metrics = _measure_phase(
            "candidate", parsed_query.normalized_sql, sandbox_db, safe_runs
        )
    finally:
        if cleanup_index:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        psql.SQL("DROP INDEX IF EXISTS public.{}").format(
                            psql.Identifier(safe_index)
                        )
                    )
            finally:
                conn.close()
        else:
            conn.close()

    base_ms = baseline.median_execution_time_ms
    cand_ms = candidate_metrics.median_execution_time_ms
    delta_ms = round(cand_ms - base_ms, 4)
    improvement_pct = round(((base_ms - cand_ms) / base_ms) * 100.0, 2) if base_ms > 0 else 0.0

    base_blk = baseline.median_total_blocks
    cand_blk = candidate_metrics.median_total_blocks
    blocks_delta = round(cand_blk - base_blk, 2)
    blocks_reduction_pct = (
        round(((base_blk - cand_blk) / base_blk) * 100.0, 2) if base_blk > 0 else 0.0
    )

    plan_changed = baseline.plan_node_types != candidate_metrics.plan_node_types

    if baseline.actual_rows != candidate_metrics.actual_rows:
        verdict = "inconclusive"
    elif improvement_pct >= 10.0 and (base_ms - cand_ms) >= 0.2:
        verdict = "improved"
    elif improvement_pct <= -10.0 and (cand_ms - base_ms) >= 0.2:
        verdict = "degraded"
    else:
        verdict = "no_significant_change"

    summary = (
        f"Verdict: {verdict.upper()} | Median execution: {base_ms} ms -> {cand_ms} ms "
        f"({improvement_pct:+.2f}%) | Median buffer blocks: {base_blk} -> {cand_blk} "
        f"({blocks_reduction_pct:+.2f}% reduction) | Plan: "
        f"{' -> '.join(baseline.plan_node_types)} => {' -> '.join(candidate_metrics.plan_node_types)}"
    )

    limitations = [
        "Measured in a single-session local PostgreSQL sandbox after 1 warm-up run (warm buffer cache).",
        "Does not measure concurrent INSERT/UPDATE/DELETE write amplification from maintaining the new index.",
    ]
    if baseline.actual_rows != candidate_metrics.actual_rows:
        limitations.append(
            f"Row count mismatch between baseline ({baseline.actual_rows}) and candidate ({candidate_metrics.actual_rows})."
        )

    return BenchmarkComparison(
        sandbox_database=sandbox_db,
        query_sql=parsed_query.normalized_sql,
        candidate_index_name=safe_index,
        candidate_sql=validation.canonical_sql,
        baseline=baseline,
        candidate=candidate_metrics,
        execution_time_delta_ms=delta_ms,
        execution_time_improvement_pct=improvement_pct,
        total_blocks_delta=blocks_delta,
        total_blocks_reduction_pct=blocks_reduction_pct,
        plan_changed=plan_changed,
        verdict=verdict,  # type: ignore[arg-type]
        summary=summary,
        limitations=limitations,
    )

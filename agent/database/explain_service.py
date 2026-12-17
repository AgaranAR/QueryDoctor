from typing import Any
from .connection import get_connection
from .sql_validator import SQLValidationError, validate_readonly_sql


def _extract_buffers(plan: dict[str, Any]) -> dict[str, int | None] | None:
    buffer_keys = (
        "Shared Hit Blocks",
        "Shared Read Blocks",
        "Shared Dirtied Blocks",
        "Shared Written Blocks",
        "Temp Read Blocks",
        "Temp Written Blocks",
    )
    if not any(key in plan for key in buffer_keys):
        return None
    return {
        "shared_hit_blocks": plan.get("Shared Hit Blocks"),
        "shared_read_blocks": plan.get("Shared Read Blocks"),
        "shared_dirtied_blocks": plan.get("Shared Dirtied Blocks"),
        "shared_written_blocks": plan.get("Shared Written Blocks"),
        "temp_read_blocks": plan.get("Temp Read Blocks"),
        "temp_written_blocks": plan.get("Temp Written Blocks"),
    }


def explain_query_full(
    sql: str,
    analyze: bool = False,
    buffers: bool = False,
    dbname: str | None = None,
    timeout_ms: int = 10000,
    allow_analyze: bool = False,
) -> dict[str, Any]:
    """Run EXPLAIN (FORMAT JSON) safely on a validated read-only SELECT query.

    Args:
        sql: Candidate SQL query to explain.
        analyze: Whether to actually execute the query (EXPLAIN ANALYZE).
        buffers: Whether to include buffer counters (requires analyze=True).
        dbname: Optional database override (e.g., isolated sandbox DB).
        timeout_ms: Per-statement execution timeout in milliseconds.
        allow_analyze: Explicit safety gate required when analyze=True.

    Returns:
        Dictionary with plan, planning_time_ms, execution_time_ms, and is_analyzed.
    """
    if analyze and not allow_analyze:
        raise SQLValidationError(
            "EXPLAIN ANALYZE is disabled outside an explicit sandbox context (allow_analyze=True required)."
        )

    if buffers and not analyze:
        raise SQLValidationError("BUFFERS option requires analyze=True.")

    parsed = validate_readonly_sql(sql)
    safe_timeout = max(100, min(int(timeout_ms), 60_000))

    options = ["FORMAT JSON", "SUMMARY"]
    if analyze:
        options.insert(0, "ANALYZE")
    if buffers:
        options.insert(1, "BUFFERS")

    explain_sql = f"EXPLAIN ({', '.join(options)}) {parsed.normalized_sql}"

    conn = get_connection(dbname=dbname)
    try:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SET LOCAL TRANSACTION READ ONLY")
                cur.execute(f"SET LOCAL statement_timeout = {safe_timeout}")
                cur.execute(explain_sql)
                result = cur.fetchone()

        payload = result["QUERY PLAN"][0]
        return {
            "plan": payload["Plan"],
            "planning_time_ms": payload.get("Planning Time"),
            "execution_time_ms": payload.get("Execution Time") if analyze else None,
            "is_analyzed": analyze,
            "normalized_sql": parsed.normalized_sql,
        }
    finally:
        conn.close()


def explain_query(sql: str, dbname: str | None = None) -> dict[str, Any]:
    """Return the root execution plan dict for a validated read-only SQL query."""
    return explain_query_full(sql=sql, analyze=False, buffers=False, dbname=dbname)["plan"]


def collect_plan_nodes(plan: dict[str, Any], depth: int = 0) -> list[dict[str, Any]]:
    """Recursively flatten a PostgreSQL JSON plan tree into structured node dicts."""
    nodes: list[dict[str, Any]] = []

    node_info = {
        "node_type": plan.get("Node Type"),
        "relation": plan.get("Relation Name"),
        "alias": plan.get("Alias"),
        "index_name": plan.get("Index Name"),
        "join_type": plan.get("Join Type"),
        "filter": plan.get("Filter"),
        "index_cond": plan.get("Index Cond"),
        "startup_cost": plan.get("Startup Cost"),
        "total_cost": plan.get("Total Cost"),
        "estimated_rows": plan.get("Plan Rows"),
        "actual_rows": plan.get("Actual Rows"),
        "actual_loops": plan.get("Actual Loops"),
        "actual_total_time_ms": plan.get("Actual Total Time"),
        "rows_removed_by_filter": plan.get("Rows Removed by Filter"),
        "buffers": _extract_buffers(plan),
        "depth": depth,
    }
    nodes.append(node_info)

    for child in plan.get("Plans", []):
        nodes.extend(collect_plan_nodes(child, depth + 1))

    return nodes

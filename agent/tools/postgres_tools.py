import json
from langchain_core.tools import tool

from agent.database.column_stats import get_column_stats
from agent.database.explain_service import collect_plan_nodes, explain_query_full
from agent.database.index_stats import get_index_stats
from agent.database.plan_analyzer import analyze_plan
from agent.database.query_service import get_most_expensive_queries
from agent.database.sql_validator import SQLValidationError
from agent.database.table_stats import get_table_stats


def _to_json(data: object) -> str:
    return json.dumps(data, default=str, indent=2)


@tool
def tool_get_table_stats(table_name: str) -> str:
    """Retrieve estimated row count, total relation size, and live/dead tuple counts for a public table."""
    try:
        return _to_json(get_table_stats(table_name))
    except SQLValidationError as exc:
        return _to_json({"error": str(exc)})


@tool
def tool_get_column_stats(table_name: str, column_name: str) -> str:
    """Retrieve pg_stats distribution (null_frac, n_distinct, MCVs, frequencies, histogram) for a column."""
    try:
        return _to_json(get_column_stats(table_name, column_name))
    except SQLValidationError as exc:
        return _to_json({"error": str(exc)})


@tool
def tool_get_index_stats(table_name: str) -> str:
    """Retrieve existing index definitions, sizes, validity, and scan/tuple counters for a public table."""
    try:
        return _to_json(get_index_stats(table_name))
    except SQLValidationError as exc:
        return _to_json({"error": str(exc)})


@tool
def tool_explain_query(sql: str) -> str:
    """Run read-only EXPLAIN (FORMAT JSON, SUMMARY) and return flattened plan nodes and observations."""
    try:
        result = explain_query_full(sql, analyze=False, buffers=False)
        nodes = collect_plan_nodes(result["plan"])
        analysis = analyze_plan(nodes)
        return _to_json(
            {
                "is_analyzed": False,
                "planning_time_ms": result.get("planning_time_ms"),
                "execution_time_ms": None,
                "nodes": nodes,
                "observations": analysis["observations"],
                "warnings": analysis["warnings"],
            }
        )
    except SQLValidationError as exc:
        return _to_json({"error": str(exc)})


@tool
def tool_get_workload_stats(limit: int = 5) -> str:
    """Retrieve top expensive queries from pg_stat_statements."""
    stats = get_most_expensive_queries(limit=limit)
    return _to_json([s.model_dump() for s in stats])


DIAGNOSTIC_TOOLS = [
    tool_get_table_stats,
    tool_get_column_stats,
    tool_get_index_stats,
    tool_explain_query,
    tool_get_workload_stats,
]

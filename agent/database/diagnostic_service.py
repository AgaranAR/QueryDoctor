from models.diagnostic_model import (
    BufferUsage,
    ColumnStats,
    DiagnosticReport,
    ExecutionPlanReport,
    IndexStats,
    PlanNode,
    TableStats,
)
from .column_stats import get_column_stats
from .explain_service import collect_plan_nodes, explain_query_full
from .index_stats import get_index_stats
from .plan_analyzer import analyze_plan
from .query_service import find_query_stat_by_sql, get_most_expensive_queries
from .sql_validator import (
    SQLValidationError,
    get_allowed_schema_catalog,
    validate_readonly_sql,
    validate_table_and_columns,
)
from .table_stats import get_table_stats


def _build_plan_report(explain_result: dict) -> ExecutionPlanReport:
    raw_plan = explain_result["plan"]
    raw_nodes = collect_plan_nodes(raw_plan)
    analysis = analyze_plan(raw_nodes)

    plan_nodes: list[PlanNode] = []
    for node in raw_nodes:
        raw_buf = node.get("buffers")
        buf_model = BufferUsage(**raw_buf) if raw_buf is not None else None
        plan_nodes.append(
            PlanNode(
                node_type=node.get("node_type") or "Unknown",
                relation=node.get("relation"),
                alias=node.get("alias"),
                index_name=node.get("index_name"),
                join_type=node.get("join_type"),
                filter=node.get("filter"),
                index_cond=node.get("index_cond"),
                startup_cost=node.get("startup_cost"),
                total_cost=node.get("total_cost"),
                estimated_rows=node.get("estimated_rows"),
                actual_rows=node.get("actual_rows"),
                actual_loops=node.get("actual_loops"),
                actual_total_time_ms=node.get("actual_total_time_ms"),
                rows_removed_by_filter=node.get("rows_removed_by_filter"),
                buffers=buf_model,
                depth=node.get("depth", 0),
            )
        )

    return ExecutionPlanReport(
        is_analyzed=explain_result["is_analyzed"],
        planning_time_ms=explain_result.get("planning_time_ms"),
        execution_time_ms=explain_result.get("execution_time_ms"),
        root_node_type=raw_plan.get("Node Type", "Unknown"),
        total_cost=raw_plan.get("Total Cost"),
        estimated_rows=raw_plan.get("Plan Rows"),
        actual_rows=raw_plan.get("Actual Rows") if explain_result["is_analyzed"] else None,
        nodes=plan_nodes,
        observations=analysis["observations"],
        warnings=analysis["warnings"],
        raw_plan=raw_plan,
    )


def investigate_query(
    sql: str,
    dbname: str | None = None,
    include_analyze: bool = False,
    allow_analyze: bool = False,
    top_workload_limit: int = 5,
) -> DiagnosticReport:
    """Validate a SQL query and gather a structured PostgreSQL diagnostic report.

    Args:
        sql: Read-only SELECT SQL query to investigate.
        dbname: Optional PostgreSQL database name override.
        include_analyze: Whether to run EXPLAIN (ANALYZE, BUFFERS) (requires allow_analyze=True).
        allow_analyze: Explicit sandbox guard for EXPLAIN ANALYZE.
        top_workload_limit: Number of top pg_stat_statements queries to include for context.

    Returns:
        DiagnosticReport containing execution plan, table/column/index stats, and workload stats.
    """
    parsed = validate_readonly_sql(sql)
    if not parsed.tables:
        raise SQLValidationError("Query must reference at least one table in the 'public' schema.")

    catalog = get_allowed_schema_catalog(dbname=dbname)
    for table in parsed.tables:
        validate_table_and_columns(table, catalog=catalog, dbname=dbname)

    explain_result = explain_query_full(
        sql=parsed.normalized_sql,
        analyze=include_analyze,
        buffers=include_analyze,
        dbname=dbname,
        allow_analyze=allow_analyze,
    )
    plan_report = _build_plan_report(explain_result)

    warnings: list[str] = list(plan_report.warnings)
    table_stats_map: dict[str, TableStats] = {}
    index_stats_map: dict[str, list[IndexStats]] = {}
    column_stats_list: list[ColumnStats] = []

    priority_cols = set(parsed.filter_columns + parsed.join_columns + parsed.order_group_columns)
    target_cols = priority_cols or set(parsed.columns)

    for table in parsed.tables:
        raw_t_stats = get_table_stats(table, dbname=dbname)
        if "error" in raw_t_stats:
            warnings.append(raw_t_stats["error"])
        else:
            t_stats = TableStats(**raw_t_stats)
            table_stats_map[table] = t_stats
            if t_stats.estimated_rows > 0 and t_stats.live_rows == 0:
                warnings.append(
                    f"Table '{table}' has estimated_rows={t_stats.estimated_rows} but live_rows=0 "
                    "in pg_stat_user_tables (stats may have been reset; consider running ANALYZE in sandbox)."
                )

        raw_idx_stats = get_index_stats(table, dbname=dbname)
        index_stats_map[table] = [IndexStats(**idx) for idx in raw_idx_stats]

        allowed_cols = catalog.get(table, set())
        cols_to_inspect = sorted(col for col in target_cols if col in allowed_cols)
        for col in cols_to_inspect:
            raw_c_stats = get_column_stats(table, col, dbname=dbname)
            if "error" in raw_c_stats:
                warnings.append(raw_c_stats["error"])
            else:
                column_stats_list.append(
                    ColumnStats(
                        table_name=table,
                        column_name=raw_c_stats["attname"],
                        null_frac=raw_c_stats["null_frac"],
                        n_distinct=raw_c_stats["n_distinct"],
                        most_common_vals=raw_c_stats.get("most_common_vals"),
                        most_common_freqs=raw_c_stats.get("most_common_freqs"),
                        histogram_bounds=raw_c_stats.get("histogram_bounds"),
                    )
                )

    matching_stat = None
    top_queries = []
    try:
        top_queries = get_most_expensive_queries(limit=top_workload_limit, dbname=dbname)
        matching_stat = find_query_stat_by_sql(parsed.normalized_sql, dbname=dbname)
        if matching_stat is None:
            warnings.append(
                "No matching entry found in pg_stat_statements for this exact query shape."
            )
    except Exception as exc:
        warnings.append(f"pg_stat_statements unavailable: {exc}")

    return DiagnosticReport(
        query_text=sql,
        normalized_sql=parsed.normalized_sql,
        referenced_tables=parsed.tables,
        referenced_columns=parsed.columns,
        filter_columns=parsed.filter_columns,
        join_columns=parsed.join_columns,
        order_group_columns=parsed.order_group_columns,
        plan_report=plan_report,
        table_stats=table_stats_map,
        column_stats=column_stats_list,
        index_stats=index_stats_map,
        matching_query_stat=matching_stat,
        top_workload_queries=top_queries,
        warnings=warnings,
    )

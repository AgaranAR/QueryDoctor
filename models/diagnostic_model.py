from typing import Any
from pydantic import BaseModel, Field
from models.query_model import QueryStat


class BufferUsage(BaseModel):
    """Actual PostgreSQL buffer block counters from EXPLAIN (ANALYZE, BUFFERS)."""

    shared_hit_blocks: int | None = None
    shared_read_blocks: int | None = None
    shared_dirtied_blocks: int | None = None
    shared_written_blocks: int | None = None
    temp_read_blocks: int | None = None
    temp_written_blocks: int | None = None


class PlanNode(BaseModel):
    """Structured node extracted from PostgreSQL EXPLAIN (FORMAT JSON)."""

    node_type: str
    relation: str | None = None
    alias: str | None = None
    index_name: str | None = None
    join_type: str | None = None
    filter: str | None = None
    index_cond: str | None = None
    startup_cost: float | None = None
    total_cost: float | None = None
    estimated_rows: float | None = None
    actual_rows: float | None = None
    actual_loops: int | None = None
    actual_total_time_ms: float | None = None
    rows_removed_by_filter: int | None = None
    buffers: BufferUsage | None = None
    depth: int = 0


class ExecutionPlanReport(BaseModel):
    """Execution plan summary distinguishing estimated planner values from actual runtime metrics."""

    is_analyzed: bool = False
    planning_time_ms: float | None = None
    execution_time_ms: float | None = None
    root_node_type: str
    total_cost: float | None = None
    estimated_rows: float | None = None
    actual_rows: float | None = None
    nodes: list[PlanNode] = Field(default_factory=list)
    observations: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    raw_plan: dict[str, Any] = Field(default_factory=dict)


class TableStats(BaseModel):
    """Table-level size and tuple statistics from pg_class and pg_stat_user_tables."""

    table_name: str
    estimated_rows: float
    total_size: str
    live_rows: int
    dead_rows: int


class ColumnStats(BaseModel):
    """Column distribution statistics from pg_stats."""

    table_name: str
    column_name: str
    null_frac: float
    n_distinct: float
    most_common_vals: str | None = None
    most_common_freqs: list[float] | None = None
    histogram_bounds: str | None = None


class IndexStats(BaseModel):
    """Index definition, size, validity, and usage counters."""

    index_name: str
    table_name: str
    index_definition: str
    index_size: str
    index_scans: int
    tuples_read: int
    tuples_fetched: int
    is_valid: bool


class DiagnosticReport(BaseModel):
    """Complete evidence bundle gathered deterministically from PostgreSQL for a SQL query."""

    query_text: str
    normalized_sql: str
    referenced_tables: list[str] = Field(default_factory=list)
    referenced_columns: list[str] = Field(default_factory=list)
    filter_columns: list[str] = Field(default_factory=list)
    join_columns: list[str] = Field(default_factory=list)
    order_group_columns: list[str] = Field(default_factory=list)
    plan_report: ExecutionPlanReport
    table_stats: dict[str, TableStats] = Field(default_factory=dict)
    column_stats: list[ColumnStats] = Field(default_factory=list)
    index_stats: dict[str, list[IndexStats]] = Field(default_factory=dict)
    matching_query_stat: QueryStat | None = None
    top_workload_queries: list[QueryStat] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

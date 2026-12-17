from typing import Literal
from pydantic import BaseModel, Field


class BenchmarkRunSample(BaseModel):
    """Single EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) measurement."""

    run_index: int
    planning_time_ms: float
    execution_time_ms: float
    shared_hit_blocks: int
    shared_read_blocks: int
    temp_read_blocks: int
    temp_written_blocks: int
    root_node_type: str
    actual_rows: float | None = None


class PhaseBenchmarkMetrics(BaseModel):
    """Aggregated measurements across multiple controlled sandbox runs."""

    label: Literal["baseline", "candidate"]
    runs: list[BenchmarkRunSample] = Field(default_factory=list)
    warmup_discarded: bool = True
    median_planning_time_ms: float
    median_execution_time_ms: float
    min_execution_time_ms: float
    max_execution_time_ms: float
    median_shared_hit_blocks: float
    median_shared_read_blocks: float
    median_total_blocks: float
    root_node_type: str
    plan_node_types: list[str] = Field(default_factory=list)
    actual_rows: float | None = None


class BenchmarkComparison(BaseModel):
    """Before/after comparison between baseline and validated candidate index in sandbox."""

    sandbox_database: str
    query_sql: str
    candidate_index_name: str
    candidate_sql: str
    baseline: PhaseBenchmarkMetrics
    candidate: PhaseBenchmarkMetrics
    execution_time_delta_ms: float
    execution_time_improvement_pct: float
    total_blocks_delta: float
    total_blocks_reduction_pct: float
    plan_changed: bool
    verdict: Literal["improved", "degraded", "no_significant_change", "inconclusive"]
    summary: str
    limitations: list[str] = Field(default_factory=list)

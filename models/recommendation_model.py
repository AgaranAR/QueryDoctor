from typing import Literal
from pydantic import BaseModel, Field

OptimizationKind = Literal[
    "create_index",
    "query_rewrite",
    "statistics_update",
    "no_change_needed",
    "other",
]


class IndexCandidate(BaseModel):
    """Structured representation of a proposed PostgreSQL index."""

    table_name: str = Field(..., description="Target public table name.")
    columns: list[str] = Field(..., min_length=1, description="Ordered key columns for the index.")
    index_method: Literal["btree", "hash", "gin", "gist", "brin"] = "btree"
    where_clause: str | None = Field(
        default=None,
        description="Optional partial-index predicate (without the WHERE keyword).",
    )
    include_columns: list[str] = Field(
        default_factory=list,
        description="Optional non-key INCLUDE columns for index-only scans.",
    )
    candidate_sql: str = Field(
        ...,
        description="Proposed CREATE INDEX SQL statement for deterministic validation.",
    )


class OptimizationRecommendation(BaseModel):
    """Evidence-backed database optimization recommendation."""

    title: str
    kind: OptimizationKind
    rationale: str = Field(
        ...,
        description="Detailed explanation citing plan nodes, row counts, column distribution, and existing indexes.",
    )
    expected_impact: str
    trade_offs_and_risks: list[str] = Field(default_factory=list)
    confidence: Literal["high", "medium", "low"]
    limitations: list[str] = Field(default_factory=list)
    index_candidate: IndexCandidate | None = None


class AgentAnalysisOutput(BaseModel):
    """Structured diagnostic interpretation and recommendations produced by Gemini."""

    plan_interpretation: str
    root_causes: list[str] = Field(default_factory=list)
    existing_index_assessment: str = Field(
        ...,
        description="Assessment of whether existing indexes on the referenced tables help or fail for this query.",
    )
    recommendations: list[OptimizationRecommendation] = Field(default_factory=list)
    primary_candidate_index: IndexCandidate | None = None
    overall_confidence: Literal["high", "medium", "low"]
    limitations: list[str] = Field(default_factory=list)

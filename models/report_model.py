from typing import Literal
from pydantic import BaseModel, Field

from models.benchmark_model import BenchmarkComparison
from models.diagnostic_model import DiagnosticReport
from models.recommendation_model import AgentAnalysisOutput
from models.validation_model import ValidationResult


class HumanApprovalRecord(BaseModel):
    """Tracks human-in-the-loop review before any production schema change."""

    status: Literal[
        "pending_human_approval",
        "approved",
        "rejected",
        "not_applicable",
    ] = "not_applicable"
    reviewed_by: str | None = None
    reviewed_at_utc: str | None = None
    decision_note: str | None = None
    applied_to_primary: bool = False


class FinalOptimizationReport(BaseModel):
    """Complete auditable output of an end-to-end QueryDoctor optimization run."""

    run_id: str
    timestamp_utc: str
    query_text: str
    diagnostic_report: DiagnosticReport | None = None
    agent_analysis: AgentAnalysisOutput | None = None
    validation_result: ValidationResult | None = None
    benchmark_comparison: BenchmarkComparison | None = None
    outcome_status: Literal[
        "improved",
        "degraded",
        "no_significant_change",
        "inconclusive",
        "rejected_by_validator",
        "no_index_proposed",
        "failed",
    ]
    human_approval: HumanApprovalRecord = Field(default_factory=HumanApprovalRecord)
    summary: str
    error: str | None = None

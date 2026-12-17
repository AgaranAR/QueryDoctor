from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import uuid

from agent.audit.audit_logger import save_audit_report
from agent.benchmark.sandbox_benchmark import run_sandbox_benchmark
from agent.graph.query_doctor_graph import create_query_doctor_graph
from agent.validation.index_validator import validate_index_candidate
from models.recommendation_model import AgentAnalysisOutput, IndexCandidate
from models.report_model import FinalOptimizationReport, HumanApprovalRecord


def _extract_candidate_index(analysis: AgentAnalysisOutput | None) -> IndexCandidate | None:
    if analysis is None:
        return None
    if analysis.primary_candidate_index is not None:
        return analysis.primary_candidate_index
    for rec in analysis.recommendations:
        if rec.kind == "create_index" and rec.index_candidate is not None:
            return rec.index_candidate
    return None


def optimize_query(
    sql_query: str,
    dbname: str | None = None,
    num_benchmark_runs: int = 5,
    reset_sandbox: bool = False,
    graph_app: Any | None = None,
    audit_dir: Path | None = None,
) -> FinalOptimizationReport:
    """Run the complete QueryDoctor workflow: Diagnose -> Reason -> Validate -> Benchmark -> Audit.

    Never applies schema changes to the primary database; approved candidates are staged as
    pending_human_approval in the audit trail.
    """
    run_id = uuid.uuid4().hex[:12]
    timestamp_utc = datetime.now(timezone.utc).isoformat()

    app = graph_app if graph_app is not None else create_query_doctor_graph()
    graph_state = app.invoke(
        {
            "sql_query": sql_query,
            "dbname": dbname,
            "messages": [],
            "diagnostic_report": None,
            "tool_iterations": 0,
            "analysis_output": None,
            "error": None,
        }
    )

    diag_report = graph_state.get("diagnostic_report")
    analysis: AgentAnalysisOutput | None = graph_state.get("analysis_output")
    err = graph_state.get("error")

    if err or analysis is None:
        report = FinalOptimizationReport(
            run_id=run_id,
            timestamp_utc=timestamp_utc,
            query_text=sql_query,
            diagnostic_report=diag_report,
            agent_analysis=analysis,
            outcome_status="failed",
            human_approval=HumanApprovalRecord(status="not_applicable"),
            summary=err or "Agent did not produce an analysis output.",
            error=err or "Missing analysis output",
        )
        save_audit_report(report, audit_dir=audit_dir)
        return report

    candidate = _extract_candidate_index(analysis)
    if candidate is None:
        report = FinalOptimizationReport(
            run_id=run_id,
            timestamp_utc=timestamp_utc,
            query_text=sql_query,
            diagnostic_report=diag_report,
            agent_analysis=analysis,
            outcome_status="no_index_proposed",
            human_approval=HumanApprovalRecord(status="not_applicable"),
            summary="No candidate index proposed; see agent_analysis.recommendations for details.",
        )
        save_audit_report(report, audit_dir=audit_dir)
        return report

    validation = validate_index_candidate(candidate, dbname=dbname)
    if not validation.is_valid:
        report = FinalOptimizationReport(
            run_id=run_id,
            timestamp_utc=timestamp_utc,
            query_text=sql_query,
            diagnostic_report=diag_report,
            agent_analysis=analysis,
            validation_result=validation,
            outcome_status="rejected_by_validator",
            human_approval=HumanApprovalRecord(status="not_applicable"),
            summary=(
                "Candidate index rejected by deterministic validator: "
                + "; ".join(validation.rejection_reasons)
            ),
        )
        save_audit_report(report, audit_dir=audit_dir)
        return report

    benchmark = run_sandbox_benchmark(
        query_sql=sql_query,
        validation=validation,
        num_runs=num_benchmark_runs,
        cleanup_index=True,
        reset_sandbox=reset_sandbox,
    )

    approval_status = (
        "pending_human_approval" if benchmark.verdict == "improved" else "not_applicable"
    )
    report = FinalOptimizationReport(
        run_id=run_id,
        timestamp_utc=timestamp_utc,
        query_text=sql_query,
        diagnostic_report=diag_report,
        agent_analysis=analysis,
        validation_result=validation,
        benchmark_comparison=benchmark,
        outcome_status=benchmark.verdict,
        human_approval=HumanApprovalRecord(status=approval_status),
        summary=benchmark.summary,
    )
    save_audit_report(report, audit_dir=audit_dir)
    return report

import json
import os
from dotenv import load_dotenv
from langchain_core.messages import AIMessage
import pytest

from agent.audit.audit_logger import record_human_decision
from agent.graph.query_doctor_graph import create_query_doctor_graph
from agent.pipeline import optimize_query
from models.recommendation_model import (
    AgentAnalysisOutput,
    IndexCandidate,
    OptimizationRecommendation,
)

load_dotenv(override=False)


class _StubChatLLM:
    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        return AIMessage(content="Evidence sufficient.")


class _StubStructuredLLM:
    def __init__(self, output: AgentAnalysisOutput):
        self._output = output

    def invoke(self, messages):
        return self._output


def test_pipeline_rejects_unsafe_sql_and_audits(tmp_path):
    app = create_query_doctor_graph(
        llm=_StubChatLLM(),
        structured_llm=_StubStructuredLLM(
            AgentAnalysisOutput(
                plan_interpretation="n/a",
                existing_index_assessment="n/a",
                overall_confidence="low",
            )
        ),
    )
    report = optimize_query("DROP TABLE orders", graph_app=app, audit_dir=tmp_path)
    assert report.outcome_status == "failed"
    assert report.error is not None
    assert (tmp_path / f"{report.run_id}.json").exists()
    assert (tmp_path / "audit_trail.jsonl").exists()


def test_pipeline_blocks_duplicate_index_before_sandbox(tmp_path):
    dup_candidate = IndexCandidate(
        table_name="orders",
        columns=["status"],
        index_method="btree",
        candidate_sql="CREATE INDEX idx_dup ON orders (status)",
    )
    analysis = AgentAnalysisOutput(
        plan_interpretation="Bitmap scan on orders.",
        root_causes=["Testing duplicate index rejection."],
        existing_index_assessment="idx_orders_status already exists.",
        recommendations=[
            OptimizationRecommendation(
                title="Duplicate status index",
                kind="create_index",
                rationale="Test duplicate rejection.",
                expected_impact="None",
                confidence="low",
                index_candidate=dup_candidate,
            )
        ],
        primary_candidate_index=dup_candidate,
        overall_confidence="low",
    )
    app = create_query_doctor_graph(
        llm=_StubChatLLM(),
        structured_llm=_StubStructuredLLM(analysis),
    )

    report = optimize_query(
        "SELECT * FROM orders WHERE status = 'PENDING'",
        graph_app=app,
        audit_dir=tmp_path,
    )
    assert report.outcome_status == "rejected_by_validator"
    assert report.validation_result is not None
    assert report.validation_result.is_valid is False
    assert report.benchmark_comparison is None
    assert report.human_approval.status == "not_applicable"


def test_pipeline_handles_no_index_proposed(tmp_path):
    analysis = AgentAnalysisOutput(
        plan_interpretation="Already uses idx_orders_status via Bitmap Index Scan.",
        root_causes=["Query is already well-indexed for selective status='PENDING' (2%)."],
        existing_index_assessment="idx_orders_status is valid and actively chosen by planner.",
        recommendations=[
            OptimizationRecommendation(
                title="No new index needed",
                kind="no_change_needed",
                rationale="Selective 2% predicate already uses idx_orders_status.",
                expected_impact="None",
                confidence="high",
            )
        ],
        primary_candidate_index=None,
        overall_confidence="high",
    )
    app = create_query_doctor_graph(
        llm=_StubChatLLM(),
        structured_llm=_StubStructuredLLM(analysis),
    )

    report = optimize_query(
        "SELECT * FROM orders WHERE status = 'PENDING'",
        graph_app=app,
        audit_dir=tmp_path,
    )
    assert report.outcome_status == "no_index_proposed"
    assert report.human_approval.status == "not_applicable"


@pytest.mark.skipif(
    not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")),
    reason="GEMINI_API_KEY not configured",
)
def test_end_to_end_live_gemini_validate_benchmark_and_audit(tmp_path):
    report = optimize_query(
        "SELECT * FROM orders WHERE customer_id = 42",
        num_benchmark_runs=5,
        audit_dir=tmp_path,
    )
    assert report.error is None
    assert report.agent_analysis is not None
    assert report.validation_result is not None
    assert report.validation_result.is_valid is True
    assert report.benchmark_comparison is not None
    assert report.outcome_status == "improved"
    assert report.human_approval.status == "pending_human_approval"

    approved = record_human_decision(
        run_id=report.run_id,
        approved=True,
        reviewer="interview_demo",
        decision_note="Verified >90% improvement in sandbox",
        audit_dir=tmp_path,
    )
    assert approved.human_approval.status == "approved"
    saved = json.loads((tmp_path / f"{report.run_id}.json").read_text(encoding="utf-8"))
    assert saved["human_approval"]["status"] == "approved"

import os
from dotenv import load_dotenv
from langchain_core.messages import AIMessage
import pytest

from agent.graph.query_doctor_graph import create_query_doctor_graph, run_query_investigation
from models.recommendation_model import (
    AgentAnalysisOutput,
    IndexCandidate,
    OptimizationRecommendation,
)

load_dotenv(override=False)


class _FakeToolCallingLLM:
    def __init__(self, responses: list[AIMessage]):
        self._responses = list(responses)
        self.calls = 0

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        return self._responses[idx]


class _FakeStructuredLLM:
    def __init__(self, output: AgentAnalysisOutput):
        self._output = output
        self.calls = 0

    def invoke(self, messages):
        self.calls += 1
        return self._output


def _sample_analysis_output() -> AgentAnalysisOutput:
    candidate = IndexCandidate(
        table_name="orders",
        columns=["customer_id"],
        index_method="btree",
        candidate_sql="CREATE INDEX idx_orders_customer_id ON orders (customer_id)",
    )
    return AgentAnalysisOutput(
        plan_interpretation="Parallel Seq Scan on orders filtering customer_id = 42.",
        root_causes=["No index exists on orders(customer_id); existing idx_orders_status covers status only."],
        existing_index_assessment="orders_pkey (id) and idx_orders_status (status) do not match customer_id.",
        recommendations=[
            OptimizationRecommendation(
                title="Create B-tree index on orders(customer_id)",
                kind="create_index",
                rationale="customer_id has n_distinct=9976 across 500,000 rows (~50 rows per customer).",
                expected_impact="Replaces 500k-row parallel sequential scan with selective index lookup.",
                trade_offs_and_risks=["Adds write overhead on INSERT/UPDATE/DELETE and index storage."],
                confidence="high",
                limitations=["Estimated plan only; must verify in isolated sandbox with EXPLAIN ANALYZE."],
                index_candidate=candidate,
            )
        ],
        primary_candidate_index=candidate,
        overall_confidence="high",
        limitations=["Requires Phase 3 validation and Phase 4 sandbox benchmarking."],
    )


def test_graph_blocks_unsafe_sql_before_calling_llm():
    fake_llm = _FakeToolCallingLLM([AIMessage(content="should not be called")])
    fake_structured = _FakeStructuredLLM(_sample_analysis_output())
    app = create_query_doctor_graph(llm=fake_llm, structured_llm=fake_structured)

    result = app.invoke(
        {
            "sql_query": "DELETE FROM orders WHERE id = 1",
            "dbname": None,
            "messages": [],
            "diagnostic_report": None,
            "tool_iterations": 0,
            "analysis_output": None,
            "error": None,
        }
    )

    assert result["error"] is not None
    assert "SQL validation failed" in result["error"]
    assert fake_llm.calls == 0
    assert fake_structured.calls == 0


def test_graph_executes_tool_call_and_returns_structured_output():
    tool_call_msg = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "tool_get_index_stats",
                "args": {"table_name": "orders"},
                "id": "call_1",
                "type": "tool_call",
            }
        ],
    )
    done_msg = AIMessage(content="Diagnostic inspection complete.")

    fake_llm = _FakeToolCallingLLM([tool_call_msg, done_msg])
    fake_structured = _FakeStructuredLLM(_sample_analysis_output())
    app = create_query_doctor_graph(llm=fake_llm, structured_llm=fake_structured)

    result = app.invoke(
        {
            "sql_query": "SELECT * FROM orders WHERE customer_id = 42",
            "dbname": None,
            "messages": [],
            "diagnostic_report": None,
            "tool_iterations": 0,
            "analysis_output": None,
            "error": None,
        }
    )

    assert result["error"] is None
    assert result["diagnostic_report"] is not None
    assert fake_llm.calls == 2
    assert fake_structured.calls == 1
    assert isinstance(result["analysis_output"], AgentAnalysisOutput)
    assert result["analysis_output"].primary_candidate_index.columns == ["customer_id"]


def test_graph_caps_tool_iterations():
    infinite_tool_call = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "tool_get_table_stats",
                "args": {"table_name": "orders"},
                "id": "call_loop",
                "type": "tool_call",
            }
        ],
    )
    fake_llm = _FakeToolCallingLLM([infinite_tool_call, infinite_tool_call, infinite_tool_call])
    fake_structured = _FakeStructuredLLM(_sample_analysis_output())
    app = create_query_doctor_graph(
        llm=fake_llm,
        structured_llm=fake_structured,
        max_tool_iterations=1,
    )

    result = app.invoke(
        {
            "sql_query": "SELECT * FROM orders WHERE customer_id = 42",
            "dbname": None,
            "messages": [],
            "diagnostic_report": None,
            "tool_iterations": 0,
            "analysis_output": None,
            "error": None,
        }
    )

    assert result["error"] is None
    assert result["tool_iterations"] == 2
    assert fake_structured.calls == 1


@pytest.mark.skipif(
    not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")),
    reason="GEMINI_API_KEY not configured in environment/.env",
)
def test_live_gemini_query_investigation():
    result = run_query_investigation("SELECT * FROM orders WHERE customer_id = 42")
    assert result["error"] is None
    assert result["analysis_output"] is not None
    assert len(result["analysis_output"].recommendations) >= 1

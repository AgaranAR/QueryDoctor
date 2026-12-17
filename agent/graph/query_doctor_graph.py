import os
from typing import Annotated, Any, Callable, Literal, TypedDict

from dotenv import load_dotenv
from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from agent.database.diagnostic_service import investigate_query
from agent.database.sql_validator import SQLValidationError
from agent.tools.postgres_tools import DIAGNOSTIC_TOOLS
from models.diagnostic_model import DiagnosticReport
from models.recommendation_model import AgentAnalysisOutput

load_dotenv(override=False)

_SYSTEM_PROMPT = """You are QueryDoctor, a senior PostgreSQL performance engineer.
You analyze SQL queries strictly using verified diagnostic evidence from PostgreSQL tools.

Rules:
1. NEVER fabricate metrics, execution times, row counts, or buffer counts.
   If `is_analyzed` is false, explicitly note that execution time and actual rows are NOT yet measured and require sandbox EXPLAIN ANALYZE verification.
2. Always assess EXISTING indexes before proposing a new one. Explain why existing indexes are used, under-selective, or unusable for the query.
3. Use column statistics (n_distinct, MCVs, frequencies, histogram_bounds) and table size to justify recommendations.
4. Keep recommendations concrete and testable. When proposing a new index, populate `index_candidate` (and `primary_candidate_index`) with exact table_name, ordered columns, index_method, optional where_clause/include_columns, and a valid `CREATE INDEX ...` statement.
5. State confidence, limitations, and write/storage trade-offs clearly.
"""


class QueryDoctorState(TypedDict):
    """State passed through the QueryDoctor LangGraph workflow."""

    sql_query: str
    dbname: str | None
    messages: Annotated[list[AnyMessage], add_messages]
    diagnostic_report: DiagnosticReport | None
    tool_iterations: int
    analysis_output: AgentAnalysisOutput | None
    error: str | None


def build_gemini_llm(model_name: str | None = None) -> ChatGoogleGenerativeAI:
    """Create a configured Gemini chat model using environment variables."""
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Add GEMINI_API_KEY=<your_key> to .env or environment variables."
        )
    resolved_model = model_name or os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    return ChatGoogleGenerativeAI(
        model=resolved_model,
        google_api_key=api_key,
    )


def _format_report_for_prompt(report: DiagnosticReport) -> str:
    compact = report.model_dump_json(
        indent=2,
        exclude={"plan_report": {"raw_plan"}},
    )
    return (
        "Baseline PostgreSQL DiagnosticReport (collected deterministically):\n"
        f"```json\n{compact}\n```\n\n"
        "Inspect whether any additional columns, joined tables, or workload stats are needed. "
        "If you have enough evidence, do not call more tools and proceed directly to final analysis."
    )


def create_query_doctor_graph(
    llm: Any | None = None,
    structured_llm: Any | None = None,
    max_tool_iterations: int = 4,
    tool_runner: Callable[..., Any] | None = None,
):
    """Compile the LangGraph workflow for SQL investigation and optimization reasoning.

    Args:
        llm: Optional chat model instance (defaults to Gemini via build_gemini_llm()).
        structured_llm: Optional structured-output model override for testing.
        max_tool_iterations: Safety cap on diagnostic tool-calling loops.
        tool_runner: Optional replacement for ToolNode in unit tests.
    """

    def validate_and_baseline_node(state: QueryDoctorState) -> dict[str, Any]:
        try:
            report = investigate_query(
                sql=state["sql_query"],
                dbname=state.get("dbname"),
                include_analyze=False,
            )
            prompt_msg = HumanMessage(content=_format_report_for_prompt(report))
            return {
                "diagnostic_report": report,
                "messages": [SystemMessage(content=_SYSTEM_PROMPT), prompt_msg],
                "tool_iterations": 0,
                "error": None,
            }
        except SQLValidationError as exc:
            return {"error": f"SQL validation failed: {exc}"}
        except Exception as exc:
            return {"error": f"Diagnostic collection failed: {exc}"}

    def route_after_baseline(state: QueryDoctorState) -> Literal["investigator", "__end__"]:
        if state.get("error"):
            return END
        return "investigator"

    def investigator_agent_node(state: QueryDoctorState) -> dict[str, Any]:
        try:
            base_llm = llm if llm is not None else build_gemini_llm()
            llm_with_tools = base_llm.bind_tools(DIAGNOSTIC_TOOLS)
            response = llm_with_tools.invoke(state["messages"])
            return {
                "messages": [response],
                "tool_iterations": state.get("tool_iterations", 0) + 1,
            }
        except Exception as exc:
            return {"error": f"LLM investigation failed: {exc}"}

    def route_after_investigator(
        state: QueryDoctorState,
    ) -> Literal["tools", "synthesize", "__end__"]:
        if state.get("error"):
            return END
        last_msg = state["messages"][-1]
        tool_calls = getattr(last_msg, "tool_calls", None)
        if tool_calls and state.get("tool_iterations", 0) <= max_tool_iterations:
            return "tools"
        return "synthesize"

    def synthesize_recommendation_node(state: QueryDoctorState) -> dict[str, Any]:
        try:
            if structured_llm is not None:
                s_llm = structured_llm
            else:
                base_llm = llm if llm is not None else build_gemini_llm()
                s_llm = base_llm.with_structured_output(AgentAnalysisOutput)

            synthesis_prompt = HumanMessage(
                content=(
                    "Produce the final structured AgentAnalysisOutput JSON based ONLY on the "
                    "collected DiagnosticReport and tool outputs above."
                )
            )
            result = s_llm.invoke([*state["messages"], synthesis_prompt])
            if not isinstance(result, AgentAnalysisOutput):
                result = AgentAnalysisOutput.model_validate(result)
            return {"analysis_output": result}
        except Exception as exc:
            return {"error": f"Recommendation synthesis failed: {exc}"}

    graph = StateGraph(QueryDoctorState)
    graph.add_node("baseline", validate_and_baseline_node)
    graph.add_node("investigator", investigator_agent_node)
    graph.add_node("tools", tool_runner if tool_runner is not None else ToolNode(DIAGNOSTIC_TOOLS))
    graph.add_node("synthesize", synthesize_recommendation_node)

    graph.add_edge(START, "baseline")
    graph.add_conditional_edges(
        "baseline",
        route_after_baseline,
        {"investigator": "investigator", END: END},
    )
    graph.add_conditional_edges(
        "investigator",
        route_after_investigator,
        {"tools": "tools", "synthesize": "synthesize", END: END},
    )
    graph.add_edge("tools", "investigator")
    graph.add_edge("synthesize", END)

    return graph.compile()


def run_query_investigation(sql_query: str, dbname: str | None = None) -> QueryDoctorState:
    """Execute the complete Phase 2 diagnostic + LLM reasoning workflow for a SQL query."""
    app = create_query_doctor_graph()
    initial_state: QueryDoctorState = {
        "sql_query": sql_query,
        "dbname": dbname,
        "messages": [],
        "diagnostic_report": None,
        "tool_iterations": 0,
        "analysis_output": None,
        "error": None,
    }
    return app.invoke(initial_state)

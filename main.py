import argparse
import sys

from agent.audit.audit_logger import record_human_decision
from agent.database.query_service import get_most_expensive_queries
from agent.pipeline import optimize_query


def show_workload(limit: int = 5) -> None:
    queries = get_most_expensive_queries(limit)
    for query in queries:
        print("-" * 60)
        print("Query ID:", query.query_id)
        print("SQL:", query.query_text)
        print("Calls:", query.calls)
        print("Total execution:", round(query.total_exec_time, 2), "ms")
        print("Average execution:", round(query.mean_exec_time, 2), "ms")
        print("Workload share:", round(query.workload_pct, 2), "%")


def run_investigate_cli(sql: str, runs: int = 5, reset_sandbox: bool = False) -> int:
    print("=" * 72)
    print("QUERYDOCTOR — SQL PERFORMANCE INVESTIGATION")
    print("=" * 72)
    print("Query:", sql)

    report = optimize_query(sql_query=sql, num_benchmark_runs=runs, reset_sandbox=reset_sandbox)

    print(f"\nRun ID: {report.run_id}")
    print(f"Outcome: {report.outcome_status.upper()}")

    if report.error:
        print(f"Error: {report.error}")
        return 1

    if report.diagnostic_report:
        pr = report.diagnostic_report.plan_report
        print(
            f"\n[1] Baseline Plan (is_analyzed={pr.is_analyzed}): "
            f"{pr.root_node_type} | Total Cost={pr.total_cost} | Est Rows={pr.estimated_rows}"
        )
        for obs in pr.observations:
            print(f"    - {obs}")

    if report.agent_analysis:
        aa = report.agent_analysis
        print(f"\n[2] Gemini Root-Cause Analysis (Confidence: {aa.overall_confidence}):")
        print(f"    Plan Interpretation: {aa.plan_interpretation}")
        print(f"    Existing Index Assessment: {aa.existing_index_assessment}")
        for rc in aa.root_causes:
            print(f"    - Root Cause: {rc}")
        for rec in aa.recommendations:
            print(f"    * Recommendation ({rec.kind}): {rec.title}")
            print(f"      Rationale: {rec.rationale}")
            if rec.trade_offs_and_risks:
                print(f"      Trade-offs: {', '.join(rec.trade_offs_and_risks)}")

    if report.validation_result:
        vr = report.validation_result
        print(f"\n[3] Deterministic Validator: {vr.status.upper()}")
        if vr.is_valid:
            print(f"    Canonical SQL: {vr.canonical_sql}")
        else:
            for reason in vr.rejection_reasons:
                print(f"    - Rejected: {reason}")

    if report.benchmark_comparison:
        bc = report.benchmark_comparison
        print(f"\n[4] Sandbox Benchmark ({bc.sandbox_database}):")
        print(
            f"    Baseline median:  {bc.baseline.median_execution_time_ms} ms | "
            f"blocks={bc.baseline.median_total_blocks} | plan={' -> '.join(bc.baseline.plan_node_types)}"
        )
        print(
            f"    Candidate median: {bc.candidate.median_execution_time_ms} ms | "
            f"blocks={bc.candidate.median_total_blocks} | plan={' -> '.join(bc.candidate.plan_node_types)}"
        )
        print(
            f"    Delta: {bc.execution_time_improvement_pct:+.2f}% latency | "
            f"{bc.total_blocks_reduction_pct:+.2f}% buffer blocks"
        )

    print(f"\n[5] Human Approval Status: {report.human_approval.status}")
    if report.human_approval.status == "pending_human_approval" and report.validation_result:
        print(
            f"    To approve in audit log: python main.py approve {report.run_id} --reviewer <name>\n"
            f"    Approved DDL (for manual production rollout): {report.validation_result.canonical_sql}"
        )

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="QueryDoctor PostgreSQL Optimization Agent")
    subparsers = parser.add_subparsers(dest="command")

    workload_p = subparsers.add_parser("workload", help="Show top pg_stat_statements queries")
    workload_p.add_argument("--limit", type=int, default=5)

    inv_p = subparsers.add_parser("investigate", help="Investigate, validate, and benchmark a SQL query")
    inv_p.add_argument("sql", help="Read-only SELECT query to investigate")
    inv_p.add_argument("--runs", type=int, default=5, help="Benchmark runs per phase (default: 5)")
    inv_p.add_argument("--reset-sandbox", action="store_true", help="Recreate sandbox DB from primary")

    app_p = subparsers.add_parser("approve", help="Approve a benchmarked recommendation in audit log")
    app_p.add_argument("run_id")
    app_p.add_argument("--reviewer", required=True)
    app_p.add_argument("--note", default=None)

    rej_p = subparsers.add_parser("reject", help="Reject a recommendation in audit log")
    rej_p.add_argument("run_id")
    rej_p.add_argument("--reviewer", required=True)
    rej_p.add_argument("--note", default=None)

    args = parser.parse_args()

    if args.command is None or args.command == "workload":
        limit = getattr(args, "limit", 5)
        show_workload(limit=limit)
        return 0
    if args.command == "investigate":
        return run_investigate_cli(args.sql, runs=args.runs, reset_sandbox=args.reset_sandbox)
    if args.command in ("approve", "reject"):
        updated = record_human_decision(
            run_id=args.run_id,
            approved=(args.command == "approve"),
            reviewer=args.reviewer,
            decision_note=args.note,
        )
        print(f"Updated run {updated.run_id}: human_approval={updated.human_approval.status}")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())

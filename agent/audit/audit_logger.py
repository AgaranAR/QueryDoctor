import json
from datetime import datetime, timezone
from pathlib import Path

from models.report_model import FinalOptimizationReport

_DEFAULT_AUDIT_DIR = Path(__file__).resolve().parents[2] / "audit_logs"


def save_audit_report(
    report: FinalOptimizationReport,
    audit_dir: Path | None = None,
) -> Path:
    """Persist a full JSON audit record and append a summary entry to audit_trail.jsonl."""
    target_dir = audit_dir or _DEFAULT_AUDIT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    run_file = target_dir / f"{report.run_id}.json"
    run_file.write_text(report.model_dump_json(indent=2), encoding="utf-8")

    summary_entry = {
        "run_id": report.run_id,
        "timestamp_utc": report.timestamp_utc,
        "query_text": report.query_text,
        "outcome_status": report.outcome_status,
        "human_approval_status": report.human_approval.status,
        "candidate_sql": (
            report.validation_result.canonical_sql if report.validation_result else None
        ),
        "summary": report.summary,
    }
    trail_file = target_dir / "audit_trail.jsonl"
    with trail_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(summary_entry) + "\n")

    return run_file


def record_human_decision(
    run_id: str,
    approved: bool,
    reviewer: str,
    decision_note: str | None = None,
    audit_dir: Path | None = None,
) -> FinalOptimizationReport:
    """Record a human approval or rejection decision in the audit trail for a run."""
    target_dir = audit_dir or _DEFAULT_AUDIT_DIR
    run_file = target_dir / f"{run_id}.json"
    if not run_file.exists():
        raise FileNotFoundError(f"Audit record not found for run_id='{run_id}'.")

    report = FinalOptimizationReport.model_validate_json(run_file.read_text(encoding="utf-8"))
    report.human_approval.status = "approved" if approved else "rejected"
    report.human_approval.reviewed_by = reviewer
    report.human_approval.reviewed_at_utc = datetime.now(timezone.utc).isoformat()
    report.human_approval.decision_note = decision_note

    save_audit_report(report, audit_dir=target_dir)
    return report

import pytest

from agent.benchmark.sandbox_benchmark import ensure_sandbox_database, run_sandbox_benchmark
from agent.validation.index_validator import validate_index_candidate
from models.recommendation_model import IndexCandidate


def test_sandbox_benchmark_rejects_invalid_candidate():
    rejected = validate_index_candidate("CREATE INDEX idx_dup ON orders (status)")
    assert rejected.is_valid is False
    with pytest.raises(ValueError, match="Cannot benchmark"):
        run_sandbox_benchmark("SELECT * FROM orders WHERE status = 'PENDING'", rejected)


def test_sandbox_benchmark_improves_customer_id_lookup():
    sandbox_db = ensure_sandbox_database()
    assert sandbox_db == "querydoctor_sandbox"

    candidate = IndexCandidate(
        table_name="orders",
        columns=["customer_id"],
        index_method="btree",
        candidate_sql="CREATE INDEX idx_orders_customer_id ON orders (customer_id)",
    )
    validation = validate_index_candidate(candidate)
    assert validation.is_valid is True

    comparison = run_sandbox_benchmark(
        query_sql="SELECT * FROM orders WHERE customer_id = 42",
        validation=validation,
        num_runs=5,
        cleanup_index=True,
    )

    assert comparison.verdict == "improved"
    assert comparison.plan_changed is True
    assert comparison.execution_time_improvement_pct > 50.0
    assert comparison.candidate.median_execution_time_ms < comparison.baseline.median_execution_time_ms
    assert comparison.candidate.median_total_blocks < comparison.baseline.median_total_blocks
    assert comparison.baseline.actual_rows == comparison.candidate.actual_rows

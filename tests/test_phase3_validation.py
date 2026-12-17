import pytest

from agent.validation.index_validator import validate_index_candidate
from models.recommendation_model import IndexCandidate


def test_valid_index_candidate_approved_for_sandbox():
    candidate = IndexCandidate(
        table_name="orders",
        columns=["customer_id"],
        index_method="btree",
        candidate_sql="CREATE INDEX idx_orders_customer_id ON orders (customer_id)",
    )
    res = validate_index_candidate(candidate)
    assert res.is_valid is True
    assert res.status == "approved_for_sandbox"
    assert res.canonical_index_name == "qd_idx_orders_customer_id"
    assert res.canonical_sql == "CREATE INDEX qd_idx_orders_customer_id ON public.orders USING btree (customer_id)"
    assert "idx_orders_status" in res.existing_indexes_checked


def test_duplicate_existing_index_rejected():
    candidate = IndexCandidate(
        table_name="orders",
        columns=["status"],
        index_method="btree",
        candidate_sql="CREATE INDEX idx_orders_status_new ON orders (status)",
    )
    res = validate_index_candidate(candidate)
    assert res.is_valid is False
    assert res.status == "rejected"
    assert any("Duplicate of existing index 'idx_orders_status'" in r for r in res.rejection_reasons)


def test_left_prefix_redundant_index_rejected():
    fake_existing = [
        {
            "index_name": "idx_orders_cust_created",
            "table_name": "orders",
            "index_definition": "CREATE INDEX idx_orders_cust_created ON public.orders USING btree (customer_id, created_at)",
            "index_size": "10 MB",
            "index_scans": 5,
            "tuples_read": 100,
            "tuples_fetched": 50,
            "is_valid": True,
        }
    ]
    candidate = IndexCandidate(
        table_name="orders",
        columns=["customer_id"],
        index_method="btree",
        candidate_sql="CREATE INDEX idx_orders_cust ON orders (customer_id)",
    )
    res = validate_index_candidate(candidate, existing_indexes=fake_existing)
    assert res.is_valid is False
    assert any("Redundant with existing index 'idx_orders_cust_created'" in r for r in res.rejection_reasons)


def test_rejects_unknown_table_and_columns():
    res_bad_table = validate_index_candidate("CREATE INDEX idx_x ON ghost_table (id)")
    assert res_bad_table.is_valid is False

    res_bad_col = validate_index_candidate("CREATE INDEX idx_x ON orders (nonexistent_col)")
    assert res_bad_col.is_valid is False


def test_rejects_unsafe_or_smuggled_candidates():
    assert validate_index_candidate("DROP TABLE orders").is_valid is False
    assert validate_index_candidate("CREATE UNIQUE INDEX idx_u ON orders (customer_id)").is_valid is False
    assert validate_index_candidate("CREATE INDEX CONCURRENTLY idx_c ON orders (customer_id)").is_valid is False

    # Structured fields claim (customer_id), but candidate_sql tries to smuggle (total_amount)
    smuggled = IndexCandidate(
        table_name="orders",
        columns=["customer_id"],
        index_method="btree",
        candidate_sql="CREATE INDEX idx_evil ON orders (total_amount)",
    )
    res_smuggled = validate_index_candidate(smuggled)
    assert res_smuggled.is_valid is False
    assert any("do not match" in r for r in res_smuggled.rejection_reasons)


def test_valid_partial_index_approved():
    candidate = IndexCandidate(
        table_name="orders",
        columns=["created_at"],
        index_method="btree",
        where_clause="status = 'PENDING'",
        candidate_sql="CREATE INDEX idx_orders_pending_created ON orders (created_at) WHERE status = 'PENDING'",
    )
    res = validate_index_candidate(candidate)
    assert res.is_valid is True
    assert res.canonical_sql is not None
    assert "WHERE status = 'PENDING'" in res.canonical_sql

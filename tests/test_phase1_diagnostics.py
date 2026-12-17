import pytest

from agent.database.diagnostic_service import investigate_query
from agent.database.explain_service import explain_query_full
from agent.database.sql_validator import (
    SQLValidationError,
    validate_identifier,
    validate_readonly_sql,
    validate_table_and_columns,
)


def test_validate_readonly_sql_accepts_select():
    parsed = validate_readonly_sql("SELECT * FROM orders WHERE status = 'PENDING'")
    assert parsed.tables == ["orders"]
    assert "status" in parsed.filter_columns


def test_validate_readonly_sql_rejects_mutations_and_stacked_queries():
    bad_queries = [
        "",
        "DROP TABLE orders",
        "DELETE FROM orders WHERE id = 1",
        "INSERT INTO orders (id, customer_id, status, total_amount, created_at) VALUES (1, 1, 'X', 1, NOW())",
        "SELECT * FROM orders; DROP TABLE orders;",
        "WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d",
        "SELECT * INTO evil_copy FROM orders",
        "SELECT pg_sleep(5)",
        "SELECT * FROM orders FOR UPDATE",
    ]
    for bad_sql in bad_queries:
        with pytest.raises(SQLValidationError):
            validate_readonly_sql(bad_sql)


def test_validate_identifier_rejects_injection():
    assert validate_identifier("orders") == "orders"
    for bad_id in ["", "orders; DROP TABLE x", "orders--", "123bad", "public.orders"]:
        with pytest.raises(SQLValidationError):
            validate_identifier(bad_id)


def test_validate_table_and_columns_against_live_catalog():
    table, cols = validate_table_and_columns("orders", ["status", "customer_id"])
    assert table == "orders"
    assert cols == ["status", "customer_id"]

    with pytest.raises(SQLValidationError):
        validate_table_and_columns("nonexistent_table", ["id"])

    with pytest.raises(SQLValidationError):
        validate_table_and_columns("orders", ["nonexistent_column"])


def test_explain_analyze_blocked_without_sandbox_gate():
    with pytest.raises(SQLValidationError):
        explain_query_full("SELECT * FROM orders WHERE status = 'PENDING'", analyze=True)


def test_investigate_query_pending_orders_live():
    report = investigate_query("SELECT * FROM orders WHERE status = 'PENDING'")
    assert report.referenced_tables == ["orders"]
    assert "status" in report.filter_columns
    assert report.plan_report.is_analyzed is False
    assert report.plan_report.execution_time_ms is None
    assert report.plan_report.actual_rows is None
    assert "orders" in report.table_stats
    assert report.table_stats["orders"].estimated_rows == pytest.approx(500000.0)
    assert report.table_stats["orders"].live_rows >= 0
    assert any(c.column_name == "status" for c in report.column_stats)
    assert any(idx.index_name == "idx_orders_status" for idx in report.index_stats["orders"])


def test_investigate_query_seq_scan_unindexed_column():
    report = investigate_query("SELECT * FROM orders WHERE customer_id = 42")
    node_types = [n.node_type for n in report.plan_report.nodes]
    assert "Seq Scan" in node_types
    assert any("Sequential scan detected on orders" in obs for obs in report.plan_report.observations)
    assert any("Seq Scan on 'orders'" in w for w in report.plan_report.warnings)

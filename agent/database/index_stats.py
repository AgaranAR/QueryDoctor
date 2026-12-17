from .connection import get_connection
from .sql_validator import validate_identifier


def get_index_stats(table_name: str, dbname: str | None = None) -> list[dict]:
    """Retrieve index definitions, sizes, validity, and usage counters for a table."""
    safe_table = validate_identifier(table_name, kind="table name").lower()
    conn = get_connection(dbname=dbname)

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    s.indexrelname AS index_name,
                    s.relname AS table_name,
                    pg_get_indexdef(s.indexrelid) AS index_definition,
                    pg_size_pretty(
                        pg_relation_size(s.indexrelid)
                    ) AS index_size,
                    s.idx_scan AS index_scans,
                    s.idx_tup_read AS tuples_read,
                    s.idx_tup_fetch AS tuples_fetched,
                    ix.indisvalid AS is_valid
                FROM pg_stat_user_indexes s
                JOIN pg_index ix
                    ON s.indexrelid = ix.indexrelid
                WHERE s.schemaname = 'public'
                  AND s.relname = %s
                ORDER BY s.idx_scan DESC
                """,
                (safe_table,),
            )

            return cur.fetchall()
    finally:
        conn.close()

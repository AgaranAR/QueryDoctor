from .connection import get_connection
from .sql_validator import validate_identifier


def get_table_stats(table_name: str, dbname: str | None = None) -> dict:
    """Retrieve row estimates, relation size, and live/dead tuple counts for a table."""
    safe_table = validate_identifier(table_name, kind="table name").lower()
    conn = get_connection(dbname=dbname)

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    c.relname AS table_name,
                    c.reltuples AS estimated_rows,
                    pg_size_pretty(
                        pg_total_relation_size(c.oid)
                    ) AS total_size,
                    s.n_live_tup AS live_rows,
                    s.n_dead_tup AS dead_rows
                FROM pg_class c
                JOIN pg_stat_user_tables s
                    ON c.oid = s.relid
                WHERE c.relname = %s
                """,
                (safe_table,),
            )

            result = cur.fetchone()
            if result is None:
                return {"error": f"Table '{safe_table}' not found"}

            return result
    finally:
        conn.close()

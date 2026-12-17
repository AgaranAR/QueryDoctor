from .connection import get_connection
from .sql_validator import validate_identifier


def get_column_stats(table_name: str, column_name: str, dbname: str | None = None) -> dict:
    """Retrieve planner column statistics from pg_stats for a table and column."""
    safe_table = validate_identifier(table_name, kind="table name").lower()
    safe_column = validate_identifier(column_name, kind="column name").lower()
    conn = get_connection(dbname=dbname)

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    attname,
                    null_frac,
                    n_distinct,
                    most_common_vals::text,
                    most_common_freqs,
                    histogram_bounds::text
                FROM pg_stats
                WHERE schemaname = 'public'
                  AND tablename = %s
                  AND attname = %s
                """,
                (safe_table, safe_column),
            )

            result = cur.fetchone()
            if result is None:
                return {"error": f"Column statistics not found for {safe_table}.{safe_column}"}

            return result
    finally:
        conn.close()

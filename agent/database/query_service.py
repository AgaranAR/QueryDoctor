import re
from agent.database.connection import get_connection
from models.query_model import QueryStat


def _row_to_query_stat(row: dict) -> QueryStat:
    total_tracked = row["total_tracked_exec_time"] or 0.0
    if total_tracked > 0:
        workload_pct = (row["total_exec_time"] / total_tracked) * 100
    else:
        workload_pct = 0.0

    return QueryStat(
        query_id=row["query_id"],
        query_text=row["query_text"],
        calls=row["calls"],
        total_exec_time=row["total_exec_time"],
        mean_exec_time=row["mean_exec_time"],
        rows=row["rows"],
        workload_pct=workload_pct,
    )


def get_most_expensive_queries(limit: int = 5, dbname: str | None = None) -> list[QueryStat]:
    """Return top queries by total_exec_time from pg_stat_statements."""
    safe_limit = max(1, min(int(limit), 100))
    conn = get_connection(dbname=dbname)

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    queryid AS query_id,
                    query AS query_text,
                    calls,
                    total_exec_time,
                    mean_exec_time,
                    rows,
                    SUM(total_exec_time) OVER ()
                        AS total_tracked_exec_time
                FROM pg_stat_statements
                ORDER BY total_exec_time DESC
                LIMIT %s
                """,
                (safe_limit,),
            )
            results = cur.fetchall()
            return [_row_to_query_stat(row) for row in results]
    finally:
        conn.close()


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(";").lower()


def _strip_literals_for_matching(text: str) -> str:
    # Normalize single-quoted string literals and numeric constants to placeholders
    # to help match pg_stat_statements parameterized entries like $1.
    no_strings = re.sub(r"'[^']*'", "$param", text)
    no_nums = re.sub(r"\b\d+(?:\.\d+)?\b", "$param", no_strings)
    no_pg_params = re.sub(r"\$\d+", "$param", no_nums)
    return _normalize_whitespace(no_pg_params)


def find_query_stat_by_sql(sql: str, dbname: str | None = None) -> QueryStat | None:
    """Find a matching pg_stat_statements entry for the given SQL if tracked."""
    target_exact = _normalize_whitespace(sql)
    target_shape = _strip_literals_for_matching(sql)
    candidates = get_most_expensive_queries(limit=100, dbname=dbname)

    for stat in candidates:
        if not stat.query_text:
            continue
        if _normalize_whitespace(stat.query_text) == target_exact:
            return stat

    for stat in candidates:
        if not stat.query_text:
            continue
        if _strip_literals_for_matching(stat.query_text) == target_shape:
            return stat

    return None


import os
import psycopg


def connect_database():

    conn = psycopg.connect(
        host=os.environ["PGHOST"],
        port=os.environ["PGPORT"],
        dbname=os.environ["PGDATABASE"],
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"]
    )

    return conn


def get_order_count():

    conn = connect_database()

    try:
        with conn.cursor() as cur:

            cur.execute(
                "SELECT COUNT(*) FROM orders"
            )

            result = cur.fetchone()

            print("Total orders:", result[0])

    finally:
        conn.close()

def get_slowest_queries():

    conn = connect_database()

    try:
        with conn.cursor() as cur:

            cur.execute("""
                SELECT
                    queryid,
                    query,
                    calls,
                    total_exec_time,
                    mean_exec_time,
                    rows
                FROM pg_stat_statements
                ORDER BY total_exec_time DESC
                LIMIT 10
            """)

            results = cur.fetchall()

            for row in results:

                print("-" * 60)

                print("Query ID:", row[0])
                print("SQL:", row[1])
                print("Calls:", row[2])
                print("Total Time:", round(row[3], 2), "ms")
                print("Mean Time:", round(row[4], 2), "ms")
                print("Rows:", row[5])

    finally:
        conn.close()


def get_most_expensive_queries():
    conn = connect_database()
    cursor = conn.cursor()

    try:
        cursor.execute("""
            SELECT
    query,
    calls,
    total_exec_time,
    mean_exec_time,
    ROUND(
        (
            total_exec_time /
            NULLIF(SUM(total_exec_time) OVER (), 0)
        )::numeric * 100,
        2
    ) AS cost_percentage
FROM pg_stat_statements
ORDER BY total_exec_time DESC
LIMIT 5;
        """)

        rows = cursor.fetchall()

        for row in rows:
            query, calls, total_time, avg_time, percentage = row

            print("-" * 60)
            print(f"Query: {query}")
            print(f"Calls: {calls}")
            print(f"Total Execution Time: {total_time:.2f} ms")
            print(f"Average Execution Time: {avg_time:.2f} ms")
            print(f"Cost Percentage: {percentage or 0}%")

        return rows

    finally:
        cursor.close()
        conn.close()

if __name__ == "__main__":
    get_order_count()
    get_most_expensive_queries()

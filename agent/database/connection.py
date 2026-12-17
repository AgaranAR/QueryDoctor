import os
from pathlib import Path
from dotenv import load_dotenv
import psycopg
from psycopg.rows import dict_row

# Load .env from repository root if present without overriding real shell env vars
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(_PROJECT_ROOT / ".env", override=False)

_REQUIRED_PG_VARS = ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD")


def get_connection(dbname: str | None = None, autocommit: bool = True) -> psycopg.Connection:
    """Create a PostgreSQL connection using environment variables.

    Args:
        dbname: Optional database name override (e.g., sandbox database).
        autocommit: Whether to enable autocommit on the connection.

    Returns:
        An open psycopg connection configured with dict_row.
    """
    missing = [var for var in _REQUIRED_PG_VARS if not os.environ.get(var)]
    if missing:
        raise RuntimeError(
            f"Missing required PostgreSQL environment variables: {', '.join(missing)}. "
            "Configure them in your shell or .env file."
        )

    return psycopg.connect(
        host=os.environ["PGHOST"],
        port=os.environ["PGPORT"],
        dbname=dbname or os.environ["PGDATABASE"],
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"],
        row_factory=dict_row,
        autocommit=autocommit,
    )

import re
from dataclasses import dataclass, field
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from .connection import get_connection

_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,62}$")

_MAX_SQL_LENGTH = 20_000

_DISALLOWED_NODE_NAMES = (
    "Insert",
    "Update",
    "Delete",
    "Drop",
    "Create",
    "Alter",
    "Command",
    "Merge",
    "Grant",
    "Revoke",
    "Commit",
    "Rollback",
    "Transaction",
    "Lock",
    "Into",
    "Set",
    "Use",
    "Copy",
    "Truncate",
    "Analyze",
    "Vacuum",
    "Call",
)

_BLOCKED_FUNCTIONS = frozenset({
    "pg_sleep",
    "pg_sleep_for",
    "pg_sleep_until",
    "pg_terminate_backend",
    "pg_cancel_backend",
    "pg_reload_conf",
    "pg_rotate_logfile",
    "pg_read_file",
    "pg_read_binary_file",
    "pg_write_file",
    "pg_ls_dir",
    "lo_import",
    "lo_export",
    "lo_unlink",
    "dblink",
    "dblink_exec",
    "dblink_connect",
    "set_config",
    "nextval",
    "setval",
    "currval",
    "query_to_xml",
})


class SQLValidationError(ValueError):
    """Raised when a SQL statement or identifier fails deterministic safety validation."""


@dataclass(frozen=True)
class ParsedQueryInfo:
    """Structured metadata extracted deterministically from a validated read-only SQL query."""

    normalized_sql: str
    tables: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    filter_columns: list[str] = field(default_factory=list)
    join_columns: list[str] = field(default_factory=list)
    order_group_columns: list[str] = field(default_factory=list)


def validate_identifier(identifier: str, kind: str = "identifier") -> str:
    """Validate a PostgreSQL identifier against strict naming rules.

    Args:
        identifier: Raw table, column, schema, or index identifier.
        kind: Human-readable label for error messages.

    Returns:
        The stripped identifier if valid.

    Raises:
        SQLValidationError: If the identifier is empty or contains unsafe characters.
    """
    if not isinstance(identifier, str):
        raise SQLValidationError(f"Invalid {kind}: expected string.")

    cleaned = identifier.strip()
    if not _IDENTIFIER_RE.match(cleaned):
        raise SQLValidationError(
            f"Invalid {kind} '{identifier}'. Must match {_IDENTIFIER_RE.pattern}."
        )
    return cleaned


def _disallowed_node_types() -> tuple[type[exp.Expression], ...]:
    types = []
    for name in _DISALLOWED_NODE_NAMES:
        cls = getattr(exp, name, None)
        if isinstance(cls, type) and issubclass(cls, exp.Expression):
            types.append(cls)
    return tuple(types)


def validate_readonly_sql(sql: str) -> ParsedQueryInfo:
    """Parse and validate that SQL is a single, read-only SELECT query.

    Rejects stacked statements, DDL/DML mutations, SELECT INTO, locking clauses,
    and dangerous or side-effecting PostgreSQL functions.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise SQLValidationError("SQL query must be a non-empty string.")

    cleaned_sql = sql.strip().rstrip(";").strip()
    if not cleaned_sql:
        raise SQLValidationError("SQL query must contain a statement.")

    if len(cleaned_sql) > _MAX_SQL_LENGTH:
        raise SQLValidationError(
            f"SQL query exceeds maximum allowed length of {_MAX_SQL_LENGTH} characters."
        )

    try:
        expressions = sqlglot.parse(sql, read="postgres")
    except ParseError as exc:
        raise SQLValidationError(f"Invalid SQL syntax: {exc}") from exc

    non_empty = [expr for expr in expressions if expr is not None]
    if len(non_empty) != 1:
        raise SQLValidationError(
            "Exactly one SQL statement is allowed; stacked or empty statements are rejected."
        )

    ast = non_empty[0]
    if not isinstance(ast, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise SQLValidationError(
            f"Only read-only SELECT queries are permitted, got {type(ast).__name__}."
        )

    disallowed_types = _disallowed_node_types()
    for node in ast.walk():
        if isinstance(node, disallowed_types):
            raise SQLValidationError(
                f"Disallowed SQL construct detected: {type(node).__name__}."
            )
        if isinstance(node, exp.Anonymous):
            func_name = (node.name or "").lower()
            if func_name in _BLOCKED_FUNCTIONS:
                raise SQLValidationError(f"Disallowed function call: {func_name}.")
        elif isinstance(node, exp.Func):
            func_name = node.sql_name().lower() if hasattr(node, "sql_name") else ""
            if func_name in _BLOCKED_FUNCTIONS:
                raise SQLValidationError(f"Disallowed function call: {func_name}.")

    cte_names = {
        cte.alias_or_name.lower()
        for cte in ast.find_all(exp.CTE)
        if cte.alias_or_name
    }

    tables: list[str] = []
    seen_tables: set[str] = set()
    for tbl in ast.find_all(exp.Table):
        name = tbl.name
        if not name or name.lower() in cte_names:
            continue
        schema = tbl.db
        if schema and schema.lower() != "public":
            raise SQLValidationError(
                f"Only tables in the 'public' schema are allowed, got '{schema}.{name}'."
            )
        validated_name = validate_identifier(name, kind="table name").lower()
        if validated_name not in seen_tables:
            seen_tables.add(validated_name)
            tables.append(validated_name)

    def _collect_columns(subtree: exp.Expression | None) -> list[str]:
        if subtree is None:
            return []
        cols: list[str] = []
        seen: set[str] = set()
        for col in subtree.find_all(exp.Column):
            if col.name:
                col_name = col.name.lower()
                if col_name not in seen:
                    seen.add(col_name)
                    cols.append(col_name)
        return cols

    all_cols = _collect_columns(ast)

    filter_cols: list[str] = []
    for where_node in ast.find_all(exp.Where):
        for c in _collect_columns(where_node):
            if c not in filter_cols:
                filter_cols.append(c)

    join_cols: list[str] = []
    for join_node in ast.find_all(exp.Join):
        for c in _collect_columns(join_node.args.get("on")):
            if c not in join_cols:
                join_cols.append(c)

    order_group_cols: list[str] = []
    for clause_type in (exp.Order, exp.Group):
        for clause in ast.find_all(clause_type):
            for c in _collect_columns(clause):
                if c not in order_group_cols:
                    order_group_cols.append(c)

    return ParsedQueryInfo(
        normalized_sql=ast.sql(dialect="postgres"),
        tables=tables,
        columns=all_cols,
        filter_columns=filter_cols,
        join_columns=join_cols,
        order_group_columns=order_group_cols,
    )


def get_allowed_schema_catalog(dbname: str | None = None) -> dict[str, set[str]]:
    """Fetch an allowlist mapping of public table names to their valid column names."""
    conn = get_connection(dbname=dbname)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    c.relname AS table_name,
                    a.attname AS column_name
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n
                    ON n.oid = c.relnamespace
                JOIN pg_catalog.pg_attribute a
                    ON a.attrelid = c.oid
                WHERE n.nspname = 'public'
                  AND c.relkind IN ('r', 'p', 'v', 'm')
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                ORDER BY c.relname, a.attnum
                """
            )
            rows = cur.fetchall()
            catalog: dict[str, set[str]] = {}
            for row in rows:
                catalog.setdefault(row["table_name"], set()).add(row["column_name"])
            return catalog
    finally:
        conn.close()


def validate_table_and_columns(
    table_name: str,
    columns: list[str] | None = None,
    catalog: dict[str, set[str]] | None = None,
    dbname: str | None = None,
) -> tuple[str, list[str]]:
    """Validate a table name and optional column list against PostgreSQL catalog allowlist."""
    cleaned_table = validate_identifier(table_name, kind="table name").lower()
    active_catalog = catalog if catalog is not None else get_allowed_schema_catalog(dbname=dbname)

    if cleaned_table not in active_catalog:
        raise SQLValidationError(
            f"Table '{cleaned_table}' does not exist in the allowed 'public' schema."
        )

    validated_cols: list[str] = []
    allowed_cols = active_catalog[cleaned_table]
    for col in columns or []:
        cleaned_col = validate_identifier(col, kind="column name").lower()
        if cleaned_col not in allowed_cols:
            raise SQLValidationError(
                f"Column '{cleaned_col}' does not exist on table '{cleaned_table}'."
            )
        validated_cols.append(cleaned_col)

    return cleaned_table, validated_cols

import hashlib
import re
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from agent.database.index_stats import get_index_stats
from agent.database.sql_validator import (
    SQLValidationError,
    get_allowed_schema_catalog,
    validate_identifier,
    validate_readonly_sql,
    validate_table_and_columns,
)
from models.recommendation_model import IndexCandidate
from models.validation_model import ValidationResult

_ALLOWED_INDEX_METHODS = frozenset({"btree", "hash", "gin", "gist", "brin"})
_MAX_INDEX_COLUMNS = 4


def _parse_indexdef(indexdef: str) -> dict | None:
    """Parse a pg_get_indexdef() string into method, columns, include_columns, and where_clause."""
    match = re.match(
        r"^CREATE\s+(?:UNIQUE\s+)?INDEX\s+\S+\s+ON\s+(?:\S+\.)?(\S+)\s+USING\s+(\w+)\s*\(([^)]+)\)"
        r"(?:\s+INCLUDE\s*\(([^)]+)\))?(?:\s+WHERE\s+(.+))?$",
        indexdef.strip(),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    table, method, cols_raw, include_raw, where_raw = match.groups()
    cols = [c.strip().split()[0].strip('"').lower() for c in cols_raw.split(",") if c.strip()]
    includes = (
        [c.strip().strip('"').lower() for c in include_raw.split(",") if c.strip()]
        if include_raw
        else []
    )
    return {
        "table": table.strip('"').lower(),
        "method": method.lower(),
        "columns": cols,
        "include_columns": includes,
        "where_clause": where_raw.strip() if where_raw else None,
        "is_unique": indexdef.strip().upper().startswith("CREATE UNIQUE"),
    }


def _parse_candidate_sql(candidate_sql: str) -> tuple[dict | None, list[str]]:
    """Parse candidate CREATE INDEX SQL strictly using sqlglot and regex verification."""
    errors: list[str] = []
    if not candidate_sql or not candidate_sql.strip():
        return None, ["Candidate SQL is empty."]

    stripped = candidate_sql.strip().rstrip(";").strip()
    try:
        expressions = sqlglot.parse(stripped, read="postgres")
    except ParseError as exc:
        return None, [f"Candidate SQL parse error: {exc}"]

    non_empty = [e for e in expressions if e is not None]
    if len(non_empty) != 1:
        return None, ["Candidate SQL must contain exactly one CREATE INDEX statement."]

    ast = non_empty[0]
    if not isinstance(ast, exp.Create) or (ast.args.get("kind") or "").upper() != "INDEX":
        return None, [f"Only CREATE INDEX statements are supported, got {type(ast).__name__}."]

    if ast.args.get("unique"):
        errors.append("CREATE UNIQUE INDEX is rejected because uniqueness enforces a schema/data constraint.")

    if "CONCURRENTLY" in stripped.upper():
        errors.append("CONCURRENTLY is not allowed in automated sandbox validation.")

    # Parse structured components from normalized CREATE INDEX syntax
    match = re.match(
        r"^CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:\S+\s+)?ON\s+"
        r"(?:([a-zA-Z_][a-zA-Z0-9_]*)\.)?([a-zA-Z_][a-zA-Z0-9_]*)"
        r"(?:\s+USING\s+([a-zA-Z_][a-zA-Z0-9_]*))?\s*\(([^)]+)\)"
        r"(?:\s+INCLUDE\s*\(([^)]+)\))?(?:\s+WHERE\s+(.+))?$",
        stripped,
        flags=re.IGNORECASE,
    )
    if not match:
        errors.append("Candidate SQL does not match supported CREATE INDEX syntax.")
        return None, errors

    schema, table, method, cols_raw, include_raw, where_raw = match.groups()
    if schema and schema.lower() != "public":
        errors.append(f"Only 'public' schema is allowed, got '{schema}'.")

    raw_cols = [c.strip() for c in cols_raw.split(",") if c.strip()]
    parsed_cols: list[str] = []
    for col_expr in raw_cols:
        # Allow optional ASC/DESC/NULLS LAST modifiers on simple column names, reject arbitrary expressions
        tokens = col_expr.split()
        if not tokens:
            continue
        col_name = tokens[0]
        rest = [t.upper() for t in tokens[1:]]
        allowed_modifiers = {"ASC", "DESC", "NULLS", "FIRST", "LAST"}
        if any(t not in allowed_modifiers for t in rest):
            errors.append(f"Unsupported index column expression '{col_expr}'; plain column names only.")
            continue
        parsed_cols.append(col_name.lower())

    include_cols = (
        [c.strip().lower() for c in include_raw.split(",") if c.strip()]
        if include_raw
        else []
    )

    return {
        "table_name": table.lower(),
        "index_method": (method or "btree").lower(),
        "columns": parsed_cols,
        "include_columns": include_cols,
        "where_clause": where_raw.strip() if where_raw else None,
    }, errors


def _build_canonical_index_name(table_name: str, columns: list[str], where_clause: str | None) -> str:
    col_part = "_".join(columns)
    suffix = ""
    if where_clause:
        digest = hashlib.sha1(where_clause.encode("utf-8")).hexdigest()[:6]
        suffix = f"_{digest}"
    raw_name = f"qd_idx_{table_name}_{col_part}{suffix}"
    return raw_name[:63]


def validate_index_candidate(
    candidate: IndexCandidate | str,
    dbname: str | None = None,
    catalog: dict[str, set[str]] | None = None,
    existing_indexes: list[dict] | None = None,
) -> ValidationResult:
    """Deterministically validate a proposed index candidate against rules and live PostgreSQL metadata.

    Never trusts raw LLM SQL: parses, allowlist-checks table/columns/method, checks for
    duplicate or redundant existing indexes, and reconstructs canonical CREATE INDEX SQL.
    """
    reasons: list[str] = []
    warnings: list[str] = []

    if isinstance(candidate, str):
        parsed_sql, sql_errors = _parse_candidate_sql(candidate)
        reasons.extend(sql_errors)
        if parsed_sql is None:
            return ValidationResult(
                is_valid=False,
                status="rejected",
                rejection_reasons=reasons,
            )
        table_name = parsed_sql["table_name"]
        columns = parsed_sql["columns"]
        include_columns = parsed_sql["include_columns"]
        index_method = parsed_sql["index_method"]
        where_clause = parsed_sql["where_clause"]
    else:
        table_name = candidate.table_name.strip().lower()
        columns = [c.strip().lower() for c in candidate.columns]
        include_columns = [c.strip().lower() for c in candidate.include_columns]
        index_method = candidate.index_method.strip().lower()
        where_clause = candidate.where_clause.strip() if candidate.where_clause else None

        parsed_sql, sql_errors = _parse_candidate_sql(candidate.candidate_sql)
        reasons.extend(sql_errors)
        if parsed_sql is not None:
            if parsed_sql["table_name"] != table_name:
                reasons.append(
                    f"Candidate SQL table '{parsed_sql['table_name']}' does not match "
                    f"structured table_name '{table_name}'."
                )
            if parsed_sql["columns"] != columns:
                reasons.append(
                    f"Candidate SQL columns {parsed_sql['columns']} do not match "
                    f"structured columns {columns}."
                )
            if parsed_sql["index_method"] != index_method:
                reasons.append(
                    f"Candidate SQL method '{parsed_sql['index_method']}' does not match "
                    f"structured index_method '{index_method}'."
                )

    # 1. Method allowlist and column count bounds
    if index_method not in _ALLOWED_INDEX_METHODS:
        reasons.append(
            f"Unsupported index method '{index_method}'. Allowed: {sorted(_ALLOWED_INDEX_METHODS)}."
        )

    if not columns:
        reasons.append("Index candidate must specify at least one column.")
    elif len(columns) > _MAX_INDEX_COLUMNS:
        reasons.append(f"Index has {len(columns)} columns; maximum allowed is {_MAX_INDEX_COLUMNS}.")

    if len(set(columns)) != len(columns):
        reasons.append(f"Duplicate columns in index key list: {columns}.")

    overlap = set(columns) & set(include_columns)
    if overlap:
        reasons.append(f"INCLUDE columns cannot overlap key columns: {sorted(overlap)}.")

    # 2. Identifier and schema catalog allowlist checks
    validated_table = None
    validated_cols: list[str] = []
    validated_includes: list[str] = []
    try:
        active_catalog = catalog if catalog is not None else get_allowed_schema_catalog(dbname=dbname)
        validated_table, validated_cols = validate_table_and_columns(
            table_name,
            columns=columns,
            catalog=active_catalog,
            dbname=dbname,
        )
        if include_columns:
            _, validated_includes = validate_table_and_columns(
                table_name,
                columns=include_columns,
                catalog=active_catalog,
                dbname=dbname,
            )
    except SQLValidationError as exc:
        reasons.append(str(exc))

    # 3. Validate partial index WHERE clause if present
    normalized_where: str | None = None
    if where_clause and validated_table:
        probe_sql = f"SELECT 1 FROM public.{validated_table} WHERE {where_clause}"
        try:
            parsed_where = validate_readonly_sql(probe_sql)
            if parsed_where.tables != [validated_table]:
                reasons.append("Partial index WHERE clause must reference only the target table.")
            else:
                active_catalog = catalog if catalog is not None else get_allowed_schema_catalog(dbname=dbname)
                validate_table_and_columns(
                    validated_table,
                    columns=parsed_where.filter_columns,
                    catalog=active_catalog,
                    dbname=dbname,
                )
                # Extract cleaned WHERE expression after "WHERE "
                where_idx = parsed_where.normalized_sql.upper().find(" WHERE ")
                normalized_where = (
                    parsed_where.normalized_sql[where_idx + 7 :].strip()
                    if where_idx != -1
                    else where_clause
                )
        except SQLValidationError as exc:
            reasons.append(f"Invalid partial index WHERE clause: {exc}")

    # 4. Duplicate and redundant index checks against live pg_index metadata
    checked_names: list[str] = []
    if validated_table and validated_cols:
        idx_rows = (
            existing_indexes
            if existing_indexes is not None
            else get_index_stats(validated_table, dbname=dbname)
        )
        for row in idx_rows:
            idx_name = row["index_name"]
            checked_names.append(idx_name)
            if not row.get("is_valid", True):
                warnings.append(f"Existing index '{idx_name}' is marked invalid (indisvalid=false).")
                continue

            parsed_existing = _parse_indexdef(row["index_definition"])
            if not parsed_existing:
                continue

            ex_cols = parsed_existing["columns"]
            ex_method = parsed_existing["method"]
            ex_where = parsed_existing["where_clause"]
            ex_includes = parsed_existing["include_columns"]

            # Exact duplicate check
            if (
                ex_method == index_method
                and ex_cols == validated_cols
                and ex_includes == validated_includes
                and (ex_where or "").lower() == (normalized_where or "").lower()
            ):
                reasons.append(
                    f"Duplicate of existing index '{idx_name}' ({row['index_definition']})."
                )
            # Left-prefix redundancy check for full (non-partial) btree indexes without extra INCLUDEs
            elif (
                index_method == "btree"
                and ex_method == "btree"
                and ex_where is None
                and normalized_where is None
                and not validated_includes
                and len(ex_cols) >= len(validated_cols)
                and ex_cols[: len(validated_cols)] == validated_cols
            ):
                reasons.append(
                    f"Redundant with existing index '{idx_name}' whose leading columns {ex_cols} "
                    f"already cover {validated_cols}."
                )
            # Superset check: warn if existing narrower index could be superseded
            elif (
                index_method == "btree"
                and ex_method == "btree"
                and ex_where is None
                and normalized_where is None
                and len(validated_cols) > len(ex_cols)
                and validated_cols[: len(ex_cols)] == ex_cols
            ):
                warnings.append(
                    f"Proposed index {validated_cols} shares prefix with existing index '{idx_name}' "
                    f"{ex_cols}; consider whether '{idx_name}' could be dropped after verification."
                )

    if reasons:
        return ValidationResult(
            is_valid=False,
            status="rejected",
            table_name=validated_table or table_name,
            columns=validated_cols or columns,
            include_columns=validated_includes or include_columns,
            index_method=index_method,
            where_clause=normalized_where or where_clause,
            rejection_reasons=reasons,
            warnings=warnings,
            existing_indexes_checked=checked_names,
        )

    # 5. Deterministically reconstruct canonical CREATE INDEX SQL
    canonical_name = validate_identifier(
        _build_canonical_index_name(validated_table, validated_cols, normalized_where),
        kind="index name",
    )
    cols_sql = ", ".join(validated_cols)
    canonical_sql = f"CREATE INDEX {canonical_name} ON public.{validated_table} USING {index_method} ({cols_sql})"
    if validated_includes:
        canonical_sql += f" INCLUDE ({', '.join(validated_includes)})"
    if normalized_where:
        canonical_sql += f" WHERE {normalized_where}"

    return ValidationResult(
        is_valid=True,
        status="approved_for_sandbox",
        table_name=validated_table,
        columns=validated_cols,
        include_columns=validated_includes,
        index_method=index_method,
        where_clause=normalized_where,
        canonical_index_name=canonical_name,
        canonical_sql=canonical_sql,
        rejection_reasons=[],
        warnings=warnings,
        existing_indexes_checked=checked_names,
    )

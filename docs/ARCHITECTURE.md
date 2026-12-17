# QueryDoctor Architecture, Decisions & Interview Guide

## System Architecture

```text
USER / CLI (main.py)
        |
        v
[1] SQL & Catalog Validator (sql_validator.py)
    - sqlglot AST check: single read-only SELECT only
    - Public schema & identifier allowlist from pg_catalog
        |
        v
[2] Deterministic Diagnostic Service (diagnostic_service.py)
    - EXPLAIN (FORMAT JSON, SUMMARY) inside READ ONLY txn + statement_timeout
    - table_stats, column_stats, index_stats, pg_stat_statements
    - Structured Pydantic DiagnosticReport (estimated vs actual strictly separated)
        |
        v
[3] LangGraph + Gemini Agent (query_doctor_graph.py)
    - Bounded tool-calling loop (max_tool_iterations=4) over safe PG tools
    - Structured Pydantic AgentAnalysisOutput (assesses existing indexes first)
        |
        v
[4] Deterministic Index Validator (index_validator.py)
    - Parses CREATE INDEX with sqlglot + matches structured fields
    - Rejects UNIQUE, CONCURRENTLY, invalid methods, unknown tables/columns
    - Rejects exact duplicates & left-prefix redundant B-tree indexes
    - Reconstructs canonical_sql deterministically (never runs raw LLM SQL)
        |
        v
[5] Isolated Sandbox Benchmark (sandbox_benchmark.py)
    - Ensures isolated querydoctor_sandbox database != primary DB
    - Baseline: ANALYZE + 1 warm-up + 5x EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
    - Applies canonical_sql in sandbox + ANALYZE + 1 warm-up + 5x runs
    - Computes median latency, buffer block delta, plan diff, verdict
    - Cleans up candidate index in sandbox finally block
        |
        v
[6] Audit Trail & Human Approval Gate (audit_logger.py)
    - Persists audit_logs/<run_id>.json & audit_logs/audit_trail.jsonl
    - Primary database remains untouched until human review/rollout
```

---

## Key Engineering Decisions

1. **LLM proposes; deterministic Python validates; PostgreSQL proves.**
   - *Why:* LLMs hallucinate column names, miss existing composite left-prefix indexes, and cannot predict planner cost thresholds under real data skew.
2. **AST parsing (`sqlglot`) + catalog allowlist + `SET LOCAL TRANSACTION READ ONLY`.**
   - *Why:* Defense-in-depth blocks stacked queries, `WITH ... DELETE`, `SELECT INTO`, `pg_sleep`, and row-locking clauses before any DB execution.
3. **Never execute raw LLM-generated `CREATE INDEX` text.**
   - *Why:* `validate_index_candidate()` parses the LLM SQL, checks consistency with structured fields, validates identifiers against `pg_catalog`, and deterministically builds `canonical_sql`.
4. **Separate `querydoctor_sandbox` database with warm-up + median of multiple runs.**
   - *Why:* `EXPLAIN ANALYZE` and `CREATE INDEX` mutate or load the DB. Running 1 discarded warm-up + 5 measured runs in an isolated sandbox avoids production lock contention and smooths OS/cache jitter.
5. **Strict separation of estimated vs actual execution metrics.**
   - *Why:* `EXPLAIN (FORMAT JSON)` reports `Plan Rows` (post-filter estimates) and `Total Cost`, while `execution_time_ms` and `Buffers` are `None` until `EXPLAIN (ANALYZE, BUFFERS)` runs in the sandbox.

---

## Core Interview Concepts to Review

- **B-tree Left-Prefix Rule:** An index on `(a, b)` accelerates filters on `(a)` and `(a, b)`, but not `(b)` alone.
- **Selectivity & Skew:** On `orders.status` (70% `DELIVERED`, 2% `PENDING`), an index helps `WHERE status = 'PENDING'` (Bitmap Index/Heap Scan), whereas `WHERE status = 'DELIVERED'` will cause PostgreSQL to choose a Sequential Scan because fetching 70% via random I/O is slower than sequential I/O.
- **`Plan Rows` vs Table Size:** On `Seq Scan` with a `Filter`, `Plan Rows` is the estimated surviving rows, not the scanned rows. Check `Total Cost`, `table_stats`, or `Rows Removed by Filter` (`ANALYZE`).
- **Write Amplification & Storage Trade-off:** Every new index speeds up matching reads at the cost of extra disk space and slower `INSERT`/`UPDATE`/`DELETE` maintenance.

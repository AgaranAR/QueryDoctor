# QueryDoctor — Complete Project Guide

## 1. What Is QueryDoctor?

**QueryDoctor** is an AI-assisted PostgreSQL performance engineering prototype that investigates slow SQL queries, gathers real database execution and catalog statistics, generates evidence-backed optimization recommendations with **Gemini** orchestrated by **LangGraph**, validates proposed index changes deterministically in **Python**, benchmarks them in an **isolated PostgreSQL sandbox**, and gates any production rollout behind **human approval** and an **audit trail**.

### The Problem It Solves

Slow SQL queries usually stem from missing or misaligned indexes, skewed data distributions, stale planner statistics, or inefficient query shapes. Using a raw LLM to "tune SQL" directly against a database is unsafe because LLMs can:

- Hallucinate non-existent tables, columns, or execution metrics.
- Propose duplicate or redundant indexes without inspecting existing catalog definitions.
- Recommend destructive or constraint-altering DDL (such as `CREATE UNIQUE INDEX` or `DROP`).
- Confuse planner **estimates** (`EXPLAIN`) with actual **execution measurements** (`EXPLAIN ANALYZE`).

QueryDoctor solves this by separating **reasoning** from **enforcement** and **proof**:

> **LLM proposes → Deterministic Python validates → Isolated PostgreSQL sandbox benchmarks → Human approves.**

---

## 2. System Architecture & Execution Flow

```mermaid
flowchart TD
    U["User / CLI (main.py)"] --> P["Pipeline Orchestrator (agent/pipeline.py)"]
    P --> V1["1. SQL & Catalog Validator (sql_validator.py)"]
    V1 -->|Unsafe / Invalid SQL| FAIL["Fail & Audit (0 LLM calls)"]
    V1 -->|Valid Read-Only SELECT| D["2. Diagnostic Service (diagnostic_service.py)"]
    D --> PG1[("Primary PostgreSQL: querydoctor")]
    PG1 -->|EXPLAIN JSON, pg_stats, pg_index, pg_stat_statements| RPT["Structured DiagnosticReport"]
    RPT --> LG["3. LangGraph + Gemini Agent (query_doctor_graph.py)"]
    LG <-->|Bounded Tool Loop| TOOLS["Read-Only PG Tools (postgres_tools.py)"]
    LG --> OUT["Structured AgentAnalysisOutput"]
    OUT -->|No Index Proposed| NOIDX["Audit & Return"]
    OUT -->|IndexCandidate| VAL["4. Deterministic Validator (index_validator.py)"]
    VAL -->|Duplicate / Redundant / Unsafe| REJ["Reject & Audit (Sandbox Skipped)"]
    VAL -->|Approved canonical_sql| SB["5. Sandbox Benchmark (sandbox_benchmark.py)"]
    SB <-->|EXPLAIN ANALYZE, BUFFERS before/after| PG2[("Isolated Sandbox: querydoctor_sandbox")]
    SB --> AUD["6. Audit Trail & Human Approval Gate (audit_logger.py)"]
```

### Stage-by-Stage Execution

1. **Input Guardrails (`sql_validator.py`)**: Parses the query with `sqlglot` (`read="postgres"`). Only a single read-only `SELECT` (or set operation) referencing `public` tables is accepted. Stacked queries (`;`), DML/DDL (`INSERT`, `UPDATE`, `DELETE`, `DROP`), CTE mutations (`WITH ... DELETE`), `SELECT INTO`, row locks (`FOR UPDATE`), and side-effecting functions (`pg_sleep`, `dblink`, `pg_read_file`, etc.) are rejected before any LLM or DB execution occurs.
2. **Diagnostic Evidence Gathering (`diagnostic_service.py`)**:
   - Executes `EXPLAIN (FORMAT JSON, SUMMARY)` inside `SET LOCAL TRANSACTION READ ONLY` with `SET LOCAL statement_timeout`—ensuring planner estimates (`Plan Rows`, `Total Cost`, `Planning Time`) are captured without running `EXPLAIN ANALYZE` on the primary database.
   - Collects table sizes and tuple counts (`table_stats.py`), column skew/distinctness/histograms from `pg_stats` (`column_stats.py`), index definitions/usage/validity (`index_stats.py`), and workload context from `pg_stat_statements` (`query_service.py`).
   - Strictly separates planner estimates from runtime measurements (`actual_rows`, `execution_time_ms`, and `buffers` remain `None` until sandbox `ANALYZE` runs).
3. **LangGraph + Gemini Reasoning (`query_doctor_graph.py`)**:
   - State (`QueryDoctorState`) flows through `baseline` → `investigator` ↔ `tools` → `synthesize`.
   - Conditional routing short-circuits invalid queries straight to `END` with zero LLM calls, and caps tool iterations (`max_tool_iterations=4`) to prevent loops.
   - Gemini (`gemini-2.5-flash` by default via `GEMINI_API_KEY`) must assess existing indexes first and output a typed Pydantic `AgentAnalysisOutput` containing root causes, confidence, limitations, trade-offs, and an optional structured `IndexCandidate`.
4. **Deterministic Validation (`index_validator.py`)**:
   - Parses `candidate_sql` via `sqlglot` and enforces consistency with `IndexCandidate` fields (`table_name`, `columns`, `index_method`) so no hidden column or table can be smuggled inside raw SQL.
   - Enforces allowlisted methods (`btree`, `hash`, `gin`, `gist`, `brin`), max 4 key columns, no `CREATE UNIQUE INDEX`, and no `CONCURRENTLY`.
   - Validates identifiers against live `pg_catalog` allowlists.
   - Inspects existing indexes on the table to reject **exact duplicates** and **B-tree left-prefix redundancies** (for example, rejecting `(a)` if `(a, b)` already exists).
   - **Deterministically reconstructs `canonical_sql`** from validated identifiers—raw LLM SQL text is never executed against PostgreSQL.
5. **Isolated Sandbox Benchmarking (`sandbox_benchmark.py`)**:
   - Provisions `querydoctor_sandbox` (distinct from `querydoctor`, verified programmatically) using `CREATE DATABASE ... TEMPLATE querydoctor` (with an `init.sql` + index-clone fallback if `ObjectInUse` occurs).
   - Runs `ANALYZE` on the target table, discards 1 warm-up execution, and captures 5 measured runs of `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` for **baseline**.
   - Applies `canonical_sql` in `querydoctor_sandbox` only, runs `ANALYZE`, discards 1 warm-up, captures 5 measured runs for **candidate**, and always drops the test index in a `finally` block so the sandbox returns cleanly to baseline.
   - Computes median planning time, median execution time, median buffer blocks (`Shared Hit + Shared Read`), plan node changes, row-count equivalence (`baseline.actual_rows == candidate.actual_rows`), and an objective verdict (`improved`, `degraded`, `no_significant_change`, or `inconclusive`).
6. **Audit Trail & Human Approval (`audit_logger.py`, `main.py`)**:
   - Every run writes a full JSON record to `audit_logs/<run_id>.json` and appends a summary line to `audit_logs/audit_trail.jsonl`.
   - Improved recommendations are staged as `pending_human_approval`. An operator records approval or rejection via `main.py approve` / `main.py reject`; the primary database is never automatically modified.

---

## 3. Repository & Module Map

| Path | Responsibility |
| :--- | :--- |
| [main.py](file:///a:/projects/QueryDoc/main.py) | CLI entry point (`workload`, `investigate`, `approve`, `reject`) |
| [agent/pipeline.py](file:///a:/projects/QueryDoc/agent/pipeline.py) | End-to-end `optimize_query()` orchestrator |
| [agent/database/connection.py](file:///a:/projects/QueryDoc/agent/database/connection.py) | `.env`-backed `psycopg` connection factory (`get_connection`) |
| [agent/database/sql_validator.py](file:///a:/projects/QueryDoc/agent/database/sql_validator.py) | `sqlglot` read-only AST validator and `pg_catalog` allowlist checks |
| [agent/database/diagnostic_service.py](file:///a:/projects/QueryDoc/agent/database/diagnostic_service.py) | Aggregates plan, table, column, index, and workload stats into `DiagnosticReport` |
| [agent/database/explain_service.py](file:///a:/projects/QueryDoc/agent/database/explain_service.py) | Safe `EXPLAIN` runner (`allow_analyze` gate + `READ ONLY` txn) and node flattener |
| [agent/database/plan_analyzer.py](file:///a:/projects/QueryDoc/agent/database/plan_analyzer.py) | Deterministic plan observation/warning rules (scans, joins, skew, spills) |
| [agent/database/table_stats.py](file:///a:/projects/QueryDoc/agent/database/table_stats.py) | `pg_class` & `pg_stat_user_tables` metrics |
| [agent/database/column_stats.py](file:///a:/projects/QueryDoc/agent/database/column_stats.py) | `pg_stats` distribution metrics (`null_frac`, `n_distinct`, MCVs, histograms) |
| [agent/database/index_stats.py](file:///a:/projects/QueryDoc/agent/database/index_stats.py) | `pg_stat_user_indexes` & `pg_index` definitions, sizes, scans, validity |
| [agent/database/query_service.py](file:///a:/projects/QueryDoc/agent/database/query_service.py) | `pg_stat_statements` top-N queries and normalized SQL matching |
| [agent/database/init.sql](file:///a:/projects/QueryDoc/agent/database/init.sql) | Synthetic dataset (`customers`: 10k rows; `orders`: 500k skewed rows) |
| [agent/tools/postgres_tools.py](file:///a:/projects/QueryDoc/agent/tools/postgres_tools.py) | LangChain `@tool` wrappers exposed to the LangGraph agent |
| [agent/graph/query_doctor_graph.py](file:///a:/projects/QueryDoc/agent/graph/query_doctor_graph.py) | `QueryDoctorState`, graph nodes, conditional edges, Gemini integration |
| [agent/validation/index_validator.py](file:///a:/projects/QueryDoc/agent/validation/index_validator.py) | Deterministic index candidate parser, redundancy checker, canonical SQL builder |
| [agent/benchmark/sandbox_benchmark.py](file:///a:/projects/QueryDoc/agent/benchmark/sandbox_benchmark.py) | Isolated `querydoctor_sandbox` provisioning and median before/after benchmarking |
| [agent/audit/audit_logger.py](file:///a:/projects/QueryDoc/agent/audit/audit_logger.py) | Per-run JSON and JSONL audit persistence + human approval recording |
| [models/](file:///a:/projects/QueryDoc/models/__init__.py) | Pydantic v2 schemas (`DiagnosticReport`, `AgentAnalysisOutput`, `ValidationResult`, `BenchmarkComparison`, `FinalOptimizationReport`) |
| [infrastructure/docker-compose.yml](file:///a:/projects/QueryDoc/infrastructure/docker-compose.yml) | PostgreSQL 17 container with `pg_stat_statements` preloaded |
| [tests/](file:///a:/projects/QueryDoc/tests/test_phase1_diagnostics.py) | Automated `pytest` suite covering Phases 1–5 (`23` tests) |

---

## 4. Verified Demonstration Walkthrough

The synthetic PostgreSQL database (`querydoctor`) contains `customers` (10,000 rows) and `orders` (500,000 rows, `50 MB`) with skewed `status` values (`PENDING` ~2%, `PROCESSING` ~8%, `SHIPPED` ~20%, `DELIVERED` ~70%) and existing indexes `orders_pkey` (`11 MB`, on `id`) and `idx_orders_status` (`3448 kB`, on `status`).

### Case A: Missing Index (`SELECT * FROM orders WHERE customer_id = 42`)

Observed live CLI output (Run ID `b2899a68066b`):

- **Baseline Plan (`EXPLAIN`)**: `Gather` (`Total Cost=8164.17`, `Est Rows=50.0`) → `Seq Scan` on `orders` (`Total Cost=7159.17`, worker `Est Rows=21.0`).
- **Gemini Analysis**: Identified that `orders_pkey` and `idx_orders_status` cannot filter `customer_id`, cited `n_distinct=9976.0` across `500,000` rows, noted write/storage trade-offs, and proposed a B-tree index on `orders(customer_id)`.
- **Validator**: Approved and generated `CREATE INDEX qd_idx_orders_customer_id ON public.orders USING btree (customer_id)`.
- **Sandbox Benchmark (`querydoctor_sandbox`, median of 5 runs after 1 warm-up)**:
  - **Before**: `13.512 ms`, `4555.0` buffer blocks, `Gather -> Seq Scan`
  - **After**: `0.195 ms` (**`+98.56%` faster**), `56.0` buffer blocks (**`+98.77%` fewer blocks**), `Bitmap Heap Scan -> Bitmap Index Scan`
- **Approval State**: `pending_human_approval` (primary `querydoctor` DB unchanged).

### Case B: Already-Indexed Skewed Column (`SELECT * FROM orders WHERE status = 'PENDING'`)

- Baseline plan already uses `Bitmap Heap Scan` → `Bitmap Index Scan` on `idx_orders_status` (`Plan Rows=10150`).
- Even if an LLM were to suggest a duplicate index on `orders(status)`, `validate_index_candidate()` deterministically rejects it as a duplicate of `idx_orders_status` before touching the sandbox.

---

## 5. Key Engineering Decisions & Limitations

1. **Deterministic Python over LLM Self-Verification**: Gemini never decides whether its recommendation is valid or effective; `index_validator.py` and `sandbox_benchmark.py` enforce correctness and measure real execution metrics.
2. **Estimated vs. Actual Metric Separation**: `Plan Rows` on a filtered `Seq Scan` reflects estimated *surviving* rows (e.g., `21`), not the `500,000` heap rows scanned. QueryDoctor keeps `execution_time_ms`, `actual_rows`, and `buffers` strictly `None` on non-analyzed plans and inspects `total_cost` + `table_stats` alongside `Plan Rows`.
3. **Current Scope & Limitations**:
   - Automated validation and sandbox execution currently support **single-statement `CREATE INDEX` optimizations** (`btree`, `hash`, `gin`, `gist`, `brin`, optional `INCLUDE` and partial `WHERE`). Query rewrites are reported as advisory text rather than auto-benchmarked.
   - Sandbox benchmarks measure **single-session warm-cache read latency and buffer blocks**; they do not yet simulate concurrent `INSERT`/`UPDATE`/`DELETE` write amplification under production load.
   - `backend/` is currently an empty placeholder directory; all orchestration and CLI entry points live in Python (`main.py` and `agent/`).

---

## 6. Quick Interview Pitch (30-Second Summary)

> *"QueryDoctor is an AI-assisted PostgreSQL optimization agent built with Python, LangGraph, Gemini, `sqlglot`, and PostgreSQL 17. Instead of letting an LLM run arbitrary SQL, the system gathers real execution plans and `pg_stats`/`pg_index`/`pg_stat_statements` evidence via guarded read-only tools, uses Gemini to propose structured index candidates, validates those candidates deterministically in Python against `pg_catalog` and existing left-prefix indexes, and proves performance impact in an isolated sandbox database using multi-run median `EXPLAIN (ANALYZE, BUFFERS)` before staging changes for human approval."*

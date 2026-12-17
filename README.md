# QueryDoctor

AI-powered PostgreSQL performance investigation, deterministic optimization validation, and sandboxed before/after benchmarking.

**Core Engineering Principle:**
> **LLM proposes -> Deterministic Python validates -> Isolated PostgreSQL sandbox benchmarks -> Human approves.**

---

## Setup Instructions

1. **Start PostgreSQL 17 (`pg_stat_statements` enabled):**
   ```powershell
   docker compose -f infrastructure/docker-compose.yml up -d
   ```

2. **Configure environment variables:**
   Copy `.env.example` to `.env` and add your `GEMINI_API_KEY`:
   ```env
   PGHOST=localhost
   PGPORT=5432
   PGDATABASE=querydoctor
   PGUSER=qd_admin
   PGPASSWORD=dev_only_password
   PGSANDBOX_DATABASE=querydoctor_sandbox
   GEMINI_API_KEY=<your-gemini-api-key>
   GEMINI_MODEL=gemini-2.5-flash
   ```

3. **Create / activate Python 3.12 virtual environment and install dependencies:**
   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

---

## Demonstration Scenarios

### 1. View top workload queries (`pg_stat_statements`)
```powershell
.\.venv\Scripts\python.exe main.py workload --limit 5
```

### 2. Investigate an unindexed query (End-to-End Optimization Demo)
```powershell
.\.venv\Scripts\python.exe main.py investigate "SELECT * FROM orders WHERE customer_id = 42"
```
This runs:
1. SQL AST + catalog validation + `EXPLAIN (FORMAT JSON, SUMMARY)` + table/column/index/workload stats.
2. LangGraph + Gemini diagnostic reasoning (`AgentAnalysisOutput`).
3. Deterministic index validation (`validate_index_candidate`) checking schema allowlist and existing/redundant indexes.
4. Isolated sandbox (`querydoctor_sandbox`) before/after `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` across 1 warm-up + 5 measured median runs.
5. Audit logging under `audit_logs/<run_id>.json` and `audit_logs/audit_trail.jsonl`, staged as `pending_human_approval`.

### 3. Record Human Approval / Rejection
```powershell
.\.venv\Scripts\python.exe main.py approve <run_id> --reviewer your_name --note "Verified in sandbox"
```

### 4. Investigate an already-indexed skewed query
```powershell
.\.venv\Scripts\python.exe main.py investigate "SELECT * FROM orders WHERE status = 'PENDING'"
```

---

## Run Automated Test Suite

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

See [docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md) for the complete project explanation and walkthrough, and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the architecture diagram, decision log, and interview revision notes.

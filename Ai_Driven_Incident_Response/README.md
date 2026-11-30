# AI-Driven Incident Response & IT Alert Management System

An autonomous, safe, and auditable Incident Management and Remediation Platform powered by **n8n**, **Google Gemini**, **PostgreSQL + pgvector**, and **Telegram Approval State Machines**.

---

## 🏛️ Architecture Overview

```
[ Monitoring / Alert Sources ]
 (Prometheus / Grafana / Webhooks)
               │
               ▼
      [ n8n Webhook Ingestion ] (Phase 3)
               │
               ├──> Payload Normalization & Deduplication (alerts table)
               ├──> Gemini Flash Triage & Root Cause Hypothesis (ai_logs)
               │
               ▼
 [ pgvector Semantic SOP Retrieval ] (Phase 2)
  (Cosine similarity search over runbooks table)
               │
               ▼
    [ Safety Policy Engine ] (Phase 4)
  (Safe vs Destructive Command Categorization)
       │                              │
   [Safe Cmd]                   [Destructive Cmd]
       │                              │
       ▼                              ▼
 [Direct Exec]               [Telegram Approval Gate]
 (Dry-run First)             ([Approve] / [Reject] Inline)
       │                              │
       └──────────────┬───────────────┘
                      │
                      ▼
            [ Remediation Runner ]
           (actions & timeline tables)
                      │
                      ▼
     [ Automated Verification Engine ] (Phase 5)
          (HTTP / Service Probes)
          │                     │
      [Passed]               [Failed]
          │                     │
          ▼                     ▼
[Gemini Post-Mortem]      [Escalate to On-Call]
(Executive Summary, RCA) (Telegram & Email Alerts)
```

---

## 🔬 Reference Repositories Synthesized

1. **[RAG_pgvector](https://github.com/haripriyasb/RAG_pgvector)**: PostgreSQL schema design with pgvector vector types, cosine-distance retrieval index (`hnsw`), and database setup patterns.
2. **[autonomous-agent-runbook-guard](https://github.com/Eldergenix/autonomous-agent-runbook-guard)**: Deterministic command safety filtering (`safe` vs `destructive`), `dry_run` by default execution receipts, and typed audit bundles.
3. **[RAG_with_n8n](https://github.com/akshaykarthicks/RAG_with_n8n)**: n8n workflow pipelines, webhook intake routing, and vector store integration.

---

## 🗄️ Database Schema (PostgreSQL + pgvector)

| Table | Responsibility | Key Attributes |
|---|---|---|
| `incidents` | Master incident lifecycle | `id (UUID)`, `title`, `severity`, `status`, `postmortem` |
| `alerts` | Webhook alert ingestion & deduplication | `fingerprint (UNIQUE)`, `raw_payload`, `normalized_payload`, `deduplicated` |
| `runbooks` | SOP chunks & vector embeddings | `embedding (VECTOR(768))`, `content`, `chunk_index`, `metadata` |
| `actions` | Remediation commands & receipts | `command`, `command_type`, `approval_status`, `dry_run`, `stdout/stderr` |
| `timeline` | Chronological audit trail | `event_type`, `description`, `actor`, `metadata` |
| `ai_logs` | Audit trail of all LLM reasoning | `model`, `prompt`, `response`, `token_count`, `latency_ms` |

---

## 🚀 Quickstart & Setup (Phase 1)

### 1. Python Environment Setup
```powershell
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Configure Environment
Copy `.env.example` to `.env` and configure your PostgreSQL connection:
```powershell
Copy-Item .env.example .env
```

### 3. Initialize Database & Tables
```powershell
python db/setup_db.py
```

### 4. Run Phase 1 Verification
```powershell
python db/verify_schema.py
```
Expected output: JSON verification report with `"status": "PASS"`.

---

## 📦 Deployment via Docker / Coolify (Optional)
If running inside Docker or deploying on Coolify:
```bash
docker compose up -d
```

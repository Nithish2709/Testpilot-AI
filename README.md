# TestPilot AI — Autonomous Multi-Agent Application Testing & Reliability Platform

TestPilot AI accepts authorized target application URLs and feature descriptions, analyzes requirements using LangGraph agents, generates realistic user personas and versioned workflows, orchestrates hybrid API (Locust) + real-browser (Playwright) tests, detects functional/concurrency/performance defects, and renders evidence-backed engineering reports.

---

## Tech Stack
- **Backend:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.x, Alembic
- **Database:** PostgreSQL 16+
- **Async & Cache:** Celery, Redis (with in-memory test fallback)
- **AI Orchestration & Gateway:** LangGraph + Provider-Independent AI Gateway (`OpenRouter`, `Groq`, `Sarvam AI`)
- **Security:** Argon2id password hashing, JWT Access + Refresh tokens, RBAC (`admin`, `developer`, `viewer`), SSRF & DNS rebinding protection, Redis-backed rate limiting & idempotency
- **Testing & Load Engines:** Locust, Playwright, Pytest

---

## Local Setup Instructions

### 1. Clone & Install Dependencies
```bash
pip install -r requirements.txt
```

### 2. Configure Environment Variables
Copy the safe environment template and fill in your PostgreSQL credentials, JWT secret, and AI provider keys (never commit `.env`):
```bash
cp .env.example .env
```

Key AI Gateway variables in `.env`:
```ini
AI_PRIMARY_PROVIDER=openrouter
AI_PROVIDER_ORDER=openrouter,groq,sarvam

OPENROUTER_API_KEY=<your-openrouter-key>
GROQ_API_KEY=<your-groq-key>
SARVAM_API_KEY=<your-sarvam-key>

OPENROUTER_MODEL=meta-llama/llama-3.3-70b-instruct:free
GROQ_MODEL=llama-3.3-70b-versatile
SARVAM_MODEL=sarvam-105b
```

### 3. Apply PostgreSQL Migrations
Ensure PostgreSQL is running and database `testpilot_ai` exists:
```bash
alembic upgrade head
```

### 4. Run the FastAPI Server
```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```
- Swagger UI: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`
- OpenAPI Spec: `http://localhost:8000/openapi.json`

### 5. Run Celery Background Worker (Optional in Dev when `CELERY_TASK_ALWAYS_EAGER=false`)
```bash
celery -A app.workers.celery_app worker --loglevel=info
```

### 6. Run Automated Test Suite
All database, API, security, multi-provider AI gateway, and LangGraph tests run offline without consuming real LLM credits:
```bash
pytest -v
```

---

## Architecture & Stage Documentation
- [Stage 1 Requirements Engineering](TESTPILOT_AI_STAGE_1_REQUIREMENTS_ENGINEERING.md)
- [Stage 3 Software Architecture](STAGE_3_SOFTWARE_ARCHITECTURE.md)
- [Stage 4 UML Design Specification](TESTPILOT_AI_STAGE_4_UML_DESIGN.md)
- [Stage 5 PostgreSQL Database Schema](TESTPILOT_AI_STAGE_5_POSTGRESQL_SCHEMA.md)
- [Stage 6 Module-Level Design](testpilot_ai_module_level_design(Stage%206).md)
- [Stage 7 API Design & Multi-Provider AI Gateway](TESTPILOT_AI_STAGE_7_API_AND_GATEWAY.md)

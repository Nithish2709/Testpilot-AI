"""FastAPI application entry point for TestPilot AI API."""

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.v1 import (
    analytics,
    applications,
    auth,
    evidence,
    jobs_admin,
    projects,
    requirements_personas_workflows,
    security_assessments,
    security_authorizations,
    test_runs_reports,
)
from app.core.config import get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware


def create_app() -> FastAPI:
    """Construct and configure the TestPilot AI FastAPI application."""
    configure_logging()
    settings = get_settings()

    tags_metadata = [
        {"name": "Authentication", "description": "Argon2id + JWT registration, login, refresh rotation, logout, and RBAC."},
        {"name": "Applications", "description": "Independent registration of authorized target web/API applications with SSRF protection."},
        {"name": "Projects", "description": "Testing projects (1 Project targets exactly 1 TargetApplication)."},
        {"name": "Requirements, Personas, Workflows & Configs", "description": "AI requirement analysis, persona modeling, versioned workflows with review gates, and test templates."},
        {"name": "Test Runs & Reports", "description": "Asynchronous test run orchestration, immutable config snapshots, cancellation, results, and reports."},
        {"name": "Evidence", "description": "Secure retrieval of persisted browser evidence metadata and stored screenshot/DOM artifacts."},
        {"name": "Analytics", "description": "Deterministic execution summary, workflow/endpoint analytics, and bottleneck detection."},
        {"name": "Security Authorizations", "description": "Explicit, scope-bound target authorization and safety controls for security assessments."},
        {"name": "Security Assessments", "description": "Authorized security assessment lifecycle linked 1:1 with TestRun."},
        {"name": "Jobs & System Health", "description": "Background job tracking, API health, and Admin AI Gateway provider telemetry."},
    ]

    application = FastAPI(
        title="TestPilot AI API",
        version=settings.app_version,
        description=(
            "Autonomous Multi-Agent Application Testing and Reliability Platform API. "
            "Supports authorized application testing using hybrid Locust + Playwright simulation, "
            "versioned workflows, immutable execution snapshots, and a multi-provider AI Gateway "
            "(OpenRouter, Groq, Sarvam AI)."
        ),
        openapi_tags=tags_metadata,
        openapi_url="/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
    )

    # Security & Observability Middleware
    application.add_middleware(RequestContextMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID", "X-Correlation-ID"],
    )

    # Centralized Exception Handlers
    register_exception_handlers(application)

    # API v1 Router Registration
    api_v1 = APIRouter(prefix=settings.api_v1_prefix)
    api_v1.include_router(auth.router)
    api_v1.include_router(applications.router)
    api_v1.include_router(projects.router)
    api_v1.include_router(requirements_personas_workflows.router)
    api_v1.include_router(test_runs_reports.router)
    api_v1.include_router(evidence.router)
    api_v1.include_router(analytics.router)
    api_v1.include_router(security_authorizations.router)
    api_v1.include_router(security_assessments.router)
    api_v1.include_router(jobs_admin.router)

    application.include_router(api_v1)
    return application


app = create_app()

"""Pydantic v2 schemas for Phase 5.3 SecurityAssessment lifecycle."""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
import uuid
from pydantic import BaseModel, ConfigDict, Field, field_validator

SecurityCategory = Literal[
    "authentication",
    "authorization",
    "sql_injection",
    "xss",
    "api_security",
    "csrf",
    "business_logic",
    "rate_limiting",
    "misconfiguration",
]

SECURITY_ASSESSMENT_SCHEMA_VERSION = "1.0"


class SecurityAssessmentCreate(BaseModel):
    """Request payload to create & queue an authorized security assessment."""

    model_config = ConfigDict(extra="forbid")

    authorization_id: uuid.UUID
    config_id: Optional[uuid.UUID] = None
    enabled_categories: List[SecurityCategory] = Field(
        default_factory=lambda: ["misconfiguration", "api_security"],
        min_length=1,
        max_length=9,
    )
    max_rps: Optional[int] = Field(default=None, ge=1, le=50)
    max_concurrency: Optional[int] = Field(default=None, ge=1, le=10)
    duration_seconds: int = Field(default=60, ge=1, le=3600)
    target_domains: Optional[List[str]] = Field(default=None, min_length=1, max_length=20)
    target_path_prefixes: Optional[List[str]] = Field(default=None, min_length=1, max_length=50)

    @field_validator("enabled_categories")
    @classmethod
    def dedupe_categories(cls, values: List[SecurityCategory]) -> List[SecurityCategory]:
        seen = set()
        out: List[SecurityCategory] = []
        for v in values:
            if v not in seen:
                seen.add(v)
                out.append(v)
        return out


class SecurityAssessmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    assessment_id: uuid.UUID
    test_run_id: uuid.UUID
    authorization_id: uuid.UUID
    project_id: uuid.UUID
    created_by: uuid.UUID
    status: str
    enabled_categories: List[str]
    config_snapshot: Dict[str, Any]
    scope_snapshot: Dict[str, Any]
    schema_version: str
    failure_category: Optional[str] = None
    failure_detail: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None
    created_at: datetime


class SecurityAssessmentStatusOut(BaseModel):
    assessment_id: uuid.UUID
    test_run_id: uuid.UUID
    authorization_id: uuid.UUID
    status: str
    failure_category: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    cancelled_at: Optional[datetime] = None

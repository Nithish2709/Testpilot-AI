"""Pydantic v2 schemas for Phase 5.2 TargetAuthorization & runtime safety validation."""

from datetime import datetime
import re
from typing import List, Literal, Optional
import uuid
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))*$"
)


class TargetAuthorizationCreate(BaseModel):
    """Explicit target authorization request (no wildcard domains permitted)."""

    model_config = ConfigDict(extra="forbid")

    application_id: uuid.UUID
    environment: Literal["dev", "sandbox", "staging", "production"] = "staging"
    allowed_domains: List[str] = Field(min_length=1, max_length=20)
    allowed_ports: List[int] = Field(default_factory=lambda: [443, 80], min_length=1, max_length=10)
    allowed_path_prefixes: List[str] = Field(default_factory=lambda: ["/"], min_length=1, max_length=50)
    max_rps: int = Field(default=5, ge=1, le=50)
    max_concurrency: int = Field(default=2, ge=1, le=10)
    allow_destructive: bool = False
    valid_from: Optional[datetime] = None
    valid_until: datetime
    authorization_note: Optional[str] = Field(default=None, max_length=2000)

    @field_validator("allowed_domains")
    @classmethod
    def validate_exact_domains(cls, values: List[str]) -> List[str]:
        cleaned: List[str] = []
        seen = set()
        for raw in values:
            host = raw.strip().lower()
            if not host or "*" in host:
                raise ValueError("Wildcard domains are not permitted; provide exact hostnames only.")
            if "://" in host or "/" in host or ":" in host or any(ch.isspace() for ch in host):
                raise ValueError(f"Domain '{raw}' must be a bare hostname without scheme, port, or path.")
            if not _HOSTNAME_RE.match(host):
                raise ValueError(f"Invalid hostname '{raw}'.")
            if host not in seen:
                seen.add(host)
                cleaned.append(host)
        return cleaned

    @field_validator("allowed_ports")
    @classmethod
    def validate_ports(cls, values: List[int]) -> List[int]:
        cleaned: List[int] = []
        seen = set()
        for p in values:
            if isinstance(p, bool) or not (1 <= int(p) <= 65535):
                raise ValueError(f"Port '{p}' must be between 1 and 65535.")
            if p not in seen:
                seen.add(p)
                cleaned.append(int(p))
        return cleaned

    @field_validator("allowed_path_prefixes")
    @classmethod
    def validate_path_prefixes(cls, values: List[str]) -> List[str]:
        cleaned: List[str] = []
        seen = set()
        for raw in values:
            p = raw.strip()
            if not p.startswith("/"):
                raise ValueError(f"Path prefix '{raw}' must start with '/'.")
            if ".." in p or "?" in p or "#" in p or "*" in p or any(ch.isspace() for ch in p):
                raise ValueError(f"Path prefix '{raw}' contains disallowed traversal, wildcard, or query syntax.")
            if p not in seen:
                seen.add(p)
                cleaned.append(p)
        return cleaned

    @model_validator(mode="after")
    def validate_window(self) -> "TargetAuthorizationCreate":
        if self.valid_from is not None and self.valid_until <= self.valid_from:
            raise ValueError("valid_until must be strictly later than valid_from.")
        return self


class TargetAuthorizationRevoke(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Optional[str] = Field(default=None, max_length=1000)


class TargetAuthorizationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    authorization_id: uuid.UUID
    project_id: uuid.UUID
    application_id: uuid.UUID
    approved_by: uuid.UUID
    environment: str
    allowed_domains: List[str]
    allowed_ports: List[int]
    allowed_path_prefixes: List[str]
    max_rps: int
    max_concurrency: int
    allow_destructive: bool
    status: str
    authorization_note: Optional[str] = None
    valid_from: datetime
    valid_until: datetime
    revoked_at: Optional[datetime] = None
    revoked_by: Optional[uuid.UUID] = None
    revocation_reason: Optional[str] = None
    created_at: datetime

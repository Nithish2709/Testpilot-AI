"""Target application registration schemas."""

from datetime import datetime
from typing import Literal, Optional
import uuid
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.core.security import validate_target_url


class ApplicationCreate(BaseModel):
    application_name: str = Field(min_length=2, max_length=150)
    application_url: str = Field(min_length=8, max_length=2048)
    application_type: Literal["web", "api", "hybrid"] = "hybrid"

    @field_validator("application_url")
    @classmethod
    def check_safe_url(cls, value: str) -> str:
        return validate_target_url(value)


class ApplicationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    application_id: uuid.UUID
    owner_id: Optional[uuid.UUID] = None
    application_name: str
    application_url: str
    application_type: str
    created_at: datetime
    updated_at: datetime

"""Project management schemas (1 Project -> Exactly 1 TargetApplication)."""

from datetime import datetime
from typing import Literal, Optional
import uuid
from pydantic import BaseModel, ConfigDict, Field


class ProjectCreate(BaseModel):
    application_id: uuid.UUID
    project_name: str = Field(min_length=2, max_length=150)
    description: Optional[str] = Field(default=None, max_length=4000)


class ProjectUpdate(BaseModel):
    project_name: Optional[str] = Field(default=None, min_length=2, max_length=150)
    description: Optional[str] = Field(default=None, max_length=4000)
    status: Optional[Literal["active", "archived", "disabled"]] = None


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    project_id: uuid.UUID
    user_id: uuid.UUID
    application_id: Optional[uuid.UUID] = None
    project_name: str
    description: Optional[str] = None
    status: str
    created_at: datetime
    updated_at: datetime

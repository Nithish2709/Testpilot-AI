"""Requirements and Personas schemas."""

from datetime import datetime
from typing import Literal, Optional
import uuid
from pydantic import BaseModel, ConfigDict, Field


class RequirementAnalyzeRequest(BaseModel):
    feature_descriptions: str = Field(min_length=10, max_length=20000)
    expected_behaviour: str = Field(min_length=5, max_length=10000)
    default_priority: Literal["low", "medium", "high", "critical"] = "medium"


class RequirementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    requirement_id: uuid.UUID
    project_id: uuid.UUID
    title: str
    description: Optional[str] = None
    expected_behaviour: str
    priority: str
    created_at: datetime
    updated_at: datetime


class PersonaCreate(BaseModel):
    persona_name: str = Field(min_length=2, max_length=100)
    user_role: str = Field(min_length=2, max_length=50)
    behaviour_description: Optional[str] = Field(default=None, max_length=4000)


class PersonaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    persona_id: uuid.UUID
    project_id: uuid.UUID
    persona_name: str
    user_role: str
    behaviour_description: Optional[str] = None
    created_at: datetime
    updated_at: datetime

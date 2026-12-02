"""Standardized API response envelopes, pagination metadata, and async job contracts."""

from datetime import datetime
from typing import Any, Dict, Generic, List, Optional, TypeVar
from pydantic import BaseModel, Field

T = TypeVar("T")


class ApiResponse(BaseModel, Generic[T]):
    success: bool = True
    message: str
    data: T


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: Dict[str, Any] = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    success: bool = False
    error: ErrorDetail
    request_id: str


class PaginationMeta(BaseModel):
    page: int
    page_size: int
    total_items: int
    total_pages: int


class PaginatedData(BaseModel, Generic[T]):
    items: List[T]
    pagination: PaginationMeta


class JobAcceptedData(BaseModel):
    job_id: str
    status: str = "queued"
    resource_id: Optional[str] = None
    resource_type: Optional[str] = None
    status_url: str


class JobStatusOut(BaseModel):
    job_id: str
    job_type: str
    status: str
    resource_id: Optional[str] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    updated_at: datetime

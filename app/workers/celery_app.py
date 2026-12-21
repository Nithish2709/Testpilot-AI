"""Celery application configuration backed by Redis."""

from celery import Celery
from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "testpilot_ai",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.workers.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_always_eager=settings.celery_task_always_eager,
    task_time_limit=settings.celery_task_time_limit,
    task_soft_time_limit=max(10, settings.celery_task_time_limit - 15),
    broker_connection_retry_on_startup=False,
)

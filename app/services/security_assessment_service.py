"""Deterministic SecurityAssessment lifecycle & execution integration service (Phase 5.3)."""

from datetime import datetime, timezone
import math
from typing import Any, Dict, List, Optional, Tuple
import uuid
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from app.core.cache import get_cache_backend, job_store
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ValidationDomainError,
)
from app.core.middleware import log_audit_event
from app.models import (
    SecurityAssessment,
    TargetAuthorization,
    TestConfiguration,
    TestRun,
    User,
)
from app.repositories.domain import TestConfigurationRepository
from app.schemas.security_assessment import (
    SECURITY_ASSESSMENT_SCHEMA_VERSION,
    SecurityAssessmentCreate,
)
from app.services.evidence_service import sanitize_text_secrets
from app.services.platform_service import ensure_writer, get_owned_project_or_403
from app.services.target_authorization_service import TargetAuthorizationService

_TERMINAL_STATES = {"completed", "failed", "cancelled"}


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _path_is_covered_by(candidate: str, allowed_prefixes: List[str]) -> bool:
    cand = candidate.strip()
    if not cand.startswith("/") or ".." in cand:
        return False
    for pref in allowed_prefixes:
        if pref == "/":
            return True
        clean = pref.rstrip("/")
        if cand == clean or cand.startswith(clean + "/"):
            return True
    return False


class SecurityAssessmentService:
    """
    Coordinates SecurityAssessment creation, immutable scope snapshotting, atomic lifecycle
    transitions, cancellation, and synchronization with the linked TestRun.

    Terminal states (completed, failed, cancelled) can never be overwritten.
    """

    @staticmethod
    def _build_frozen_scope(
        auth: TargetAuthorization,
        payload: SecurityAssessmentCreate,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        allowed_domains_set = {d.lower() for d in (auth.allowed_domains or [])}
        if payload.target_domains:
            req_domains = [d.strip().lower() for d in payload.target_domains]
            out_of_scope = [d for d in req_domains if d not in allowed_domains_set]
            if out_of_scope:
                raise ValidationDomainError(
                    code="SCOPE_EXCEEDS_AUTHORIZATION",
                    message=f"Requested domains exceed authorization scope: {', '.join(out_of_scope)}.",
                )
            eff_domains = req_domains
        else:
            eff_domains = list(auth.allowed_domains)

        if payload.target_path_prefixes:
            req_paths = [p.strip() for p in payload.target_path_prefixes]
            bad_paths = [p for p in req_paths if not _path_is_covered_by(p, auth.allowed_path_prefixes or [])]
            if bad_paths:
                raise ValidationDomainError(
                    code="SCOPE_EXCEEDS_AUTHORIZATION",
                    message="Requested path prefixes exceed authorization scope.",
                )
            eff_paths = req_paths
        else:
            eff_paths = list(auth.allowed_path_prefixes)

        eff_rps = payload.max_rps if payload.max_rps is not None else auth.max_rps
        if eff_rps > auth.max_rps:
            raise ValidationDomainError(
                code="RATE_LIMIT_EXCEEDS_AUTHORIZATION",
                message=f"Requested max_rps ({eff_rps}) exceeds authorization limit ({auth.max_rps}).",
            )

        eff_conc = payload.max_concurrency if payload.max_concurrency is not None else auth.max_concurrency
        if eff_conc > auth.max_concurrency:
            raise ValidationDomainError(
                code="CONCURRENCY_EXCEEDS_AUTHORIZATION",
                message=f"Requested max_concurrency ({eff_conc}) exceeds authorization limit ({auth.max_concurrency}).",
            )

        scope_snapshot = {
            "authorization_id": str(auth.authorization_id),
            "application_id": str(auth.application_id),
            "environment": auth.environment,
            "allowed_domains": eff_domains,
            "allowed_ports": list(auth.allowed_ports),
            "allowed_path_prefixes": eff_paths,
            "max_rps": eff_rps,
            "max_concurrency": eff_conc,
            "allow_destructive": bool(auth.allow_destructive),
            "valid_from": _ensure_utc(auth.valid_from).isoformat() if auth.valid_from else None,
            "valid_until": _ensure_utc(auth.valid_until).isoformat() if auth.valid_until else None,
        }
        config_snapshot = {
            "enabled_categories": list(payload.enabled_categories),
            "max_rps": eff_rps,
            "max_concurrency": eff_conc,
            "duration_seconds": payload.duration_seconds,
            "test_type": "security_assessment",
            "virtual_users": eff_conc,
            "ramp_up_seconds": 0,
        }
        return scope_snapshot, config_snapshot

    @staticmethod
    def _resolve_or_create_config(
        db: Session,
        *,
        project_id: uuid.UUID,
        config_id: Optional[uuid.UUID],
        eff_conc: int,
        duration_seconds: int,
    ) -> TestConfiguration:
        if config_id is not None:
            cfg = TestConfigurationRepository.get_by_id(db, config_id)
            if cfg is None:
                raise NotFoundError(code="CONFIG_NOT_FOUND", message="The specified test configuration does not exist.")
            if cfg.project_id != project_id:
                raise ValidationDomainError(
                    code="CROSS_PROJECT_CONFIG",
                    message="Test configuration must belong to the same project.",
                )
            return cfg
        cfg = TestConfiguration(
            project_id=project_id,
            config_name=f"Security Assessment ({uuid.uuid4().hex[:8]})",
            virtual_users=max(1, min(eff_conc, 10)),
            duration_seconds=max(1, duration_seconds),
            test_type="functional",
            ramp_up_seconds=0,
        )
        db.add(cfg)
        db.flush()
        return cfg

    @classmethod
    def create_assessment(
        cls,
        db: Session,
        *,
        project_id: uuid.UUID,
        payload: SecurityAssessmentCreate,
        current_user: User,
    ) -> SecurityAssessment:
        ensure_writer(current_user)
        get_owned_project_or_403(db, project_id, current_user)

        # Enforce Phase 5.2 explicit active authorization gate
        auth = TargetAuthorizationService.validate_active_authorization(
            db,
            authorization_id=payload.authorization_id,
            project_id=project_id,
            actor_id=str(current_user.user_id),
        )
        scope_snapshot, config_snapshot = cls._build_frozen_scope(auth, payload)

        cfg = cls._resolve_or_create_config(
            db,
            project_id=project_id,
            config_id=payload.config_id,
            eff_conc=config_snapshot["max_concurrency"],
            duration_seconds=payload.duration_seconds,
        )

        # Reuse standard TestRun lifecycle (1:1 link)
        run = TestRun(
            project_id=project_id,
            config_id=cfg.config_id,
            configuration_snapshot=config_snapshot,
            status="queued",
        )
        db.add(run)
        db.flush()

        assessment = SecurityAssessment(
            test_run_id=run.test_run_id,
            authorization_id=auth.authorization_id,
            project_id=project_id,
            created_by=current_user.user_id,
            status="queued",
            enabled_categories=list(payload.enabled_categories),
            config_snapshot=config_snapshot,
            scope_snapshot=scope_snapshot,
            schema_version=SECURITY_ASSESSMENT_SCHEMA_VERSION,
        )
        db.add(assessment)
        db.commit()
        db.refresh(assessment)

        log_audit_event(
            "SECURITY_ASSESSMENT_CREATED",
            actor_id=str(current_user.user_id),
            resource_type="security_assessment",
            resource_id=str(assessment.assessment_id),
            metadata={
                "project_id": str(project_id),
                "test_run_id": str(run.test_run_id),
                "authorization_id": str(auth.authorization_id),
                "categories": list(payload.enabled_categories),
            },
        )
        return assessment

    @staticmethod
    def get_assessment_or_404(
        db: Session,
        assessment_id: uuid.UUID,
        current_user: User,
    ) -> SecurityAssessment:
        assessment = db.get(SecurityAssessment, assessment_id)
        if assessment is None:
            raise NotFoundError(code="ASSESSMENT_NOT_FOUND", message="The requested security assessment does not exist.")
        try:
            get_owned_project_or_403(db, assessment.project_id, current_user)
        except AuthorizationError:
            raise NotFoundError(code="ASSESSMENT_NOT_FOUND", message="The requested security assessment does not exist.")
        return assessment

    @staticmethod
    def list_project_assessments(
        db: Session,
        *,
        project_id: uuid.UUID,
        current_user: User,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[SecurityAssessment], Dict[str, int]]:
        get_owned_project_or_403(db, project_id, current_user)
        stmt = (
            select(SecurityAssessment)
            .where(SecurityAssessment.project_id == project_id)
            .order_by(SecurityAssessment.created_at.desc())
        )
        all_items = list(db.execute(stmt).scalars().all())
        total = len(all_items)
        total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
        start = (page - 1) * page_size
        return all_items[start : start + page_size], {
            "page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": total_pages,
        }

    @staticmethod
    def claim_for_execution(db: Session, assessment_id: uuid.UUID) -> Optional[SecurityAssessment]:
        """Atomically transition queued -> running on both SecurityAssessment and linked TestRun."""
        now = datetime.now(timezone.utc)
        res = db.execute(
            update(SecurityAssessment)
            .where(
                SecurityAssessment.assessment_id == assessment_id,
                SecurityAssessment.status == "queued",
            )
            .values(status="running", started_at=now)
        )
        if not res.rowcount:
            db.rollback()
            return None
        assessment = db.get(SecurityAssessment, assessment_id)
        if assessment is not None:
            db.execute(
                update(TestRun)
                .where(TestRun.test_run_id == assessment.test_run_id, TestRun.status == "queued")
                .values(status="running", started_at=now)
            )
        db.commit()
        if assessment is not None:
            db.refresh(assessment)
        return assessment

    @staticmethod
    def complete_assessment(db: Session, assessment_id: uuid.UUID) -> bool:
        """Atomically mark a running assessment completed (never overwrites cancelled/failed)."""
        now = datetime.now(timezone.utc)
        res = db.execute(
            update(SecurityAssessment)
            .where(
                SecurityAssessment.assessment_id == assessment_id,
                SecurityAssessment.status == "running",
            )
            .values(status="completed", completed_at=now)
        )
        assessment = db.get(SecurityAssessment, assessment_id)
        if res.rowcount and assessment is not None:
            db.execute(
                update(TestRun)
                .where(TestRun.test_run_id == assessment.test_run_id, TestRun.status.in_(("queued", "running")))
                .values(status="completed", completed_at=now)
            )
        db.commit()
        return bool(res.rowcount)

    @staticmethod
    def fail_assessment(
        db: Session,
        assessment_id: uuid.UUID,
        *,
        failure_category: str,
        failure_detail: Optional[str] = None,
    ) -> bool:
        """Atomically mark a queued/running assessment failed (never overwrites terminal state)."""
        now = datetime.now(timezone.utc)
        safe_detail = sanitize_text_secrets(failure_detail) if failure_detail else None
        res = db.execute(
            update(SecurityAssessment)
            .where(
                SecurityAssessment.assessment_id == assessment_id,
                SecurityAssessment.status.in_(("queued", "running")),
            )
            .values(
                status="failed",
                failure_category=failure_category[:80],
                failure_detail=safe_detail,
                completed_at=now,
            )
        )
        assessment = db.get(SecurityAssessment, assessment_id)
        if res.rowcount and assessment is not None:
            db.execute(
                update(TestRun)
                .where(TestRun.test_run_id == assessment.test_run_id, TestRun.status.in_(("queued", "running")))
                .values(status="failed", completed_at=now)
            )
        db.commit()
        return bool(res.rowcount)

    @staticmethod
    def cancel_assessment(
        db: Session,
        *,
        assessment_id: uuid.UUID,
        current_user: User,
    ) -> Tuple[SecurityAssessment, bool]:
        """
        Idempotently cancel a queued/running SecurityAssessment and linked TestRun,
        publishing the Phase 4.7 cross-process cancellation signal.
        """
        ensure_writer(current_user)
        assessment = SecurityAssessmentService.get_assessment_or_404(db, assessment_id, current_user)
        if assessment.status in ("completed", "failed"):
            raise ConflictError(
                code="INVALID_ASSESSMENT_STATE",
                message=f"Cannot cancel a security assessment in terminal state '{assessment.status}'.",
            )
        if assessment.status == "cancelled":
            return assessment, False

        now = datetime.now(timezone.utc)
        res = db.execute(
            update(SecurityAssessment)
            .where(
                SecurityAssessment.assessment_id == assessment_id,
                SecurityAssessment.status.in_(("queued", "running")),
            )
            .values(status="cancelled", cancelled_at=now)
        )
        db.execute(
            update(TestRun)
            .where(TestRun.test_run_id == assessment.test_run_id, TestRun.status.in_(("queued", "running")))
            .values(status="cancelled", completed_at=now)
        )
        db.commit()
        db.refresh(assessment)

        signal_redis_backed = get_cache_backend().request_cancellation(
            str(assessment.test_run_id),
            actor_id=str(current_user.user_id),
            ttl_seconds=3600,
        )
        active_job_id = job_store.get_active_job("security_assessment", str(assessment.assessment_id))
        if active_job_id:
            existing = job_store.get_job(active_job_id) or {}
            job_store.save_job(
                active_job_id,
                {
                    **existing,
                    "job_id": active_job_id,
                    "job_type": "security_assessment",
                    "status": "cancelled",
                    "resource_id": str(assessment.assessment_id),
                    "updated_at": now.isoformat(),
                },
            )
            job_store.clear_active_job("security_assessment", str(assessment.assessment_id), active_job_id)

        log_audit_event(
            "SECURITY_ASSESSMENT_CANCELLED",
            actor_id=str(current_user.user_id),
            resource_type="security_assessment",
            resource_id=str(assessment.assessment_id),
            metadata={"test_run_id": str(assessment.test_run_id), "signal_redis_backed": signal_redis_backed},
        )
        return assessment, signal_redis_backed

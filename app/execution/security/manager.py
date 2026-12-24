"""
SecurityExecutionManager — coordinates explicitly registered security checks (Phase 5.4).

Reuses existing TestPilot safety primitives (TargetAuthorizationService, cancellation events,
bounded ThreadPoolExecutor concurrency, secret redaction) without creating a duplicate
Celery or Redis execution framework.
"""

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from datetime import datetime, timezone
import threading
from typing import Callable, Dict, List, Optional
from app.execution.security.base import SecurityCheck
from app.execution.security.contracts import (
    SecurityCheckContext,
    SecurityCheckExecutionSummary,
    SecurityCheckRequest,
    SecurityCheckResult,
    SecurityCheckStatus,
    normalize_security_check_result,
)
from app.execution.security.exceptions import (
    SecurityAuthorizationDeniedError,
    SecurityBudgetExhaustedError,
    SecurityCheckCancelledError,
    SecurityCheckConfigError,
    SecurityCheckError,
    SecurityCheckTimeoutError,
    SecurityHttpSafetyError,
    UnsupportedSecurityCheckError,
)
from app.execution.security.http_client import (
    OutboundAuthValidator,
    SafeSecurityHttpClient,
    SecurityHttpTransport,
    SharedRequestBudget,
)
from app.execution.security.registry import SecurityCheckRegistry

CancelProbe = Callable[[], bool]


class SecurityExecutionManager:
    """
    Validates, bounds, isolates, and executes registered SecurityCheck instances.

    Responsibilities:
    - Reject unregistered check IDs and checks disallowed by authorization context
    - Validate per-check configuration before execution
    - Enforce bounded concurrency, per-check timeouts, and per-check/global request budgets
    - Propagate cancellation signals across active checks
    - Isolate individual check exceptions into normalized error outcomes
    - Preserve deterministic result ordering matching resolved check_id order
    """

    def __init__(
        self,
        *,
        registry: SecurityCheckRegistry,
        auth_validator: OutboundAuthValidator,
        transport: SecurityHttpTransport,
    ) -> None:
        self._registry = registry
        self._auth_validator = auth_validator
        self._transport = transport

    def _validate_check_compatibility(
        self,
        check: SecurityCheck,
        context: SecurityCheckContext,
    ) -> None:
        spec = check.spec
        if spec.allow_destructive and not context.allow_destructive:
            raise UnsupportedSecurityCheckError(
                f"Check '{spec.check_id}' requires destructive operations, which are not authorized.",
                check_id=spec.check_id,
            )
        missing_perms = set(spec.required_permissions) - set(context.granted_permissions)
        if missing_perms:
            raise UnsupportedSecurityCheckError(
                f"Check '{spec.check_id}' requires missing permissions: {', '.join(sorted(missing_perms))}.",
                check_id=spec.check_id,
            )
        missing_caps = set(spec.capabilities) - set(context.supported_capabilities)
        if missing_caps:
            raise UnsupportedSecurityCheckError(
                f"Check '{spec.check_id}' requires unsupported capabilities: "
                f"{', '.join(sorted(c.value for c in missing_caps))}.",
                check_id=spec.check_id,
            )

    def validate_request(self, request: SecurityCheckRequest) -> List[tuple[SecurityCheck, Dict]]:
        """Validate target context, check resolution, capabilities, and per-check config."""
        context = request.context
        # Pre-flight authorization check against target_base_url before any check runs
        try:
            self._auth_validator(
                context.target_base_url,
                False,
                context.authorization_id,
                context.project_id,
            )
        except Exception as exc:
            raise SecurityAuthorizationDeniedError(
                f"Authorization denied for security assessment: {exc}",
            ) from exc

        checks = self._registry.resolve(
            check_ids=request.check_ids,
            categories=request.categories,
        )
        validated: List[tuple[SecurityCheck, Dict]] = []
        for check in checks:
            self._validate_check_compatibility(check, context)
            raw_cfg = request.per_check_config.get(check.spec.check_id, {})
            if not isinstance(raw_cfg, dict):
                raise SecurityCheckConfigError(
                    f"Configuration for check '{check.spec.check_id}' must be a mapping.",
                    check_id=check.spec.check_id,
                )
            cfg = check.validate_config(raw_cfg)
            validated.append((check, cfg))
        return validated

    def _run_single_check(
        self,
        check: SecurityCheck,
        cfg: Dict,
        context: SecurityCheckContext,
        global_budget: SharedRequestBudget,
        shared_cancel: threading.Event,
        external_cancel_probe: Optional[CancelProbe],
    ) -> SecurityCheckResult:
        spec = check.spec
        started_at = datetime.now(timezone.utc)

        if shared_cancel.is_set() or (external_cancel_probe and external_cancel_probe()):
            shared_cancel.set()
            now = datetime.now(timezone.utc)
            return normalize_security_check_result(
                SecurityCheckResult(
                    check_id=spec.check_id,
                    check_version=spec.version,
                    category=spec.category,
                    status=SecurityCheckStatus.SKIPPED,
                    title=f"{spec.name} skipped (cancelled)",
                    description="Check was skipped because execution was cancelled prior to start.",
                    started_at=started_at,
                    completed_at=now,
                    duration_ms=0.0,
                    error_category="CANCELLED",
                ),
                spec=spec,
                requests_used=0,
            )

        local_cancel = threading.Event()

        def _is_cancelled() -> bool:
            if shared_cancel.is_set() or (external_cancel_probe and external_cancel_probe()):
                shared_cancel.set()
                local_cancel.set()
                return True
            return False

        # Mirror shared cancellation into per-check event so HTTP calls abort promptly
        http_client = SafeSecurityHttpClient(
            authorization_id=context.authorization_id,
            project_id=context.project_id,
            auth_validator=self._auth_validator,
            transport=self._transport,
            request_budget=spec.request_budget,
            global_budget=global_budget,
            allow_destructive=context.allow_destructive,
            cancel_event=local_cancel,
            default_timeout_seconds=min(spec.timeout_seconds, 30.0),
            check_id=spec.check_id,
        )

        check_context = context.model_copy(update={"check_config": dict(cfg)})

        def _invoke() -> SecurityCheckResult:
            if _is_cancelled():
                raise SecurityCheckCancelledError("Cancelled before execution.", check_id=spec.check_id)
            return check.execute(check_context, http_client, local_cancel)

        # Single-worker inner executor enforces bounded per-check timeout without crashing neighbors
        inner_pool = ThreadPoolExecutor(max_workers=1)
        future = inner_pool.submit(_invoke)
        try:
            # Poll in short slices so external cancellation is observed during execution
            deadline = started_at.timestamp() + spec.timeout_seconds
            while True:
                remaining = deadline - datetime.now(timezone.utc).timestamp()
                if remaining <= 0:
                    local_cancel.set()
                    check.cancel(context.assessment_id)
                    raise SecurityCheckTimeoutError(
                        f"Check '{spec.check_id}' exceeded timeout of {spec.timeout_seconds}s.",
                        check_id=spec.check_id,
                    )
                if _is_cancelled():
                    check.cancel(context.assessment_id)
                try:
                    raw_result = future.result(timeout=min(remaining, 0.1))
                    return check.normalize_result(raw_result, requests_used=http_client.requests_used)
                except FuturesTimeoutError:
                    continue
        except SecurityCheckCancelledError as exc:
            return self._error_result(
                spec=spec,
                started_at=started_at,
                status=SecurityCheckStatus.SKIPPED,
                error_category="CANCELLED",
                message=exc.message,
                requests_used=http_client.requests_used,
            )
        except SecurityCheckTimeoutError as exc:
            return self._error_result(
                spec=spec,
                started_at=started_at,
                status=SecurityCheckStatus.ERROR,
                error_category="TIMEOUT",
                message=exc.message,
                requests_used=http_client.requests_used,
            )
        except SecurityBudgetExhaustedError as exc:
            return self._error_result(
                spec=spec,
                started_at=started_at,
                status=SecurityCheckStatus.ERROR,
                error_category="BUDGET_EXHAUSTED",
                message=exc.message,
                requests_used=http_client.requests_used,
            )
        except SecurityAuthorizationDeniedError as exc:
            return self._error_result(
                spec=spec,
                started_at=started_at,
                status=SecurityCheckStatus.ERROR,
                error_category="AUTHORIZATION_DENIED",
                message=exc.message,
                requests_used=http_client.requests_used,
            )
        except (SecurityHttpSafetyError, SecurityCheckError) as exc:
            return self._error_result(
                spec=spec,
                started_at=started_at,
                status=SecurityCheckStatus.ERROR,
                error_category=exc.error_code,
                message=exc.message,
                requests_used=http_client.requests_used,
            )
        except Exception as exc:
            return self._error_result(
                spec=spec,
                started_at=started_at,
                status=SecurityCheckStatus.ERROR,
                error_category="UNEXPECTED_CHECK_ERROR",
                message=f"{type(exc).__name__}: {exc}",
                requests_used=http_client.requests_used,
            )
        finally:
            inner_pool.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _error_result(
        *,
        spec,
        started_at: datetime,
        status: SecurityCheckStatus,
        error_category: str,
        message: str,
        requests_used: int,
    ) -> SecurityCheckResult:
        completed_at = datetime.now(timezone.utc)
        return normalize_security_check_result(
            SecurityCheckResult(
                check_id=spec.check_id,
                check_version=spec.version,
                category=spec.category,
                status=status,
                title=f"{spec.name} ({error_category.lower()})",
                description=message,
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=max(0.0, (completed_at - started_at).total_seconds() * 1000.0),
                requests_used=requests_used,
                error_category=error_category,
                error_message=message,
            ),
            spec=spec,
            requests_used=requests_used,
        )

    def execute(
        self,
        request: SecurityCheckRequest,
        *,
        cancel_event: Optional[threading.Event] = None,
        external_cancel_probe: Optional[CancelProbe] = None,
    ) -> SecurityCheckExecutionSummary:
        """
        Execute all validated checks with bounded concurrency and deterministic ordering.
        """
        started_at = datetime.now(timezone.utc)
        validated = self.validate_request(request)
        shared_cancel = cancel_event or threading.Event()
        global_budget = SharedRequestBudget(request.global_request_budget)

        eff_concurrency = request.max_concurrency or request.context.max_concurrency
        eff_concurrency = max(1, min(eff_concurrency, request.context.max_concurrency))

        ordered_ids = [check.spec.check_id for check, _ in validated]
        results_by_id: Dict[str, SecurityCheckResult] = {}
        errors: List[Dict[str, str]] = []

        if eff_concurrency == 1 or len(validated) <= 1:
            for check, cfg in validated:
                res = self._run_single_check(
                    check, cfg, request.context, global_budget, shared_cancel, external_cancel_probe
                )
                results_by_id[res.check_id] = res
                if res.error_category and res.status == SecurityCheckStatus.ERROR:
                    errors.append(
                        {
                            "check_id": res.check_id,
                            "error_category": res.error_category,
                            "message": res.error_message or "",
                        }
                    )
                if request.fail_fast and res.status == SecurityCheckStatus.ERROR:
                    shared_cancel.set()
        else:
            with ThreadPoolExecutor(max_workers=eff_concurrency) as pool:
                future_map = {
                    pool.submit(
                        self._run_single_check,
                        check,
                        cfg,
                        request.context,
                        global_budget,
                        shared_cancel,
                        external_cancel_probe,
                    ): check.spec.check_id
                    for check, cfg in validated
                }
                for future, cid in future_map.items():
                    res = future.result()
                    results_by_id[cid] = res
                    if res.error_category and res.status == SecurityCheckStatus.ERROR:
                        errors.append(
                            {
                                "check_id": res.check_id,
                                "error_category": res.error_category,
                                "message": res.error_message or "",
                            }
                        )
                    if request.fail_fast and res.status == SecurityCheckStatus.ERROR:
                        shared_cancel.set()

        ordered_results = [results_by_id[cid] for cid in ordered_ids if cid in results_by_id]
        completed_at = datetime.now(timezone.utc)

        counts = {
            SecurityCheckStatus.PASSED: 0,
            SecurityCheckStatus.FAILED: 0,
            SecurityCheckStatus.INCONCLUSIVE: 0,
            SecurityCheckStatus.ERROR: 0,
            SecurityCheckStatus.SKIPPED: 0,
            SecurityCheckStatus.REQUIRES_HUMAN_VERIFICATION: 0,
        }
        for r in ordered_results:
            counts[r.status] = counts.get(r.status, 0) + 1

        if not ordered_results:
            overall = "completed"
        elif shared_cancel.is_set() and counts[SecurityCheckStatus.SKIPPED] == len(ordered_results):
            overall = "cancelled"
        elif shared_cancel.is_set():
            overall = "partial"
        elif counts[SecurityCheckStatus.ERROR] == len(ordered_results):
            overall = "failed"
        elif counts[SecurityCheckStatus.ERROR] > 0:
            overall = "partial"
        else:
            overall = "completed"

        return SecurityCheckExecutionSummary(
            assessment_id=request.context.assessment_id,
            test_run_id=request.context.test_run_id,
            status=overall,
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=max(0.0, (completed_at - started_at).total_seconds() * 1000.0),
            total_checks=len(ordered_results),
            passed_count=counts[SecurityCheckStatus.PASSED],
            failed_count=counts[SecurityCheckStatus.FAILED],
            inconclusive_count=counts[SecurityCheckStatus.INCONCLUSIVE],
            error_count=counts[SecurityCheckStatus.ERROR],
            skipped_count=counts[SecurityCheckStatus.SKIPPED],
            human_verification_count=counts[SecurityCheckStatus.REQUIRES_HUMAN_VERIFICATION],
            total_requests_used=global_budget.used,
            results=ordered_results,
            errors=errors,
        )

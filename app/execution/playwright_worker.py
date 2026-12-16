"""Dedicated OS child-process worker for Playwright browser workflow execution (Phase 3.3).

Runs Playwright in a separate OS process, launches a single browser instance, creates
isolated BrowserContexts and Pages, executes validated declarative browser actions
(navigate, click, fill, select, check, uncheck, wait_for_element) in ascending
step_order with SSRF/origin guards and failure policies, and closes all resources
cleanly. Communicates strictly via atomic JSON files (no pickle, eval, or exec).
"""

import argparse
from datetime import datetime, timezone
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse

_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from app.core.exceptions import SSRFBlockedError  # noqa: E402
from app.core.security import validate_target_url  # noqa: E402
from app.execution.evidence_store import (  # noqa: E402
    DEFAULT_EVIDENCE_ROOT_DIR,
    DEFAULT_MAX_DOM_SNAPSHOT_BYTES,
    DEFAULT_MAX_SCREENSHOT_BYTES,
    LocalEvidenceStore,
)

SUPPORTED_RUNTIME_ACTIONS: Set[str] = {
    "navigate",
    "click",
    "fill",
    "select",
    "check",
    "uncheck",
    "wait_for_element",
    "assert_visible",
    "assert_text",
    "screenshot",
    "dom_snapshot",
}
ALLOWED_FAILURE_POLICIES: Set[str] = {"stop_on_failure", "continue_on_failure"}
_ROLE_NAME_RE = re.compile(r"^([a-zA-Z0-9_-]+)\s*\[\s*name\s*=\s*(['\"])(.*?)\2\s*\]$")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SENSITIVE_A11Y_LINE_RE = re.compile(
    r'(-\s+(?:textbox|searchbox)\s+"[^"]*(?:password|passwd|passcode|pin|secret|token|api[\s_-]?key|auth|bearer|credential|cookie|ssn|cvv)[^"]*"\s*:\s*)(.+)$',
    re.IGNORECASE | re.MULTILINE,
)
_BEARER_TOKEN_RE = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{4,}", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{4,}")
_SENSITIVE_KV_RE = re.compile(
    r"\b((?:password|passwd|secret|token|api[_-]?key|authorization|cookie|session[_-]?id|private[_-]?key|access[_-]?key|client[_-]?secret)\s*[:=]\s*)([^\s,\"']+)",
    re.IGNORECASE,
)


class _UnsupportedRuntimeActionError(RuntimeError):
    """Raised when a step uses a browser action not yet implemented."""


class _BrowserAssertionError(Exception):
    """Raised on failed assert_visible / assert_text checks with sanitized details."""


def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, default=str), encoding="utf-8")
    os.replace(tmp_path, path)


def _sanitize_error_message(
    exc: BaseException,
    secret_texts: Optional[List[str]] = None,
) -> str:
    """Return a concise exception summary without filesystem paths, HTML, or secret input leakage."""
    raw = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
    cleaned = raw.split("Executable doesn't exist")[0].strip() if "Executable doesn't exist" in raw else raw
    for marker in ("Actual value:", "Actual string:", "Received:", "<!doctype", "<html"):
        idx = cleaned.lower().find(marker.lower())
        if idx != -1:
            cleaned = cleaned[:idx].strip()
    cleaned = _HTML_TAG_RE.sub("", cleaned).strip()
    if secret_texts:
        for secret in secret_texts:
            if secret:
                cleaned = cleaned.replace(secret, "[REDACTED]")
    if not cleaned:
        cleaned = type(exc).__name__
    return f"{type(exc).__name__}: {cleaned[:300]}"


def _default_playwright_context_manager():
    from playwright.sync_api import sync_playwright

    return sync_playwright()


def _get_playwright_expect():
    from playwright.sync_api import expect

    return expect


def _validate_and_resolve_navigation_url(raw_url: str, target_base_url: str) -> str:
    """Validate scheme, same-origin boundary, and SSRF protections prior to page.goto()."""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        raise ValueError("Navigation step requires a non-empty URL or path.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("Navigation URL cannot contain whitespace characters.")
    if cleaned.startswith("//"):
        raise ValueError("Protocol-relative URLs are not permitted.")

    parsed_raw = urlparse(cleaned)
    parsed_base = urlparse(target_base_url)

    if parsed_raw.scheme or parsed_raw.netloc:
        if parsed_raw.scheme.lower() not in {"http", "https"}:
            raise ValueError(f"Unsupported navigation scheme '{parsed_raw.scheme}'.")
        if (
            parsed_raw.scheme.lower() != parsed_base.scheme.lower()
            or parsed_raw.netloc.lower() != parsed_base.netloc.lower()
        ):
            raise ValueError("Cross-origin navigation is unauthorized; must match target_base_url origin.")
        resolved_url = cleaned
    else:
        if not cleaned.startswith("/"):
            raise ValueError("Relative navigation path must start with '/'.")
        resolved_url = urljoin(f"{parsed_base.scheme}://{parsed_base.netloc}", cleaned)

    validate_target_url(resolved_url, resolve_dns=True)
    return resolved_url


def _resolve_locator(page: Any, strategy: str, value: str) -> Any:
    """Resolve a Playwright Locator using a declared safe LocatorStrategy."""
    norm = (strategy or "").strip().lower()
    if norm == "css":
        return page.locator(value)
    if norm == "xpath":
        return page.locator(value if value.startswith("xpath=") else f"xpath={value}")
    if norm == "text":
        return page.get_by_text(value)
    if norm == "role":
        match = _ROLE_NAME_RE.match(value.strip())
        if match:
            return page.get_by_role(match.group(1), name=match.group(3))
        return page.get_by_role(value.strip())
    if norm == "label":
        return page.get_by_label(value)
    if norm == "placeholder":
        return page.get_by_placeholder(value)
    if norm == "test_id":
        return page.get_by_test_id(value)
    raise ValueError(f"Unsupported locator strategy '{strategy}'.")


def _collect_sensitive_values_from_page(
    page: Any,
    sensitive_selectors: List[str],
    extra_secrets: Optional[List[str]] = None,
) -> List[str]:
    """Safely collect values from password inputs & sensitive selectors via Playwright Locator API (no JS eval)."""
    collected: Set[str] = set()
    if extra_secrets:
        for item in extra_secrets:
            if isinstance(item, str) and len(item) >= 2:
                collected.add(item)

    selectors = ["input[type='password']", *sensitive_selectors]
    for sel in selectors:
        try:
            loc = page.locator(sel)
            count = min(int(loc.count()), 20)
        except Exception:
            continue
        for i in range(count):
            el = loc.nth(i)
            val = None
            try:
                val = el.input_value(timeout=200)
            except Exception:
                try:
                    val = el.inner_text(timeout=200)
                except Exception:
                    val = None
            if isinstance(val, str) and len(val.strip()) >= 2:
                collected.add(val.strip())

    # Longest strings first so substring tokens don't leave fragments behind
    return sorted(collected, key=len, reverse=True)


def _redact_snapshot_text(raw_text: str, secret_values: List[str]) -> Tuple[str, int]:
    """Redact sensitive values, tokens, passwords, and configured patterns before writing DOM evidence."""
    redacted = raw_text
    count = 0

    for secret in secret_values:
        if secret and secret in redacted:
            occurrences = redacted.count(secret)
            redacted = redacted.replace(secret, "[REDACTED]")
            count += occurrences

    redacted, n_a11y = _SENSITIVE_A11Y_LINE_RE.subn(r'\1"[REDACTED]"', redacted)
    count += n_a11y

    redacted, n_jwt = _JWT_RE.subn("[REDACTED_JWT]", redacted)
    count += n_jwt

    redacted, n_bearer = _BEARER_TOKEN_RE.subn(r"\1 [REDACTED]", redacted)
    count += n_bearer

    redacted, n_kv = _SENSITIVE_KV_RE.subn(r"\1[REDACTED]", redacted)
    count += n_kv

    return redacted, count


def _capture_screenshot_evidence(
    *,
    page: Any,
    evidence_store: LocalEvidenceStore,
    test_run_id: str,
    task_id: str,
    step: Dict[str, Any],
    test_name: str,
    step_timeout_ms: float,
    max_screenshot_bytes: int,
) -> Optional[Dict[str, Any]]:
    """Capture viewport/full-page screenshot with password & selector masking, save atomically, and return EvidenceRef."""
    if page.is_closed():
        raise RuntimeError("Cannot capture screenshot on a closed browser page.")

    cfg = step.get("screenshot") or {}
    if cfg.get("enabled") is False:
        return None

    full_page = bool(cfg.get("full_page", False))
    image_format = str(cfg.get("image_format") or "png").strip().lower()
    if image_format not in {"png", "jpeg"}:
        raise ValueError(f"Unsupported screenshot format '{image_format}'.")

    mask_selectors = ["input[type='password']", *(cfg.get("mask_selectors") or [])]
    mask_locators = [page.locator(sel) for sel in mask_selectors]

    shot_kwargs: Dict[str, Any] = {
        "type": image_format,
        "full_page": full_page,
        "timeout": step_timeout_ms,
        "mask": mask_locators,
    }
    if image_format == "jpeg" and cfg.get("quality") is not None:
        shot_kwargs["quality"] = int(cfg["quality"])

    raw_bytes = page.screenshot(**shot_kwargs)
    step_id = str(step.get("step_id") or "")
    step_order = int(step.get("step_order", 1))
    stored = evidence_store.save_artifact(
        test_run_id=test_run_id,
        artifact_kind="screenshot",
        step_order=step_order,
        content=raw_bytes,
        extension=image_format,
        content_type=f"image/{image_format}",
        max_bytes=max_screenshot_bytes,
    )

    ev_meta: Dict[str, Any] = {
        "test_run_id": test_run_id,
        "task_id": task_id,
        "step_id": step_id,
        "step_order": step_order,
        "filename": stored.filename,
        "full_page": full_page,
        "image_format": image_format,
        "masked_password_inputs": True,
        "mask_selectors_count": len(cfg.get("mask_selectors") or []),
        "backend": stored.backend,
    }
    if cfg.get("name"):
        ev_meta["label"] = str(cfg["name"])

    return {
        "evidence_id": stored.evidence_id,
        "evidence_type": "screenshot",
        "storage_path": stored.storage_path,
        "content_type": stored.content_type,
        "step_id": step_id,
        "step_name": test_name,
        "file_size_bytes": stored.file_size_bytes,
        "captured_at": stored.captured_at.isoformat(),
        "metadata": ev_meta,
    }


def _capture_dom_snapshot_evidence(
    *,
    page: Any,
    evidence_store: LocalEvidenceStore,
    test_run_id: str,
    task_id: str,
    step: Dict[str, Any],
    test_name: str,
    step_timeout_ms: float,
    max_dom_snapshot_bytes: int,
    task_secrets: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Capture sanitized accessibility-oriented DOM snapshot (no arbitrary JS) and return EvidenceRef."""
    if page.is_closed():
        raise RuntimeError("Cannot capture DOM snapshot on a closed browser page.")

    current_url = str(getattr(page, "url", "") or "")
    if not current_url or current_url == "about:blank":
        raise ValueError("Cannot capture DOM snapshot on an unnavigated blank page.")

    cfg = step.get("dom_snapshot") or {}
    max_depth = cfg.get("max_depth")
    sensitive_selectors = list(cfg.get("sensitive_selectors") or [])
    extra_patterns = list(task_secrets or []) + list(cfg.get("sensitive_patterns") or [])

    snap_kwargs: Dict[str, Any] = {"timeout": step_timeout_ms}
    if max_depth is not None:
        snap_kwargs["depth"] = int(max_depth)

    raw_tree = page.locator(":root").aria_snapshot(**snap_kwargs) or ""
    try:
        body_loc = page.locator("body")
        body_tree = (body_loc.aria_snapshot(timeout=min(step_timeout_ms, 1000.0)) or "") if body_loc.count() > 0 else ""
    except Exception:
        body_tree = raw_tree

    secret_values = _collect_sensitive_values_from_page(
        page, sensitive_selectors=sensitive_selectors, extra_secrets=extra_patterns
    )
    sanitized_tree, redacted_count = _redact_snapshot_text(raw_tree, secret_values)

    parsed_url = urlparse(current_url)
    try:
        raw_title = page.title() or ""
    except Exception:
        raw_title = ""
    sanitized_title, title_redactions = _redact_snapshot_text(raw_title, secret_values)
    redacted_count += title_redactions

    is_empty = len(sanitized_tree.strip()) == 0 or len(body_tree.strip()) == 0
    snapshot_doc = {
        "schema": "testpilot.dom_snapshot.v1",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "test_run_id": test_run_id,
        "task_id": task_id,
        "step_id": str(step.get("step_id") or ""),
        "step_order": int(step.get("step_order", 1)),
        "origin": f"{parsed_url.scheme}://{parsed_url.netloc}" if parsed_url.netloc else "",
        "url_path": parsed_url.path or "/",
        "page_title": sanitized_title,
        "empty": is_empty,
        "redacted_fields_count": redacted_count,
        "accessibility_tree": sanitized_tree,
    }
    encoded = json.dumps(snapshot_doc, ensure_ascii=False, indent=2).encode("utf-8")

    step_id = str(step.get("step_id") or "")
    step_order = int(step.get("step_order", 1))
    stored = evidence_store.save_artifact(
        test_run_id=test_run_id,
        artifact_kind="dom_snapshot",
        step_order=step_order,
        content=encoded,
        extension="json",
        content_type="application/json",
        max_bytes=max_dom_snapshot_bytes,
    )

    return {
        "evidence_id": stored.evidence_id,
        "evidence_type": "dom_snapshot",
        "storage_path": stored.storage_path,
        "content_type": stored.content_type,
        "step_id": step_id,
        "step_name": test_name,
        "file_size_bytes": stored.file_size_bytes,
        "captured_at": stored.captured_at.isoformat(),
        "metadata": {
            "test_run_id": test_run_id,
            "task_id": task_id,
            "step_id": step_id,
            "step_order": step_order,
            "filename": stored.filename,
            "snapshot_schema": "testpilot.dom_snapshot.v1",
            "redacted_fields_count": redacted_count,
            "empty": snapshot_doc["empty"],
            "backend": stored.backend,
        },
    }


def _execute_browser_step(
    page: Any,
    step: Dict[str, Any],
    target_base_url: str,
    nav_timeout_ms: int,
    action_timeout_ms: int,
    *,
    evidence_store: Optional[LocalEvidenceStore] = None,
    test_run_id: str = "",
    task_id: str = "",
    test_name: str = "",
    max_screenshot_bytes: int = DEFAULT_MAX_SCREENSHOT_BYTES,
    max_dom_snapshot_bytes: int = DEFAULT_MAX_DOM_SNAPSHOT_BYTES,
    task_secrets: Optional[List[str]] = None,
) -> Tuple[Optional[Any], Optional[Dict[str, Any]]]:
    """Execute a single Phase 3.3–3.5 declarative browser step and optional evidence capture."""
    action = str(step.get("action") or "").strip().lower()
    if action not in SUPPORTED_RUNTIME_ACTIONS:
        raise _UnsupportedRuntimeActionError(
            f"Browser action '{action}' is not implemented in this runtime phase."
        )

    step_timeout_ms = float(
        step.get("timeout_ms") or (nav_timeout_ms if action == "navigate" else action_timeout_ms)
    )

    if action == "navigate":
        resolved_url = _validate_and_resolve_navigation_url(str(step.get("url") or ""), target_base_url)
        page.goto(resolved_url, timeout=step_timeout_ms, wait_until="domcontentloaded")
        # Post-navigation defense-in-depth check: block workflow continuation if redirect left authorized origin
        landed_url = getattr(page, "url", None)
        if isinstance(landed_url, str) and landed_url and landed_url != "about:blank":
            _validate_and_resolve_navigation_url(landed_url, target_base_url)
        return None, None

    if action == "screenshot":
        if evidence_store is None:
            raise RuntimeError("EvidenceStore is required for screenshot capture.")
        ev_ref = _capture_screenshot_evidence(
            page=page,
            evidence_store=evidence_store,
            test_run_id=test_run_id,
            task_id=task_id,
            step=step,
            test_name=test_name,
            step_timeout_ms=step_timeout_ms,
            max_screenshot_bytes=max_screenshot_bytes,
        )
        return None, ev_ref

    if action == "dom_snapshot":
        if evidence_store is None:
            raise RuntimeError("EvidenceStore is required for dom_snapshot capture.")
        ev_ref = _capture_dom_snapshot_evidence(
            page=page,
            evidence_store=evidence_store,
            test_run_id=test_run_id,
            task_id=task_id,
            step=step,
            test_name=test_name,
            step_timeout_ms=step_timeout_ms,
            max_dom_snapshot_bytes=max_dom_snapshot_bytes,
            task_secrets=task_secrets,
        )
        return None, ev_ref

    strategy = str(step.get("locator_strategy") or "")
    locator_value = str(step.get("locator_value") or "")
    if not strategy or not locator_value:
        raise ValueError(f"Action '{action}' requires both locator_strategy and locator_value.")

    locator = _resolve_locator(page, strategy, locator_value)

    if action == "click":
        locator.click(timeout=step_timeout_ms)
    elif action == "fill":
        if step.get("input_value") is None or step.get("input_value") == "":
            raise ValueError("Action 'fill' requires non-empty input_value.")
        locator.fill(str(step["input_value"]), timeout=step_timeout_ms)
    elif action == "select":
        if step.get("input_value") is None or step.get("input_value") == "":
            raise ValueError("Action 'select' requires non-empty input_value.")
        locator.select_option(str(step["input_value"]), timeout=step_timeout_ms)
    elif action == "check":
        locator.check(timeout=step_timeout_ms)
    elif action == "uncheck":
        locator.uncheck(timeout=step_timeout_ms)
    elif action == "wait_for_element":
        locator.wait_for(state="visible", timeout=step_timeout_ms)
    elif action == "assert_visible":
        expect_fn = _get_playwright_expect()
        try:
            expect_fn(locator).to_be_visible(timeout=step_timeout_ms)
        except AssertionError as exc:
            raise _BrowserAssertionError(
                f"Visibility assertion failed: element ({strategy}={locator_value}) "
                f"was not visible within {int(step_timeout_ms)}ms."
            ) from exc
        return "visible", None
    elif action == "assert_text":
        expected_text = step.get("expected_value")
        if expected_text is None or not str(expected_text).strip():
            raise ValueError("Action 'assert_text' requires non-empty 'expected_value'.")
        match_mode = str(step.get("match_mode") or "").strip().lower()
        if match_mode not in {"exact", "partial"}:
            raise ValueError(
                f"Action 'assert_text' requires explicit match_mode 'exact' or 'partial', got {match_mode!r}."
            )
        expect_fn = _get_playwright_expect()
        try:
            if match_mode == "exact":
                expect_fn(locator).to_have_text(str(expected_text), timeout=step_timeout_ms)
            else:
                expect_fn(locator).to_contain_text(str(expected_text), timeout=step_timeout_ms)
        except AssertionError as exc:
            raise _BrowserAssertionError(
                f"Text assertion failed (match_mode={match_mode}, expected={str(expected_text)!r}) "
                f"on locator ({strategy}={locator_value}) within {int(step_timeout_ms)}ms."
            ) from exc
        return str(expected_text), None
    return None, None


def _expand_context_assignments(
    tasks_data: List[Dict[str, Any]],
    allocated_contexts: int,
) -> List[Tuple[int, Dict[str, Any], List[Dict[str, Any]]]]:
    """Map each isolated context index to its task and sorted steps."""
    assignments: List[Tuple[int, Dict[str, Any], List[Dict[str, Any]]]] = []
    ctx_idx = 0
    for task in tasks_data:
        sorted_steps = sorted(task.get("steps") or [], key=lambda s: int(s.get("step_order", 0)))
        count = max(1, int(task.get("virtual_users", 1)))
        for _ in range(count):
            if ctx_idx >= allocated_contexts:
                break
            assignments.append((ctx_idx, task, sorted_steps))
            ctx_idx += 1
    return assignments


def run_worker_from_files(
    input_path: Path,
    output_path: Path,
    stop_flag_path: Path,
    playwright_cm_factory: Optional[Callable[[], Any]] = None,
    context_init_hook: Optional[Callable[[Any, int], None]] = None,
) -> int:
    """Execute Playwright browser lifecycle and Phase 3.3 workflow actions in an isolated OS process."""
    started_at = datetime.now(timezone.utc)
    start_mono = time.monotonic()

    try:
        plan_data = json.loads(input_path.read_text(encoding="utf-8"))
        test_run_id = str(plan_data.get("test_run_id") or "")
        browser_type = str(plan_data.get("browser_type") or "chromium").strip().lower()
        if browser_type not in {"chromium", "firefox", "webkit"}:
            raise ValueError(f"Unsupported browser_type '{browser_type}'.")
        target_base_url = str(plan_data.get("target_base_url") or "")
        headless = bool(plan_data.get("headless", True))
        nav_timeout_ms = int(plan_data.get("navigation_timeout_ms", 30000))
        action_timeout_ms = int(plan_data.get("action_timeout_ms", 10000))
        allocated_contexts = int(plan_data["allocated_contexts"])
        max_contexts = int(plan_data.get("max_browser_contexts", 20))
        failure_policy = str(plan_data.get("failure_policy") or "stop_on_failure").strip().lower()
        if failure_policy not in ALLOWED_FAILURE_POLICIES:
            raise ValueError(f"Unsupported failure_policy '{failure_policy}'.")
        runtime_hold_seconds = max(0.0, float(plan_data.get("runtime_hold_seconds", 0.0)))
        execute_workflow_steps = bool(plan_data.get("execute_workflow_steps", True))
        evidence_root_raw = plan_data.get("evidence_root_dir")
        evidence_root_dir = Path(evidence_root_raw) if evidence_root_raw else DEFAULT_EVIDENCE_ROOT_DIR
        max_screenshot_bytes = max(1, int(plan_data.get("max_screenshot_bytes", DEFAULT_MAX_SCREENSHOT_BYTES)))
        max_dom_snapshot_bytes = max(1, int(plan_data.get("max_dom_snapshot_bytes", DEFAULT_MAX_DOM_SNAPSHOT_BYTES)))
        evidence_store = LocalEvidenceStore(root_dir=evidence_root_dir)
        tasks_data = list(plan_data.get("tasks") or [])
        if allocated_contexts < 1 or allocated_contexts > max_contexts:
            raise ValueError(f"allocated_contexts ({allocated_contexts}) out of bounds (1..{max_contexts}).")
    except Exception as exc:
        now = datetime.now(timezone.utc)
        _write_json_atomic(
            output_path,
            {
                "success": False,
                "status": "failed",
                "started_at": started_at.isoformat(),
                "completed_at": now.isoformat(),
                "error_code": "WORKER_INVALID_INPUT",
                "error_message": f"Invalid Playwright worker JSON input: {type(exc).__name__}",
                "metadata": {"process_pid": os.getpid()},
            },
        )
        return 2

    if stop_flag_path.exists():
        now = datetime.now(timezone.utc)
        _write_json_atomic(
            output_path,
            {
                "success": True,
                "status": "cancelled",
                "started_at": started_at.isoformat(),
                "completed_at": max(started_at, now).isoformat(),
                "step_outcomes": [],
                "metrics": [],
                "error_code": None,
                "error_message": None,
                "metadata": {
                    "runtime_ready": False,
                    "workflow_execution_implemented": True,
                    "browser_type": browser_type,
                    "headless": headless,
                    "process_pid": os.getpid(),
                    "allocated_contexts": allocated_contexts,
                    "contexts_created": 0,
                    "pages_created": 0,
                    "contexts_closed": 0,
                    "pages_closed": 0,
                    "browser_closed": True,
                    "playwright_stopped": True,
                    "isolated_contexts_per_run": True,
                    "failure_policy": failure_policy,
                    "total_steps": 0,
                    "successful_steps": 0,
                    "failed_steps": 0,
                    "skipped_steps": 0,
                    "worker_status": "cancelled",
                },
            },
        )
        return 0

    if playwright_cm_factory is None and importlib.util.find_spec("playwright") is None:
        now = datetime.now(timezone.utc)
        _write_json_atomic(
            output_path,
            {
                "success": False,
                "status": "failed",
                "started_at": started_at.isoformat(),
                "completed_at": max(started_at, now).isoformat(),
                "error_code": "PLAYWRIGHT_PACKAGE_MISSING",
                "error_message": "Python package 'playwright' is not installed in worker environment.",
                "metadata": {"process_pid": os.getpid(), "browser_type": browser_type},
            },
        )
        return 3

    cancel_requested = threading.Event()

    def _on_signal(*_args: Any) -> None:
        cancel_requested.set()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except Exception:
                pass

    factory = playwright_cm_factory or _default_playwright_context_manager

    pw_cm = None
    pw = None
    browser = None
    contexts: List[Any] = []
    pages: List[Any] = []
    step_outcomes: List[Dict[str, Any]] = []
    run_evidence: List[Dict[str, Any]] = []

    contexts_closed = 0
    pages_closed = 0
    browser_closed = False
    playwright_stopped = False

    error_code: Optional[str] = None
    error_message: Optional[str] = None
    playwright_version: Optional[str] = None

    try:
        try:
            playwright_version = importlib.metadata.version("playwright")
        except Exception:
            playwright_version = None

        pw_cm = factory()
        pw = pw_cm.__enter__()

        browser_launcher = getattr(pw, browser_type, None)
        if browser_launcher is None:
            error_code = "BROWSER_LAUNCH_FAILED"
            error_message = f"Unsupported Playwright browser launcher '{browser_type}'."
        else:
            exe_path = getattr(browser_launcher, "executable_path", None)
            if isinstance(exe_path, str) and exe_path and not Path(exe_path).is_file():
                error_code = "BROWSER_BINARY_MISSING"
                error_message = (
                    f"Selected Playwright browser binary '{browser_type}' is not installed. "
                    f"Run: python -m playwright install {browser_type}"
                )
            else:
                try:
                    browser = browser_launcher.launch(headless=headless, timeout=float(nav_timeout_ms))
                except Exception as exc:
                    error_code = "BROWSER_LAUNCH_FAILED"
                    error_message = f"Failed to launch Playwright '{browser_type}' browser: {_sanitize_error_message(exc)}"

        if error_code is None and browser is not None:
            for idx in range(allocated_contexts):
                if cancel_requested.is_set() or stop_flag_path.exists():
                    cancel_requested.set()
                    break
                try:
                    ctx = browser.new_context()
                    contexts.append(ctx)
                    if context_init_hook is not None:
                        context_init_hook(ctx, idx)
                    page = ctx.new_page()
                    page.set_default_navigation_timeout(float(nav_timeout_ms))
                    page.set_default_timeout(float(action_timeout_ms))
                    pages.append(page)
                except Exception as exc:
                    error_code = "CONTEXT_CREATION_FAILED"
                    error_message = (
                        f"Failed to create isolated browser context {idx + 1} of {allocated_contexts}: "
                        f"{_sanitize_error_message(exc)}"
                    )
                    break

        if error_code is None and not cancel_requested.is_set() and execute_workflow_steps and tasks_data:
            assignments = _expand_context_assignments(tasks_data, len(pages))
            for ctx_idx, task, sorted_steps in assignments:
                task_id = str(task.get("task_id") or "")
                persona_name = str(task.get("persona_name") or task_id[:8] or f"ctx-{ctx_idx}")
                page = pages[ctx_idx]
                halted_by_failure = False
                task_secrets = [str(s["input_value"]) for s in sorted_steps if s.get("input_value")]

                for step in sorted_steps:
                    step_id = str(step.get("step_id") or f"{task_id}-step-{step.get('step_order')}")
                    step_order = int(step.get("step_order", 1))
                    action_label = str(step.get("action") or "action")
                    test_name = f"{persona_name}:{step_order}:{action_label}"[:150]

                    if cancel_requested.is_set() or stop_flag_path.exists():
                        cancel_requested.set()
                        now_step = datetime.now(timezone.utc)
                        step_outcomes.append(
                            {
                                "task_id": task_id,
                                "step_id": step_id,
                                "step_order": step_order,
                                "test_name": test_name,
                                "status": "skipped",
                                "latency_ms": 0.0,
                                "error_message": "Skipped due to execution cancellation.",
                                "started_at": now_step.isoformat(),
                                "completed_at": now_step.isoformat(),
                                "executed_at": now_step.isoformat(),
                            }
                        )
                        continue

                    if halted_by_failure:
                        now_step = datetime.now(timezone.utc)
                        step_outcomes.append(
                            {
                                "task_id": task_id,
                                "step_id": step_id,
                                "step_order": step_order,
                                "test_name": test_name,
                                "status": "skipped",
                                "latency_ms": 0.0,
                                "error_message": "Skipped due to failure_policy='stop_on_failure' after prior step failure.",
                                "started_at": now_step.isoformat(),
                                "completed_at": now_step.isoformat(),
                                "executed_at": now_step.isoformat(),
                            }
                        )
                        continue

                    step_started_at = datetime.now(timezone.utc)
                    step_mono = time.monotonic()
                    step_err: Optional[str] = None
                    step_status = "passed"
                    expected_outcome_val: Optional[Any] = None
                    step_evidence: List[Dict[str, Any]] = []
                    if action_label == "assert_visible":
                        expected_outcome_val = "visible"
                    elif action_label == "assert_text":
                        expected_outcome_val = step.get("expected_value")

                    try:
                        returned_expected, ev_ref = _execute_browser_step(
                            page=page,
                            step=step,
                            target_base_url=target_base_url,
                            nav_timeout_ms=nav_timeout_ms,
                            action_timeout_ms=action_timeout_ms,
                            evidence_store=evidence_store,
                            test_run_id=test_run_id,
                            task_id=task_id,
                            test_name=test_name,
                            max_screenshot_bytes=max_screenshot_bytes,
                            max_dom_snapshot_bytes=max_dom_snapshot_bytes,
                            task_secrets=task_secrets,
                        )
                        if returned_expected is not None:
                            expected_outcome_val = returned_expected
                        if ev_ref is not None:
                            step_evidence.append(ev_ref)
                            run_evidence.append(ev_ref)
                    except _BrowserAssertionError as exc:
                        step_status = "failed"
                        step_err = str(exc)
                    except SSRFBlockedError as exc:
                        step_status = "failed"
                        step_err = f"SSRFBlockedError: {exc.message}"
                    except Exception as exc:
                        step_status = "failed"
                        step_err = _sanitize_error_message(exc, secret_texts=task_secrets)

                    step_completed_at = datetime.now(timezone.utc)
                    if step_completed_at < step_started_at:
                        step_completed_at = step_started_at
                    step_latency_ms = round(max(0.0, (time.monotonic() - step_mono) * 1000.0), 3)

                    step_outcomes.append(
                        {
                            "task_id": task_id,
                            "step_id": step_id,
                            "step_order": step_order,
                            "test_name": test_name,
                            "status": step_status,
                            "latency_ms": step_latency_ms,
                            "error_message": step_err,
                            "expected_value": expected_outcome_val,
                            "actual_value": None,
                            "evidence": step_evidence,
                            "started_at": step_started_at.isoformat(),
                            "completed_at": step_completed_at.isoformat(),
                            "executed_at": step_completed_at.isoformat(),
                        }
                    )

                    if step_status == "failed" and failure_policy == "stop_on_failure":
                        halted_by_failure = True

        if error_code is None and not cancel_requested.is_set() and runtime_hold_seconds > 0:
            hold_deadline = time.monotonic() + runtime_hold_seconds
            while time.monotonic() < hold_deadline:
                if cancel_requested.is_set() or stop_flag_path.exists():
                    cancel_requested.set()
                    break
                time.sleep(0.05)

    except Exception as exc:
        if error_code is None:
            error_code = "WORKER_RUNTIME_ERROR"
            error_message = _sanitize_error_message(exc)
    finally:
        for page in reversed(pages):
            try:
                page.close()
                pages_closed += 1
            except Exception:
                pass
        for ctx in reversed(contexts):
            try:
                ctx.close()
                contexts_closed += 1
            except Exception:
                pass
        if browser is not None:
            try:
                browser.close()
                browser_closed = True
            except Exception:
                pass
        if pw_cm is not None:
            try:
                pw_cm.__exit__(None, None, None)
                playwright_stopped = True
            except Exception:
                pass

    completed_at = datetime.now(timezone.utc)
    if completed_at < started_at:
        completed_at = started_at
    duration_ms = round(max(0.1, (time.monotonic() - start_mono) * 1000.0), 3)

    total_steps = len(step_outcomes)
    successful_steps = sum(1 for o in step_outcomes if o["status"] == "passed")
    failed_steps = sum(1 for o in step_outcomes if o["status"] in {"failed", "error"})
    skipped_steps = sum(1 for o in step_outcomes if o["status"] == "skipped")

    was_cancelled = cancel_requested.is_set() or stop_flag_path.exists()
    if error_code is not None and not was_cancelled:
        _write_json_atomic(
            output_path,
            {
                "success": False,
                "status": "failed",
                "started_at": started_at.isoformat(),
                "completed_at": completed_at.isoformat(),
                "step_outcomes": step_outcomes,
                "error_code": error_code,
                "error_message": error_message,
                "metadata": {
                    "runtime_ready": False,
                    "workflow_execution_implemented": True,
                    "playwright_version": playwright_version,
                    "browser_type": browser_type,
                    "headless": headless,
                    "process_pid": os.getpid(),
                    "browser_process_count": 1 if browser is not None else 0,
                    "allocated_contexts": allocated_contexts,
                    "contexts_created": len(contexts),
                    "pages_created": len(pages),
                    "contexts_closed": contexts_closed,
                    "pages_closed": pages_closed,
                    "browser_closed": browser_closed,
                    "playwright_stopped": playwright_stopped,
                    "isolated_contexts_per_run": True,
                    "failure_policy": failure_policy,
                    "total_steps": total_steps,
                    "successful_steps": successful_steps,
                    "failed_steps": failed_steps,
                    "skipped_steps": skipped_steps,
                    "execution_duration_ms": duration_ms,
                    "worker_status": "failed",
                },
            },
        )
        return 1

    if was_cancelled:
        final_status = "cancelled"
        result_err_msg = None
    elif failed_steps == 0 and skipped_steps == 0:
        final_status = "completed"
        result_err_msg = None
    elif successful_steps > 0 and failed_steps > 0:
        final_status = "partial"
        result_err_msg = next((o["error_message"] for o in step_outcomes if o.get("error_message")), None)
    else:
        final_status = "failed"
        result_err_msg = next((o["error_message"] for o in step_outcomes if o.get("error_message")), "Browser workflow steps failed.")

    metrics = [
        {
            "metric_name": "browser_contexts_created",
            "metric_value": float(len(contexts)),
            "unit": "count",
            "labels": {"browser_type": browser_type},
        },
        {
            "metric_name": "browser_pages_created",
            "metric_value": float(len(pages)),
            "unit": "count",
            "labels": {"browser_type": browser_type},
        },
        {
            "metric_name": "browser_steps_total",
            "metric_value": float(total_steps),
            "unit": "count",
            "labels": {"browser_type": browser_type},
        },
        {
            "metric_name": "browser_steps_passed",
            "metric_value": float(successful_steps),
            "unit": "count",
            "labels": {"browser_type": browser_type},
        },
        {
            "metric_name": "browser_steps_failed",
            "metric_value": float(failed_steps),
            "unit": "count",
            "labels": {"browser_type": browser_type},
        },
        {
            "metric_name": "browser_steps_skipped",
            "metric_value": float(skipped_steps),
            "unit": "count",
            "labels": {"browser_type": browser_type},
        },
        {
            "metric_name": "execution_duration_ms",
            "metric_value": duration_ms,
            "unit": "ms",
            "labels": {"browser_type": browser_type},
        },
        {
            "metric_name": "browser_evidence_count",
            "metric_value": float(len(run_evidence)),
            "unit": "count",
            "labels": {"browser_type": browser_type},
        },
    ]

    _write_json_atomic(
        output_path,
        {
            "success": final_status != "failed" or total_steps > 0,
            "status": final_status,
            "started_at": started_at.isoformat(),
            "completed_at": completed_at.isoformat(),
            "step_outcomes": step_outcomes,
            "metrics": metrics,
            "evidence": run_evidence,
            "error_code": None,
            "error_message": result_err_msg,
            "metadata": {
                "runtime_ready": not was_cancelled,
                "workflow_execution_implemented": True,
                "evidence_capture_implemented": True,
                "playwright_version": playwright_version,
                "browser_type": browser_type,
                "headless": headless,
                "process_pid": os.getpid(),
                "browser_process_count": 1 if browser is not None else 0,
                "allocated_contexts": allocated_contexts,
                "contexts_created": len(contexts),
                "pages_created": len(pages),
                "contexts_closed": contexts_closed,
                "pages_closed": pages_closed,
                "browser_closed": browser_closed,
                "playwright_stopped": playwright_stopped,
                "isolated_contexts_per_run": True,
                "failure_policy": failure_policy,
                "total_steps": total_steps,
                "successful_steps": successful_steps,
                "failed_steps": failed_steps,
                "skipped_steps": skipped_steps,
                "evidence_count": len(run_evidence),
                "runtime_duration_ms": duration_ms,
                "execution_duration_ms": duration_ms,
                "worker_status": final_status,
            },
        },
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="TestPilot AI Isolated Playwright Workflow Worker")
    parser.add_argument("--input", required=True, help="Path to JSON workflow runtime configuration")
    parser.add_argument("--output", required=True, help="Path to JSON execution output")
    parser.add_argument("--stop-flag", required=True, help="Path to graceful stop flag file")
    args = parser.parse_args()
    return run_worker_from_files(Path(args.input), Path(args.output), Path(args.stop_flag))


if __name__ == "__main__":
    raise SystemExit(main())

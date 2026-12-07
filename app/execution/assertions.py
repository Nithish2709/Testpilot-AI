"""Pure-Python declarative step assertion evaluation (zero networking/framework imports)."""

from typing import Any, Dict, List, Optional, Tuple


def _extract_nested_field(data: Any, dotted_path: str) -> Tuple[bool, Any]:
    """Safely look up a dotted key path inside a JSON dictionary/list."""
    current = data
    for segment in dotted_path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif isinstance(current, list):
            try:
                idx = int(segment)
                current = current[idx]
            except (ValueError, IndexError):
                return False, None
        else:
            return False, None
    return True, current


def evaluate_step_assertions(
    response: Any,
    latency_ms: float,
    assertions: List[Dict[str, Any]],
) -> Tuple[bool, Optional[str], Optional[Any], Optional[Any]]:
    """
    Evaluate declarative WorkflowStepSpec assertions against an HTTP response.

    Returns (passed, error_message, expected_value, actual_value).
    Never uses eval() or exec().
    """
    if not assertions:
        passed = 100 <= int(getattr(response, "status_code", 0) or 0) < 400
        if not passed:
            return (
                False,
                f"Unexpected HTTP status {getattr(response, 'status_code', None)}",
                "< 400",
                getattr(response, "status_code", None),
            )
        return True, None, None, None

    for rule in assertions:
        rule_type = str(rule.get("type") or "").strip().lower()
        if not rule_type and "expected_status" in rule:
            rule_type = "status_code"
        expected = rule.get("expected", rule.get("expected_status"))

        if rule_type == "status_code":
            actual_status = getattr(response, "status_code", None)
            allowed = expected if isinstance(expected, list) else [expected]
            if actual_status not in allowed:
                return False, f"Expected HTTP status {expected}, got {actual_status}", expected, actual_status

        elif rule_type == "max_latency_ms":
            if expected is not None and latency_ms > float(expected):
                return (
                    False,
                    f"Latency {latency_ms:.2f}ms exceeded threshold {expected}ms",
                    expected,
                    round(latency_ms, 2),
                )

        elif rule_type == "contains":
            body_text = getattr(response, "text", "") or ""
            if str(expected) not in body_text:
                return False, "Response body did not contain expected substring.", str(expected), None

        elif rule_type in ("json_equals", "json_exists"):
            field = str(rule.get("field") or "")
            try:
                body_json = response.json()
            except Exception:
                return False, "Response body is not valid JSON for JSON assertion.", expected, None
            found, actual_val = _extract_nested_field(body_json, field)
            if not found:
                return False, f"Expected JSON field '{field}' not found.", field, None
            if rule_type == "json_equals" and actual_val != expected:
                return False, f"JSON field '{field}' expected {expected!r}, got {actual_val!r}", expected, actual_val

    return True, None, None, None

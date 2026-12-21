"""Bounded error metadata for storage and UI, never provider response content.

Categories describe the observed failure only. They do not authorize a retry or
prove that a provider did not bill an operation.
"""
import re
from asyncio import CancelledError

import httpx

PROVIDER_CODES = frozenset({
    "CANCELLED", "UNKNOWN", "INVALID_ARGUMENT", "DEADLINE_EXCEEDED", "NOT_FOUND",
    "ALREADY_EXISTS", "PERMISSION_DENIED", "RESOURCE_EXHAUSTED", "FAILED_PRECONDITION",
    "ABORTED", "OUT_OF_RANGE", "UNIMPLEMENTED", "INTERNAL", "UNAVAILABLE", "DATA_LOSS",
    "UNAUTHENTICATED",
})


def _attribute(value: object, name: str):
    try:
        return getattr(value, name, None)
    except BaseException:
        # Diagnostic extraction must not hide the original failure.
        return None


def error_diagnostic(error: BaseException) -> dict[str, str | int | bool]:
    """Keep closed metadata only, never response messages, bodies, URLs or tokens."""
    error_type = type(error).__name__
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", error_type):
        error_type = "BaseException"
    status = None
    for source, names in (
        (error, ("http_status", "status_code", "code")),
        (_attribute(error, "response"), ("status_code",)),
    ):
        for name in names:
            candidate = _attribute(source, name)
            # Do not coerce strings, booleans or objects from provider payloads.
            if type(candidate) is int and 100 <= candidate <= 599:
                status = candidate
                break
        if status is not None:
            break

    code = _attribute(error, "provider_code")
    code = code if isinstance(code, str) and code in PROVIDER_CODES else None
    if code == "RESOURCE_EXHAUSTED":
        category = "quota"
    elif code in ("UNAUTHENTICATED", "PERMISSION_DENIED") or status in (401, 403):
        category = "auth"
    elif status in (402, 429):
        category = "quota"
    elif status in (408, 425) or (status is not None and status >= 500):
        category = "unavailable"
    elif code in ("INVALID_ARGUMENT", "OUT_OF_RANGE", "FAILED_PRECONDITION") or (
            status is not None and 400 <= status < 500):
        category = "invalid_request"
    elif isinstance(error, (TimeoutError, ConnectionError, httpx.TransportError, CancelledError)):
        category = "transport"
    elif isinstance(error, (ValueError, TypeError)):
        category = "invalid_request"
    else:
        category = "unavailable"

    result = {"error_type": error_type, "category": category}
    if status is not None:
        result["http_status"] = status
    if code is not None:
        result["provider_code"] = code
    provider_status = _attribute(error, "provider_status")
    if provider_status in ("failed", "cancelled", "incomplete"):
        result["provider_status"] = provider_status
    if _attribute(error, "terminal") is True:
        result["terminal"] = True
    stage = _attribute(error, "stage")
    if stage in ("input_budget", "submission", "completion", "reconciliation"):
        result["stage"] = stage
    return result


def format_error(error: BaseException) -> str:
    """Human-readable diagnostics assembled solely from the bounded fields."""
    diagnostic = error_diagnostic(error)
    fields = [diagnostic["error_type"]]
    if "http_status" in diagnostic:
        fields.append(f"HTTP {diagnostic['http_status']}")
    if "provider_code" in diagnostic:
        fields.append(diagnostic["provider_code"])
    fields.append(diagnostic["category"])
    return "; ".join(fields)

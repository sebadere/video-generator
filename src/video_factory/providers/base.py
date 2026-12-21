from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


class ProviderError(RuntimeError):
    """Sanitized, non-secret provider error. Never contains response bodies or tokens."""

    def __init__(self, message: str, *, http_status: int | None = None, stage: str | None = None,
                 provider_code: str | None = None, provider_status: str | None = None,
                 terminal: bool = False):
        super().__init__(message)
        self.http_status = http_status
        self.stage = stage
        self.provider_code = provider_code
        self.provider_status = provider_status
        self.terminal = terminal


class NotConfigured(ProviderError):
    pass


class AmbiguousOperation(ProviderError):
    """A write may have succeeded. Reconcile; do not submit it again."""

    def __init__(self, message: str, operation_id: str | None = None):
        super().__init__(message)
        self.operation_id = operation_id


@dataclass(frozen=True)
class ProviderResult:
    artifact_path: str
    operation_id: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    # None means unknown, not free. The caller must retain its conservative reservation.
    cost_usd: Decimal | None = None

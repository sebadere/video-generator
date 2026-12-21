"""Gemini Interactions generation with durable operation handoff and no write retries.

API contract: https://aistudio.google.com/docs/omni (checked 2026-12-09).
"""
import asyncio
import base64
import inspect
import time
from collections.abc import Awaitable, Callable
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types

from video_factory.config import Settings
from video_factory.contracts import Scene
from video_factory.diagnostics import PROVIDER_CODES

from .base import AmbiguousOperation, NotConfigured, ProviderError, ProviderResult

OperationCallback = Callable[[str], Awaitable[None] | None]
IMAGE_RESERVATION_USD = Decimal("2.50")
PRICING_REVISION = "gemini-standard-2026-12-09"


def _conservative_image_cost(usage: dict, model: str | None) -> Decimal | None:
    """Charge all non-input tokens at the highest image rate, including thoughts.

    This is a conservative accounting estimate, not an invoice. Missing or
    inconsistent usage retains the full reservation. No grounding tools are used.
    """
    if model != "gemini-nano-banana-3":
        return None
    names = ("total_tokens", "total_input_tokens", "total_output_tokens")
    counts = [usage.get(name) for name in names]
    if any(type(value) is not int or value < 0 for value in counts):
        return None
    total, inputs, outputs = counts
    thoughts = usage.get("total_thought_tokens", 0)
    if type(thoughts) is not int or thoughts < 0 or total < inputs + outputs + thoughts or outputs == 0:
        return None
    estimate = (Decimal(inputs) * Decimal("1.50") + Decimal(total - inputs) * 30) / 1_000_000
    # Never turn conservative accounting into a greater charge than the reserved
    # bound because thinking was deliberately valued at the higher image rate.
    if estimate > IMAGE_RESERVATION_USD:
        return None
    return estimate.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)


def _get(value: Any, key: str, default: Any = None) -> Any:
    return value.get(key, default) if isinstance(value, dict) else getattr(value, key, default)


def _http_status(error: Exception) -> int | None:
    # Interactions uses status_code; generateContent uses numeric code. A provider's
    # symbolic code (e.g. INVALID_ARGUMENT) must never hide the HTTP status.
    for candidate in (getattr(error, "status_code", None),
                      getattr(getattr(error, "response", None), "status_code", None),
                      getattr(error, "code", None)):
        if isinstance(candidate, int) and not isinstance(candidate, bool) and 100 <= candidate <= 599:
            return candidate
        if isinstance(candidate, str) and candidate.isdigit() and 100 <= int(candidate) <= 599:
            return int(candidate)
    return None


class GeminiProvider:
    def __init__(self, settings: Settings, *, client: Any = None, poll_seconds: float = 5,
                 max_wait_seconds: float = 600):
        self.settings = settings
        self.poll_seconds = poll_seconds
        self.max_wait_seconds = max_wait_seconds
        if client is None:
            if not settings.gemini_api_key.get_secret_value():
                raise NotConfigured("Configure FACTORY_GEMINI_API_KEY")
            client = genai.Client(
                api_key=settings.gemini_api_key.get_secret_value(),
                http_options=types.HttpOptions(
                    api_version="v1beta", timeout=120_000,
                    retry_options=types.HttpRetryOptions(attempts=1),
                ),
            )
        self.client = client

    async def generate_image(
        self, prompt: str, path: Path, *, operation_id: str | None = None,
        on_operation: OperationCallback | None = None,
    ) -> ProviderResult:
        return await self._generate(
            model=self.settings.image_model, content=prompt[:12000], kind="image", path=path,
            response_format={"type": "image", "aspect_ratio": "9:16", "image_size": "1K",
                             "mime_type": "image/png"},
            operation_id=operation_id, on_operation=on_operation,
            generation_config={"thinking_level": "minimal"},
        )

    async def generate_video(
        self, scene: Scene, reference_image: Path | None, path: Path, *,
        operation_id: str | None = None, on_operation: OperationCallback | None = None,
    ) -> ProviderResult:
        content = [{"type": "text", "text": (
            f"{scene.visual_prompt}\nAudio original: {scene.audio_prompt}\n"
            "Maintain the reference character's identity. No captions, logos or watermarks. "
            "Any dialogue must be in Latin American Spanish."
        )[:16000]}]
        if reference_image is not None and operation_id is None:
            data = Path(reference_image).read_bytes()
            if len(data) > 10 * 1024 * 1024:
                raise ProviderError("Character reference exceeds 10 MB")
            content.insert(0, {"type": "image", "mime_type": "image/png",
                               "data": base64.b64encode(data).decode("ascii")})
        return await self._generate(
            model=self.settings.video_model, content=content, kind="video", path=path,
            response_format={"type": "video", "aspect_ratio": "9:16", "resolution": "720p",
                             "duration": f"{scene.duration_seconds}s"},
            operation_id=operation_id, on_operation=on_operation,
            generation_config={"max_output_tokens": scene.duration_seconds * 5792 + 4096},
        )

    async def _generate(self, *, model: str, content: Any, kind: str, path: Path,
                        response_format: dict, operation_id: str | None,
                        on_operation: OperationCallback | None, generation_config: dict) -> ProviderResult:
        if operation_id is not None:
            return await self.recover(operation_id, path, kind=kind)
        await self._check_input_budget(model, content, kind)
        try:
            interaction = await self.client.aio.interactions.create(
                model=model, input=content, response_format=response_format,
                generation_config=generation_config,
                # SDK 3.8 rejects automatic_continuation=False with background=True
                # before sending HTTP. Background already disables client continuation
                # hops; HttpRetryOptions(attempts=1) independently disables write retries.
                background=True, store=True,
            )
        except Exception as exc:
            code = _http_status(exc)
            if code in (400, 401, 403, 404, 422, 429):
                raise ProviderError(f"Gemini rejected generation (HTTP {code})",
                                    http_status=code, stage="submission", terminal=True,
                                    provider_code="RESOURCE_EXHAUSTED" if code == 429 else None) from None
            diagnostic = f"{type(exc).__name__}" + (f", HTTP {code}" if code else "")
            raise AmbiguousOperation(
                f"Gemini submission has an unknown outcome ({diagnostic}); do not resubmit automatically",
                getattr(exc, "interaction_id", None),
            ) from None
        operation_id = _get(interaction, "id")
        if not operation_id:
            raise AmbiguousOperation("Gemini did not return a recoverable operation ID")
        # The orchestrator commits this ID before we wait for the completed artifact.
        if on_operation is not None:
            try:
                saved = on_operation(operation_id)
                if inspect.isawaitable(saved):
                    await saved
            except Exception:
                raise AmbiguousOperation(
                    "Gemini operation was submitted but its checkpoint could not be saved", operation_id,
                ) from None
        return await self._finish(interaction, path, kind=kind)

    async def _check_input_budget(self, model: str, content: Any, kind: str) -> None:
        """Bound actual multimodal tokens before the paid request, not just file size.

        Nano Banana ignores/rejects max_output_tokens. Its documented image output
        ceiling is 65,536 tokens. Reserve a separate full 65,536 text/thought tokens
        conservatively: 65536*$30/M + 65536*$7.50/M + 16000*$1.50/M = $2.4816.
        Sources: aistudio.google.com/docs/models/gemini-nano-banana-3.md and
        docs.cloud.google.com/gemini/platform/models/gemini/nano-banana-3
        (Technical specifications: output images limited to 65,536 output tokens).
        Image size and minimal thinking reduce expected cost; they are not caps.
        Video's (5792 * seconds + 4096) * $12/M + 32000 * $1.50/M is below
        $0.08 * seconds + $0.10 for all supported 3–15 second scenes.
        A padding of 512 input tokens reserves room for provider serialization.
        """
        parts = [types.Part(text=content)] if isinstance(content, str) else []
        if not isinstance(content, str):
            for item in content:
                if item["type"] == "text":
                    parts.append(types.Part(text=item["text"]))
                elif item["type"] == "image":
                    parts.append(types.Part.from_bytes(
                        data=base64.b64decode(item["data"]), mime_type=item["mime_type"],
                    ))
        try:
            counted = await self.client.aio.models.count_tokens(
                model=model, contents=[types.Content(role="user", parts=parts)],
            )
        except Exception as exc:
            code = _http_status(exc)
            suffix = f" (HTTP {code})" if code else ""
            raise ProviderError("Could not verify generation input cost before submission" + suffix,
                                http_status=code, stage="input_budget") from None
        count = _get(counted, "total_tokens")
        maximum = 16000 if kind == "image" else 32000
        if count is None or count < 0 or count + 512 > maximum:
            raise ProviderError("Generation input exceeds its reserved token budget")

    async def recover(self, operation_id: str, path: Path, *, kind: str = "video") -> ProviderResult:
        try:
            interaction = await self.client.aio.interactions.get(operation_id)
        except Exception:
            raise AmbiguousOperation("Gemini operation could not be reconciled", operation_id) from None
        return await self._finish(interaction, path, kind=kind)

    async def _finish(self, interaction: Any, path: Path, *, kind: str) -> ProviderResult:
        operation_id = _get(interaction, "id")
        deadline = time.monotonic() + self.max_wait_seconds
        while _get(interaction, "status") in ("in_progress", "running", "queued"):
            if time.monotonic() >= deadline:
                raise AmbiguousOperation("Gemini generation is still pending", operation_id)
            await asyncio.sleep(self.poll_seconds)
            try:
                interaction = await self.client.aio.interactions.get(operation_id)
            except Exception:
                raise AmbiguousOperation("Gemini polling interrupted", operation_id) from None
        status = _get(interaction, "status")
        if status != "completed":
            # Failed/incomplete generations may still incur charges; caller retains the reservation.
            codes = [_get(error, "code") for error in (_get(interaction, "errors", []) or [])]
            codes = [code for code in codes if isinstance(code, str) and code in PROVIDER_CODES]
            code = "RESOURCE_EXHAUSTED" if "RESOURCE_EXHAUSTED" in codes else next(iter(codes), None)
            terminal = status in ("failed", "cancelled", "incomplete")
            raise ProviderError("Gemini generation did not complete", stage="completion",
                                provider_code=code, provider_status=status if terminal else None,
                                terminal=terminal)
        output = _get(interaction, f"output_{kind}")
        if not output:
            for step in _get(interaction, "steps", []) or []:
                for part in _get(step, "content", []) or []:
                    if _get(part, "type") == kind:
                        output = part
                        break
        data = _get(output, "data")
        if not data:
            raise ProviderError(f"Gemini completed without a {kind} artifact")
        try:
            decoded = base64.b64decode(data, validate=True)
        except (ValueError, TypeError):
            raise ProviderError("Gemini returned invalid artifact bytes") from None
        if not decoded or len(decoded) > 100 * 1024 * 1024:
            raise ProviderError("Gemini artifact is empty or exceeds 100 MB")
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".part")
        temporary.write_bytes(decoded)
        temporary.replace(path)
        usage = _get(interaction, "usage", {}) or {}
        if hasattr(usage, "model_dump"):
            usage = usage.model_dump(mode="json", exclude_none=True)
        elif not isinstance(usage, dict):
            usage = {}
        cost = _conservative_image_cost(usage, _get(interaction, "model")) if kind == "image" else None
        if cost is not None:
            usage["accounting"] = {"kind": "conservative_upper_bound", "pricing_revision": PRICING_REVISION,
                                   "input_usd_per_million": "1.50", "other_usd_per_million": "30.00"}
        return ProviderResult(str(path), operation_id, usage, cost)

    async def available_models(self) -> set[str]:
        try:
            pager = await self.client.aio.models.list()
            return {item.name.rsplit("/", 1)[-1] async for item in pager if item.name}
        except Exception:
            raise ProviderError("Could not verify configured Gemini models") from None

    async def close(self) -> None:
        await self.client.aio.aclose()

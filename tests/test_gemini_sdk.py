"""Real SDK serialization and error handling over an offline-only HTTP transport."""
import base64
import json

import httpx
import pytest
from google import genai
from google.genai import types

from video_factory.config import Settings
from video_factory.providers.base import AmbiguousOperation, ProviderError
from video_factory.providers.gemini import GeminiProvider, _http_status


def sdk_client(http):
    return genai.Client(
        api_key="offline-fixture-key",
        http_options=types.HttpOptions(
            base_url="https://offline.invalid", api_version="v1beta", httpx_async_client=http,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )


@pytest.mark.asyncio
async def test_sdk_rejects_incompatible_background_options_before_http():
    calls = []
    async def handler(request):
        calls.append(request)
        raise AssertionError("SDK validation must reject this before HTTP")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = sdk_client(http)
        try:
            with pytest.raises(ValueError, match="automatic_continuation=False cannot be used"):
                await client.aio.interactions.create(
                    model="gemini-nano-banana-3", input="An original cactus",
                    response_format={"type": "image", "aspect_ratio": "9:16",
                                     "image_size": "1K", "mime_type": "image/png"},
                    generation_config={"max_output_tokens": 4096},
                    background=True, store=True, automatic_continuation=False,
                )
        finally:
            await client.aio.aclose()
    assert calls == []


@pytest.mark.asyncio
async def test_sdk_image_background_submission_checkpoint_and_rest_artifact(tmp_path):
    calls, checkpoints = [], []

    async def checkpoint(operation_id):
        checkpoints.append(operation_id)

    async def handler(request):
        calls.append((request.method, request.url.path))
        assert request.url.host == "offline.invalid"
        if request.url.path.endswith(":countTokens"):
            return httpx.Response(200, json={"totalTokens": 100})
        if request.method == "POST":
            body = json.loads(request.content)
            assert body["background"] and body["store"]
            assert "automatic_continuation" not in body
            assert body["response_format"] == {
                "type": "image", "aspect_ratio": "9:16", "image_size": "1K", "mime_type": "image/png",
            }
            assert body["generation_config"] == {"thinking_level": "minimal"}
            return httpx.Response(200, json={
                "object": "interaction", "id": "sdk-operation-1", "status": "in_progress",
            })
        assert checkpoints == ["sdk-operation-1"], "Persist operation ID before polling"
        return httpx.Response(200, json={
            "object": "interaction", "id": "sdk-operation-1", "status": "completed",
            "model": "gemini-nano-banana-3",
            "usage": {"total_input_tokens": 100, "total_output_tokens": 1120,
                      "total_thought_tokens": 10, "total_tokens": 1230},
            "steps": [{"type": "model_output", "content": [{
                "type": "image", "mime_type": "image/png",
                "data": base64.b64encode(b"offline-png-fixture").decode(),
            }]}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = sdk_client(http)
        provider = GeminiProvider(Settings(_env_file=None), client=client, poll_seconds=0)
        try:
            result = await provider.generate_image("An original cactus", tmp_path / "asset.png",
                                                   on_operation=checkpoint)
        finally:
            await client.aio.aclose()
    assert result.operation_id == "sdk-operation-1"
    assert str(result.cost_usd) == "0.034050"
    assert result.usage["accounting"]["kind"] == "conservative_upper_bound"
    assert (tmp_path / "asset.png").read_bytes() == b"offline-png-fixture"
    assert calls.count(("POST", "/v1beta/interactions")) == 1
    assert calls.count(("GET", "/v1beta/interactions/sdk-operation-1")) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 403, 429, 500, 503])
async def test_sdk_http_errors_are_sanitized_and_never_resubmitted(tmp_path, status):
    submissions = []
    async def handler(request):
        if request.url.path.endswith(":countTokens"):
            return httpx.Response(200, json={"totalTokens": 100})
        submissions.append(request.url.path)
        return httpx.Response(status, json={"error": {
            "code": "INVALID_ARGUMENT" if status < 500 else "INTERNAL",
            "message": "secret fixture text must never be copied to the application log",
        }})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = sdk_client(http)
        provider = GeminiProvider(Settings(_env_file=None), client=client)
        try:
            expected = ProviderError if status < 500 else AmbiguousOperation
            with pytest.raises(expected) as caught:
                await provider.generate_image("Original cube", tmp_path / "asset.png")
            assert f"HTTP {status}" in str(caught.value)
            assert "secret fixture" not in str(caught.value)
            if status < 500:
                assert not isinstance(caught.value, AmbiguousOperation)
                assert caught.value.http_status == status
                assert caught.value.stage == "submission"
        finally:
            await client.aio.aclose()
    assert submissions == ["/v1beta/interactions"]


def test_http_status_takes_precedence_over_symbolic_error_code():
    error = RuntimeError("not copied")
    error.code = "INVALID_ARGUMENT"
    error.status_code = 400
    assert _http_status(error) == 400


@pytest.mark.asyncio
async def test_sdk_input_budget_failure_exposes_stage_without_submission(tmp_path):
    calls = []
    async def handler(request):
        calls.append(request.url.path)
        assert request.url.path.endswith(":countTokens")
        return httpx.Response(429, json={"error": {"code": 429, "message": "secret fixture"}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = sdk_client(http)
        provider = GeminiProvider(Settings(_env_file=None), client=client)
        try:
            with pytest.raises(ProviderError) as caught:
                await provider.generate_image("An original cactus", tmp_path / "asset.png")
            assert caught.value.http_status == 429
            assert caught.value.stage == "input_budget"
            assert "secret fixture" not in str(caught.value)
        finally:
            await client.aio.aclose()
    assert len(calls) == 1

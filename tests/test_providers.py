import base64
import socket
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from video_factory.config import Settings
from video_factory.contracts import Scene
from video_factory.providers.base import AmbiguousOperation, NotConfigured, ProviderError
from video_factory.providers.gemini import (
    IMAGE_RESERVATION_USD,
    GeminiProvider,
    _conservative_image_cost,
)
from video_factory.providers.http import download_media
from video_factory.providers.instagram import InstagramProvider
from video_factory.providers.storage import R2Storage
from video_factory.providers.tiktok import TikTokOrganicProvider


def ig_settings(**kwargs):
    return Settings(_env_file=None, instagram_account_id="123", instagram_token="sensitive-token",
                    publishing_enabled=True, **kwargs)


def genai_client(create, get=None, token_count=100):
    return SimpleNamespace(aio=SimpleNamespace(
        interactions=SimpleNamespace(create=create, get=get),
        models=SimpleNamespace(count_tokens=AsyncMock(return_value={"total_tokens": token_count})),
    ))


@pytest.mark.asyncio
async def test_gemini_commits_operation_before_polling(tmp_path):
    events = []
    async def save(operation_id):
        events.append(("saved", operation_id))
    async def fetch(operation_id):
        assert events == [("saved", "op-1")]
        events.append(("get", operation_id))
        return {"id": operation_id, "status": "completed", "output_video": {
            "data": base64.b64encode(b"generated-video").decode()}, "usage": {"output_tokens": 20}}
    create = AsyncMock(return_value={"id": "op-1", "status": "in_progress"})
    client = genai_client(create, fetch)
    provider = GeminiProvider(Settings(_env_file=None), client=client, poll_seconds=0)
    scene = Scene(index=0, duration_seconds=10, visual_prompt="A dancing pear", audio_prompt="Plop")
    result = await provider.generate_video(scene, None, tmp_path / "out.mp4", on_operation=save)
    assert Path(result.artifact_path).read_bytes() == b"generated-video"
    assert result.operation_id == "op-1"
    assert result.cost_usd is None
    assert create.await_count == 1
    assert create.call_args.kwargs["response_format"]["duration"] == "10s"
    assert "automatic_continuation" not in create.call_args.kwargs
    assert create.call_args.kwargs["background"] is True


@pytest.mark.asyncio
async def test_gemini_timeout_is_ambiguous_and_never_retried(tmp_path):
    create = AsyncMock(side_effect=httpx.ReadTimeout("do not leak this key"))
    provider = GeminiProvider(Settings(_env_file=None), client=genai_client(create))
    with pytest.raises(AmbiguousOperation, match="unknown outcome") as exc:
        await provider.generate_image("A pear", tmp_path / "image.png")
    assert "key" not in str(exc.value)
    assert create.await_count == 1


@pytest.mark.asyncio
async def test_gemini_recovery_never_creates(tmp_path):
    create = AsyncMock()
    get = AsyncMock(return_value={"id": "old-op", "status": "completed",
                                "output_image": {"data": base64.b64encode(b"png").decode()}})
    provider = GeminiProvider(Settings(_env_file=None), client=genai_client(create, get))
    await provider.generate_image("ignored", tmp_path / "image.png", operation_id="old-op")
    create.assert_not_called()
    get.assert_awaited_once_with("old-op")


@pytest.mark.asyncio
async def test_gemini_failed_checkpoint_keeps_recoverable_id(tmp_path):
    create = AsyncMock(return_value={"id": "submitted-op", "status": "in_progress"})
    provider = GeminiProvider(Settings(_env_file=None), client=genai_client(create))
    save = AsyncMock(side_effect=RuntimeError("database unavailable"))
    with pytest.raises(AmbiguousOperation) as exc:
        await provider.generate_image("Pear", tmp_path / "out.png", on_operation=save)
    assert exc.value.operation_id == "submitted-op"
    assert create.await_count == 1


@pytest.mark.asyncio
async def test_generation_rejects_unbudgeted_multimodal_input_before_spending(tmp_path):
    create = AsyncMock()
    provider = GeminiProvider(Settings(_env_file=None), client=genai_client(create, token_count=16000))
    with pytest.raises(ProviderError, match="reserved token budget"):
        await provider.generate_image("Pear", tmp_path / "out.png")
    create.assert_not_called()


def test_worst_case_generation_prices_fit_reservations():
    from decimal import Decimal
    image_maximum = (Decimal(65536) * Decimal("37.50") + Decimal(16000) * Decimal("1.50")) / 1_000_000
    assert image_maximum == Decimal("2.4816")
    assert image_maximum < IMAGE_RESERVATION_USD
    for seconds in range(3, 16):
        maximum = (Decimal(5792 * seconds + 4096) * 12 + Decimal(32000) * Decimal("1.50")) / 1_000_000
        assert maximum < Decimal(seconds) * Decimal("0.08") + Decimal("0.10")


@pytest.mark.parametrize("usage", [
    {}, {"total_tokens": 20},
    {"total_tokens": 10, "total_input_tokens": 20, "total_output_tokens": 5},
    {"total_tokens": 100, "total_input_tokens": 20, "total_output_tokens": 60, "total_thought_tokens": 30},
    {"total_tokens": 100, "total_input_tokens": True, "total_output_tokens": 60},
    {"total_tokens": 100, "total_input_tokens": 20, "total_output_tokens": 0},
    {"total_tokens": 90000, "total_input_tokens": 20, "total_output_tokens": 89980},
])
def test_incomplete_or_inconsistent_image_usage_retains_reservation(usage):
    assert _conservative_image_cost(usage, "gemini-nano-banana-3") is None


def test_conservative_image_usage_includes_thinking_and_rounds_up():
    from decimal import Decimal
    usage = {"total_tokens": 1221, "total_input_tokens": 1,
             "total_output_tokens": 1120, "total_thought_tokens": 100}
    assert _conservative_image_cost(usage, "gemini-nano-banana-3") == Decimal("0.036602")
    assert _conservative_image_cost(usage, "unpriced-model") is None


@pytest.mark.asyncio
async def test_instagram_ai_label_and_no_secret_in_query():
    requests = []
    def handler(request):
        requests.append(request)
        assert request.headers["authorization"] == "Bearer sensitive-token"
        assert "access_token" not in request.url.params
        assert b'"is_ai_generated":true' in request.content
        return httpx.Response(200, json={"id": "456"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = InstagramProvider(ig_settings(), client=client)
        assert await provider.create_container("https://storage.example/video.mp4", "Original") == "456"
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_instagram_publish_timeout_never_retries():
    posts = []
    def handler(request):
        if request.method == "POST":
            posts.append(request)
            raise httpx.ReadTimeout("secret response", request=request)
        if request.url.path.endswith("content_publishing_limit"):
            return httpx.Response(200, json={"data": [{"quota_usage": 0, "config": {"quota_total": 100}}]})
        return httpx.Response(200, json={"status_code": "FINISHED"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = InstagramProvider(ig_settings(), client=client)
        with pytest.raises(AmbiguousOperation) as exc:
            await provider.publish("456")
        assert exc.value.operation_id == "456"
        assert "secret" not in str(exc.value)
        assert len(posts) == 1
        assert (await provider.reconcile("456"))["status"] == "unknown"


@pytest.mark.asyncio
async def test_instagram_published_container_not_republished():
    def handler(request):
        assert request.method == "GET"
        return httpx.Response(200, json={"status_code": "PUBLISHED"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = InstagramProvider(ig_settings(), client=client)
        with pytest.raises(AmbiguousOperation, match="already published"):
            await provider.publish("456")
        result = await provider.reconcile("456")
        assert result["status"] == "published" and result["external_id"] is None


@pytest.mark.asyncio
async def test_metrics_missing_not_zero_and_milliseconds_converted():
    def handler(request):
        metric = request.url.params["metric"]
        value = {"shares": 0, "views": 500, "ig_reels_avg_watch_time": 25000}.get(metric)
        return httpx.Response(200, json={"data": [] if value is None else [
            {"name": metric, "values": [{"value": value}]}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await InstagramProvider(ig_settings(), client=client).metrics("456")
    assert result["reach"] is None
    assert result["shares"] == 0
    assert result["average_watch_seconds"] == 25
    assert result["missing_reasons"]["reach"] == "not_available_at_observation"


@pytest.mark.asyncio
async def test_discovery_uses_documented_fields_and_keeps_missing_file():
    def handler(request):
        if request.url.path.endswith("ig_hashtag_search"):
            return httpx.Response(200, json={"data": [{"id": "789"}]})
        assert "username" not in request.url.params["fields"]
        return httpx.Response(200, json={"data": [
            {"id": "1", "media_type": "VIDEO", "caption": "A pear", "permalink": "https://instagram.com/p/x"}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = InstagramProvider(ig_settings(instagram_discovery_enabled=True), client=client)
        result = await provider.discover(["humorabsurdo"])
    assert len(result) == 1
    assert result[0]["coverage"] == "metadata" and result[0]["media_url"] is None
    assert result[0]["creator"] is None


@pytest.mark.asyncio
async def test_download_refuses_private_dns(monkeypatch, tmp_path):
    import asyncio
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", AsyncMock(return_value=[
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]))
    with pytest.raises(ProviderError, match="public addresses"):
        await download_media("https://reference.example/a.mp4", tmp_path / "a.mp4")


@pytest.mark.asyncio
async def test_download_pins_dns_and_enforces_size(monkeypatch, tmp_path):
    import asyncio
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", AsyncMock(return_value=[
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]))
    def handler(request):
        assert request.url.host == "8.8.8.8"
        assert request.headers["host"] == "reference.example"
        assert request.extensions["sni_hostname"] == "reference.example"
        return httpx.Response(200, content=b"123456", headers={"content-type": "video/mp4"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ProviderError, match="size limit"):
            await download_media("https://reference.example/a.mp4", tmp_path / "a.mp4", max_bytes=5, client=client)
    assert not (tmp_path / "a.mp4").exists()
    assert not (tmp_path / "a.mp4.part").exists()


@pytest.mark.asyncio
async def test_storage_key_is_deterministic_and_private_url(tmp_path):
    class FakeS3:
        def upload_file(self, filename, bucket, key, ExtraArgs):
            assert key == "originals/one/master.mp4"
            assert ExtraArgs["ContentType"] == "video/mp4"
        def generate_presigned_url(self, operation, Params, ExpiresIn):
            assert operation == "get_object" and ExpiresIn == 21600
            return "https://r2.example/signed"
    path = tmp_path / "master.mp4"
    path.write_bytes(b"test")
    storage = R2Storage(Settings(_env_file=None, r2_bucket="private"), client=FakeS3())
    assert await storage.upload(path, "originals/one/master.mp4") == "https://r2.example/signed"


@pytest.mark.asyncio
async def test_tiktok_unverified_publish_is_explicitly_disabled():
    provider = TikTokOrganicProvider(Settings(_env_file=None, tiktok_enabled=True, tiktok_account_id="1",
                                             tiktok_access_token="x"))
    try:
        assert provider.capabilities()["publishing"] is False
        with pytest.raises(NotConfigured, match="Organic publishing"):
            await provider.publish("ignored")
    finally:
        await provider.close()

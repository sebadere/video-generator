import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

SCRIPT = Path(__file__).parents[1] / "scripts" / "verify_credentials.py"
spec = importlib.util.spec_from_file_location("credential_checks", SCRIPT)
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


async def test_gemini_only_lists_models_and_reports_missing_configuration():
    provider = SimpleNamespace(available_models=AsyncMock(return_value={"a", "b"}), close=AsyncMock())
    settings = SimpleNamespace(analysis_model="a", creative_model="b", image_model="c", video_model="d")
    result = await checks.check_gemini(settings, provider_factory=lambda _: provider)
    assert result["authenticated"] and result["status"] == "models_unavailable"
    assert result["generation_requests"] == 0
    assert not result["configured_models"]["video"]["available"]
    provider.available_models.assert_awaited_once()
    provider.close.assert_awaited_once()


def test_r2_read_only_never_writes():
    client = Mock()
    result = checks.check_r2(SimpleNamespace(r2_bucket="test"), storage_factory=lambda _: SimpleNamespace(client=client))
    assert result["head_bucket"]["status"] == "ok"
    client.head_bucket.assert_called_once_with(Bucket="test")
    client.put_object.assert_not_called()
    client.delete_object.assert_not_called()


def test_r2_roundtrip_cleans_up_only_the_synthetic_key():
    client = Mock()
    payloads = {}
    client.put_object.side_effect = lambda **kw: payloads.update({kw["Key"]: kw["Body"]})
    client.get_object.side_effect = lambda **kw: {"Body": io.BytesIO(payloads[kw["Key"]])}
    result = checks.check_r2(SimpleNamespace(r2_bucket="test"), True, lambda _: SimpleNamespace(client=client))
    assert result["roundtrip"]["status"] == "ok"
    key = client.put_object.call_args.kwargs["Key"]
    assert key.startswith("_checks/video-factory/")
    client.delete_object.assert_called_once_with(Bucket="test", Key=key)


def test_failed_roundtrip_redacts_exception_and_attempts_cleanup():
    client = Mock()
    client.put_object.side_effect = RuntimeError("credential-value https://signed.example/private")
    result = checks.check_r2(SimpleNamespace(r2_bucket="test"), True, lambda _: SimpleNamespace(client=client))
    rendered = json.dumps(result)
    assert "credential-value" not in rendered and "https://" not in rendered
    assert result["roundtrip"]["status"] == "failed"
    client.delete_object.assert_called_once()

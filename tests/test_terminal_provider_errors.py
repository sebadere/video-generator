import json
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from video_factory.agents import AgentSuite
from video_factory.config import Settings
from video_factory.contracts import PolicyReport, Scene
from video_factory.db import BudgetExceeded, Operation, Store, UnresolvedOperation, now
from video_factory.diagnostics import error_diagnostic, format_error
from video_factory.providers.base import ProviderError
from video_factory.providers.gemini import GeminiProvider
from video_factory.workflow import Pipeline

PRIVATE_MESSAGE = "fake-secret https://private.invalid/?signature=secret"


@pytest.fixture
def store(tmp_path):
    value = Store(Settings(_env_file=None, mode="demo",
        database_url=f"sqlite:///{tmp_path / 'factory.db'}", data_dir=tmp_path / "data",
        monthly_budget=Decimal("10"), candidate_budget=Decimal("4"), storage_provision=Decimal("0")))
    yield value
    value.engine.dispose()


def quota_error():
    return ProviderError(PRIVATE_MESSAGE, provider_code="RESOURCE_EXHAUSTED",
                         provider_status="failed", stage="completion", terminal=True)


@pytest.mark.parametrize("object_response", [False, True])
async def test_recovery_preserves_terminal_quota_without_creating_or_leaking(tmp_path, object_response):
    error = {"code": "RESOURCE_EXHAUSTED", "message": PRIVATE_MESSAGE}
    response = {"id": "existing-op", "status": "failed", "errors": [error]}
    if object_response:
        response = SimpleNamespace(**{**response, "errors": [SimpleNamespace(**error)]})
    create, get = AsyncMock(), AsyncMock(return_value=response)
    provider = GeminiProvider(Settings(_env_file=None), client=SimpleNamespace(
        aio=SimpleNamespace(interactions=SimpleNamespace(create=create, get=get))))
    with pytest.raises(ProviderError) as caught:
        await provider.recover("existing-op", tmp_path / "out.mp4")
    diagnostic = error_diagnostic(caught.value)
    assert diagnostic == {"error_type": "ProviderError", "category": "quota",
        "provider_code": "RESOURCE_EXHAUSTED", "provider_status": "failed",
        "terminal": True, "stage": "completion"}
    assert "RESOURCE_EXHAUSTED" in format_error(caught.value)
    assert PRIVATE_MESSAGE not in str(caught.value) + json.dumps(diagnostic)
    assert not (tmp_path / "out.mp4").exists()
    create.assert_not_called()
    get.assert_awaited_once_with("existing-op")


async def test_rejected_submission_keeps_actual_http_status_and_never_retries(tmp_path):
    error = RuntimeError(PRIVATE_MESSAGE)
    error.code = 429
    create = AsyncMock(side_effect=error)
    count = AsyncMock(return_value={"total_tokens": 100})
    provider = GeminiProvider(Settings(_env_file=None), client=SimpleNamespace(aio=SimpleNamespace(
        interactions=SimpleNamespace(create=create), models=SimpleNamespace(count_tokens=count))))
    with pytest.raises(ProviderError) as caught:
        await provider.generate_video(Scene(index=0, duration_seconds=3,
            visual_prompt="An original cartoon pear", audio_prompt="A pop"), None, tmp_path / "out.mp4")
    assert error_diagnostic(caught.value) == {"error_type": "ProviderError", "category": "quota",
        "http_status": 429, "provider_code": "RESOURCE_EXHAUSTED", "terminal": True,
        "stage": "submission"}
    assert PRIVATE_MESSAGE not in str(caught.value)
    create.assert_awaited_once()


def test_unrecognized_provider_metadata_cannot_escape_diagnostics():
    error = ProviderError(PRIVATE_MESSAGE, provider_code=PRIVATE_MESSAGE,
                          provider_status=PRIVATE_MESSAGE, stage=PRIVATE_MESSAGE)
    assert error_diagnostic(error) == {"error_type": "ProviderError", "category": "unavailable"}


def test_terminal_failure_retains_budget_and_identity_across_restart(store):
    run = store.create_run()
    original = store.reserve("failed-video", run.id, "video", Decimal("3"))
    store.operation_submitted(original.key, "provider-existing-id")
    store.operation_unknown(original.key, quota_error())
    with store.transaction() as session:
        session.get(Operation, original.id).created_at = now().replace(day=1) - timedelta(days=2)
    reopened = Store(store.settings)
    try:
        operation = reopened.operation(original.key)
        assert operation.status == "failed"
        assert operation.id == original.id
        assert operation.external_id == "provider-existing-id"
        assert operation.reserved == Decimal("3")
        assert operation.spent == 0
        assert reopened.budget()["reserved"] == Decimal("3")
        assert reopened.budget()["available"] == Decimal("7")
        with pytest.raises(UnresolvedOperation):
            reopened.reserve(original.key, run.id, "video", Decimal("3"))
        with pytest.raises(UnresolvedOperation):
            reopened.operation_submitted(original.key, "new-id")
        with pytest.raises(BudgetExceeded):
            reopened.reserve("another-video", run.id, "video", Decimal("1.1"))
        reopened.operation_unknown(original.key, UnresolvedOperation("retry refused"))
        saved = reopened.operation(original.key)
        assert saved.status == "failed"
        assert saved.result == operation.result
        assert saved.external_id == "provider-existing-id"
    finally:
        reopened.engine.dispose()


async def test_pipeline_does_not_resubmit_or_poll_terminal_failure(store, tmp_path):
    run = store.create_run()
    key = f"{run.id}:video:0"
    store.reserve(key, run.id, "video", Decimal("0.34"), store.settings.video_model)
    store.operation_submitted(key, "provider-existing-id")
    store.operation_unknown(key, quota_error())
    generator = SimpleNamespace(generate_video=AsyncMock(), recover=AsyncMock())
    pipeline = Pipeline(store.settings, store, generator=generator, renderer=object())
    with pytest.raises(UnresolvedOperation):
        await pipeline._artifact(run.id, key, "video", tmp_path / "out.mp4", scene=Scene(
            index=0, duration_seconds=3, visual_prompt="A pear", audio_prompt="A pop"))
    generator.generate_video.assert_not_called()
    generator.recover.assert_not_called()
    assert store.operation(key).status == "failed"


async def test_agent_refuses_failed_operation_before_any_provider_call(store):
    run = store.create_run()
    key = f"{run.id}:policy:0"
    store.reserve(key, run.id, "editorial", Decimal("0.20"), store.settings.creative_model)
    store.operation_unknown(key, quota_error())
    suite = AgentSuite(store.settings, store)
    suite.settings = store.settings.model_copy(update={"mode": "live"})
    count = AsyncMock()
    suite.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(count_tokens=count)))
    with pytest.raises(UnresolvedOperation):
        await suite.ask("editorial", PolicyReport, {}, key=key, run_id=run.id)
    count.assert_not_called()

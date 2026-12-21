"""Error observability never serializes provider messages or releases reservations."""
import asyncio
import json
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from google import genai
from google.genai import errors, types
from sqlalchemy import select
from sqlalchemy.orm import Session

from video_factory.agents import AgentSuite
from video_factory.config import Settings
from video_factory.contracts import PolicyReport
from video_factory.db import Audit, Store, UnresolvedOperation
from video_factory.diagnostics import error_diagnostic, format_error
from video_factory.workflow import Pipeline

SECRET = "fake-private-credential-should-never-be-saved"
PRIVATE_URL = "https://private.invalid/object?signature=fake-signed-secret"


class ProviderFailure(Exception):
    pass


def provider_failure(code):
    error = ProviderFailure(f"Authorization: {SECRET}; request={PRIVATE_URL}")
    error.code = code
    error.body = {"token": SECRET}
    error.headers = {"Authorization": SECRET}
    error.response = SimpleNamespace(
        status_code=code, body=SECRET, headers={"Authorization": SECRET}, url=PRIVATE_URL,
    )
    error.__cause__ = RuntimeError(SECRET)
    return error


@pytest.mark.parametrize("status,category", [
    (400, "invalid_request"), (404, "invalid_request"), (422, "invalid_request"),
    (401, "auth"), (403, "auth"), (402, "quota"), (429, "quota"),
    (408, "unavailable"), (425, "unavailable"), (500, "unavailable"),
    (503, "unavailable"),
])
def test_http_diagnostic_contains_only_allowlisted_fields(status, category):
    error = provider_failure(status)
    diagnostic = error_diagnostic(error)
    assert diagnostic == {
        "error_type": "ProviderFailure", "http_status": status, "category": category,
    }
    serialized = json.dumps(diagnostic) + format_error(error)
    assert SECRET not in serialized
    assert PRIVATE_URL not in serialized
    assert "Authorization" not in serialized


@pytest.mark.parametrize("invalid", [True, False, "429", 429.0, 99, 600, None,
                                         SECRET, {"token": SECRET}])
def test_status_must_be_an_exact_integer_in_http_range(invalid):
    diagnostic = error_diagnostic(provider_failure(invalid))
    assert "http_status" not in diagnostic
    assert diagnostic == {"error_type": "ProviderFailure", "category": "unavailable"}
    assert SECRET not in json.dumps(diagnostic)


@pytest.mark.parametrize("attribute", ["status_code", "response"])
def test_http_status_can_come_from_provider_or_response(attribute):
    error = ProviderFailure(SECRET)
    setattr(error, attribute, 403 if attribute == "status_code" else SimpleNamespace(status_code=403))
    assert error_diagnostic(error) == {
        "error_type": "ProviderFailure", "http_status": 403, "category": "auth",
    }


@pytest.mark.parametrize("error,category", [
    (ValueError(SECRET), "invalid_request"),
    (TypeError(SECRET), "invalid_request"),
    (RuntimeError(SECRET), "unavailable"),
    (TimeoutError(SECRET), "transport"),
    (ConnectionError(SECRET), "transport"),
    (httpx.ConnectError(SECRET), "transport"),
    (httpx.ReadTimeout(SECRET), "transport"),
    (asyncio.CancelledError(SECRET), "transport"),
])
def test_non_http_categories_are_closed_and_do_not_include_messages(error, category):
    diagnostic = error_diagnostic(error)
    assert diagnostic["category"] == category
    assert set(diagnostic) == {"error_type", "category"}
    assert SECRET not in json.dumps(diagnostic) + format_error(error)


def test_actual_sdk_client_error_discards_response_body_and_headers():
    response = httpx.Response(429, headers={"Authorization": SECRET},
                              request=httpx.Request("POST", PRIVATE_URL),
                              json={"error": {"message": SECRET}})
    error = errors.ClientError(429, {"error": {
        "code": 429, "status": "RESOURCE_EXHAUSTED", "message": SECRET,
        "details": [{"url": PRIVATE_URL}],
    }}, response=response)
    assert error_diagnostic(error) == {
        "error_type": "ClientError", "http_status": 429, "category": "quota",
    }
    assert SECRET not in format_error(error)
    assert PRIVATE_URL not in format_error(error)


@pytest.fixture
def store(tmp_path):
    settings = Settings(_env_file=None, mode="demo", gemini_api_key="offline-test-key",
                        database_url=f"sqlite:///{tmp_path / 'factory.db'}",
                        data_dir=tmp_path / "data", monthly_budget=Decimal("10"),
                        candidate_budget=Decimal("4"), storage_provision=Decimal("0"))
    value = Store(settings)
    yield value
    value.engine.dispose()


def test_unknown_operation_retains_budget_id_and_safe_diagnostic_on_reopen(store):
    run = store.create_run()
    store.reserve("failure", run.id, "video", Decimal("1.5"))
    store.operation_submitted("failure", "recoverable-operation-id")
    store.operation_unknown("failure", provider_failure(503))
    # Legacy callers without an error cannot erase the useful diagnostic.
    store.operation_unknown("failure")
    reopened = Store(store.settings)
    try:
        operation = reopened.operation("failure")
        assert operation.status == "unknown"
        assert operation.external_id == "recoverable-operation-id"
        assert operation.reserved == Decimal("1.5")
        assert operation.spent == 0
        assert operation.result == {"error": {
            "error_type": "ProviderFailure", "http_status": 503, "category": "unavailable",
        }}
        assert reopened.budget()["reserved"] == Decimal("1.5")
        assert SECRET not in json.dumps(operation.result)
        assert PRIVATE_URL not in json.dumps(operation.result)
    finally:
        reopened.engine.dispose()


async def test_real_adk_error_is_persisted_and_unknown_call_cannot_retry(store):
    requests = []

    def handle(request):
        requests.append(request.url.path)
        if request.url.path.endswith(":countTokens"):
            return httpx.Response(200, json={"totalTokens": 50})
        assert request.url.path.endswith(":generateContent")
        config = json.loads(request.content)["generationConfig"]
        assert "responseJsonSchema" in config
        assert "responseSchema" not in config
        schema = config["responseJsonSchema"]
        assert schema["additionalProperties"] is False
        assert "additional_properties" not in json.dumps(schema)
        return httpx.Response(429, headers={"X-Private": SECRET}, json={"error": {
            "code": 429, "status": "RESOURCE_EXHAUSTED", "message": SECRET,
            "details": [{"url": PRIVATE_URL}],
        }})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as transport:
        client = genai.Client(api_key="offline-test-key", vertexai=False,
            http_options=types.HttpOptions(httpx_async_client=transport,
                retry_options=types.HttpRetryOptions(attempts=1)))
        # Keep the durable store in a temporary SQLite database. Only the agent
        # uses live behavior, and all SDK requests terminate at MockTransport.
        suite = AgentSuite(store.settings, store)
        suite.settings = store.settings.model_copy(update={"mode": "live"})
        suite.client = client
        run = store.create_run()
        key = f"{run.id}:policy:0"
        try:
            with pytest.raises(errors.ClientError) as failure:
                await suite.ask("editorial", PolicyReport, {"test": "offline"},
                                key=key, run_id=run.id)
            operation = store.operation(key)
            assert operation.status == "unknown"
            assert operation.reserved == Decimal("0.20")
            assert operation.spent == 0
            assert operation.result == {"error": {
                "error_type": type(failure.value).__name__,
                "http_status": 429, "category": "quota",
            }}
            assert SECRET not in json.dumps(operation.result)
            assert PRIVATE_URL not in json.dumps(operation.result)
            with pytest.raises(UnresolvedOperation):
                await suite.ask("editorial", PolicyReport, {"test": "offline"},
                                key=key, run_id=run.id)
            assert len(requests) == 2
            assert store.budget()["reserved"] == Decimal("0.20")
        finally:
            await client.aio.aclose()
            client.close()


async def test_pipeline_surfaces_only_safe_error_fields_in_run_and_audit(store):
    error = provider_failure(403)

    class FailingAgents:
        async def storyboard(self, *args):
            raise error

    run = store.create_run()
    pipeline = Pipeline(store.settings, store, agents=FailingAgents(), renderer=object())
    # Demo re-raises after persisting diagnostics; live keeps the blocked result.
    with pytest.raises(ProviderFailure):
        await pipeline.run(run.id)
    saved = store.get_run(run.id)
    assert saved.status == "blocked"
    assert "ProviderFailure; HTTP 403; auth" in saved.error
    with Session(store.engine) as session:
        messages = list(session.scalars(select(Audit.message).where(Audit.run_id == run.id)))
    persisted = json.dumps({"error": saved.error, "audit": messages})
    assert SECRET not in persisted
    assert PRIVATE_URL not in persisted

"""Exercise durable publication boundaries without any external writes."""
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from video_factory.config import Settings
from video_factory.contracts import PolicyReport, QualityReport
from video_factory.db import Operation, Published, Snapshot, Store, utc
from video_factory.providers.base import AmbiguousOperation
from video_factory.service import Factory


@pytest.fixture
def setup(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, mode="demo", database_url=f"sqlite:///{tmp_path}/factory.db", data_dir=tmp_path,
                        instagram_account_id="123", instagram_token="test-only",
                        publishing_enabled=True)
    store = Store(settings)
    # The live DB requirement is tested separately. SQLite is sufficient for these serial fault tests.
    settings.mode = "live"
    provider = AsyncMock()
    provider.create_container.return_value = "456"
    provider.container_status.return_value = {"status_code": "FINISHED"}
    provider.publish.return_value = "789"
    provider.reconcile.return_value = {"status": "unknown", "external_id": None,
                                       "container_id": "456", "status_code": "FINISHED"}
    provider.metrics.return_value = {
        "reach": 200, "shares": 0, "views": 400, "average_watch_seconds": 15.0,
        "missing_reasons": {}, "metric_definition_version": "instagram-test-v1",
        "provider_as_of": None,
    }
    provider.followers.return_value = 12
    storage = AsyncMock()
    storage.upload.return_value = "https://storage.example/master.mp4"
    monkeypatch.setattr("video_factory.providers.instagram.InstagramProvider", lambda _: provider)
    monkeypatch.setattr("video_factory.providers.storage.R2Storage", lambda _: storage)
    yield settings, store, Factory(settings, store), provider, storage
    store.engine.dispose()


def ready_run(store, tmp_path):
    run = store.create_run()
    video = tmp_path / f"{run.id}.mp4"
    video.write_bytes(b"test fixture; no provider or FFmpeg reads it")
    quality = QualityReport(hook_clarity=4, punchline_clarity=4, visual_coherence=4,
                            audiovisual_execution=4, technical_passed=True,
                            policy=PolicyReport(allowed=True, unambiguous=True, original=True))
    store.update_run(run.id, status="ready", data={
        "quality": quality.model_dump(mode="json"),
        "technical": {"passed": True, "duration_seconds": 12},
        "storyboard": {"caption": "Un cactus de vacaciones"}, "video_path": str(video),
    })
    return run


def publication(store):
    with Session(store.engine) as session:
        return session.scalar(select(Published))


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_gate", ["quality", "technical", "policy"])
async def test_rejected_gate_never_uploads_or_publishes(setup, tmp_path, failed_gate):
    _, store, factory, provider, storage = setup
    run = ready_run(store, tmp_path)
    data = store.get_run(run.id).data
    if failed_gate == "quality":
        data["quality"]["hook_clarity"] = 3
    elif failed_gate == "technical":
        data["technical"]["passed"] = False
    else:
        data["quality"]["policy"]["unambiguous"] = False
    store.update_run(run.id, data=data)
    await factory.publish(run.id)
    storage.upload.assert_not_called()
    provider.create_container.assert_not_called()
    assert publication(store) is None


@pytest.mark.asyncio
async def test_ambiguous_container_creation_is_never_resubmitted(setup, tmp_path):
    _, store, factory, provider, storage = setup
    run = ready_run(store, tmp_path)
    provider.create_container.side_effect = AmbiguousOperation("Transport timed out")
    await factory.publish(run.id)
    await factory.publish(run.id)
    record = publication(store)
    assert record.status == "unknown" and record.container_id is None
    provider.create_container.assert_awaited_once()
    provider.publish.assert_not_called()
    storage.upload.assert_awaited_once()


@pytest.mark.asyncio
async def test_ambiguous_publish_only_reconciles_on_retry(setup, tmp_path):
    _, store, factory, provider, _ = setup
    run = ready_run(store, tmp_path)
    provider.publish.side_effect = AmbiguousOperation("Response lost", "456")
    await factory.publish(run.id)
    assert store.get_run(run.id).status == "blocked"
    await factory.publish(run.id)
    record = publication(store)
    assert record.status == "unknown" and record.container_id == "456"
    assert record.external_id is None
    provider.publish.assert_awaited_once_with("456")
    provider.reconcile.assert_awaited_once_with("456")


@pytest.mark.asyncio
async def test_unrelated_blocked_run_cannot_enter_publication(setup, tmp_path):
    _, store, factory, provider, storage = setup
    run = ready_run(store, tmp_path)
    store.update_run(run.id, status="blocked", error="A different unresolved operation")
    await factory.publish(run.id)
    storage.upload.assert_not_called()
    provider.create_container.assert_not_called()
    provider.publish.assert_not_called()
    assert publication(store) is None


@pytest.mark.asyncio
async def test_crash_after_publish_before_commit_preserves_unknown(setup, tmp_path, monkeypatch):
    _, store, factory, provider, _ = setup
    run = ready_run(store, tmp_path)
    transaction = store.transaction
    failed = False

    @contextmanager
    def fail_publication_commit_once():
        nonlocal failed
        with transaction() as session:
            yield session
            if not failed and any(isinstance(item, Published) and item.status == "published"
                                  for item in session.identity_map.values()):
                failed = True
                raise OSError("Simulated disk failure after remote publication")

    monkeypatch.setattr(store, "transaction", fail_publication_commit_once)
    await factory.publish(run.id)
    assert failed
    record = publication(store)
    assert record.status == "unknown" and record.container_id == "456"
    assert record.external_id is None
    provider.reconcile.return_value = {"status": "published", "status_code": "PUBLISHED",
                                       "container_id": "456", "external_id": None}
    await factory.publish(run.id)
    provider.publish.assert_awaited_once()
    assert publication(store).status == "unknown"


@pytest.mark.asyncio
async def test_successful_publication_is_idempotent_and_does_not_spend_ai_budget(setup, tmp_path):
    _, store, factory, provider, storage = setup
    run = ready_run(store, tmp_path)
    budget_before = store.budget()
    await factory.publish(run.id)
    await factory.publish(run.id)
    record = publication(store)
    assert record.status == "published" and record.external_id == "789"
    assert store.get_run(run.id).status == "published"
    provider.publish.assert_awaited_once()
    storage.upload.assert_awaited_once_with(Path(run.data.get("video_path", tmp_path / f"{run.id}.mp4")),
                                          f"masters/{run.id}.mp4")
    assert store.budget() == budget_before
    assert store.cost(run.id) == Decimal(0)
    with Session(store.engine) as session:
        assert list(session.scalars(select(Operation))) == []


@pytest.mark.asyncio
async def test_demo_gate_can_never_authorize_a_live_publication(setup, tmp_path):
    settings, store, factory, provider, storage = setup
    settings.mode = "demo"
    run = ready_run(store, tmp_path)
    settings.mode = "live"
    await factory.publish(run.id)
    storage.upload.assert_not_called()
    provider.publish.assert_not_called()
    assert publication(store) is None


@pytest.mark.asyncio
async def test_overdue_snapshots_keep_actual_time_and_are_not_duplicated(setup, tmp_path, monkeypatch):
    _, store, factory, provider, _ = setup
    observed = datetime(2026, 12, 9, 22, 0, tzinfo=UTC)
    monkeypatch.setattr("video_factory.service.now", lambda: observed)
    run = ready_run(store, tmp_path)
    with store.transaction() as session:
        session.add(Published(key=f"{run.id}:instagram", run_id=run.id, platform="instagram",
                              account_id="123", status="published", external_id="789",
                              published_at=observed - timedelta(hours=200)))
    await factory.collect_metrics()
    await factory.collect_metrics()
    with Session(store.engine) as session:
        snapshots = list(session.scalars(select(Snapshot)))
    assert sorted(row.target_hours for row in snapshots) == [1, 6, 24, 72, 168]
    assert all(utc(row.observed_at) == observed for row in snapshots)
    assert all(datetime.fromisoformat(row.data["observed_at"]) == observed for row in snapshots)
    assert all(row.data["shares"] == 0 for row in snapshots)
    provider.metrics.assert_awaited_once_with("789")
    seven_day = next(row.data for row in snapshots if row.target_hours == 168)
    age = (datetime.fromisoformat(seven_day["observed_at"])
           - datetime.fromisoformat(seven_day["published_at"])).total_seconds() / 3600
    assert age == 200 and abs(age - 168) > 12


@pytest.mark.asyncio
async def test_unavailable_metrics_stay_missing(setup, tmp_path, monkeypatch):
    _, store, factory, provider, _ = setup
    observed = datetime(2026, 12, 9, 22, 0, tzinfo=UTC)
    monkeypatch.setattr("video_factory.service.now", lambda: observed)
    run = ready_run(store, tmp_path)
    provider.metrics.return_value = {
        "reach": None, "shares": 0, "views": None, "average_watch_seconds": None,
        "missing_reasons": {"reach": "provider_delay", "views": "provider_delay"},
        "metric_definition_version": "instagram-test-v1", "provider_as_of": None,
    }
    with store.transaction() as session:
        session.add(Published(key=f"{run.id}:instagram", run_id=run.id, platform="instagram",
                              account_id="123", status="published", external_id="789",
                              published_at=observed - timedelta(hours=2)))
    await factory.collect_metrics()
    with Session(store.engine) as session:
        snapshot = session.scalar(select(Snapshot)).data
    assert snapshot["reach"] is None and snapshot["shares"] == 0
    assert snapshot["missing_reasons"]["reach"] == "provider_delay"


@pytest.mark.asyncio
async def test_account_metric_failure_does_not_discard_video_observation(setup, tmp_path, monkeypatch):
    _, store, factory, provider, _ = setup
    observed = datetime(2026, 12, 9, 22, 0, tzinfo=UTC)
    monkeypatch.setattr("video_factory.service.now", lambda: observed)
    run = ready_run(store, tmp_path)
    provider.followers.side_effect = RuntimeError("Account insight is temporarily unavailable")
    with store.transaction() as session:
        session.add(Published(key=f"{run.id}:instagram", run_id=run.id, platform="instagram",
                              account_id="123", status="published", external_id="789",
                              published_at=observed - timedelta(hours=2)))
    await factory.collect_metrics()
    with Session(store.engine) as session:
        row = session.scalar(select(Snapshot))
    assert row is not None, "A missing follower count must not erase valid video insights"
    assert row.data["reach"] == 200 and row.data["shares"] == 0
    assert row.data["followers"] is None
    assert row.data["missing_reasons"].get("followers")

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

from sqlalchemy import select
from sqlalchemy.orm import Session

from video_factory.config import Settings
from video_factory.db import Published, Store
from video_factory.service import Factory


def setup_factory(tmp_path, monkeypatch, moment):
    settings = Settings(_env_file=None, mode="demo", data_dir=tmp_path, database_url=f"sqlite:///{tmp_path}/test.db",
                        automation_enabled=True, publishing_enabled=True)
    store = Store(settings)
    factory = Factory(settings, store)
    monkeypatch.setattr("video_factory.service.now", lambda: moment)
    factory.collect_metrics = AsyncMock()
    factory.analyze_references = AsyncMock()
    factory.process = AsyncMock()
    factory.publish = AsyncMock()
    return factory


async def test_daily_schedule_does_not_burst_after_resume(tmp_path, monkeypatch):
    # Monday at 20:00 ART.
    factory = setup_factory(tmp_path, monkeypatch, datetime(2026, 12, 7, 23, tzinfo=UTC))
    for _ in range(3):
        await factory.tick()
    assert len(factory.store.runs()) == 1
    assert factory.analyze_references.await_count == 1


async def test_pause_keeps_metrics_but_stops_production(tmp_path, monkeypatch):
    factory = setup_factory(tmp_path, monkeypatch, datetime(2026, 12, 7, 23, tzinfo=UTC))
    factory.store.pause(True)
    await factory.tick()
    factory.collect_metrics.assert_awaited_once()
    assert not factory.store.runs()
    factory.analyze_references.assert_not_awaited()


async def test_unknown_publication_consumes_daily_slot(tmp_path, monkeypatch):
    moment = datetime(2026, 12, 7, 23, tzinfo=UTC)
    factory = setup_factory(tmp_path, monkeypatch, moment)
    factory.settings.automation_enabled = False
    failed = factory.store.create_run()
    next_run = factory.store.create_run()
    factory.store.update_run(failed.id, status="blocked")
    factory.store.update_run(next_run.id, status="ready")
    with factory.store.transaction() as session:
        session.add(Published(key=f"{failed.id}:instagram", run_id=failed.id, platform="instagram",
            account_id="", status="unknown", data={"attempted_at": moment.isoformat()}))
    await factory.tick()
    factory.publish.assert_not_awaited()


async def test_old_unknown_does_not_block_next_day(tmp_path, monkeypatch):
    moment = datetime(2026, 12, 8, 23, tzinfo=UTC)
    factory = setup_factory(tmp_path, monkeypatch, moment)
    factory.settings.automation_enabled = False
    failed = factory.store.create_run()
    next_run = factory.store.create_run()
    factory.store.update_run(failed.id, status="blocked")
    factory.store.update_run(next_run.id, status="ready")
    with factory.store.transaction() as session:
        session.add(Published(key=f"{failed.id}:instagram", run_id=failed.id, platform="instagram",
            account_id="", status="unknown", data={"attempted_at": (moment-timedelta(days=1)).isoformat()}))
    await factory.tick()
    factory.publish.assert_awaited_once_with(next_run.id)
    with Session(factory.store.engine) as session:
        assert session.scalar(select(Published)).status == "unknown"

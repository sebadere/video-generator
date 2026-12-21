import asyncio
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from video_factory.batch import (
    EditorialItem,
    QuotaAwareStore,
    batch_lock,
    batch_report,
    clear_provider_hold,
    detect_provider_hold,
    execute_batch,
    prepare_batch,
)
from video_factory.config import Settings
from video_factory.contracts import PolicyReport, QualityReport
from video_factory.db import BudgetExceeded, Operation, Published, Store, now
from video_factory.editorial import CABA_GUIDANCE, prepare_review
from video_factory.providers.base import ProviderError
from video_factory.service import Factory
from video_factory.style import default_style


@pytest.fixture
def setup(tmp_path):
    settings = Settings(_env_file=None, mode="demo", database_url=f"sqlite:///{tmp_path}/factory.db",
        data_dir=tmp_path / "data", monthly_budget=150, candidate_budget=4, storage_provision=0)
    store = Store(settings)
    items = [EditorialItem(index=i, title=f"Pieza {i}", category="programación", premise=f"Premisa {i}",
        dialogue=[{"speaker": "Nora", "text": "Una frase original."}], visual_hook="Acción absurda",
        punchline=f"Remate {i}", setting="Cocina", family="absurd_daily") for i in range(20)]
    yield store, items
    store.engine.dispose()


def prepare(store, items, **kwargs):
    return prepare_batch(store, "caba-test", items, default_style(), Path("manifest.json"), **kwargs)


def test_batch_is_atomic_idempotent_and_does_not_consume_experiment_ordinals(setup):
    store, items = setup
    assert store.create_run().ordinal == 0
    ids = prepare(store, items)
    store.update_run(ids[0], status="rejected")
    assert prepare(store, items) == ids
    assert len(store.runs()) == 21
    assert store.get_run(ids[0]).status == "rejected"
    assert all(store.get_run(identifier).ordinal < 0 for identifier in ids)
    assert all(store.get_run(identifier).tone == "irreverent" for identifier in ids)
    assert all(store.get_run(identifier).data["exclude_from_learning"] for identifier in ids)
    assert store.create_run().ordinal == 1
    changed = deepcopy(items)
    changed[0].punchline = "Otro remate"
    with pytest.raises(ValueError, match="otro manifiesto"):
        prepare(store, changed)
    assert len(store.runs()) == 22


def test_batch_and_piece_caps_survive_reopening_with_larger_runtime_limits(setup):
    store, items = setup
    ids = prepare(store, items, max_cost=Decimal("5"))
    store.reserve("one", ids[0], "video", Decimal("3"))
    settings = store.settings.model_copy(update={"candidate_budget": Decimal("99")})
    reopened = Store(settings)
    try:
        with pytest.raises(BudgetExceeded, match="pieza"):
            reopened.reserve("piece-limit", ids[0], "video", Decimal("1.1"))
        with pytest.raises(BudgetExceeded, match="lote"):
            reopened.reserve("batch-limit", ids[1], "video", Decimal("2.1"))
        reopened.reserve("rest", ids[1], "video", Decimal("2"))
        assert reopened.budget()["reserved"] == 5
    finally:
        reopened.engine.dispose()


def test_local_batch_lock_prevents_two_runners(setup):
    store, _ = setup
    with batch_lock(store, "caba-test"):
        with pytest.raises(ValueError, match="ejecutor activo"):
            with batch_lock(store, "caba-test"):
                pytest.fail("Duplicate runner entered the batch")


async def test_restart_skips_finished_and_uncertain_text_and_bounds_concurrency(setup):
    store, items = setup
    ids = prepare(store, items)
    store.update_run(ids[0], status="ready")
    store.update_run(ids[1], status="rejected")
    store.update_run(ids[2], status="blocked")
    store.reserve("uncertain-text", ids[2], "director", Decimal(".2"))
    store.operation_unknown("uncertain-text")
    store.update_run(ids[3], status="blocked")
    store.reserve("video-with-id", ids[3], "video", Decimal(".3"))
    store.operation_submitted("video-with-id", "provider-123")
    store.operation_unknown("video-with-id")
    active = maximum = 0
    processed = []

    class FakePipeline:
        async def run(self, run_id):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            processed.append(run_id)
            await asyncio.sleep(.01)
            store.update_run(run_id, status="ready")
            active -= 1

    await execute_batch(store, "caba-test", ids, concurrency=2, limit=3,
                        resume_blocked=True, pipeline_factory=FakePipeline)
    assert processed == ids[3:6]
    assert maximum == 2
    assert store.get_run(ids[2]).status == "blocked"
    assert store.get_run(ids[6]).status == "batch_pending"
    report = batch_report(store, "caba-test", ids)
    assert report["total"] == 20
    assert report["approved_exports"] == 0  # Status alone is not quality approval.
    assert report["reserved_usd"] == "0.500000"


async def test_calendar_worker_does_not_take_over_batch_or_publish_it(setup):
    store, items = setup
    ids = prepare(store, items)
    # Even a legacy/interrupted queued state remains owned by the explicit runner.
    store.update_run(ids[0], status="queued")
    store.update_run(ids[1], status="running", lease_until=now())
    factory = Factory(store.settings, store)
    factory.process = AsyncMock()
    await factory.tick()
    factory.process.assert_not_awaited()
    store.update_run(ids[0], status="ready")
    await factory.publish(ids[0])
    with store.transaction() as session:
        assert list(session.scalars(select(Published))) == []


async def test_ready_feedback_requires_explicit_batch_execution_and_respects_pause(setup):
    store, items = setup
    ids = prepare(store, items)
    store.update_run(ids[0], status="ready", data={"revision": 1})
    store.update_run(ids[1], status="ready")
    store.add_feedback(ids[0], "El remate necesita una consecuencia más clara.",
                       store.feedback_version(ids[0]))
    assert store.get_run(ids[0]).status == "ready"
    processed = []

    class FeedbackPipeline:
        async def run(self, run_id):
            processed.append(run_id)

    store.pause(True)
    await execute_batch(store, "caba-test", ids, limit=1, pipeline_factory=FeedbackPipeline)
    assert processed == []
    store.pause(False)
    await execute_batch(store, "caba-test", ids, limit=1, pipeline_factory=FeedbackPipeline)
    assert processed == [ids[0]]
    assert store.get_run(ids[0]).data["revision"] == 1
    assert store.get_run(ids[1]).status == "ready"


def test_editorial_assignment_cannot_enter_learning_even_if_ordinal_is_corrupted(setup):
    store, items = setup
    ids = prepare(store, items)
    store.update_run(ids[0], status="published", ordinal=0)
    with store.transaction() as session:
        session.add(Published(key="editorial-test", run_id=ids[0], platform="instagram", account_id="test",
                              status="published", published_at=now()))
    result = Factory(store.settings, store).refresh_learning()
    assert result["baseline"]["groups"] == []


async def test_quota_stops_pending_jobs_and_survives_restart_without_losing_reservations(setup):
    store, items = setup
    ids = prepare(store, items)
    started = []

    class QuotaPipeline:
        async def run(self, run_id):
            started.append(run_id)
            store.reserve("first-quota", run_id, "video", Decimal(".5"), "omni")
            store.operation_submitted("first-quota", "existing-provider-operation")
            store.operation_unknown("first-quota", ProviderError("private URL must not leak", http_status=429))
            store.update_run(run_id, status="blocked")

    result = await execute_batch(store, "caba-test", ids, concurrency=2, pipeline_factory=QuotaPipeline)
    assert started == [ids[0]]
    assert result["provider_hold"]["status"] == "active"
    assert result["provider_hold"]["http_status"] == 429
    assert result["pieces"][0]["provider_issue"] == "quota"
    assert result["reserved_usd"] == "0.500000"
    assert store.operation("first-quota").external_id == "existing-provider-operation"
    assert all(store.get_run(run_id).status == "batch_pending" for run_id in ids[1:])
    # --resume-blocked cannot turn an exhausted quota into automatic retries.
    await execute_batch(store, "caba-test", ids, resume_blocked=True, pipeline_factory=QuotaPipeline)
    assert started == [ids[0]]
    page = (store.settings.data_dir / "exports/caba-test/index.html").read_text()
    assert "límite del proveedor" in page
    assert "private URL" not in page
    reopened = Store(store.settings)
    try:
        report = await execute_batch(reopened, "caba-test", ids, pipeline_factory=QuotaPipeline)
        assert report["provider_hold"]["status"] == "active"
        assert started == [ids[0]]
        assert reopened.budget()["reserved"] == Decimal(".5")
    finally:
        reopened.engine.dispose()


def test_guard_blocks_next_paid_step_of_inflight_peer_but_preserves_its_completed_work(setup):
    store, items = setup
    ids = prepare(store, items)
    guard = QuotaAwareStore(store, "caba-test", ids)
    guard.reserve("source-failed", ids[0], "video", Decimal(".5"), "omni")
    guard.reserve("peer-sent", ids[1], "video", Decimal(".5"), "omni")
    guard.operation_submitted("source-failed", "source-id")
    guard.operation_unknown("source-failed", ProviderError("quota", http_status=429))
    # Do not cancel or discard an already submitted peer response.
    guard.complete("peer-sent", {"artifact_path": "saved.mp4"}, Decimal(".3"))
    with pytest.raises(BudgetExceeded, match="proveedor"):
        guard.reserve("peer-next-paid-step", ids[1], "critic", Decimal(".2"), "hydrogen")
    assert store.operation("peer-next-paid-step") is None
    assert store.operation("peer-sent").status == "completed"
    assert store.operation("peer-sent").spent == Decimal(".3")
    assert store.get_run(ids[1]).data["provider_hold_wait"] is True
    assert not store.paused()  # This hold is scoped to the batch.


def test_terminal_resource_exhausted_needs_no_http429_and_clear_does_not_retry_failures(setup):
    store, items = setup
    ids = prepare(store, items)
    op = store.reserve("terminal-quota", ids[0], "video", Decimal(".5"), "omni")
    with store.transaction() as session:
        saved = session.get(Operation, op.id)
        saved.status = "failed"
        saved.result = {"error": {"category": "quota", "provider_code": "RESOURCE_EXHAUSTED",
                                  "terminal": True, "stage": "completion"}}
    store.update_run(ids[0], status="blocked")
    store.update_run(ids[1], status="blocked", data={"provider_hold_wait": True})
    hold = detect_provider_hold(store, "caba-test", ids)
    assert hold["provider_code"] == "RESOURCE_EXHAUSTED"
    assert "http_status" not in hold  # The polling GET itself can have succeeded.
    store.pause(True)
    clear_provider_hold(store, "caba-test", ids)
    assert store.paused()  # Explicit clear does not resume the factory or spend.
    assert store.get_run(ids[0]).status == "blocked"
    assert store.get_run(ids[1]).status == "batch_pending"
    assert store.operation("terminal-quota").reserved == Decimal(".5")
    assert store.operation("terminal-quota").status == "failed"
    assert detect_provider_hold(store, "caba-test", ids)["status"] == "cleared"
    # The immutable batch manifest still matches after its hold is cleared.
    assert prepare(store, items) == ids


def test_quota_before_operation_reservation_is_visible_and_new_failure_reopens_hold(setup):
    store, items = setup
    ids = prepare(store, items)
    store.update_run(ids[0], status="blocked", data={
        "last_error": {"category": "quota", "http_status": 429}, "last_error_at": "2026-12-09T00:00:00Z"})
    assert detect_provider_hold(store, "caba-test", ids)["status"] == "active"
    assert detect_provider_hold(store, "caba-test", ids)["trigger_operation_id"] is None
    clear_provider_hold(store, "caba-test", ids)
    assert detect_provider_hold(store, "caba-test", ids)["status"] == "cleared"
    store.update_run(ids[0], data={"last_error_at": "2026-12-10T00:00:00Z"})
    assert detect_provider_hold(store, "caba-test", ids)["status"] == "active"


def terminal_guidance_case(store, items, *, kind="video", category="quota", terminal=True, amount=".5"):
    profile = default_style().model_copy(update={"style_id": "retro-caba-30"})
    ids = prepare_batch(store, "caba-test", items, profile, Path("manifest.json"))
    for run_id in ids[1:]:
        store.update_run(run_id, status="ready")
    store.update_run(ids[0], status="blocked", data={"storyboard": {"brief": {"title": "Anterior"}},
        "storyboard_revision": 0, "revision": 0, "scene_versions": {"0": 0}})
    op = store.reserve(f"{ids[0]}:scene:0:0", ids[0], kind, Decimal(amount), "omni")
    with store.transaction() as session:
        saved = session.get(Operation, op.id)
        saved.status = "failed"
        saved.external_id = "terminal-provider-id"
        saved.result = {"error": {"category": category, "terminal": terminal, "stage": "completion"}}
    detect_provider_hold(store, "caba-test", ids)
    clear_provider_hold(store, "caba-test", ids)
    return ids, op


async def test_terminal_quota_with_new_guidance_requires_explicit_resume_and_keeps_failed_operation(setup):
    store, items = setup
    ids, op = terminal_guidance_case(store, items)
    processed = []

    class NewGuidancePipeline:
        async def run(self, run_id):
            processed.append(run_id)

    await execute_batch(store, "caba-test", ids, pipeline_factory=NewGuidancePipeline)
    assert processed == []
    await execute_batch(store, "caba-test", ids, resume_blocked=True, pipeline_factory=NewGuidancePipeline)
    assert processed == [ids[0]]
    saved = store.operation(op.key)
    assert saved.id == op.id
    assert saved.status == "failed"
    assert saved.reserved == Decimal(".5")
    assert saved.external_id == "terminal-provider-id"


@pytest.mark.parametrize("state", ["submitted", "unknown", "reserved"])
async def test_new_guidance_never_starts_while_any_operation_is_uncertain(setup, state):
    store, items = setup
    ids, _ = terminal_guidance_case(store, items)
    store.reserve("other-inflight", ids[0], "video", Decimal(".3"))
    if state != "reserved":
        store.operation_submitted("other-inflight", "recoverable-but-not-reconciled")
    if state == "unknown":
        store.operation_unknown("other-inflight")
    process = AsyncMock()

    class NeverCalled:
        run = process

    await execute_batch(store, "caba-test", ids, resume_blocked=True, pipeline_factory=NeverCalled)
    process.assert_not_awaited()
    assert store.operation("other-inflight").status == state


@pytest.mark.parametrize("change", ["same_guidance", "not_quota", "not_terminal", "not_video"])
async def test_failed_operations_need_new_guidance_and_proven_terminal_video_quota(setup, change):
    store, items = setup
    ids, _ = terminal_guidance_case(store, items, category="invalid_request" if change == "not_quota" else "quota",
        kind="image" if change == "not_video" else "video", terminal=change != "not_terminal")
    if change == "same_guidance":
        store.update_run(ids[0], data={"storyboard_editorial_version": CABA_GUIDANCE["version"]})
    process = AsyncMock()

    class NeverCalled:
        run = process

    await execute_batch(store, "caba-test", ids, resume_blocked=True, pipeline_factory=NeverCalled)
    process.assert_not_awaited()


@pytest.mark.parametrize("exhausted", ["creative", "scene", "budget"])
async def test_resumed_new_guidance_still_hits_cumulative_preflight_before_inference(setup, exhausted):
    store, items = setup
    ids, op = terminal_guidance_case(store, items, amount="2.9" if exhausted == "budget" else ".5")
    if exhausted == "creative":
        store.update_run(ids[0], data={"revision": 2, "storyboard_revision": 2})
    if exhausted == "scene":
        store.update_run(ids[0], data={"scene_versions": {"0": 2}})
    inference = AsyncMock()

    class PreflightPipeline:
        async def run(self, run_id):
            assert store.claim(run_id)
            prepare_review(store, store.get_run(run_id), prior_status="blocked")
            await inference()

    await execute_batch(store, "caba-test", ids, resume_blocked=True, pipeline_factory=PreflightPipeline)
    inference.assert_not_awaited()
    assert store.get_run(ids[0]).data["feedback_revision"]["state"] == "blocked"
    assert store.operation(op.key).reserved == Decimal("2.9" if exhausted == "budget" else ".5")


def test_previous_approved_export_survives_review_and_only_new_approval_replaces_it(setup):
    store, items = setup
    ids = prepare(store, items)
    directory = store.settings.data_dir / "runs" / ids[0]
    directory.mkdir(parents=True)
    previous = directory / "master-0.mp4"
    previous.write_bytes(b"approved-original")
    quality = QualityReport(hook_clarity=4, punchline_clarity=4, visual_coherence=4,
        audiovisual_execution=4, technical_passed=True,
        policy=PolicyReport(allowed=True, unambiguous=True, original=True)).model_dump(mode="json")
    snapshot = {"video_path": str(previous), "quality": quality, "technical": {"passed": True},
                "storyboard_revision": 0, "quality_attempt": 0}
    store.update_run(ids[0], status="ready", data=snapshot)
    report = batch_report(store, "caba-test", ids)
    exported = Path(report["pieces"][0]["export_path"])
    assert exported.read_bytes() == b"approved-original"
    assert report["approved_exports"] == 1
    candidate = directory / "master-1.mp4"
    candidate.write_bytes(b"not-approved-yet")
    for status in ("running", "blocked", "rejected"):
        store.update_run(ids[0], status=status, data={"approved_version": snapshot,
            "video_path": str(candidate), "quality": None, "technical": None,
            "storyboard_revision": 1, "quality_attempt": 1})
        report = batch_report(store, "caba-test", ids)
        assert report["approved_exports"] == 1
        assert report["pieces"][0]["showing_previous_approved"] is True
        assert report["pieces"][0]["export_version"]["storyboard_revision"] == 0
        assert exported.read_bytes() == b"approved-original"
    store.update_run(ids[0], status="ready", data={"quality": quality, "technical": {"passed": True}})
    report = batch_report(store, "caba-test", ids)
    assert report["pieces"][0]["showing_previous_approved"] is False
    assert report["pieces"][0]["export_version"]["storyboard_revision"] == 1
    assert exported.read_bytes() == b"not-approved-yet"

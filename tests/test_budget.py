from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

import pytest

from video_factory.config import Settings
from video_factory.db import BudgetExceeded, Operation, Store, now


@pytest.fixture
def store(tmp_path):
    settings = Settings(
        _env_file=None,
        mode="demo",
        database_url=f"sqlite:///{tmp_path / 'factory.db'}",
        data_dir=tmp_path / "data",
        monthly_budget=Decimal("10"),
        candidate_budget=Decimal("2"),
        storage_provision=Decimal("0"),
    )
    value = Store(settings)
    yield value
    value.engine.dispose()


def test_concurrent_monthly_reservations_cannot_overspend(store):
    barrier = Barrier(8)

    def reserve(index):
        barrier.wait()
        try:
            return store.reserve(f"research-{index}", None, "research", Decimal("3")).id
        except BudgetExceeded:
            return None

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(reserve, range(8)))
    assert sum(result is not None for result in results) == 3
    assert store.budget()["reserved"] == Decimal("9")
    assert store.budget()["available"] == Decimal("1")


def test_concurrent_candidate_reservations_cannot_overspend(store):
    run = store.create_run()
    barrier = Barrier(8)

    def reserve(index):
        barrier.wait()
        try:
            return store.reserve(f"scene-{index}", run.id, "video", Decimal("0.6")).id
        except BudgetExceeded:
            return None

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(reserve, range(8)))
    assert sum(result is not None for result in results) == 3
    assert store.budget()["reserved"] == Decimal("1.8")


def test_concurrent_duplicate_key_is_one_reservation(store):
    run = store.create_run()
    barrier = Barrier(8)

    def reserve(_):
        barrier.wait()
        return store.reserve("same-operation", run.id, "video", Decimal("1"), "model").id

    with ThreadPoolExecutor(max_workers=8) as executor:
        ids = list(executor.map(reserve, range(8)))
    assert len(set(ids)) == 1
    assert store.budget()["reserved"] == Decimal("1")


def test_reservations_and_unknown_operations_survive_reopening(store):
    run = store.create_run()
    operation = store.reserve("uncertain", run.id, "video", Decimal("1.5"))
    store.operation_submitted("uncertain", "provider-operation-1")
    store.operation_unknown("uncertain")
    reopened = Store(store.settings)
    try:
        recovered = reopened.operation("uncertain")
        assert recovered.id == operation.id
        assert recovered.external_id == "provider-operation-1"
        assert recovered.status == "unknown"
        assert reopened.budget()["reserved"] == Decimal("1.5")
        with pytest.raises(BudgetExceeded):
            reopened.reserve("extra", run.id, "video", Decimal("0.6"))
        assert reopened.reserve("uncertain", run.id, "video", Decimal("1.5")).id == operation.id
    finally:
        reopened.engine.dispose()


def test_unknown_reservations_from_prior_month_still_reduce_available_budget(store):
    operation = store.reserve("old-unknown", None, "video", Decimal("3"))
    with store.transaction() as session:
        saved = session.get(Operation, operation.id)
        saved.created_at = now().replace(day=1) - timedelta(days=2)
        saved.status = "unknown"
    assert store.budget()["available"] == Decimal("7")


def test_completion_reconciles_cost_and_repeated_completion_is_idempotent(store):
    run = store.create_run()
    store.reserve("complete", run.id, "video", Decimal("1.5"))
    store.complete("complete", {"artifact_path": "asset.mp4"}, Decimal("0.9"))
    store.complete("complete", {"artifact_path": "another.mp4"}, Decimal("0.9"))
    assert store.cost(run.id) == Decimal("0.9")
    assert store.budget()["spent"] == Decimal("0.9")
    assert store.budget()["reserved"] == 0
    assert store.operation("complete").result["artifact_path"] == "asset.mp4"
    assert store.reserve("complete", run.id, "video", Decimal("1.5")).status == "completed"


def test_missing_actual_cost_consumes_upper_bound_instead_of_becoming_free(store):
    run = store.create_run()
    store.reserve("upper-bound", run.id, "video", Decimal("1.1"))
    store.complete("upper-bound", {"artifact_path": "asset.mp4"})
    assert store.cost(run.id) == Decimal("1.1")
    assert store.operation("upper-bound").cost_basis == "upper_bound"
    with pytest.raises(BudgetExceeded):
        store.reserve("too-much", run.id, "video", Decimal("1"))


def test_actual_cost_above_reservation_pauses_and_records_full_cost(store):
    store.reserve("underestimated", None, "video", Decimal("0.1"))
    store.complete("underestimated", {}, Decimal("0.3"))
    assert store.paused()
    assert store.budget()["spent"] == Decimal("0.3")
    with pytest.raises(BudgetExceeded):
        store.reserve("new-operation", None, "video", Decimal("0.1"))
    reopened = Store(store.settings)
    try:
        assert reopened.paused()
    finally:
        reopened.engine.dispose()


@pytest.mark.parametrize(
    "changed",
    [
        {"run_id": "another-run"},
        {"kind": "image"},
        {"amount": Decimal("0.9")},
        {"model": "different-model"},
    ],
)
def test_idempotency_key_cannot_be_reused_for_a_different_request(store, changed):
    run = store.create_run()
    parameters = {
        "key": "fixed-key",
        "run_id": run.id,
        "kind": "video",
        "amount": Decimal("1"),
        "model": "model",
    }
    store.reserve(**parameters)
    with pytest.raises(ValueError, match="Idempotency"):
        store.reserve(**{**parameters, **changed})
    assert store.budget()["reserved"] == Decimal("1")


def test_failed_transaction_does_not_leave_a_reservation(store):
    with pytest.raises(ValueError):
        store.reserve("negative", None, "video", Decimal("-1"))
    assert store.operation("negative") is None
    assert store.budget()["available"] == Decimal("10")


def test_pause_blocks_new_reservations_and_claims(store):
    run = store.create_run()
    store.pause(True)
    assert store.claim(run.id) is False
    with pytest.raises(BudgetExceeded):
        store.reserve("paused", None, "video", Decimal("0.1"))
    store.pause(False)
    assert store.claim(run.id) is True


def test_concurrent_claims_allow_only_one_worker(store):
    run = store.create_run()
    barrier = Barrier(8)

    def claim(_):
        barrier.wait()
        return store.claim(run.id)

    with ThreadPoolExecutor(max_workers=8) as executor:
        assert sum(executor.map(claim, range(8))) == 1


def test_expired_lease_is_recoverable_but_terminal_runs_are_not(store):
    run = store.create_run()
    store.update_run(run.id, status="running", lease_until=now() - timedelta(minutes=1))
    assert store.claim(run.id) is True
    for status in ("published", "rejected"):
        store.update_run(run.id, status=status, lease_until=None)
        assert store.claim(run.id) is False


def test_rejected_original_reuses_its_slot_without_colliding_with_active_ordinals(store):
    first, second, third = [store.create_run() for _ in range(3)]
    store.update_run(second.id, status="rejected")
    replacement = store.create_run()
    assert replacement.ordinal == second.ordinal == 1
    assert replacement.data["assignment"] == second.data["assignment"]
    assert replacement.ordinal not in (first.ordinal, third.ordinal)
    assert store.create_run().ordinal == 3

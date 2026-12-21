from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from video_factory.analytics import assignment_for
from video_factory.config import Settings
from video_factory.db import Control, Published, Snapshot, Store
from video_factory.service import Factory

START = datetime(2026, 9, 1, 18, tzinfo=UTC)


@pytest.fixture
def factory(tmp_path):
    # Test only: initialize the SQLite ledger in demo mode, then exercise live
    # decision branches through an injected Store. No provider is constructed.
    settings = Settings(
        _env_file=None,
        mode="demo",
        data_dir=tmp_path / "data",
        database_url=f"sqlite:///{tmp_path / 'factory.db'}",
        instagram_account_id="account-1",
    )
    store = Store(settings)
    settings = settings.model_copy(update={"mode": "live"})
    store.settings = settings
    yield Factory(settings, store)
    store.engine.dispose()


def test_director_uses_ranked_brand_references_without_leaking_to_other_presets(factory):
    store = factory.store
    general = {"reference_id": "general"}
    store.add_reference(url="https://example.com/ordinary", analysis=general)
    store.add_reference(url="https://example.com/curated", analysis={"reference_id": "curated"},
                        metadata_={"analysis_mode": "live", "director_selection_only": True})
    ranked = [{"reference_id": "second-observed"}, {"reference_id": "first-observed"}]
    with store.transaction() as session:
        state = session.get(Control, 1)
        state.schedule = {**state.schedule, "director_reference_selections": {
            "live:retro-caba-30": {"references": ranked},
            "demo:other": {"references": [{"reference_id": "demo-only"}]},
        }}
    assert store.director_references("retro-caba-30") == ranked
    assert store.director_references("other") == [general]


def seed_published(factory, count=60, account="account-1"):
    store = factory.store
    for index in range(count):
        run = store.create_run()
        published = START + timedelta(days=index)
        store.update_run(run.id, status="published")
        publication = Published(
            key=f"publication-{index}",
            run_id=run.id,
            platform="instagram",
            account_id=account,
            status="published",
            published_at=published,
        )
        with store.transaction() as session:
            session.add(publication)
            session.flush()
            observed = published + timedelta(days=7)
            snapshot = {
                "original_id": run.id,
                "publication_id": publication.id,
                "platform": "instagram",
                "account_id": account,
                "published_at": published.isoformat(),
                "observed_at": observed.isoformat(),
                "target_hours": 168,
                "reach": 1000,
                "shares": 15 if run.hook_variant == "B" else 10,
                "average_watch_seconds": 18,
                "duration_seconds": 15,
                "metric_definition_version": "v1",
                "simulated": factory.settings.mode == "demo",
            }
            session.add(
                Snapshot(
                    key=f"{publication.id}:168",
                    publication_id=publication.id,
                    target_hours=168,
                    observed_at=observed,
                    data=snapshot,
                )
            )


def seed_learning(factory, *, key_account=None):
    account = key_account or factory.settings.instagram_account_id
    key = f"learning:{factory.settings.mode}:{account}"
    with factory.store.transaction() as session:
        control = session.get(Control, 1)
        control.schedule = {
            **control.schedule,
            key: {
                "promoted_hook": "B",
                "recommendations": [{"kind": "adopt_hook", "evidence": "measured"}],
                "pattern_hypotheses": [{"hypothesis": "Una transformación visual observada"}],
            },
        }


def test_reference_patterns_and_recommendations_flow_into_new_run_context(factory):
    reference = factory.store.add_reference(
        url="https://example.invalid/original",
        creator="creator-1",
        coverage="video",
        metadata_={"analysis_mode": "live"},
        analysis={
            "coverage": "video",
            "observations": [
                {
                    "attribute": "style",
                    "value": "3D",
                    "confidence": 0.9,
                    "evidence": "Personajes geométricos visibles",
                }
            ],
        },
    )
    learned = factory.refresh_learning()
    run = factory.store.create_run()
    assert run.data["learning"]["recommendations"] == learned["recommendations"]
    assert run.data["learning"]["pattern_hypotheses"] == learned["pattern_hypotheses"]
    assert run.data["learning"]["pattern_hypotheses"][0]["reference_ids"] == [reference.id]


def test_pre_experiment_runs_ignore_a_stored_promotion(factory):
    seed_learning(factory)
    for ordinal in range(60):
        run = factory.store.create_run()
        assert run.data["assignment"] == assignment_for(ordinal)


def test_after_experiment_adopts_only_hook_and_preserves_tone_family(factory):
    for _ in range(60):
        factory.store.create_run()
    seed_learning(factory)
    for ordinal in range(60, 68):
        run = factory.store.create_run()
        original = assignment_for(ordinal)
        assert run.hook_variant == "B"
        assert run.tone == original["tone"]
        assert run.family == original["family"]
        assert run.data["assignment"]["experiment_phase"] == "adopted_hook"


def test_demo_never_adopts_even_if_storage_contains_a_promotion(factory):
    factory.settings.mode = "demo"
    seed_learning(factory)
    for ordinal in range(68):
        run = factory.store.create_run()
        assert run.data["assignment"] == assignment_for(ordinal)


def test_different_account_promotion_key_does_not_leak(factory):
    for _ in range(60):
        factory.store.create_run()
    seed_learning(factory, key_account="other-account")
    run = factory.store.create_run()
    assert run.data["assignment"] == assignment_for(60)


def test_refresh_cannot_store_another_accounts_winner_under_current_account(factory):
    seed_published(factory, account="other-account")
    learned = factory.refresh_learning()
    assert learned["promoted_hook"] is None
    assert factory.store.create_run().data["assignment"] == assignment_for(60)


def test_frozen_baseline_values_do_not_change_when_provider_revises_metrics(factory):
    seed_published(factory)
    learned = factory.refresh_learning()
    frozen = deepcopy(learned["frozen_baselines"])
    assert frozen
    with factory.store.transaction() as session:
        for snapshot in session.scalars(select(Snapshot)):
            snapshot.data = {**snapshot.data, "reach": 10000, "shares": 150}
    refreshed = factory.refresh_learning()
    assert refreshed["frozen_baselines"] == frozen


def test_high_performance_labels_use_frozen_baseline_not_revised_calibration(factory):
    seed_published(factory)
    # Make one later piece clearly outperform the original frozen baseline.
    candidate = next(run for run in factory.store.runs() if run.ordinal == 40)
    with factory.store.transaction() as session:
        for snapshot in session.scalars(select(Snapshot)):
            if snapshot.data["original_id"] == candidate.id:
                snapshot.data = {**snapshot.data, "reach": 3000, "shares": 45}
    learned = factory.refresh_learning()
    assert candidate.id in {item["original_id"] for item in learned["high_performers"]}
    calibration_ids = {run.id for run in factory.store.runs() if run.ordinal < 20}
    with factory.store.transaction() as session:
        for snapshot in session.scalars(select(Snapshot)):
            if snapshot.data["original_id"] in calibration_ids:
                snapshot.data = {**snapshot.data, "reach": 10000, "shares": 100}
    refreshed = factory.refresh_learning()
    assert candidate.id in {item["original_id"] for item in refreshed["high_performers"]}

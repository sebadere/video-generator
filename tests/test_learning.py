from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from video_factory.analytics import assignment_for
from video_factory.learning import learning_context, pattern_report

AT = datetime(2026, 12, 9, 18, tzinfo=timezone.utc)
START = datetime(2026, 9, 1, 18, tzinfo=timezone.utc)


def observation(attribute="Estilo visual", value="3D Colorido", confidence=0.9, **extra):
    return {
        "attribute": attribute,
        "value": value,
        "confidence": confidence,
        "evidence": "Se observan personajes geométricos de colores vivos.",
        "start_seconds": 0,
        "end_seconds": 2,
        **extra,
    }


def reference(index, days=1, observations=None, coverage="video"):
    return {
        "id": f"ref-{index}",
        "creator": f"creator-{index % 3}",
        "created_at": (AT - timedelta(days=days)).isoformat(),
        "coverage": coverage,
        "analysis": {
            "coverage": coverage,
            "summary": "Referencia",
            "observations": [observation()] if observations is None else observations,
        },
    }


def corpus(count=60, *, platform="instagram", account="account-1", simulated=False):
    runs, publications, snapshots = [], [], []
    for index in range(count):
        assignment = assignment_for(index)
        original, publication = f"original-{index}", f"{platform}-publication-{index}"
        published = START + timedelta(days=index)
        shares = 15 if assignment["hook_variant"] == "B" else 10
        runs.append(
            {
                "id": original,
                "ordinal": index,
                "mode": "demo" if simulated else "live",
                "status": "published",
                **assignment,
            }
        )
        publications.append(
            {
                "id": publication,
                "run_id": original,
                "platform": platform,
                "account_id": account,
                "published_at": published.isoformat(),
                "status": "published",
                "simulated": simulated,
            }
        )
        snapshots.append(
            {
                "original_id": original,
                "publication_id": publication,
                "platform": platform,
                "account_id": account,
                "published_at": published.isoformat(),
                "observed_at": (published + timedelta(hours=168)).isoformat(),
                "target_hours": 168,
                "reach": 1000,
                "shares": shares,
                "average_watch_seconds": 18,
                "duration_seconds": 15,
                "simulated": simulated,
                "metric_definition_version": "v1",
            }
        )
    return runs, publications, snapshots


def test_patterns_count_each_reference_once_and_normalize_descriptors():
    first = reference(
        0, observations=[observation(), observation(value="3d COLORÍDO", confidence=0.95)]
    )
    second = reference(1, observations=[observation(attribute="visual_style", value="3D colorido")])
    result = pattern_report([first, first, second], AT)
    assert result["coverage"]["total"] == 2
    assert len(result["features"]) == 1
    feature = result["features"][0]
    assert feature["attribute"] == "visual_style"
    assert feature["value"] == "3d colorido"
    assert feature["count"] == 2
    assert feature["mean_confidence"] == pytest.approx(0.925)
    assert len(feature["evidence"]) == 2
    assert result["format_groups"][0]["count"] == 2


def test_temporal_comparison_uses_proportions_not_raw_sample_counts():
    previous = [
        reference(i, days=8, observations=[observation(value="3D" if i < 2 else "2D")])
        for i in range(5)
    ]
    recent = [
        reference(i + 5, days=1, observations=[observation(value="3D" if i < 4 else "2D")])
        for i in range(10)
    ]
    result = pattern_report(previous + recent, AT)
    feature = next(f for f in result["features"] if f["value"] == "3d")
    assert feature["recent_count"] == 4
    assert feature["previous_count"] == 2
    assert feature["recent_fraction"] == feature["previous_fraction"] == 0.4
    assert feature["change_pp"] == 0
    assert feature["trend_status"] == "stable_in_sample"
    assert result["windows"]["basis"] == "reference_ingestion_time"


def test_temporal_comparison_requires_five_observed_references_per_window():
    previous = [reference(i, days=8) for i in range(4)]
    recent = [reference(i + 5) for i in range(5)]
    # An unanalyzed reference cannot make the observed descriptor sample larger.
    missing = reference(20, days=9)
    missing["analysis"] = None
    result = pattern_report(previous + recent + [missing], AT)
    feature = result["features"][0]
    assert feature["previous_observed_references"] == 4
    assert feature["change_pp"] is None
    assert feature["trend_status"] == "insufficient_sample"


def test_coverage_low_confidence_and_missing_evidence_prevent_invented_patterns():
    animation = observation("animation", "Transformación continua")
    image = reference(0, observations=[animation, observation()], coverage="image")
    metadata = reference(
        1,
        observations=[animation, observation(), observation("topic", "Humor")],
        coverage="metadata",
    )
    weak = reference(
        2, observations=[observation(confidence=0.6), observation(value="otra", evidence=None)]
    )
    untimed = reference(
        3, observations=[observation("hook", "Acción imposible", start_seconds=None)]
    )
    result = pattern_report([image, metadata, weak, untimed], AT)
    assert {(f["attribute"], f["value"]) for f in result["features"]} == {
        ("visual_style", "3d colorido"),
        ("topic", "humor"),
    }
    assert result["coverage"]["ignored_observations"]["unsupported_by_coverage"] == 3
    assert result["coverage"]["ignored_observations"]["missing_timestamp"] == 1


def test_format_hypotheses_are_observational_and_have_source_ids():
    result = pattern_report([reference(i) for i in range(5)], AT)
    assert result["format_groups"][0]["evidence_strength"] == "repeated_observation"
    hypothesis = result["hypotheses"][0]
    assert hypothesis["causal"] is False
    assert hypothesis["observed_count"] == 5
    assert len(hypothesis["reference_ids"]) == 5


def test_future_references_do_not_leak_into_report_and_undated_are_not_trends():
    future, undated = reference(0, days=-1), reference(1)
    undated["created_at"] = None
    result = pattern_report([future, undated], AT)
    assert result["coverage"]["future_references_ignored"] == 1
    assert result["coverage"]["total"] == 1
    assert result["windows"]["undated_references"] == 1
    assert result["features"][0]["trend_status"] == "insufficient_sample"
    with pytest.raises(ValueError, match="timezone"):
        pattern_report([], datetime(2026, 12, 9))


def test_empty_inputs_produce_bootstrap_recommendation_without_a_winner():
    result = learning_context([], [], [])
    assert result["promoted_hook"] is None
    assert result["baseline"]["groups"] == []
    assert result["recommendations"][0]["kind"] == "start_calibration"


def test_complete_baseline_and_fixed_experiment_produce_evidence_backed_feedback():
    runs, publications, snapshots = corpus()
    result = learning_context(runs, publications, snapshots)
    baseline = result["baseline"]["groups"][0]
    assert baseline["ready_to_freeze"] is True
    assert baseline["original_ids"] == [f"original-{i}" for i in range(20)]
    assert baseline["mature_count"] == 20
    assert baseline["median_reach"] == 1000
    assert result["promoted_hook"] == "B"
    recommendation = next(r for r in result["recommendations"] if r["kind"] == "adopt_hook")
    assert recommendation["applicable_after_ordinal"] == 60
    assert recommendation["evidence"]["relative_lift"] == 0.5
    assert recommendation["evidence"]["assigned"] == {"A": 20, "B": 20}


def test_missing_calibration_cannot_be_replaced_with_a_later_good_post():
    runs, publications, snapshots = corpus(61)
    snapshots = [snapshot for snapshot in snapshots if snapshot["original_id"] != "original-3"]
    result = learning_context(runs, publications, snapshots)
    baseline = result["baseline"]["groups"][0]
    assert baseline["ready_to_freeze"] is False
    assert baseline["missing_ordinals"] == [3]
    assert baseline["mature_count"] == 19
    assert "original-60" not in baseline["original_ids"]


def test_later_promoted_content_cannot_reinforce_its_own_adoption():
    runs, publications, snapshots = corpus(75)
    original = learning_context(runs, publications, snapshots)
    for snap in snapshots:
        if int(snap["original_id"].split("-")[1]) >= 60:
            snap.update(shares=9_000_000, reach=10_000_000)
    later = learning_context(runs, publications, snapshots)
    assert original["experiments"] == later["experiments"]
    assert original["baseline"] == later["baseline"]


def test_high_performers_require_prior_calibration_and_share_rate_guardrail():
    runs, publications, snapshots = corpus()
    snapshots[40].update(reach=3000, shares=30)
    snapshots[41].update(reach=3000, shares=29)
    snapshots[21].update(reach=3000, shares=30)  # Baseline not yet mature at this publication.
    result = learning_context(runs, publications, snapshots)
    assert {r["original_id"] for r in result["high_performers"]} == {"original-40"}


def test_missing_experiment_outcomes_remain_in_coverage_denominator():
    runs, publications, snapshots = corpus()
    remove = {r["id"] for r in runs if r["hook_variant"] == "B" and 20 <= r["ordinal"] < 30}
    assert len(remove) >= 4
    snapshots = [s for s in snapshots if s["original_id"] not in remove]
    result = learning_context(runs, publications, snapshots)
    arm = result["experiments"]["groups"][0]["arms"]["B"]
    assert arm["assigned"] == 20
    assert arm["evaluable"] == 20 - len(remove)
    assert result["promoted_hook"] is None


def test_simulated_results_never_promote_even_when_snapshot_flag_is_wrong():
    runs, publications, snapshots = corpus(simulated=True)
    for snapshot in snapshots:
        snapshot["simulated"] = False
    result = learning_context(runs, publications, snapshots)
    assert result["promoted_hook"] is None
    assert result["baseline"]["groups"][0]["ready_to_freeze"] is False
    assert not any(r["kind"] == "adopt_hook" for r in result["recommendations"])
    assert result["high_performers"] == []


def test_accounts_and_crossposts_are_separate_and_global_adoption_stays_ambiguous():
    runs, publications, snapshots = corpus()
    _, tiktok_publications, tiktok_snapshots = corpus(platform="tiktok", account="account-2")
    result = learning_context(
        runs, publications + tiktok_publications, snapshots + tiktok_snapshots
    )
    assert len(result["experiments"]["groups"]) == 2
    assert len(result["baseline"]["groups"]) == 2
    assert result["promoted_hook"] is None
    assert Counter(r["kind"] for r in result["recommendations"])["adopt_hook"] == 2


def test_repeated_publications_and_polls_do_not_inflate_originals():
    runs, publications, snapshots = corpus()
    repeated = deepcopy(publications[30])
    repeated["id"] = "republish"
    repeated["published_at"] = (START + timedelta(days=90)).isoformat()
    snapshots = [
        {"id": index, "target_hours": 168, "data": snapshot}
        for index, snapshot in enumerate(snapshots)
    ]
    result = learning_context(runs, publications + [repeated], snapshots * 2)
    assert result["baseline"]["groups"][0]["mature_count"] == 20
    assert result["experiments"]["groups"][0]["arms"]["A"]["assigned"] == 20
    assert result["promoted_hook"] == "B"

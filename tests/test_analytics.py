from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from video_factory.analytics import (
    assignment_for,
    evaluate_experiment,
    follower_growth,
    metric_values,
    relative_performance,
    summarize_metrics,
)

START = datetime(2026, 10, 1, tzinfo=timezone.utc)


def snapshot(index=0, **overrides):
    published = START + timedelta(days=index)
    return {
        "original_id": f"original-{index}",
        "platform": "instagram",
        "account_id": "account-1",
        "publication_id": f"publication-{index}",
        "published_at": published.isoformat(),
        "observed_at": (published + timedelta(hours=168)).isoformat(),
        "target_hours": 168,
        "reach": 1000,
        "shares": 10,
        "views": 1500,
        "average_watch_seconds": 18,
        "duration_seconds": 15,
        "metric_definition_version": "v1",
        "simulated": False,
        **overrides,
    }


def records():
    values = []
    for index in range(20, 60):
        assignment = assignment_for(index)
        value = snapshot(index, shares=10 if assignment["hook_variant"] == "A" else 15)
        values.append(
            {
                **assignment,
                "original_id": value["original_id"],
                "platform": "instagram",
                "account_id": "account-1",
                "published_at": value["published_at"],
                "snapshot": value,
            }
        )
    return values


def evaluate(values):
    return evaluate_experiment(values, bootstrap_samples=300)["groups"][0]


def test_assignments_are_reproducible_and_balanced_within_each_stratum():
    calibration = [assignment_for(i) for i in range(20)]
    experiment = [assignment_for(i) for i in range(20, 60)]
    assert set(Counter((a["tone"], a["family"]) for a in calibration).values()) == {5}
    counts = Counter((a["tone"], a["family"], a["hook_variant"]) for a in experiment)
    assert len(counts) == 8
    assert set(counts.values()) == {5}
    assert Counter(a["hook_variant"] for a in experiment) == {"A": 20, "B": 20}
    assert [assignment_for(i) for i in reversed(range(60))] == list(
        reversed(calibration + experiment)
    )
    assert [assignment_for(i, seed=43) for i in range(20)] != calibration


@pytest.mark.parametrize("index", [-1, True, 1.5])
def test_assignment_rejects_invalid_index(index):
    with pytest.raises(ValueError):
        assignment_for(index)


def test_rates_preserve_missingness_zero_and_repeated_views():
    assert metric_values(snapshot(shares=None))["shares_per_1000_reached"] is None
    assert metric_values(snapshot(shares=0))["shares_per_1000_reached"] == 0
    assert metric_values(snapshot(reach=0))["shares_per_1000_reached"] is None
    assert metric_values(snapshot())["watch_ratio"] == 1.2
    assert metric_values(snapshot(shares=2000))["shares_per_1000_reached"] == 2000


def test_summary_keeps_platforms_and_windows_separate_and_deduplicates_polls():
    reference = snapshot()
    duplicate = {
        **reference,
        "observed_at": (START + timedelta(hours=169)).isoformat(),
        "shares": 99,
    }
    tiktok = {**reference, "platform": "tiktok", "shares": 20}
    early = {
        **reference,
        "target_hours": 72,
        "observed_at": (START + timedelta(hours=72)).isoformat(),
    }
    result = summarize_metrics([reference, duplicate, tiktok, early])
    assert result["input_snapshots"] == 4
    assert result["distinct_observations"] == 3
    assert len(result["groups"]) == 3
    ig7d = next(
        g for g in result["groups"] if g["platform"] == "instagram" and g["target_hours"] == 168
    )
    assert ig7d["originals"] == 1
    assert ig7d["shares_sum"] == 10
    assert ig7d["shares_per_1000_reached"] == 10


def test_summary_excludes_late_primary_snapshots_without_relabeling():
    result = summarize_metrics([snapshot(observed_at=(START + timedelta(hours=181)).isoformat())])
    assert result["groups"][0]["originals"] == 0
    assert result["groups"][0]["late_or_missing"] == 1
    assert result["groups"][0]["shares_per_1000_reached"] is None


def test_complete_retry_inside_window_can_fill_missing_metrics():
    incomplete = snapshot(shares=None)
    retry = snapshot(observed_at=(START + timedelta(hours=169)).isoformat())
    result = summarize_metrics([incomplete, retry])
    assert result["groups"][0]["shares_per_1000_reached"] == 10
    assert result["distinct_observations"] == 1


def test_clear_improvement_can_promote_and_is_reproducible():
    values = records()
    result = evaluate(values)
    assert result["promotion"] == "B"
    assert result["relative_lift"] == 0.5
    assert result["bootstrap_95_interval"] == [0.5, 0.5]
    assert result["arms"]["A"]["mean_watch_ratio"] == 1.2
    assert evaluate(values) == result


def test_twenty_percent_boundary_is_not_lost_to_float_rounding():
    values = records()
    for value in values:
        if value["hook_variant"] == "B":
            value["snapshot"]["shares"] = 12
    assert evaluate(values)["promotion"] == "B"


def test_small_experiment_and_duplicate_records_cannot_inflate_sample_size():
    values = records()[:8]
    result = evaluate(values * 10)
    assert result["promotion"] is None
    assert result["arms"]["A"]["assigned"] == 4
    assert "insufficient_assignments_A" in result["reasons"]


def test_missing_metrics_remain_in_assigned_denominator_and_block_promotion():
    values = records()
    removed = 0
    for value in values:
        if value["hook_variant"] == "B" and removed < 5:
            value["snapshot"] = None
            removed += 1
    result = evaluate(values)
    assert result["arms"]["B"]["assigned"] == 20
    assert result["arms"]["B"]["evaluable"] == 15
    assert result["arms"]["B"]["coverage"] == 0.75
    assert "insufficient_coverage_B" in result["reasons"]
    assert "coverage_imbalance" in result["reasons"]
    assert result["promotion"] is None


def test_balanced_eighty_percent_coverage_is_allowed():
    values = records()
    for value in values[:8]:
        value["snapshot"] = None
    result = evaluate(values)
    assert result["arms"]["A"]["coverage"] == 0.8
    assert result["arms"]["B"]["coverage"] == 0.8
    assert result["promotion"] == "B"


def test_missing_retention_blocks_automatic_promotion():
    values = records()
    values[0]["snapshot"]["average_watch_seconds"] = None
    result = evaluate(values)
    assert result["promotion"] is None
    assert any("retention_unverifiable" in reason for reason in result["reasons"])


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("reach", 800, "reach_deterioration"),
        ("average_watch_seconds", 15, "retention_deterioration"),
    ],
)
def test_distribution_and_retention_guardrails(field, value, reason):
    values = records()
    for record in values:
        if record["hook_variant"] == "B":
            record["snapshot"][field] = value
    result = evaluate(values)
    assert result["promotion"] is None
    assert reason in result["reasons"]


def test_low_reach_videos_are_not_filtered_out():
    values = records()
    values[0]["snapshot"].update(reach=0, shares=0)
    result = evaluate(values)
    arm = values[0]["hook_variant"]
    assert result["arms"][arm]["evaluable"] == 20
    assert result["arms"][arm]["coverage"] == 1
    assert result["arms"][arm]["mean_reach"] == 950


def test_zero_control_rate_is_undefined_not_infinite_improvement():
    values = records()
    for record in values:
        if record["hook_variant"] == "A":
            record["snapshot"]["shares"] = 0
    result = evaluate(values)
    assert result["promotion"] is None
    assert result["relative_lift"] is None
    assert "relative_lift_undefined" in result["reasons"]


def test_uncertainty_blocks_adopting_one_lucky_outlier():
    values = records()
    treatment = [record for record in values if record["hook_variant"] == "B"]
    for record in treatment:
        record["snapshot"]["shares"] = 0
    treatment[0]["snapshot"]["shares"] = 300
    result = evaluate(values)
    assert result["relative_lift"] == 0.5
    assert "uncertain_improvement" in result["reasons"]
    assert result["promotion"] is None


def test_crossposts_are_separate_and_no_global_promotion_is_returned():
    values = records()
    tiktok = deepcopy(values)
    for record in tiktok:
        record["platform"] = "tiktok"
        record["snapshot"]["platform"] = "tiktok"
        record["snapshot"]["shares"] = 10
    result = evaluate_experiment(values + tiktok, bootstrap_samples=100)
    assert result["promotion"] is None
    assert len(result["groups"]) == 2
    assert result["groups"][0]["promotion"] == "B"
    assert result["groups"][1]["promotion"] is None
    assert all(g["arms"]["A"]["assigned"] == 20 for g in result["groups"])


def test_definition_changes_and_simulation_cannot_promote():
    values = records()
    changed = deepcopy(values)
    for record in changed:
        record["snapshot"]["metric_definition_version"] = "v2"
    result = evaluate_experiment(values + changed, bootstrap_samples=100)
    assert all(g["promotion"] is None for g in result["groups"])
    assert all("mixed_metric_definitions" in g["reasons"] for g in result["groups"])
    for record in values:
        record["snapshot"]["simulated"] = True
    assert "simulated_data" in evaluate(values)["reasons"]


def test_late_window_and_naive_timestamps_cannot_be_used_as_seven_day_data():
    values = records()
    for record in values:
        snap = record["snapshot"]
        date = datetime.fromisoformat(snap["published_at"])
        snap["observed_at"] = (date + timedelta(hours=181)).isoformat()
    result = evaluate(values)
    assert result["arms"]["A"]["evaluable"] == 0
    assert result["promotion"] is None
    values[0]["snapshot"]["observed_at"] = "2026-11-09T00:00:00"
    assert evaluate(values)["promotion"] is None


def test_window_boundary_is_inclusive():
    values = records()
    for record in values:
        snap = record["snapshot"]
        date = datetime.fromisoformat(snap["published_at"])
        snap["observed_at"] = (date + timedelta(hours=180)).isoformat()
    assert evaluate(values)["promotion"] == "B"


def test_conflicting_assignment_for_same_original_blocks_promotion():
    values = records()
    conflicting = deepcopy(values[0])
    conflicting["hook_variant"] = "A" if values[0]["hook_variant"] == "B" else "B"
    result = evaluate(values + [conflicting])
    assert "conflicting_assignment" in result["reasons"]
    assert result["promotion"] is None


def test_mismatched_snapshot_identity_blocks_promotion():
    values = records()
    values[0]["snapshot"]["original_id"] = "wrong-original"
    result = evaluate(values)
    assert result["promotion"] is None
    assert "identity_mismatch" in result["reasons"]


def test_missing_group_identity_does_not_disappear_from_analysis():
    values = records()
    for record in values:
        record.pop("platform")
        record.pop("account_id")
    values[0]["snapshot"] = None
    assert sum(g["assigned"] for g in evaluate(values)["arms"].values()) == 40
    foreign = {
        **values[1],
        "original_id": "foreign",
        "snapshot": {
            **values[1]["snapshot"],
            "original_id": "foreign",
            "platform": "tiktok",
        },
    }
    result = evaluate_experiment(values + [foreign], bootstrap_samples=100)
    assert result["unassigned_records"] == 1
    assert all(g["promotion"] is None for g in result["groups"])


def test_relative_performance_uses_a_frozen_prior_baseline_not_future_posts():
    baseline = [snapshot(i) for i in range(20)]
    candidate = snapshot(30, reach=3000, shares=30)
    result = relative_performance(candidate, baseline)
    assert result["high_relative_performance"] is True
    assert result["reach_multiple"] == 3
    expanded = baseline + [snapshot(21, reach=1_000_000)]
    assert relative_performance(candidate, expanded) == result
    assert (
        relative_performance(snapshot(30, reach=3000, shares=29), baseline)[
            "high_relative_performance"
        ]
        is False
    )
    assert (
        relative_performance(snapshot(22, reach=3000, shares=30), baseline)["reason"]
        == "insufficient_baseline"
    )


def test_relative_performance_rejects_missing_or_zero_baseline():
    baseline = [snapshot(i, reach=0, shares=0) for i in range(20)]
    assert relative_performance(snapshot(30), baseline)["reason"] == "baseline_or_rate_undefined"
    assert relative_performance(snapshot(30), [snapshot(0)])["baseline_count"] == 1


def test_follower_growth_deduplicates_account_polls_across_videos():
    previous = snapshot(followers=100, observed_at=START.isoformat())
    latest = snapshot(1, followers=125, observed_at=(START + timedelta(days=7)).isoformat())
    duplicate = {
        **latest,
        "original_id": "another-original",
        "publication_id": "another-publication",
    }
    result = follower_growth([previous, latest, duplicate])
    assert result["attribution"] == "account_level_only"
    group = result["groups"][0]
    assert group["delta_7d"] == 25
    assert group["distinct_observation_times"] == 2
    assert group["current_followers"] == 125


@pytest.mark.parametrize("latest,previous,expected", [(0, 0, 0), (90, 100, -10), (10, 0, 10)])
def test_follower_growth_preserves_zero_and_negative_absolute_change(latest, previous, expected):
    result = follower_growth(
        [
            snapshot(followers=previous, observed_at=START.isoformat()),
            snapshot(followers=latest, observed_at=(START + timedelta(days=7)).isoformat()),
        ]
    )
    assert result["groups"][0]["delta_7d"] == expected


def test_missing_latest_follower_count_is_not_a_zero_or_an_older_current_count():
    result = follower_growth(
        [
            snapshot(followers=100, observed_at=START.isoformat()),
            snapshot(followers=120, observed_at=(START + timedelta(days=6)).isoformat()),
            snapshot(followers=None, observed_at=(START + timedelta(days=7)).isoformat()),
        ]
    )
    group = result["groups"][0]
    assert group["current_followers"] is None
    assert group["delta_7d"] is None
    assert group["reason"] == "missing_latest_followers"


def test_follower_comparison_rejects_stale_baseline_outside_twelve_hours():
    result = follower_growth(
        [
            snapshot(followers=100, observed_at=START.isoformat()),
            snapshot(followers=150, observed_at=(START + timedelta(hours=181)).isoformat()),
        ]
    )
    assert result["groups"][0]["delta_7d"] is None
    assert result["groups"][0]["reason"] == "missing_seven_day_observation"


def test_follower_counts_conflicting_at_same_time_are_not_selected_for_favorable_growth():
    latest = (START + timedelta(days=7)).isoformat()
    result = follower_growth(
        [
            snapshot(followers=100, observed_at=START.isoformat()),
            snapshot(followers=110, observed_at=latest),
            snapshot(followers=200, observed_at=latest),
        ]
    )
    assert result["groups"][0]["delta_7d"] is None
    assert result["groups"][0]["reason"] == "conflicting_latest_counts"


def test_follower_growth_does_not_mix_accounts_platforms_or_simulation():
    previous = snapshot(followers=100, observed_at=START.isoformat())
    latest = snapshot(followers=150, observed_at=(START + timedelta(days=7)).isoformat())
    result = follower_growth(
        [
            previous,
            {**latest, "account_id": "account-2"},
            {**latest, "platform": "tiktok"},
            {**latest, "simulated": True},
        ]
    )
    assert len(result["groups"]) == 4
    assert all(group["delta_7d"] is None for group in result["groups"])

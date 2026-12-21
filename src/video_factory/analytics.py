"""Reproducible experiments on original videos, never on individual viewers.

All results are JSON serializable. Observed shares are events, not unique sharers.
Missing outcomes remain in the assigned denominator used for coverage checks.
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from math import isfinite
from random import Random
from statistics import mean, median
from typing import Any

import numpy as np

PRIMARY_HOURS = 168
TOLERANCE_HOURS = 12
CELLS = (
    ("broad", "absurd_daily"),
    ("broad", "impossible_transformation"),
    ("irreverent", "absurd_daily"),
    ("irreverent", "impossible_transformation"),
)


def assignment_for(index: int, seed: int = 42) -> dict[str, str]:
    """Zero-based original index; stable randomization independent of call order.

    Every four calibration pieces cover all cells. Every eight subsequent pieces
    cover all cell/arm pairs. The first experiment therefore has 20 pieces/arm.
    Callers must evaluate one predeclared 40-piece experiment at a time.
    """
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise ValueError("index must be a non-negative integer")
    if index < 20:
        block, offset = divmod(index, 4)
        assignments = [(tone, family, "calibration") for tone, family in CELLS]
        phase = "calibration"
    else:
        block, offset = divmod(index - 20, 8)
        assignments = [(tone, family, arm) for tone, family in CELLS for arm in ("A", "B")]
        phase = "hook_test"
    Random(f"{seed}:{phase}:{block}").shuffle(assignments)
    tone, family, arm = assignments[offset]
    return {"tone": tone, "family": family, "hook_variant": arm, "experiment_phase": phase}


def _as_dict(value: Any) -> dict:
    if hasattr(value, "model_dump"):
        return value.model_dump()
    return value if isinstance(value, dict) else {}


def _instant(value: Any) -> datetime | None:
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if not isinstance(value, datetime) or value.tzinfo is None:
            return None
        return value.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if isfinite(value) and value >= 0 else None


def _group_key(snapshot: dict, record: dict | None = None) -> tuple:
    record = record or {}
    return (
        snapshot.get("platform", record.get("platform")),
        snapshot.get("account_id", record.get("account_id")),
        snapshot.get("metric_definition_version", record.get("metric_definition_version", "v1")),
        bool(snapshot.get("simulated", record.get("simulated", False))),
    )


def _group_fields(key: tuple) -> dict:
    platform, account_id, definition, simulated = key
    return {
        "platform": platform,
        "account_id": account_id,
        "metric_definition_version": definition,
        "simulated": simulated,
    }


def metric_values(snapshot: dict) -> dict:
    """Descriptive values with explicit missingness; retention is not clamped."""
    snapshot = _as_dict(snapshot)
    shares, reach = _number(snapshot.get("shares")), _number(snapshot.get("reach"))
    watch = _number(snapshot.get("average_watch_seconds"))
    duration = _number(snapshot.get("duration_seconds"))
    return {
        "shares_per_1000_reached": (
            1000 * shares / reach if shares is not None and reach and reach > 0 else None
        ),
        "watch_ratio": watch / duration
        if watch is not None and duration and duration > 0
        else None,
    }


def _primary_problem(snapshot: dict, original_id: str | None = None) -> str | None:
    if not snapshot:
        return "missing_snapshot"
    if original_id and snapshot.get("original_id") != original_id:
        return "original_mismatch"
    if snapshot.get("target_hours") != PRIMARY_HOURS:
        return "wrong_window"
    published, observed = (
        _instant(snapshot.get("published_at")),
        _instant(snapshot.get("observed_at")),
    )
    if published is None or observed is None:
        return "invalid_timestamp"
    error = abs((observed - published).total_seconds() / 3600 - PRIMARY_HOURS)
    if error > TOLERANCE_HOURS:
        return "outside_window"
    as_of = _instant(snapshot.get("provider_as_of"))
    if as_of and (as_of < published or as_of > observed):
        return "invalid_provider_timestamp"
    shares, reach = _number(snapshot.get("shares")), _number(snapshot.get("reach"))
    if shares is None or reach is None:
        return "missing_primary_metrics"
    if reach == 0 and shares > 0:
        return "inconsistent_primary_metrics"
    return None


def _snapshot_order(snapshot: dict) -> tuple:
    published, observed = (
        _instant(snapshot.get("published_at")),
        _instant(snapshot.get("observed_at")),
    )
    target = _number(snapshot.get("target_hours"))
    error = (
        abs((observed - published).total_seconds() / 3600 - target)
        if published and observed and target is not None
        else float("inf")
    )
    # Prefer a complete in-window observation, then the closest scheduled one.
    # Reconciliation can fill a delayed field; its numeric value never ranks it.
    incomplete = (
        snapshot.get("target_hours") == PRIMARY_HOURS and _primary_problem(snapshot) is not None
    )
    return (
        incomplete,
        error,
        observed.isoformat() if observed else "",
        str(snapshot.get("publication_id", "")),
    )


def _aggregate(snapshots: list[dict]) -> dict:
    valid = [
        s
        for s in snapshots
        if _number(s.get("reach")) is not None and _number(s.get("shares")) is not None
    ]
    reach = sum(s["reach"] for s in valid)
    shares = sum(s["shares"] for s in valid)
    watch = [metric_values(s)["watch_ratio"] for s in snapshots]
    watch = [value for value in watch if value is not None]
    return {
        "originals": len(snapshots),
        "primary_observed": len(valid),
        "reach_sum": reach if valid else None,
        "shares_sum": shares if valid else None,
        "shares_per_1000_reached": 1000 * shares / reach if reach > 0 else None,
        "mean_reach": mean(s["reach"] for s in valid) if valid else None,
        "retention_observed": len(watch),
        "mean_watch_ratio": mean(watch) if watch else None,
        "per_original": [
            {
                "original_id": s.get("original_id"),
                "reach": s.get("reach"),
                "shares": s.get("shares"),
                **metric_values(s),
            }
            for s in snapshots
        ],
    }


def summarize_metrics(snapshots: list[dict]) -> dict:
    """Summarize distinct originals separately for each account and target age.

    Repeated polls do not inflate totals. Late polls remain visible but never
    contribute to a headline for a seven-day window.
    """
    grouped: dict[tuple, dict[str, dict]] = defaultdict(dict)
    invalid = 0
    for value in snapshots:
        snapshot = _as_dict(value)
        key = (*_group_key(snapshot), snapshot.get("target_hours"))
        original_id = snapshot.get("original_id")
        if not original_id or not key[0] or not key[1]:
            invalid += 1
            continue
        previous = grouped[key].get(original_id)
        if previous is None or _snapshot_order(snapshot) < _snapshot_order(previous):
            grouped[key][original_id] = snapshot
    groups = []
    for key, originals in sorted(grouped.items(), key=lambda item: str(item[0])):
        values = list(originals.values())
        is_primary = key[-1] == PRIMARY_HOURS
        eligible = [s for s in values if not is_primary or _primary_problem(s) is None]
        groups.append(
            {
                **_group_fields(key[:-1]),
                "target_hours": key[-1],
                "observed_originals": len(values),
                "late_or_missing": len(values) - len(eligible),
                **_aggregate(eligible),
            }
        )
    return {
        "groups": groups,
        "input_snapshots": len(snapshots),
        "distinct_observations": sum(len(group) for group in grouped.values()),
        "invalid_snapshots": invalid,
        "unit": "sharing_events_per_1000_accounts_reached",
    }


def _choose_record(records: list[dict]) -> tuple[dict, bool]:
    assignments = {(r.get("hook_variant"), r.get("tone"), r.get("family")) for r in records}
    # A republished original remains one unit: use the earliest publication.
    dated = [
        (_instant(_as_dict(r.get("snapshot")).get("published_at", r.get("published_at"))), r)
        for r in records
    ]
    dates = [date for date, _ in dated if date]
    if dates:
        records = [r for date, r in dated if date == min(dates)]
    record = min(records, key=lambda r: _snapshot_order(_as_dict(r.get("snapshot"))))
    return record, len(assignments) > 1


def _bootstrap_lift(arms: dict[str, list[dict]], samples: int, seed: int) -> list[float] | None:
    rng = np.random.default_rng(seed)
    rates = {}
    for arm in ("A", "B"):
        strata = defaultdict(list)
        for record in arms[arm]:
            s = record["snapshot"]
            strata[(record.get("tone"), record.get("family"))].append((s["shares"], s["reach"]))
        sums = np.zeros((samples, 2), dtype=float)
        for values in strata.values():
            array = np.asarray(values, dtype=float)
            draws = rng.integers(0, len(array), size=(samples, len(array)))
            sums += array[draws].sum(axis=1)
        rates[arm] = np.divide(
            sums[:, 0], sums[:, 1], out=np.full(samples, np.nan), where=sums[:, 1] > 0
        )
    # Zero-control replicates make relative lift undefined; do not silently drop
    # them and thereby bias the confidence interval upward.
    if not np.all(np.isfinite(rates["A"])) or np.any(rates["A"] <= 0):
        return None
    if not np.all(np.isfinite(rates["B"])):
        return None
    lifts = rates["B"] / rates["A"] - 1
    return [float(value) for value in np.quantile(lifts, [0.025, 0.975])]


def _evaluate_group(key: tuple, raw_records: list[dict], samples: int, seed: int) -> dict:
    by_original = defaultdict(list)
    for record in raw_records:
        by_original[record["original_id"]].append(record)
    chosen = [_choose_record(values) for values in by_original.values()]
    reasons = []
    if any(conflict for _, conflict in chosen):
        reasons.append("conflicting_assignment")
    records = [record for record, _ in chosen]
    if any(_group_key(_as_dict(r.get("snapshot")), r) != key for r in records):
        reasons.append("group_mismatch")
    if any(
        record.get(field) is not None
        and snapshot.get(field) is not None
        and record[field] != snapshot[field]
        for record in records
        for snapshot in [_as_dict(record.get("snapshot"))]
        for field in ("original_id", "platform", "account_id")
    ):
        reasons.append("identity_mismatch")
    arms, all_arms, problems = {}, {}, {}
    summaries = {}
    for arm in ("A", "B"):
        all_arms[arm] = [r for r in records if r.get("hook_variant") == arm]
        arms[arm] = []
        problems[arm] = Counter()
        for record in all_arms[arm]:
            snapshot = _as_dict(record.get("snapshot"))
            problem = _primary_problem(snapshot, record["original_id"])
            if problem:
                problems[arm][problem] += 1
            else:
                arms[arm].append({**record, "snapshot": snapshot})
        assigned = len(all_arms[arm])
        summaries[arm] = {
            "assigned": assigned,
            "evaluable": len(arms[arm]),
            "coverage": len(arms[arm]) / assigned if assigned else 0,
            "missing_reasons": dict(problems[arm]),
            **_aggregate([r["snapshot"] for r in arms[arm]]),
        }
        if assigned < 20:
            reasons.append(f"insufficient_assignments_{arm}")
        if summaries[arm]["coverage"] < 0.8:
            reasons.append(f"insufficient_coverage_{arm}")
        if summaries[arm]["retention_observed"] != len(arms[arm]) or not arms[arm]:
            reasons.append(f"retention_unverifiable_{arm}")
    if abs(summaries["A"]["coverage"] - summaries["B"]["coverage"]) > 0.1 + 1e-12:
        reasons.append("coverage_imbalance")
    assigned_strata = {
        arm: Counter((r.get("tone"), r.get("family")) for r in all_arms[arm]) for arm in ("A", "B")
    }
    if any(
        abs(assigned_strata["A"][cell] - assigned_strata["B"][cell]) > 1
        for cell in set(assigned_strata["A"]) | set(assigned_strata["B"])
    ):
        reasons.append("unbalanced_assignment")
    if any((r.get("tone"), r.get("family")) not in CELLS for r in records):
        reasons.append("unknown_stratum")
    observed_strata = {
        arm: Counter((r.get("tone"), r.get("family")) for r in arms[arm]) for arm in ("A", "B")
    }
    if observed_strata["A"].keys() != observed_strata["B"].keys():
        reasons.append("incomparable_strata")
    a, b = summaries["A"], summaries["B"]
    rate_a, rate_b = a["shares_per_1000_reached"], b["shares_per_1000_reached"]
    lift = rate_b / rate_a - 1 if rate_a and rate_b is not None else None
    interval = None
    if lift is None:
        reasons.append("relative_lift_undefined")
    else:
        if lift < 0.2 - 1e-12:
            reasons.append("minimum_lift_not_met")
        interval = _bootstrap_lift(arms, samples, seed)
        if interval is None or interval[0] <= 0:
            reasons.append("uncertain_improvement")
    for metric, label in (("mean_reach", "reach"), ("mean_watch_ratio", "retention")):
        control, treatment = a[metric], b[metric]
        if control is None or treatment is None:
            reasons.append(f"{label}_guardrail_unverifiable")
        elif treatment < control * 0.9 - 1e-12:
            reasons.append(f"{label}_deterioration")
    if key[3]:
        reasons.append("simulated_data")
    return {
        **_group_fields(key),
        "arms": summaries,
        "relative_lift": lift,
        "bootstrap_95_interval": interval,
        "promotion": "B" if not reasons else None,
        "status": "promote" if not reasons else "inconclusive",
        "reasons": list(dict.fromkeys(reasons)),
        "method": "stratified_original_bootstrap",
        "bootstrap_samples": samples,
    }


def evaluate_experiment(records: list[dict], bootstrap_samples: int = 2000, seed: int = 42) -> dict:
    """Compare one predeclared A/B experiment; never pool platforms or versions.

    Records with missing outcomes still require platform/account identifiers.
    These can be inferred only when the input has one unambiguous group. Missing
    group identity or metric-definition changes block automatic promotion.
    """
    if not isinstance(bootstrap_samples, int) or bootstrap_samples < 100:
        raise ValueError("bootstrap_samples must be an integer >= 100")
    records = [_as_dict(r) for r in records if _as_dict(r).get("hook_variant") in ("A", "B")]
    known = {
        _group_key(_as_dict(r.get("snapshot")), r)
        for r in records
        if all(_group_key(_as_dict(r.get("snapshot")), r)[:2])
    }
    groups = defaultdict(list)
    unassigned = 0
    for record in records:
        key = _group_key(_as_dict(record.get("snapshot")), record)
        if not all(key[:2]):
            if len(known) == 1 and not _as_dict(record.get("snapshot")):
                key = next(iter(known))
                record = {**_group_fields(key), **record}
            else:
                unassigned += 1
                continue
        if not record.get("original_id"):
            unassigned += 1
            continue
        groups[key].append(record)
    results = [
        _evaluate_group(key, values, bootstrap_samples, seed)
        for key, values in sorted(groups.items(), key=lambda item: str(item[0]))
    ]
    versions = defaultdict(set)
    modes = defaultdict(set)
    for key in groups:
        versions[key[:2]].add(key[2])
        modes[key[:2]].add(key[3])
    for result in results:
        identity = (result["platform"], result["account_id"])
        extra = []
        if len(versions[identity]) > 1:
            extra.append("mixed_metric_definitions")
        if len(modes[identity]) > 1:
            extra.append("mixed_simulation_modes")
        if unassigned:
            extra.append("unassigned_group_records")
        if extra:
            result["promotion"], result["status"] = None, "inconclusive"
            result["reasons"].extend(extra)
    return {
        "groups": results,
        "promotion": results[0]["promotion"] if len(results) == 1 else None,
        "reasons": (["no_experiment_records"] if not results else [])
        + (["multiple_groups_evaluated_separately"] if len(results) > 1 else [])
        + (["unassigned_group_records"] if unassigned else []),
        "unassigned_records": unassigned,
        "primary_window_hours": PRIMARY_HOURS,
        "tolerance_hours": TOLERANCE_HOURS,
        "unit": "sharing_events_per_1000_accounts_reached",
    }


def relative_performance(snapshot: dict, baseline_snapshots: list[dict]) -> dict:
    """Compare with the first 20 eligible earlier originals in the same group.

    Persist those baseline IDs at calibration completion; supplying an expanding
    pool is also deterministic because later publications cannot displace them.
    """
    snapshot = _as_dict(snapshot)
    key = _group_key(snapshot)
    problem = _primary_problem(snapshot)
    published = _instant(snapshot.get("published_at"))
    unique = {}
    for value in baseline_snapshots:
        value = _as_dict(value)
        date = _instant(value.get("published_at"))
        original = value.get("original_id")
        if (
            _group_key(value) != key
            or _primary_problem(value)
            or not original
            or original == snapshot.get("original_id")
            or not date
            or not published
            or date + timedelta(hours=PRIMARY_HOURS) > published
        ):
            continue
        previous = unique.get(original)
        if previous is None or _snapshot_order(value) < _snapshot_order(previous):
            unique[original] = value
    baseline = sorted(
        unique.values(), key=lambda s: (_instant(s["published_at"]), s["original_id"])
    )[:20]
    result = {
        **_group_fields(key),
        "high_relative_performance": None,
        "baseline_count": len(baseline),
        "baseline_original_ids": [s["original_id"] for s in baseline],
        "label": "alto_rendimiento_relativo",
        "reason": None,
    }
    if key[3]:
        return {**result, "reason": "simulated_data"}
    if problem:
        return {**result, "reason": problem}
    if len(baseline) < 20:
        return {**result, "reason": "insufficient_baseline"}
    baseline_reach = median(s["reach"] for s in baseline)
    baseline_rate = _aggregate(baseline)["shares_per_1000_reached"]
    rate = metric_values(snapshot)["shares_per_1000_reached"]
    if baseline_reach <= 0 or baseline_rate is None or rate is None:
        return {**result, "reason": "baseline_or_rate_undefined"}
    return {
        **result,
        "high_relative_performance": snapshot["reach"] >= 3 * baseline_reach
        and rate >= baseline_rate,
        "baseline_median_reach": baseline_reach,
        "baseline_shares_per_1000_reached": baseline_rate,
        "reach_multiple": snapshot["reach"] / baseline_reach,
        "shares_per_1000_reached": rate,
    }


def follower_growth(snapshots: list[dict]) -> dict:
    """Absolute account growth over seven days, with no per-video attribution.

    Anchor on the latest observed timestamp (even if its count is missing). Pick
    the closest complete observation to seven days earlier within +/-12 hours.
    Identical account polls attached to several videos count only once. Conflicts
    at the same timestamp remain unknown instead of selecting a favorable value.
    """
    grouped = defaultdict(list)
    for value in snapshots:
        snapshot = _as_dict(value)
        if "data" in snapshot and "original_id" not in snapshot:
            snapshot = _as_dict(snapshot["data"])
        key = _group_key(snapshot)
        observed = _instant(snapshot.get("observed_at"))
        if all(key[:2]) and observed is not None:
            grouped[key].append((observed, snapshot))
    groups = []
    for key, observations in sorted(grouped.items(), key=lambda item: str(item[0])):
        by_time = defaultdict(set)
        for observed, snapshot in observations:
            followers = _number(snapshot.get("followers"))
            by_time[observed].add(
                int(followers) if followers is not None and followers.is_integer() else None
            )
        counts = {}
        conflicts = set()
        for observed, values in by_time.items():
            complete = values - {None}
            if len(complete) == 1:
                counts[observed] = next(iter(complete))
            else:
                counts[observed] = None
                if len(complete) > 1:
                    conflicts.add(observed)
        latest = max(counts)
        target = latest - timedelta(hours=PRIMARY_HOURS)
        candidates = [
            observed
            for observed, count in counts.items()
            if count is not None
            and abs((observed - target).total_seconds()) <= TOLERANCE_HOURS * 3600
        ]
        baseline = (
            min(
                candidates,
                key=lambda observed: (abs((observed - target).total_seconds()), observed),
            )
            if candidates
            else None
        )
        current, previous = counts[latest], counts[baseline] if baseline else None
        reason = None
        if latest in conflicts:
            reason = "conflicting_latest_counts"
        elif current is None:
            reason = "missing_latest_followers"
        elif previous is None:
            reason = "missing_seven_day_observation"
        observed_publications = {
            snapshot.get("publication_id", snapshot.get("original_id"))
            for _, snapshot in observations
            if (published := _instant(snapshot.get("published_at"))) is not None
            and target < published <= latest
        } - {None}
        groups.append(
            {
                **_group_fields(key),
                "current_followers": current,
                "previous_followers": previous,
                "delta_7d": current - previous if reason is None else None,
                "current_observed_at": latest.isoformat(),
                "baseline_observed_at": baseline.isoformat() if baseline else None,
                "elapsed_hours": (latest - baseline).total_seconds() / 3600 if baseline else None,
                "tolerance_hours": TOLERANCE_HOURS,
                "distinct_observation_times": len(counts),
                "conflicting_timestamps": len(conflicts),
                "observed_publications_in_window": len(observed_publications),
                "status": "observed" if reason is None else "unavailable",
                "reason": reason,
            }
        )
    return {
        "groups": groups,
        "unit": "account_followers_absolute_change",
        "attribution": "account_level_only",
    }

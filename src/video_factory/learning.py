"""Evidence-only pattern summaries and the production feedback loop.

No model calls, invented observations, inferred missing metrics, or policy edits.
Reference windows measure changes in the collected corpus, not platform traffic.
"""

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from statistics import mean, median

from .analytics import (
    _as_dict,
    _instant,
    _number,
    _primary_problem,
    _snapshot_order,
    evaluate_experiment,
    relative_performance,
)

ATTRIBUTE_ALIASES = {
    "formato": "format",
    "estilo": "visual_style",
    "style": "visual_style",
    "estilo visual": "visual_style",
    "visual style": "visual_style",
    "animacion": "animation",
    "estructura": "structure",
    "narrative structure": "structure",
    "apertura": "hook",
    "gancho": "hook",
    "remate": "punchline",
    "payoff": "punchline",
    "ritmo": "pacing",
    "cortes": "cuts",
    "transiciones": "transitions",
    "camara": "camera",
    "camera movement": "camera",
    "personajes": "characters",
    "objetos": "objects",
    "iluminacion": "lighting",
    "colores": "colors",
    "palette": "colors",
    "texto": "text",
    "captions": "text",
    "subtitles": "text",
    "voz": "voice",
    "musica": "music",
    "sonido": "audio",
    "sound": "audio",
    "cierre": "ending",
    "loop": "ending",
    "tema": "topic",
    "idioma": "language",
    "duracion": "duration",
}
TEMPORAL_ATTRIBUTES = {
    "animation",
    "structure",
    "hook",
    "punchline",
    "pacing",
    "cuts",
    "transitions",
    "voice",
    "music",
    "audio",
    "ending",
}
METADATA_ATTRIBUTES = {"topic", "language", "duration", "format"}
FORMAT_ATTRIBUTES = ("format", "structure", "visual_style", "animation")
CONFIDENCE_MINIMUM = 0.7


def _normalize(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    text = "".join(character for character in text if not unicodedata.combining(character))
    return re.sub(r"[^\w]+", " ", text.replace("_", " "), flags=re.UNICODE).strip()


def _attribute(value: object) -> str:
    normalized = _normalize(value)
    return ATTRIBUTE_ALIASES.get(normalized, normalized.replace(" ", "_"))


def _coverage(reference: dict, analysis: dict) -> str:
    levels = {"metadata": 0, "image": 1, "video": 2}
    analyzed = analysis.get("coverage", reference.get("coverage", "metadata"))
    available = reference.get("coverage", analyzed)
    level = min(levels.get(analyzed, 0), levels.get(available, 0))
    return ("metadata", "image", "video")[level]


def _supported(attribute: str, coverage: str) -> bool:
    if coverage == "metadata":
        return attribute in METADATA_ATTRIBUTES
    return coverage == "video" or attribute not in TEMPORAL_ATTRIBUTES


def pattern_report(references: list[dict], at: datetime) -> dict:
    """Summarize descriptors once/reference, with provenance and bounded claims.

    Descriptor matching is normalized exact matching, not semantic clustering.
    A visual family shares the same observed format/style/structure/animation
    descriptors. This intentionally avoids inventing similarity on sparse data.
    """
    at = _instant(at)
    if at is None:
        raise ValueError("at must be timezone-aware")
    recent_start, previous_start = at - timedelta(days=7), at - timedelta(days=14)
    unique = {}
    future = 0
    for item in references:
        reference = _as_dict(item)
        identifier = reference.get("id")
        if not identifier:
            continue
        created = _instant(reference.get("created_at"))
        if created and created > at:
            future += 1
            continue
        # Repeated ingestion of the same id must not inflate any count.
        if identifier not in unique or (
            reference.get("analysis") and not unique[identifier].get("analysis")
        ):
            unique[identifier] = reference
    feature_refs = defaultdict(dict)
    observed_attributes = defaultdict(set)
    windows = {"recent": set(), "previous": set(), "undated": set()}
    coverage_counts = Counter()
    families = defaultdict(list)
    ignored = Counter()
    analyzed_count = 0
    for identifier, reference in unique.items():
        analysis = _as_dict(reference.get("analysis"))
        coverage = _coverage(reference, analysis)
        coverage_counts[coverage] += 1
        created = _instant(reference.get("created_at"))
        if created is None:
            windows["undated"].add(identifier)
        elif recent_start <= created <= at:
            windows["recent"].add(identifier)
        elif previous_start <= created < recent_start:
            windows["previous"].add(identifier)
        if not analysis:
            continue
        analyzed_count += 1
        accepted = {}
        for item in analysis.get("observations", []):
            observation = _as_dict(item)
            attribute, value = (
                _attribute(observation.get("attribute")),
                _normalize(observation.get("value")),
            )
            confidence = _number(observation.get("confidence"))
            if (
                not attribute
                or not value
                or confidence is None
                or confidence < CONFIDENCE_MINIMUM
                or confidence > 1
            ):
                ignored["low_confidence_or_invalid"] += 1
                continue
            if not _supported(attribute, coverage):
                ignored["unsupported_by_coverage"] += 1
                continue
            if (
                not isinstance(observation.get("evidence"), str)
                or not observation["evidence"].strip()
            ):
                ignored["missing_evidence"] += 1
                continue
            if (
                attribute in TEMPORAL_ATTRIBUTES
                and _number(observation.get("start_seconds")) is None
            ):
                ignored["missing_timestamp"] += 1
                continue
            key = (attribute, value)
            if key not in accepted or confidence > accepted[key]["confidence"]:
                accepted[key] = {
                    "confidence": confidence,
                    "evidence": str(observation["evidence"])[:500],
                    "start_seconds": observation.get("start_seconds"),
                    "end_seconds": observation.get("end_seconds"),
                }
        for key, evidence in accepted.items():
            feature_refs[key][identifier] = evidence
            observed_attributes[key[0]].add(identifier)
        descriptors = tuple(
            sorted(
                (attribute, value)
                for attribute, value in accepted
                if attribute in FORMAT_ATTRIBUTES
            )
        )
        if descriptors and coverage in ("video", "image"):
            families[descriptors].append(identifier)
    features = []
    for (attribute, value), evidence in feature_refs.items():
        ids = set(evidence)
        recent_denominator = len(observed_attributes[attribute] & windows["recent"])
        previous_denominator = len(observed_attributes[attribute] & windows["previous"])
        recent_count, previous_count = len(ids & windows["recent"]), len(ids & windows["previous"])
        comparable = recent_denominator >= 5 and previous_denominator >= 5
        recent_fraction = recent_count / recent_denominator if recent_denominator else None
        previous_fraction = previous_count / previous_denominator if previous_denominator else None
        change = 100 * (recent_fraction - previous_fraction) if comparable else None
        features.append(
            {
                "attribute": attribute,
                "value": value,
                "count": len(ids),
                "observed_reference_count": len(observed_attributes[attribute]),
                "fraction_of_observed": len(ids) / len(observed_attributes[attribute]),
                "reference_ids": sorted(ids),
                "mean_confidence": mean(item["confidence"] for item in evidence.values()),
                "evidence": [
                    {"reference_id": identifier, **item}
                    for identifier, item in sorted(evidence.items())
                ],
                "recent_count": recent_count,
                "previous_count": previous_count,
                "recent_observed_references": recent_denominator,
                "previous_observed_references": previous_denominator,
                "recent_fraction": recent_fraction,
                "previous_fraction": previous_fraction,
                "change_pp": change,
                "trend_status": (
                    "insufficient_sample"
                    if not comparable
                    else "increased_in_sample"
                    if change > 0
                    else "decreased_in_sample"
                    if change < 0
                    else "stable_in_sample"
                ),
            }
        )
    features.sort(key=lambda feature: (-feature["count"], feature["attribute"], feature["value"]))
    format_groups = []
    for descriptors, ids in families.items():
        creators = {unique[identifier].get("creator") for identifier in ids}
        creators -= {None, "", "unknown"}
        signature = json.dumps(descriptors, ensure_ascii=False, separators=(",", ":"))
        format_groups.append(
            {
                "id": hashlib.sha256(signature.encode()).hexdigest()[:12],
                "descriptors": [
                    {"attribute": attribute, "value": value} for attribute, value in descriptors
                ],
                "reference_ids": sorted(ids),
                "count": len(ids),
                "creator_count": len(creators),
                "evidence_strength": "repeated_observation"
                if len(ids) >= 3 and len(creators) >= 2
                else "sparse",
                "grouping_method": "normalized_exact_descriptors",
            }
        )
    format_groups.sort(key=lambda group: (-group["count"], group["id"]))
    hypotheses = []
    for group in format_groups[:3]:
        description = "; ".join(f"{d['attribute']}: {d['value']}" for d in group["descriptors"])
        hypotheses.append(
            {
                "hypothesis": f"Probar una apertura original compatible con {description}, conservando la asignación experimental.",
                "format_group_id": group["id"],
                "reference_ids": group["reference_ids"],
                "observed_count": group["count"],
                "evidence_strength": group["evidence_strength"],
                "claim_type": "hypothesis_from_observation",
                "causal": False,
            }
        )
    return {
        "features": features,
        "format_groups": format_groups,
        "hypotheses": hypotheses,
        "coverage": {
            "total": len(unique),
            "analyzed": analyzed_count,
            **dict(coverage_counts),
            "future_references_ignored": future,
            "ignored_observations": dict(ignored),
        },
        "windows": {
            "basis": "reference_ingestion_time",
            "at": at.isoformat(),
            "recent_start": recent_start.isoformat(),
            "previous_start": previous_start.isoformat(),
            "recent_references": len(windows["recent"]),
            "previous_references": len(windows["previous"]),
            "undated_references": len(windows["undated"]),
        },
        "limitations": [
            "Frecuencias del corpus recolectado; no estiman popularidad en toda la plataforma.",
            "created_at mide recolección, no fecha de publicación ni velocidad de viralización.",
            "Confianza declarada del analista, no probabilidad calibrada de verdad.",
            "Cambios descriptivos y asociaciones; no prueban causalidad ni rendimiento futuro.",
        ],
    }


def _snapshot_dict(value: dict) -> dict:
    value = _as_dict(value)
    return _as_dict(value["data"]) if "data" in value and "original_id" not in value else value


def _ordinal(run: dict) -> int | None:
    value = run.get("ordinal")
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def learning_context(runs: list[dict], publications: list[dict], snapshots: list[dict]) -> dict:
    """Calculate feedback from one fixed experiment, with group-specific evidence.

    A ready calibration baseline contains one valid observation for every ordinal
    0..19. Persist returned IDs/snapshots when ready_to_freeze first becomes true.
    Experiment evidence is restricted to ordinals 20..59; later winners cannot
    reinforce their own original adoption decision.
    """
    run_map = {r["id"]: r for item in runs if (r := _as_dict(item)).get("id")}
    snapshots_by_publication = defaultdict(list)
    for item in snapshots:
        snapshot = _snapshot_dict(item)
        if snapshot.get("target_hours") == 168:
            snapshots_by_publication[snapshot.get("publication_id")].append(snapshot)
    earliest_publications = {}
    for item in publications:
        publication = _as_dict(item)
        original = publication.get("original_id", publication.get("run_id"))
        if publication.get("status") != "published" or original not in run_map:
            continue
        if not publication.get("platform") or not publication.get("account_id"):
            continue
        published = _instant(publication.get("published_at"))
        if published is None:
            continue
        key = (publication["platform"], publication["account_id"], original)
        previous = earliest_publications.get(key)
        if previous is None or published < _instant(previous["published_at"]):
            earliest_publications[key] = {**publication, "original_id": original}
    records_by_group = defaultdict(list)
    experiment_records = []
    for publication in earliest_publications.values():
        original = publication["original_id"]
        run = run_map[original]
        ordinal = _ordinal(run)
        if ordinal is None:
            continue
        simulated = (
            bool(publication.get("simulated"))
            or run.get("mode") == "demo"
            or publication["platform"] == "demo"
        )
        candidates = snapshots_by_publication.get(publication.get("id"), [])
        # Preserve corrupt identities for the evaluator to reject; never replace
        # an absent own outcome with another original's outcome.
        snapshot = min(candidates, key=_snapshot_order) if candidates else None
        if snapshot and simulated:
            snapshot = {**snapshot, "simulated": True}
        record = {
            "original_id": original,
            "ordinal": ordinal,
            "tone": run.get("tone"),
            "family": run.get("family"),
            "hook_variant": run.get("hook_variant"),
            "platform": publication["platform"],
            "account_id": publication["account_id"],
            "published_at": publication["published_at"],
            "simulated": simulated,
            "snapshot": snapshot,
        }
        records_by_group[(publication["platform"], publication["account_id"], simulated)].append(
            record
        )
        if 20 <= ordinal < 60:
            experiment_records.append(record)
    experiments = evaluate_experiment(experiment_records)
    baselines, high_performers, recommendations = [], [], []
    for key, records in sorted(records_by_group.items(), key=lambda item: str(item[0])):
        platform, account_id, simulated = key
        calibration = [record for record in records if record["ordinal"] < 20]
        counts = Counter(record["ordinal"] for record in calibration)
        valid = [
            record
            for record in calibration
            if record["snapshot"]
            and _primary_problem(record["snapshot"], record["original_id"]) is None
            and record["snapshot"].get("platform") == platform
            and record["snapshot"].get("account_id") == account_id
        ]
        valid.sort(key=lambda record: record["ordinal"])
        definitions = {
            record["snapshot"].get("metric_definition_version", "v1") for record in valid
        }
        missing = sorted(set(range(20)) - {record["ordinal"] for record in valid})
        reasons = []
        if missing:
            reasons.append("incomplete_calibration")
        if any(count != 1 for count in counts.values()):
            reasons.append("duplicate_calibration_ordinal")
        if len(definitions) > 1:
            reasons.append("mixed_metric_definitions")
        if simulated or any(record["snapshot"].get("simulated") for record in valid):
            reasons.append("simulated_data")
        ready = not reasons and len(valid) == 20
        baseline_snapshots = [record["snapshot"] for record in valid]
        reach = sum(snapshot["reach"] for snapshot in baseline_snapshots)
        shares = sum(snapshot["shares"] for snapshot in baseline_snapshots)
        baseline = {
            "platform": platform,
            "account_id": account_id,
            "simulated": simulated,
            "metric_definition_version": next(iter(definitions)) if len(definitions) == 1 else None,
            "ready_to_freeze": ready,
            "original_ids": [record["original_id"] for record in valid],
            "snapshots": baseline_snapshots,
            "mature_count": len(valid),
            "missing_ordinals": missing,
            "median_reach": median(s["reach"] for s in baseline_snapshots)
            if baseline_snapshots
            else None,
            "shares_per_1000_reached": 1000 * shares / reach if reach else None,
            "reasons": reasons,
        }
        baselines.append(baseline)
        if not ready:
            recommendations.append(
                {
                    "kind": "collect_baseline",
                    "platform": platform,
                    "account_id": account_id,
                    "message": "Completar la referencia inicial; conservar tonos y familias equilibrados.",
                    "evidence": {
                        "mature_originals": len(valid),
                        "required": 20,
                        "reasons": reasons,
                    },
                }
            )
        if ready:
            for record in records:
                if record["ordinal"] < 20 or not record["snapshot"]:
                    continue
                performance = relative_performance(record["snapshot"], baseline_snapshots)
                if performance["high_relative_performance"]:
                    high_performers.append({"original_id": record["original_id"], **performance})
    for group in experiments["groups"]:
        promote = group["promotion"] == "B" and not group["simulated"]
        recommendations.append(
            {
                "kind": "adopt_hook" if promote else "balanced_exploration",
                "platform": group["platform"],
                "account_id": group["account_id"],
                "message": (
                    "Usar el hook B desde el original 60, preservando tonos, familias, calidad, política y presupuesto."
                    if promote
                    else "Mantener A/B equilibrado; la evidencia todavía no permite adoptar un ganador."
                ),
                "applicable_after_ordinal": 60,
                "evidence": {
                    "relative_lift": group["relative_lift"],
                    "bootstrap_95_interval": group["bootstrap_95_interval"],
                    "reasons": group["reasons"],
                    "assigned": {arm: value["assigned"] for arm, value in group["arms"].items()},
                },
            }
        )
    if not recommendations:
        recommendations.append(
            {
                "kind": "start_calibration",
                "message": "Publicar y medir los primeros 20 originales equilibrados antes de optimizar.",
                "evidence": {"mature_originals": 0, "required": 20},
            }
        )
    real_groups = [group for group in experiments["groups"] if not group["simulated"]]
    # A global creative decision is safe only for a single unambiguous account.
    real_accounts = {
        (platform, account) for platform, account, simulated in records_by_group if not simulated
    }
    promoted = (
        "B"
        if len(real_groups) == len(experiments["groups"]) == len(real_accounts) == 1
        and real_groups[0]["promotion"] == "B"
        else None
    )
    return {
        "experiments": experiments,
        "baseline": {"groups": baselines},
        "high_performers": high_performers,
        "recommendations": recommendations,
        "promoted_hook": promoted,
    }

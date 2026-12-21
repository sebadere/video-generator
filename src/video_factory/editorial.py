"""Versioned editorial corrections and durable, bounded human review requests.

This layer changes narrative direction, never frozen visual identity, experiment
assignments, spending limits, or the meaning of an independent quality approval.
"""
from copy import deepcopy
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .contracts import Storyboard
from .db import Control, Feedback, Operation, Run, Store, now
from .style import style_for_run

CABA_GUIDANCE = {
    "version": "caba-observacional-v1",
    "source": "docs/reference-humor-caba.md",
    "evidence_status": "Hipótesis editoriales de observación y lectura; no patrones de viralidad validados.",
    "precedence": (
        "Para esta tanda editorial, esta guía y el feedback humano pueden reformular la premisa y "
        "el remate del borrador propio, aunque topic, editorial_draft o style_profile pidan conservarlos. "
        "También sustituyen preferencias narrativas de cuatro turnos fijos o anomalía obligatoria al abrir. "
        "Preservar identidad y estilo visual, tono, familia, hook_variant, política y límites técnicos/económicos. "
        "Si la familia es impossible_transformation, la transformación sigue presente y nace del conflicto; "
        "esta guía no cambia la asignación ni se aplica a otros experimentos."
    ),
    "direction": [
        "Primero una situación reconocible. Definir qué quiere cada personaje y qué contradicción concreta lo deja en evidencia.",
        "Diálogo motivado: pedir, ocultar, exigir, evitar o conseguir algo. Nora no existe solo para preguntar y Milo explicar.",
        "La acción o respuesta final revela otra lectura del mismo conflicto. Evitar una metáfora nueva que requiera explicación.",
        "Voseo y sintaxis porteña naturales. Barrios, jerga o puteadas no sustituyen el gag: debe funcionar sin el insulto.",
        "Resolver el diálogo antes de repartirlo en fuentes. Variar cantidad de turnos según la situación; no rellenar clips.",
        "Cada oración debe oírse completa en el master, incluyendo inicio, final y remate. Acortar o redistribuir texto cuando no quepa; verificar audio real, no solo captions o intención del prompt.",
        "Conservar el absurdo cuando tenga causa o consecuencia clara. No añadir objetos o transformaciones como decoración del remate.",
        "Las referencias orientan mecanismos generales; no copiar diálogos, personas, voces, personajes ni muletillas ajenas.",
    ],
}


class ReviewBlocked(Exception):
    """A new review cannot proceed; an already approved version stays intact."""


def guidance_for_run(settings, run) -> dict:
    if (run.data.get("exclude_from_learning") is True
            and style_for_run(settings, run.data).style_id == "retro-caba-30"):
        return deepcopy(CABA_GUIDANCE)
    return {}


def needs_editorial_revision(settings, run) -> bool:
    guide = guidance_for_run(settings, run)
    return bool(guide and run.data.get("storyboard") and run.status not in ("ready", "published")
                and run.data.get("storyboard_editorial_version") != guide["version"])


def human_objective(run) -> dict:
    """The same human objective reaches the director and the independent critic."""
    return deepcopy(run.data.get("active_human_feedback", {"ids": [], "comments": []}))


def batch_feedback_observations(store: Store, run) -> dict:
    """Subjective cross-piece notes, never claims of quality, orders, or metrics."""
    batch_id = run.data.get("batch_id")
    if run.data.get("exclude_from_learning") is not True or not batch_id:
        return {}
    with Session(store.engine) as session:
        comments = list(session.scalars(select(Feedback).join(Run, Feedback.run_id == Run.id).where(
            Feedback.mode == store.settings.mode, Run.mode == store.settings.mode,
            Feedback.run_id != run.id, Run.data["batch_id"].as_string() == batch_id,
            Run.data["exclude_from_learning"].as_boolean().is_(True),
        ).order_by(Feedback.created_at.desc(), Feedback.id.desc()).limit(6)))
    return {"scope": "Opiniones subjetivas sobre otros originales de este lote; no son órdenes ni métricas.",
            "observations": [{"feedback_id": item.id, "original_id": item.run_id,
                              "comment": item.comment[:600], "truncated": len(item.comment) > 600}
                             for item in comments]}


def provider_hold_reason(store: Store, run) -> str | None:
    key = run.data.get("batch_ledger_key")
    if not key:
        return None
    with Session(store.engine) as session:
        hold = session.get(Control, 1).schedule.get("editorial_batch_holds", {}).get(key, {})
    if hold.get("status") == "active":
        return "El lote está detenido por cuota del proveedor; verificar cupo y levantar el bloqueo explícitamente"
    return None


def remaining_budget(store: Store, run) -> Decimal:
    """Read the same persisted commitments as reserve(), including failed calls."""
    with Session(store.engine) as session:
        operations = list(session.scalars(select(Operation).where(Operation.run_id == run.id)))
        committed = sum((op.spent + op.reserved for op in operations), Decimal(0))
        limits = [store.budget(session)["available"], store.settings.candidate_budget - committed]
        key = run.data.get("batch_ledger_key")
        if key:
            batch = session.get(Control, 1).schedule.get("editorial_batches", {}).get(key)
            if not batch or run.id not in batch["run_ids"] or batch["mode"] != store.settings.mode:
                return Decimal(0)
            batch_ops = session.scalars(select(Operation).where(Operation.run_id.in_(batch["run_ids"])))
            total = sum((op.spent + op.reserved for op in batch_ops), Decimal(0))
            limits.extend([Decimal(batch["piece_limit_usd"]) - committed,
                           Decimal(batch["max_cost_usd"]) - total])
        return max(Decimal(0), min(limits))


def version_snapshot(run) -> dict:
    fields = ("storyboard_revision", "quality_attempt", "storyboard", "policy", "quality",
              "technical", "video_path", "scene_paths", "scene_versions", "scene_generation_revision",
              "storyboard_editorial_version", "active_human_feedback")
    return {"title": run.title, "status": run.status, "saved_at": now().isoformat(),
            **{key: deepcopy(run.data.get(key)) for key in fields}}


def _block(store, run, ids, reason):
    if ids:
        store.update_feedback_status(ids, "blocked", blocked_reason=reason)
    request = run.data.get("feedback_revision", {})
    store.update_run(run.id, data={"feedback_revision": {**request, "state": "blocked",
                                                         "feedback_ids": ids, "reason": reason}})
    store.audit(run.id, "feedback_blocked", reason)
    raise ReviewBlocked(reason)


def prepare_review(store: Store, run, *, prior_status: str) -> None:
    """Called under the run lease. Preparation survives restarts before inference."""
    request = run.data.get("feedback_revision", {})
    if request.get("state") in ("prepared", "drafted"):
        return
    context = store.feedback_context(run.id)
    pending = context["pending"]
    guide = guidance_for_run(store.settings, run)
    # claim() already changed the status; evaluate the original readiness.
    previous = deepcopy(run)
    previous.status = prior_status
    refresh = needs_editorial_revision(store.settings, previous)
    if not pending and not refresh:
        return
    ids = [item["id"] for item in pending]
    revision = max(run.data.get("revision", 0), run.data.get("storyboard_revision") or 0)
    previous_call = store.operation(f"{run.id}:storyboard:{revision}")
    if run.data.get("storyboard") or previous_call:
        revision += 1
    if revision > store.settings.max_creative_revisions:
        _block(store, run, ids, "Se agotaron las dos revisiones creativas; no se reinician con feedback nuevo")
    versions = dict(run.data.get("scene_versions", {}))
    generated = set()
    with Session(store.engine) as session:
        operations = list(session.scalars(select(Operation).where(Operation.run_id == run.id)))
    if any(op.status in ("submitted", "unknown") for op in operations):
        _block(store, run, ids, "Hay operaciones pagadas de resultado incierto; reconciliarlas antes de crear otra revisión")
    for operation in operations:
        if operation.kind != "video":
            continue
        parts = operation.key.removeprefix(f"{run.id}:scene:").split(":")
        if operation.key.startswith(f"{run.id}:scene:") and len(parts) >= 2:
            index, attempt = parts[:2]
            if index.isdigit() and attempt.isdigit():
                generated.add(index)
                versions[index] = max(versions.get(index, 0), int(attempt))
    generated.update(str(index) for index, _ in enumerate(run.data.get("scene_paths", [])))
    if any(versions.get(index, 0) >= store.settings.max_scene_regenerations for index in generated):
        _block(store, run, ids, "Una escena agotó sus dos regeneraciones; el feedback no reinicia ese límite")
    # Cheapest legal film: 10 generated seconds, one clip, plus three creative calls.
    # A second bound checks the actual new board before any video is generated.
    if remaining_budget(store, run) < Decimal("1.50"):
        _block(store, run, ids, "El presupuesto restante no cubre una nueva revisión completa; se conserva la versión anterior")
    for index in generated:
        versions[index] = versions.get(index, 0) + 1
    snapshot = version_snapshot(previous)
    history = list(run.data.get("version_history", []))
    if run.data.get("storyboard"):
        history.append(snapshot)
    changes = {
        "revision": revision, "version_history": history,
        "active_human_feedback": {"ids": ids, "comments": pending},
        "feedback_revision": {"state": "prepared", "revision": revision, "feedback_ids": ids,
            "source": "human_feedback" if ids else "editorial_guidance", "prepared_at": now().isoformat(),
            "prior_status": prior_status, "next_scene_versions": versions},
    }
    if guide:
        changes["editorial_guidance"] = guide
    if prior_status == "ready" and run.data.get("quality") and run.data.get("video_path"):
        changes["approved_version"] = snapshot
    store.update_run(run.id, data=changes)
    store.audit(run.id, "feedback_prepared", f"Revisión {revision}; comentarios {','.join(ids) or 'guía editorial'}")


def accept_review_board(store: Store, run, board: Storyboard, revision: int) -> dict:
    """Return draft fields only after feasibility; applied never means approved."""
    request = run.data.get("feedback_revision", {})
    if request.get("state") != "prepared" or request.get("revision") != revision:
        return {}
    maximum = sum((Decimal(scene.duration_seconds) * Decimal("0.08") + Decimal("0.10")
                   for scene in board.scenes), Decimal("0.40"))  # policy + critic; director already reserved/charged
    if remaining_budget(store, run) < maximum:
        store.update_run(run.id, data={"blocked_feedback_draft": {"storyboard_revision": revision,
            "storyboard": board.model_dump(mode="json"), "required_remaining_usd": str(maximum)}})
        _block(store, run, request["feedback_ids"],
               "El nuevo borrador excede el presupuesto restante de producción y evaluación; no se generan escenas")
    return {"feedback_revision": {**request, "state": "drafted"},
            "scene_generation_revision": revision, "scene_versions": request["next_scene_versions"],
            "quality_attempt": run.data.get("quality_attempt", 0) + (1 if run.data.get("quality") else 0),
            "scene_paths": [], "video_path": None, "quality": None, "policy": None,
            "technical": None, "media_error": False}


def mark_feedback_applied(store: Store, run) -> None:
    request = run.data.get("feedback_revision", {})
    if request.get("state") == "drafted" and request.get("feedback_ids"):
        # Policy may request another screenplay after the human request was
        # already incorporated. Preserve that first application, not the newest
        # revision, and recover safely if a restart followed the event commit.
        context = store.feedback_context(run.id)
        pending = {item["id"] for item in context["pending"]}
        ids = [identifier for identifier in request["feedback_ids"] if identifier in pending]
        if ids:
            store.update_feedback_status(ids, "applied", applied_revision=run.data["storyboard_revision"])
        if "applied_revision" not in request:
            applied = [item["applied_revision"] for item in context["applied"]
                       if item["id"] in request["feedback_ids"]]
            revision = min(applied) if applied else run.data["storyboard_revision"]
            store.update_run(run.id, data={"feedback_revision": {**request, "applied_revision": revision}})

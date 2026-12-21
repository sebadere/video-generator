"""Versioned editorial comments, without production or publishing side effects."""
import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Audit, Control, Feedback, FeedbackEvent, Run, utc

if TYPE_CHECKING:
    from .db import Store


class FeedbackVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    storyboard_revision: int | None = Field(default=None, ge=0, strict=True)
    quality_attempt: int | None = Field(default=None, ge=0, strict=True)
    video_path: str | None = Field(default=None, max_length=4096)
    video_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comment: str = Field(min_length=1, max_length=4000)
    expected_version: FeedbackVersion

    @field_validator("comment", mode="before")
    @classmethod
    def trim_comment(cls, value):
        return value.strip() if isinstance(value, str) else value


class FeedbackVersionConflict(ValueError):
    pass


def _same_mode_run(store: "Store", session: Session, run_id: str) -> Run:
    run = session.get(Run, run_id)
    if run is None or run.mode != store.settings.mode:
        raise KeyError(run_id)
    return run


def visible_data(run: Run) -> dict:
    approved = run.data.get("approved_version")
    if run.status not in ("ready", "published") and isinstance(approved, dict) and approved.get("video_path"):
        return approved
    return run.data


def visible_video_path(store: "Store", run: Run) -> Path | None:
    """Resolve only registered files under the run-artifact root, including symlinks."""
    raw = visible_data(run).get("video_path")
    if not isinstance(raw, str) or not raw:
        return None
    path = Path(raw).resolve()
    if not path.is_relative_to((store.settings.data_dir / "runs").resolve()) or not path.is_file():
        return None
    return path


def _version(store: "Store", run: Run) -> dict:
    data = visible_data(run)
    path = visible_video_path(store, run)
    digest = None
    if path:
        hasher = hashlib.sha256()
        with path.open("rb") as file:
            for chunk in iter(lambda: file.read(1024*1024), b""):
                hasher.update(chunk)
        digest = hasher.hexdigest()
    version = {"video_path": str(path) if path else None, "video_sha256": digest}
    for name in ("storyboard_revision", "quality_attempt"):
        value = data.get(name)
        version[name] = value if type(value) is int and value >= 0 else None
    return FeedbackVersion.model_validate(version).model_dump(mode="json")


def feedback_version(store: "Store", run_id: str) -> dict:
    with Session(store.engine) as session:
        return _version(store, _same_mode_run(store, session, run_id))


def _history(store: "Store", session: Session, run_id: str) -> list[dict]:
    _same_mode_run(store, session, run_id)
    comments = list(session.scalars(select(Feedback).where(Feedback.run_id == run_id,
        Feedback.mode == store.settings.mode).order_by(Feedback.created_at.desc(), Feedback.id.desc())))
    events = list(session.scalars(select(FeedbackEvent).where(FeedbackEvent.feedback_id.in_([c.id for c in comments]),
        FeedbackEvent.mode == store.settings.mode).order_by(FeedbackEvent.id)))
    current = {event.feedback_id: event for event in events}
    history = []
    for comment in comments:
        event = current.get(comment.id)
        history.append({"id": comment.id, "run_id": comment.run_id, "mode": comment.mode,
            "comment": comment.comment, "version": comment.version,
            "created_at": utc(comment.created_at).isoformat(),
            "status": event.status if event else "pending",
            "blocked_reason": event.blocked_reason if event else None,
            "applied_revision": event.applied_revision if event else None,
            "status_changed_at": utc(event.created_at).isoformat() if event else utc(comment.created_at).isoformat()})
    return history


def add_feedback(store: "Store", run_id: str, comment: str, expected_version: dict) -> dict:
    request = FeedbackRequest(comment=comment, expected_version=expected_version)
    with store.transaction() as session:
        run = _same_mode_run(store, session, run_id)
        version = _version(store, run)
        if request.expected_version.model_dump(mode="json") != version:
            raise FeedbackVersionConflict("El video cambió; revisá la versión actual antes de guardar")
        item = Feedback(run_id=run_id, mode=store.settings.mode, comment=request.comment, version=version)
        session.add(item)
        session.flush()
        session.add(FeedbackEvent(feedback_id=item.id, mode=store.settings.mode, status="pending"))
        session.add(Audit(run_id=run_id, stage="feedback_saved",
            message="Comentario editorial guardado para una próxima revisión; el video actual se conserva"))
        identifier = item.id
    return next(item for item in list_feedback(store, run_id) if item["id"] == identifier)


def list_feedback(store: "Store", run_id: str, *, limit: int = 100) -> list[dict]:
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("Límite de historial inválido")
    with Session(store.engine) as session:
        return _history(store, session, run_id)[:limit]


def feedback_state(store: "Store", run_id: str) -> dict:
    with Session(store.engine) as session:
        run = _same_mode_run(store, session, run_id)
        history = _history(store, session, run_id)
        control = session.get(Control, 1)
        hold = control.schedule.get("editorial_batch_holds", {}).get(run.data.get("batch_ledger_key"), {})
        blockers = []
        if control.paused:
            blockers.append({"code": "factory_paused", "message": "La fábrica está pausada; podés guardar tu opinión"})
        if hold.get("status") == "active":
            blockers.append({"code": "provider_quota", "message": "La revisión espera cupo del proveedor"})
        if run.status == "ready" and (run.data.get("storyboard_revision") or 0) >= store.settings.max_creative_revisions:
            blockers.append({"code": "creative_limit", "message": "Esta pieza ya usó sus revisiones de guion. Tu opinión queda en el historial"})
        return {"run_id": run_id, "version": _version(store, run), "latest": history[0] if history else None,
            "history": history[:100], "total_count": len(history), "has_more": len(history) > 100,
            "pending_count": sum(item["status"] == "pending" for item in history),
            "iteration_blockers": blockers}


def feedback_context(store: "Store", run_id: str) -> dict:
    with Session(store.engine) as session:
        history = _history(store, session, run_id)
    pending = [item for item in reversed(history) if item["status"] == "pending"]
    selected, characters = [], 0
    for item in pending:
        if len(selected) == 10 or characters + len(item["comment"]) > 12000:
            break
        selected.append({key: item[key] for key in ("id", "comment", "version")})
        characters += len(item["comment"])
    return {"pending": selected, "omitted_pending_count": len(pending)-len(selected),
        "applied": [{key: item[key] for key in ("id", "applied_revision", "version")}
                    for item in history if item["status"] == "applied"][:10],
        "blocked": [{key: item[key] for key in ("id", "blocked_reason", "version")}
                    for item in history if item["status"] == "blocked"][:10]}


def update_feedback_status(store: "Store", ids: list[str], status: str, blocked_reason: str | None = None,
                           applied_revision: int | None = None) -> None:
    if status not in ("pending", "applied", "blocked"):
        raise ValueError("Estado de feedback inválido")
    if status == "blocked" and (not isinstance(blocked_reason, str) or not blocked_reason.strip()):
        raise ValueError("Un bloqueo de feedback necesita motivo")
    if blocked_reason and len(blocked_reason) > 1000:
        raise ValueError("Motivo de bloqueo demasiado largo")
    if status == "applied" and (type(applied_revision) is not int or applied_revision < 0):
        raise ValueError("Aplicar feedback requiere una revisión persistida")
    with store.transaction() as session:
        for identifier in dict.fromkeys(ids):
            item = session.get(Feedback, identifier)
            if item is None or item.mode != store.settings.mode:
                raise KeyError(identifier)
            run = _same_mode_run(store, session, item.run_id)
            event = session.scalar(select(FeedbackEvent).where(FeedbackEvent.feedback_id == identifier)
                                   .order_by(FeedbackEvent.id.desc()).limit(1))
            current = event.status if event else "pending"
            if current == status:
                if status == "pending":
                    continue
                if status == "applied":
                    if event.applied_revision == applied_revision:
                        continue
                    raise ValueError("Feedback ya aplicado en otra revisión")
                if event.blocked_reason == blocked_reason.strip():
                    continue
            if current == "applied":
                raise ValueError("Un comentario aplicado no puede volver a pendiente")
            if status == "applied":
                source_revision = item.version.get("storyboard_revision")
                source_revision = source_revision if type(source_revision) is int else -1
                if (not run.data.get("storyboard") or run.data.get("storyboard_revision") != applied_revision
                        or applied_revision <= source_revision):
                    raise ValueError("La revisión que aplica el feedback no está persistida o no es posterior")
            session.add(FeedbackEvent(feedback_id=identifier, mode=store.settings.mode, status=status,
                blocked_reason=blocked_reason.strip() if status == "blocked" else None,
                applied_revision=applied_revision if status == "applied" else None))

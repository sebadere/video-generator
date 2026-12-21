"""Import an already generated Flow master, retaining its credit receipt and independent review."""
import hashlib
import os
import shutil
import tempfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .batch import batch_lock, batch_report
from .contracts import CreativeBrief, QualityReport, Scene, Storyboard
from .db import Audit, Control, Operation, Run, Store, now
from .editorial import guidance_for_run, version_snapshot
from .media import MediaRenderer


class FlowReview(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    position: int = Field(ge=6, le=20)
    original_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    asset_id: str = Field(min_length=1, max_length=512)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    model: str = Field(min_length=1, max_length=100)
    flow_credits: int = Field(strict=True, ge=0)
    title: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=12000)
    reviewer: str = Field(min_length=1, max_length=150)
    visual_evidence: str = Field(min_length=1, max_length=1500)
    heard_dialogue: str = Field(min_length=1, max_length=1500)
    ending_observed: str = Field(min_length=1, max_length=1000)
    complete_dialogue: bool = Field(strict=True)
    quality: QualityReport


def _digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


async def import_flow(store: Store, batch_id: str, video: Path, review: FlowReview, *, apply: bool):
    """Offline check by default. Only --apply records the result or exposes an approved master."""
    video = video.resolve(strict=True)
    if video.suffix.lower() != ".mp4" or _digest(video) != review.sha256:
        raise ValueError("La revisión debe corresponder al MP4 exacto por SHA256")
    technical = await MediaRenderer(store.settings).check(video)
    quality = review.quality.model_copy(deep=True)
    quality.technical_passed = quality.technical_passed and technical["passed"]
    approved = review.complete_dialogue and quality.passed
    result = {"position": review.position, "original_id": review.original_id, "passed": approved,
              "technical": technical, "flow_credits": review.flow_credits, "applied": apply}
    with batch_lock(store, batch_id):
        with store.transaction() as session:
            key = f"{store.settings.mode}:{batch_id}"
            record = session.get(Control, 1).schedule.get("editorial_batches", {}).get(key)
            if not record or record["run_ids"][review.position - 1] != review.original_id:
                raise ValueError("La posición y el original no corresponden al lote")
            runs = list(session.scalars(select(Run).where(Run.id.in_(record["run_ids"]))))
            run = next(r for r in runs if r.id == review.original_id)
            if not run.data.get("generation_only") or run.mode != store.settings.mode:
                raise ValueError("Solo se admite un original editorial del modo activo")
            receipt = review.model_dump(mode="json")
            for candidate in runs:
                for item in candidate.data.get("flow_attempts", []):
                    if item["asset_id"] == review.asset_id or item["sha256"] == review.sha256:
                        if candidate.id != run.id or item["review"] != receipt:
                            raise ValueError("El archivo o asset ya tiene una revisión registrada")
                        if apply and item["passed"]:
                            existing = Path(item["master_path"])
                            if not existing.is_file() or _digest(existing) != review.sha256:
                                raise ValueError("Restaurar el master importado antes de exportar")
                        result["already_recorded"] = True
            if not result.get("already_recorded"):
                if run.status not in ("blocked", "queued", "batch_pending") or run.lease_until:
                    raise ValueError("La pieza ya fue aprobada, descartada o tiene un trabajo en curso")
                operations = list(session.scalars(select(Operation).where(Operation.run_id == run.id)))
                if any(op.kind in ("video", "image") and op.status in ("reserved", "submitted", "unknown")
                       for op in operations):
                    raise ValueError("Hay una generación audiovisual pendiente de conciliación")
                old = run.data
                revision = max(old.get("revision") or 0, old.get("storyboard_revision") or 0)
                if old.get("storyboard") or any(op.kind == "director" for op in operations):
                    revision += 1
                versions = dict(old.get("scene_versions", {}))
                for op in operations:
                    if op.kind == "video" and op.key.startswith(f"{run.id}:scene:"):
                        parts = op.key.split(":")
                        if len(parts) >= 4 and parts[2].isdigit() and parts[3].isdigit():
                            versions[parts[2]] = max(versions.get(parts[2], 0), int(parts[3]))
                attempts = list(old.get("flow_attempts", []))
                previous_source = "0" in versions or bool(old.get("scene_paths"))
                attempt = versions.get("0", 0) + int(previous_source) + len(attempts)
                if revision > store.settings.max_creative_revisions or attempt > store.settings.max_scene_regenerations:
                    raise ValueError("El original agotó sus revisiones o regeneraciones permitidas")
                if not apply:
                    return result
                entry = {"asset_id": review.asset_id, "sha256": review.sha256, "flow_credits": review.flow_credits,
                         "review": receipt, "technical": technical, "passed": approved, "recorded_at": now().isoformat()}
                data = {**old, "flow_attempts": [*attempts, entry]}
                if approved:
                    duration = round(technical["duration_seconds"])
                    if not 10 <= duration <= 15:
                        raise ValueError("La importación de toma única requiere un clip de 10 a 15 segundos")
                    style = old["style_profile"]
                    board = Storyboard(brief=CreativeBrief(title=review.title, premise=review.visual_evidence,
                        tone=run.tone, family=run.family, hook_variant=run.hook_variant, hook=review.visual_evidence,
                        punchline=review.ending_observed, hypothesis="Evaluar el remate en una toma con frase completa",
                        original_characters=style["original_characters"], style=style["visual_style"]),
                        character_prompt=style["character_reference_prompt"], caption=review.title,
                        scenes=[Scene(index=0, duration_seconds=duration, visual_prompt=review.prompt,
                                      audio_prompt=review.heard_dialogue)])
                    target_dir = (store.settings.data_dir / "runs" / run.id).resolve()
                    target_dir.mkdir(parents=True, exist_ok=True)
                    target = target_dir / f"flow-{review.sha256}.mp4"
                    with tempfile.NamedTemporaryFile(dir=target_dir, delete=False) as file:
                        temporary = Path(file.name)
                        try:
                            with video.open("rb") as source:
                                shutil.copyfileobj(source, file)
                            file.flush()
                            if _digest(temporary) != review.sha256:
                                raise ValueError("El video cambió después de la revisión")
                            os.replace(temporary, target)
                        finally:
                            temporary.unlink(missing_ok=True)
                    entry["master_path"] = str(target)
                    history = list(old.get("version_history", []))
                    if old.get("storyboard"):
                        history.append(version_snapshot(run))
                    guide = guidance_for_run(store.settings, run)
                    data.update({"version_history": history, "revision": revision, "storyboard_revision": revision,
                        "storyboard": board.model_dump(mode="json"), "video_path": str(target),
                        "scene_paths": [str(target)], "scene_versions": {**versions, "0": attempt},
                        "quality_attempt": (old.get("quality_attempt") or 0) + len(attempts),
                        "scene_generation_revision": revision, "policy": quality.policy.model_dump(mode="json"),
                        "technical": technical, "quality": quality.model_dump(mode="json"),
                        "models": {**old.get("models", {}), "video": review.model, "video_provider": "Google Flow"},
                        "storyboard_editorial_version": guide.get("version"), "editorial_guidance": guide})
                    run.title, run.status, run.error = review.title, "ready", None
                run.data = data
                if approved:
                    run.data = {**data, "approved_version": version_snapshot(run)}
                session.add(Audit(run_id=run.id, stage="flow_review",
                    message=f"Flow, posición {review.position}, {review.flow_credits} créditos, "
                            f"SHA256 {review.sha256}, " + ("aprobado" if approved else "requiere corrección")))
        if apply and approved:
            batch_report(store, batch_id, record["run_ids"])
    return result

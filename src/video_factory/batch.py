"""Explicit editorial batches: persisted identity, bounded spending, local exports.

The batch owns its jobs; the calendar worker never starts or publishes them.
All paid work still goes through Pipeline, Store.reserve and its quality gates.
"""
import asyncio
import fcntl
import hashlib
import html
import json
import logging
import re
import shutil
import tempfile
from collections import Counter
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .config import Settings
from .contracts import Family, QualityReport, StyleProfile
from .db import Audit, BudgetExceeded, Control, Operation, Run, Store, now, utc
from .editorial import needs_editorial_revision
from .media import MediaRenderer
from .style import style_digest
from .workflow import Pipeline


class Dialogue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    speaker: str = Field(min_length=1, max_length=60)
    text: str = Field(min_length=1, max_length=220)


class EditorialItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int = Field(ge=0, le=20)
    title: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=100)
    premise: str = Field(min_length=1, max_length=3000)
    dialogue: list[Dialogue] = Field(min_length=1, max_length=8)
    visual_hook: str = Field(min_length=1, max_length=3000)
    punchline: str = Field(min_length=1, max_length=1000)
    setting: str = Field(min_length=1, max_length=1000)
    family: Family


def load_manifest(path: Path) -> list[EditorialItem]:
    payload = json.loads(path.read_text())
    if isinstance(payload, dict):
        payload = payload.get("items", payload.get("videos"))
    if not isinstance(payload, list) or len(payload) != 20:
        raise ValueError("El lote debe contener exactamente 20 piezas editoriales")
    items = sorted([EditorialItem.model_validate(item) for item in payload], key=lambda item: item.index)
    if [item.index for item in items] not in [list(range(20)), list(range(1, 21))]:
        raise ValueError("Los índices deben ser únicos y consecutivos: 0–19 o 1–20")
    if len({item.title.casefold().strip() for item in items}) != 20:
        raise ValueError("Los títulos del lote deben ser distintos")
    return items


def _fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def _batch_key(batch_id: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", batch_id):
        raise ValueError("Identificador de lote inválido")
    return batch_id


def _atomic_text(path: Path, value: str) -> None:
    # A read-only report command can run while the producer finishes a piece.
    # Unique staging files avoid the two processes racing over one *.tmp path.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".report-", delete=False) as file:
        file.write(value)
        temporary = Path(file.name)
    temporary.replace(path)


def prepare_batch(store: Store, batch_id: str, items: list[EditorialItem], profile: StyleProfile,
                  manifest_path: Path, *, max_cost: Decimal = Decimal("80")) -> list[str]:
    batch_id = _batch_key(batch_id)
    if len(items) != 20 or not Decimal("0") < max_cost <= Decimal("80"):
        raise ValueError("Se requieren 20 piezas y un límite de lote de hasta USD 80")
    input_hash = _fingerprint([item.model_dump(mode="json") for item in items])
    profile_hash = style_digest(profile)
    ids = [hashlib.sha256(f"{store.settings.mode}:{batch_id}:{i}".encode()).hexdigest()[:32]
           for i in range(20)]
    record = {"id": batch_id, "mode": store.settings.mode, "manifest_sha256": input_hash,
              "style_sha256": profile_hash, "max_cost_usd": str(max_cost),
              "piece_limit_usd": "4", "run_ids": ids, "generation_only": True}
    key = f"{store.settings.mode}:{batch_id}"
    with store.transaction() as session:
        control = session.get(Control, 1)
        batches = dict(control.schedule.get("editorial_batches", {}))
        if key in batches:
            if batches[key] != record:
                raise ValueError("El lote existente tiene otro manifiesto, estilo o límite; no se reemplaza")
            if any(session.get(Run, run_id) is None for run_id in ids):
                raise ValueError("Falta una pieza del lote persistido; restaurar datos antes de continuar")
            return ids
        if any(session.get(Run, run_id) for run_id in ids):
            raise ValueError("IDs de lote ocupados sin manifiesto persistido")
        existing = list(session.scalars(select(Run).where(Run.mode == store.settings.mode)))
        next_ordinal = min([0, *(run.ordinal for run in existing)]) - 1
        for position, (run_id, item) in enumerate(zip(ids, items, strict=True)):
            assignment = {"tone": "irreverent", "family": item.family,
                          "hook_variant": "calibration", "experiment_phase": "editorial"}
            topic = ("Lote editorial solicitado por el usuario: humor más picante para adultos de unos "
                     "30 años de CABA, programación, tecnología, inversiones, entrenamiento y negocios. "
                     "Español rioplatense natural, voseo, sarcasmo adulto y puteadas cuando sumen al remate. "
                     "Respetar la premisa y el remate del borrador; optimizar la puesta en escena y el ritmo. "
                     "No formular consejos financieros reales ni afirmar cotizaciones actuales. "
                     "Datos del borrador propio: " + json.dumps(item.model_dump(mode="json"), ensure_ascii=False))
            session.add(Run(id=run_id, mode=store.settings.mode, ordinal=next_ordinal-position,
                status="batch_pending", topic=topic, title=item.title, tone="irreverent",
                family=item.family, hook_variant="calibration", data={
                    "assignment": assignment, "exclude_from_learning": True, "generation_only": True,
                    "batch_id": batch_id, "batch_position": position+1, "batch_ledger_key": key,
                    "draft_source": str(manifest_path), "editorial_draft": item.model_dump(mode="json"),
                    "style_profile": profile.model_dump(mode="json"), "style_profile_sha256": profile_hash,
                }))
            session.add(Audit(run_id=run_id, stage="batch_pending",
                message=f"Lote editorial {batch_id}, pieza {position+1}/20; tono solicitado, fuera del experimento"))
        batches[key] = record
        control.schedule = {**control.schedule, "editorial_batches": batches}
    return ids


@contextmanager
def batch_lock(store: Store, batch_id: str):
    directory = store.settings.data_dir / "batches" / _batch_key(batch_id)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "runner.lock").open("a") as lockfile:
        try:
            fcntl.flock(lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("El lote ya tiene un ejecutor activo") from None
        connection = None
        advisory_key = int.from_bytes(hashlib.sha256(
            f"factory-batch:{store.settings.mode}:{batch_id}".encode()).digest()[:8], "big", signed=True)
        try:
            if store.engine.dialect.name == "postgresql":
                connection = store.engine.connect()
                acquired = connection.execute(text("SELECT pg_try_advisory_lock(:key)"),
                                              {"key": advisory_key}).scalar()
                connection.commit()
                if not acquired:
                    raise ValueError("El lote ya tiene un ejecutor activo en PostgreSQL")
            yield
        finally:
            if connection is not None:
                try:
                    connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": advisory_key})
                    connection.commit()
                finally:
                    connection.close()
            fcntl.flock(lockfile, fcntl.LOCK_UN)


class SerialMontageRenderer(MediaRenderer):
    def __init__(self, settings: Settings):
        super().__init__(settings)
        self._assembly_lock = asyncio.Lock()

    async def assemble(self, *args, **kwargs):
        async with self._assembly_lock:
            return await super().assemble(*args, **kwargs)


PROVIDER_HOLD_MESSAGE = (
    "El proveedor informó un límite de cuota o capacidad; el lote está detenido. "
    "Verificar el cupo disponible y revisar las operaciones antes de continuar."
)


def _is_quota_diagnostic(diagnostic: dict) -> bool:
    return (
        diagnostic.get("category") == "quota"
        or diagnostic.get("provider_code") == "RESOURCE_EXHAUSTED"
        or diagnostic.get("http_status") in (402, 429)
    )


def _is_quota_operation(operation: Operation) -> bool:
    return operation.status != "completed" and _is_quota_diagnostic((operation.result or {}).get("error", {}))


def detect_provider_hold(store: Store, batch_id: str, run_ids: list[str]) -> dict:
    """Persist a hold from structured errors; never infer a quota reset from time."""
    key = f"{store.settings.mode}:{batch_id}"
    with store.transaction() as session:
        control = session.get(Control, 1)
        holds = dict(control.schedule.get("editorial_batch_holds", {}))
        previous = holds.get(key, {})
        if previous.get("status") == "active":
            return previous
        acknowledged = set(previous.get("acknowledged_operation_ids", []))
        operations = list(session.scalars(select(Operation).where(Operation.run_id.in_(run_ids))
                                         .order_by(Operation.created_at)))
        trigger = next((op for op in operations if op.id not in acknowledged and _is_quota_operation(op)), None)
        acknowledged_errors = previous.get("acknowledged_run_errors", {})
        runs = list(session.scalars(select(Run).where(Run.id.in_(run_ids))))
        trigger_run = next((run for run in runs if _is_quota_diagnostic(run.data.get("last_error", {}))
            and run.data.get("last_error_at")
            and acknowledged_errors.get(run.id) != run.data["last_error_at"]), None)
        if trigger is None and trigger_run is None:
            return previous
        diagnostic = (trigger.result or {}).get("error", {}) if trigger else trigger_run.data["last_error"]
        run_id = trigger.run_id if trigger else trigger_run.id
        hold = {"status": "active", "reason": "provider_quota", "message": PROVIDER_HOLD_MESSAGE,
                "detected_at": now().isoformat(), "trigger_operation_id": trigger.id if trigger else None,
                "run_id": run_id, "model": trigger.model if trigger else None,
                "acknowledged_operation_ids": sorted(acknowledged),
                "acknowledged_run_errors": acknowledged_errors}
        if diagnostic.get("provider_code") == "RESOURCE_EXHAUSTED":
            hold["provider_code"] = "RESOURCE_EXHAUSTED"
        if diagnostic.get("http_status") in (402, 429):
            hold["http_status"] = diagnostic["http_status"]
        holds[key] = hold
        control.schedule = {**control.schedule, "editorial_batch_holds": holds}
        session.add(Audit(run_id=run_id, stage="batch_provider_hold", message=PROVIDER_HOLD_MESSAGE))
        return hold


def clear_provider_hold(store: Store, batch_id: str, run_ids: list[str]) -> None:
    """Explicit operator action after verifying capacity; does not retry failures.

    Acknowledging existing failures prevents them from reopening the same hold.
    New failures always reopen it. Reservations and the global pause are untouched.
    """
    key = f"{store.settings.mode}:{_batch_key(batch_id)}"
    with store.transaction() as session:
        control = session.get(Control, 1)
        record = control.schedule.get("editorial_batches", {}).get(key)
        if not record or record["run_ids"] != run_ids:
            raise ValueError("El lote no tiene un manifiesto persistido válido")
        holds = dict(control.schedule.get("editorial_batch_holds", {}))
        previous = holds.get(key, {})
        operations = list(session.scalars(select(Operation).where(Operation.run_id.in_(run_ids))))
        acknowledged = set(previous.get("acknowledged_operation_ids", []))
        acknowledged.update(op.id for op in operations if _is_quota_operation(op))
        acknowledged_errors = dict(previous.get("acknowledged_run_errors", {}))
        for run_id in run_ids:
            run = session.get(Run, run_id)
            if _is_quota_diagnostic(run.data.get("last_error", {})) and run.data.get("last_error_at"):
                acknowledged_errors[run_id] = run.data["last_error_at"]
        holds[key] = {**previous, "status": "cleared", "cleared_at": now().isoformat(),
                      "acknowledged_operation_ids": sorted(acknowledged),
                      "acknowledged_run_errors": acknowledged_errors,
                      "clear_basis": "operator_verified_provider_capacity"}
        control.schedule = {**control.schedule, "editorial_batch_holds": holds}
        for run_id in run_ids:
            run = session.get(Run, run_id)
            uncertain = any(op.run_id == run_id and op.status in ("submitted", "unknown", "failed")
                            for op in operations)
            # Only jobs waiting before a new reservation become pending again.
            # Failed/ambiguous operations require their own explicit reconciliation.
            if run.status == "blocked" and run.data.get("provider_hold_wait") and not uncertain:
                run.status, run.error = "batch_pending", None
                run.data = {**run.data, "provider_hold_wait": False}
        session.add(Audit(stage="batch_provider_hold_cleared",
            message=f"Lote {batch_id}: operador confirmó cupo disponible; reservas y fallos conservados"))


class QuotaAwareStore(Store):
    """Shared by the concurrent pipelines; stops their next paid reservation."""

    def __init__(self, store: Store, batch_id: str, run_ids: list[str]):
        # Reuse the existing engine/ledger; do not initialize another database.
        self.settings, self.engine = store.settings, store.engine
        self.batch_id, self.run_ids = batch_id, run_ids

    def reserve(self, key, run_id, kind, amount, model=""):
        hold = detect_provider_hold(self, self.batch_id, self.run_ids)
        if hold.get("status") == "active":
            if run_id in self.run_ids:
                self.update_run(run_id, data={"provider_hold_wait": True})
            raise BudgetExceeded(PROVIDER_HOLD_MESSAGE)
        return super().reserve(key, run_id, kind, amount, model)

    def operation_unknown(self, key, error=None):
        super().operation_unknown(key, error)
        # Store has already preserved the provider operation ID and its charge.
        detect_provider_hold(self, self.batch_id, self.run_ids)


def _approved_export_source(store: Store, run: Run) -> tuple[dict | None, Path | None, bool]:
    """A revision in progress must not replace the last independently approved film."""
    candidates = []
    if run.status in ("ready", "published"):
        candidates.append((run.data, False))
    previous = run.data.get("approved_version")
    if isinstance(previous, dict):
        candidates.append((previous, True))
    for version, preserved in candidates:
        try:
            approved = (QualityReport.model_validate(version.get("quality")).passed
                        and bool((version.get("technical") or {}).get("passed")))
        except ValueError:
            approved = False
        raw_path = version.get("video_path")
        if not approved or not isinstance(raw_path, str) or not raw_path:
            continue
        source = Path(raw_path).resolve()
        if source.is_relative_to((store.settings.data_dir / "runs").resolve()) and source.is_file():
            return version, source, preserved
    return None, None, False


def _export_approved(source: Path, target: Path) -> None:
    original = source.stat()
    if target.exists():
        exported = target.stat()
        if (exported.st_size, exported.st_mtime_ns) == (original.st_size, original.st_mtime_ns):
            return
    # Keep the previous export readable until the new approved copy is complete.
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".approved-", delete=False) as file:
        temporary = Path(file.name)
    try:
        shutil.copy2(source, temporary)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def batch_report(store: Store, batch_id: str, run_ids: list[str]) -> dict:
    directory = store.settings.data_dir / "exports" / _batch_key(batch_id)
    directory.mkdir(parents=True, exist_ok=True)
    with Session(store.engine) as session:
        ops = list(session.scalars(select(Operation).where(Operation.run_id.in_(run_ids))))
        record = session.get(Control, 1).schedule["editorial_batches"][f"{store.settings.mode}:{batch_id}"]
        hold = session.get(Control, 1).schedule.get("editorial_batch_holds", {}).get(
            f"{store.settings.mode}:{batch_id}", {})
    pieces = []
    for index, run_id in enumerate(run_ids, 1):
        run = store.get_run(run_id)
        export_version, source, preserved = _approved_export_source(store, run)
        approved = source is not None
        export = None
        if source:
            target = directory / f"{index:02d}.mp4"
            _export_approved(source, target)
            export = str(target.resolve())
        quota_failed = run.status == "blocked" and (
            any(op.run_id == run_id and _is_quota_operation(op) for op in ops)
            or _is_quota_diagnostic(run.data.get("last_error", {})))
        pieces.append({"position": index, "run_id": run_id, "title": run.title, "status": run.status,
            "approved": approved, "export_path": export, "error": run.error,
            "showing_previous_approved": preserved,
            "export_version": {key: export_version.get(key) for key in
                ("storyboard_revision", "quality_attempt", "video_path")} if export_version else None,
            "provider_issue": "quota" if quota_failed else None,
            "waiting_for_provider_capacity": bool(run.data.get("provider_hold_wait")),
            "category": run.data["editorial_draft"]["category"],
            "flow_credits": sum(item["flow_credits"] for item in run.data.get("flow_attempts", [])),
            "spent_usd": str(sum((op.spent for op in ops if op.run_id == run_id), Decimal(0))),
            "reserved_usd": str(sum((op.reserved for op in ops if op.run_id == run_id), Decimal(0)))})
    report = {"batch_id": batch_id, "mode": store.settings.mode, "updated_at": now().isoformat(),
        "total": len(pieces), "approved_exports": sum(bool(p["export_path"]) for p in pieces),
        "status_counts": dict(Counter(piece["status"] for piece in pieces)),
        "flow_credits": sum(piece["flow_credits"] for piece in pieces),
        "spent_usd": str(sum((op.spent for op in ops), Decimal(0))),
        "reserved_usd": str(sum((op.reserved for op in ops), Decimal(0))),
        "max_cost_usd": record["max_cost_usd"], "generation_only": True, "pieces": pieces,
        "provider_hold": hold or None, "paused": store.paused()}
    _atomic_text(directory / "report.json", json.dumps(report, ensure_ascii=False, indent=2))
    cards = []
    category_labels = {"programacion": "Programación", "tecnologia": "Tecnología",
                       "inversiones": "Inversiones", "actividad_fisica": "Entrenamiento",
                       "negocios": "Negocios"}
    status_labels = {"ready": "Aprobado", "published": "Publicado", "running": "En producción",
                     "batch_pending": "Pendiente", "queued": "Pendiente",
                     "blocked": "Pendiente de corrección", "rejected": "No aprobado"}
    for piece in pieces:
        media = (f'<video controls preload="metadata" src="{piece["position"]:02d}.mp4"></video>'
                 if piece["export_path"] else '<p class="pending">Video aún no aprobado</p>')
        label = ("Detenido por límite del proveedor" if piece["provider_issue"] == "quota"
                 or piece["waiting_for_provider_capacity"]
                 else status_labels.get(piece["status"], piece["status"]))
        if piece["showing_previous_approved"]:
            label = "Versión aprobada anterior · " + label
        cards.append(f'<article><h2>{piece["position"]:02d}. {html.escape(piece["title"])}</h2>'
                     f'<p>{html.escape(category_labels.get(piece["category"], piece["category"]))} · '
                     f'{html.escape(label)}</p>{media}</article>')
    hold_notice = (f'<p role="status">{html.escape(PROVIDER_HOLD_MESSAGE)}</p>'
                   if hold.get("status") == "active" else "")
    flow_cost = f' · {report["flow_credits"]} créditos de Flow registrados' if report["flow_credits"] else ""
    page = ('<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" '
        'content="width=device-width,initial-scale=1"><title>Lote editorial CABA</title><style>'
        'body{background:#12151b;color:#f2f4f8;font:16px system-ui;margin:32px}main{display:grid;'
        'grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:24px}article{background:#202632;'
        'border-radius:16px;padding:16px}h2{font-size:18px}video{width:100%;max-height:640px}'
        'p{color:#bac4d7}.pending{padding:80px 0;text-align:center}</style>'
        '<h1>Modo Absurdo · Humor porteño</h1>'
        '<p>Tecnología, guita, entrenamiento y negocios para treintañeros de CABA.</p>'
        f'<p>{report["approved_exports"]}/{len(pieces)} videos aprobados · '
        f'USD {Decimal(report["spent_usd"]):.2f} contabilizados + '
        f'{Decimal(report["reserved_usd"]):.2f} reservados{flow_cost}. Sin publicar.</p>'
        + hold_notice + '<main>' + ''.join(cards) + '</main></html>')
    _atomic_text(directory / "index.html", page)
    return report


async def execute_batch(store: Store, batch_id: str, run_ids: list[str], *, concurrency: int = 1,
                        limit: int | None = None, resume_blocked: bool = False,
                        pipeline_factory=None) -> dict:
    if concurrency not in (1, 2) or (limit is not None and not 1 <= limit <= 20):
        raise ValueError("Concurrencia 1–2 y límite 1–20")
    if detect_provider_hold(store, batch_id, run_ids).get("status") == "active":
        return batch_report(store, batch_id, run_ids)
    renderer = SerialMontageRenderer(store.settings)
    guarded_store = QuotaAwareStore(store, batch_id, run_ids)
    pipeline_factory = pipeline_factory or (lambda: Pipeline(store.settings, guarded_store, renderer=renderer))
    eligible = []
    for run_id in run_ids:
        run = store.get_run(run_id)
        if run.status == "running" and run.lease_until and utc(run.lease_until) > now():
            continue
        if run.status == "ready" and store.feedback_context(run_id).get("pending"):
            # Saving an opinion never spends. An explicit batch execution can
            # revise the same candidate, retaining all cumulative limits.
            eligible.append(run_id)
            continue
        if run.status == "blocked" and resume_blocked:
            with Session(store.engine) as session:
                operations = list(session.scalars(select(Operation).where(Operation.run_id == run_id)))
            unresolved = [op for op in operations if op.status in ("submitted", "unknown")]
            if needs_editorial_revision(store.settings, run):
                # New guidance starts a genuinely new storyboard/scene revision;
                # it must never overlap unresolved work or replay a failed key.
                failed = [op for op in operations if op.status == "failed"]
                if (unresolved or any(op.status == "reserved" for op in operations) or not failed
                        or any(op.kind != "video" or not _is_quota_operation(op)
                               or (op.result or {}).get("error", {}).get("terminal") is not True
                               for op in failed)):
                    continue
                # Pipeline.prepare_review remains the authority for cumulative
                # creative, scene-regeneration and budget limits before inference.
            elif (not unresolved or any(not op.external_id or op.kind not in ("image", "video")
                                        for op in unresolved)):
                # Existing IDs can still be reconciled without new guidance;
                # unknown text calls or missing provider IDs cannot be replayed.
                continue
        elif run.status not in ("batch_pending", "queued", "running"):
            continue
        eligible.append(run_id)
    if limit is not None:
        eligible = eligible[:limit]
    semaphore = asyncio.Semaphore(concurrency)

    async def process(run_id: str):
        async with semaphore:
            if store.paused() or detect_provider_hold(store, batch_id, run_ids).get("status") == "active":
                return
            try:
                await pipeline_factory().run(run_id)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                # Do not emit raw exception text, which can contain provider URLs or keys.
                store.update_run(run_id, status="blocked", lease_until=None,
                    error=f"Ejecutor de lote detenido ({type(error).__name__})")
                logging.getLogger(__name__).error("Batch job stopped: %s", type(error).__name__)
            finally:
                detect_provider_hold(store, batch_id, run_ids)
                report = batch_report(store, batch_id, run_ids)
                print(json.dumps({"event": "batch_progress", "run_id": run_id,
                    "status": store.get_run(run_id).status, "approved_exports": report["approved_exports"],
                    "total": report["total"], "spent_usd": report["spent_usd"],
                    "reserved_usd": report["reserved_usd"]}), flush=True)

    await asyncio.gather(*(process(run_id) for run_id in eligible))
    return batch_report(store, batch_id, run_ids)

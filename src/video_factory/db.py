"""Durable domain state. PostgreSQL in production; SQLite for offline demos/tests."""
import hashlib
import re
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import (
    JSON,
    DateTime,
    Integer,
    Numeric,
    String,
    Text,
    create_engine,
    event,
    func,
    select,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from .config import Settings
from .diagnostics import error_diagnostic


def now() -> datetime:
    return datetime.now(UTC)


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def uid() -> str:
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    pass


class Control(Base):
    __tablename__ = "control"
    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    paused: Mapped[bool] = mapped_column(default=False)
    sequence: Mapped[int] = mapped_column(default=0)
    schedule: Mapped[dict] = mapped_column(JSON, default=dict)


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=uid)
    mode: Mapped[str] = mapped_column(String(12))
    ordinal: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30), default="queued", index=True)
    topic: Mapped[str] = mapped_column(Text, default="Humor visual absurdo")
    title: Mapped[str] = mapped_column(Text, default="Nueva pieza")
    tone: Mapped[str] = mapped_column(String(30))
    family: Mapped[str] = mapped_column(String(40))
    hook_variant: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSON, default=dict)


class Reference(Base):
    __tablename__ = "references"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=uid)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    url: Mapped[str] = mapped_column(Text)
    creator: Mapped[str] = mapped_column(Text, default="unknown")
    caption: Mapped[str] = mapped_column(Text, default="")
    coverage: Mapped[str] = mapped_column(String(20), default="metadata")
    authorized: Mapped[bool] = mapped_column(default=False)
    media_path: Mapped[str | None] = mapped_column(Text)
    media_url: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(40), default="curated")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    analysis: Mapped[dict | None] = mapped_column(JSON)
    metadata_: Mapped[dict] = mapped_column("metadata", JSON, default=dict)


class CatalogItem(Base):
    """Discovery inventory. Only Reference objects can enter the analyst's queue."""
    __tablename__ = "reference_catalog"
    mode: Mapped[str] = mapped_column(String(12), primary_key=True)
    catalog: Mapped[str] = mapped_column(String(80), primary_key=True)
    shortcode: Mapped[str] = mapped_column(String(32), primary_key=True)
    selected_rank: Mapped[int | None] = mapped_column(Integer)
    item: Mapped[dict] = mapped_column(JSON)


class Operation(Base):
    __tablename__ = "operations"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=uid)
    key: Mapped[str] = mapped_column(String(240), unique=True)
    run_id: Mapped[str | None] = mapped_column(String(40), index=True)
    mode: Mapped[str] = mapped_column(String(12))
    kind: Mapped[str] = mapped_column(String(60))
    model: Mapped[str] = mapped_column(String(100), default="")
    status: Mapped[str] = mapped_column(String(20), default="reserved")
    reserved: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0)
    ceiling: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0)
    spent: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0)
    cost_basis: Mapped[str] = mapped_column(String(30), default="reservation")
    external_id: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Audit(Base):
    __tablename__ = "audit"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str | None] = mapped_column(String(40), index=True)
    stage: Mapped[str] = mapped_column(String(50))
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Feedback(Base):
    """An immutable comment on the version that was visible when it was saved."""

    __tablename__ = "feedback"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(String(40), index=True)
    mode: Mapped[str] = mapped_column(String(12), index=True)
    comment: Mapped[str] = mapped_column(Text)
    version: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class FeedbackEvent(Base):
    """Append-only lifecycle evidence; applying a comment is not video approval."""

    __tablename__ = "feedback_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    feedback_id: Mapped[str] = mapped_column(String(40), index=True)
    mode: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(20))
    blocked_reason: Mapped[str | None] = mapped_column(Text)
    applied_revision: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


@event.listens_for(Feedback, "before_update")
@event.listens_for(Feedback, "before_delete")
@event.listens_for(FeedbackEvent, "before_update")
@event.listens_for(FeedbackEvent, "before_delete")
def immutable_feedback(_mapper, _connection, _target):
    raise ValueError("El historial de feedback es append-only")


class Published(Base):
    __tablename__ = "publications"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=uid)
    key: Mapped[str] = mapped_column(String(100), unique=True)
    run_id: Mapped[str] = mapped_column(String(40), index=True)
    platform: Mapped[str] = mapped_column(String(30))
    account_id: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(30), default="pending")
    container_id: Mapped[str | None] = mapped_column(Text)
    external_id: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    data: Mapped[dict] = mapped_column(JSON, default=dict)


class Snapshot(Base):
    __tablename__ = "snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(100), unique=True)
    publication_id: Mapped[str] = mapped_column(String(40), index=True)
    target_hours: Mapped[int] = mapped_column(Integer)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    data: Mapped[dict] = mapped_column(JSON)


class BudgetExceeded(Exception):
    pass


class UnresolvedOperation(Exception):
    pass


class Store:
    def __init__(self, settings: Settings):
        self.settings = settings
        settings.prepare()
        if settings.mode == "live" and not settings.database_url.startswith("postgresql"):
            raise ValueError("Live mode requires PostgreSQL for durable jobs and concurrency control")
        self.engine = create_engine(settings.database_url, pool_pre_ping=True)
        if self.engine.dialect.name == "sqlite":
            @event.listens_for(self.engine, "connect")
            def configure_sqlite(connection, _):
                connection.execute("PRAGMA busy_timeout=10000")
                connection.execute("PRAGMA journal_mode=WAL")
        Base.metadata.create_all(self.engine)
        with self.transaction() as session:
            if not session.get(Control, 1):
                session.add(Control(id=1))

    @contextmanager
    def transaction(self):
        with Session(self.engine, expire_on_commit=False) as session:
            try:
                if self.engine.dialect.name == "sqlite":
                    session.execute(text("BEGIN IMMEDIATE"))
                else:
                    # One small ledger/control lock: serializes reservations and assignment.
                    session.execute(text("SELECT pg_advisory_xact_lock(72645011)"))
                yield session
                session.commit()
            except BaseException:
                session.rollback()
                raise

    def paused(self) -> bool:
        with Session(self.engine) as s:
            return s.get(Control, 1).paused

    def pause(self, paused: bool):
        with self.transaction() as s:
            s.get(Control, 1).paused = paused
            s.add(Audit(stage="control", message="Pausado" if paused else "Reanudado"))

    def create_run(self, topic: str = "Humor visual absurdo") -> Run:
        from .analytics import assignment_for
        with self.transaction() as s:
            # Independent ordinal by mode: demos never consume experimental assignment.
            occupied = {r.ordinal for r in s.scalars(select(Run).where(
                Run.mode == self.settings.mode, Run.status != "rejected"))}
            ordinal = 0
            while ordinal in occupied:
                ordinal += 1
            assignment = assignment_for(ordinal)
            learning_key = f"learning:{self.settings.mode}:{self.settings.instagram_account_id}"
            learned = s.get(Control, 1).schedule.get(learning_key, {})
            if ordinal >= 60 and self.settings.mode == "live" and learned.get("promoted_hook") == "B":
                assignment = {**assignment, "hook_variant": "B", "experiment_phase": "adopted_hook"}
            run = Run(mode=self.settings.mode, ordinal=ordinal, topic=topic,
                      tone=assignment["tone"], family=assignment["family"],
                      hook_variant=assignment["hook_variant"], data={"assignment": assignment,
                          "learning": {"recommendations": learned.get("recommendations", []),
                                       "pattern_hypotheses": learned.get("pattern_hypotheses", []),
                                       "promoted_hook": learned.get("promoted_hook")}})
            s.add(run)
            s.flush()
            s.add(Audit(run_id=run.id, stage="queued", message="Pieza asignada al experimento"))
            return run

    def get_run(self, run_id: str) -> Run:
        with Session(self.engine) as s:
            run = s.get(Run, run_id)
            if not run:
                raise KeyError(run_id)
            return run

    def update_run(self, run_id: str, *, data: dict | None = None, **fields):
        with self.transaction() as s:
            run = s.get(Run, run_id)
            if data is not None:
                run.data = {**run.data, **data}
            for key, value in fields.items():
                setattr(run, key, value)

    def claim(self, run_id: str) -> bool:
        with self.transaction() as s:
            run = s.get(Run, run_id)
            if s.get(Control, 1).paused or run.status in ("published", "rejected"):
                return False
            if run.lease_until and utc(run.lease_until) > now():
                return False
            run.lease_until = now() + timedelta(minutes=10)
            run.status = "running"
            run.error = None
            # A reclaimed run may have crashed between an agent's start and finish.
            s.add(Audit(run_id=run.id, stage="claimed", message="El worker tomó la pieza."))
            return True

    def audit(self, run_id: str | None, stage: str, message: str):
        with self.transaction() as s:
            s.add(Audit(run_id=run_id, stage=stage, message=message))

    def feedback_version(self, run_id: str) -> dict:
        from .feedback import feedback_version
        return feedback_version(self, run_id)

    def add_feedback(self, run_id: str, comment: str, expected_version: dict) -> dict:
        from .feedback import add_feedback
        return add_feedback(self, run_id, comment, expected_version)

    def list_feedback(self, run_id: str, *, limit: int = 100) -> list[dict]:
        from .feedback import list_feedback
        return list_feedback(self, run_id, limit=limit)

    def feedback_context(self, run_id: str) -> dict:
        from .feedback import feedback_context
        return feedback_context(self, run_id)

    def update_feedback_status(self, ids: list[str], status: str, blocked_reason: str | None = None,
                               applied_revision: int | None = None) -> None:
        from .feedback import update_feedback_status
        update_feedback_status(self, ids, status, blocked_reason, applied_revision)

    def budget(self, session=None) -> dict:
        if session is None:
            with Session(self.engine) as s:
                return self.budget(s)
        start = now().astimezone(ZoneInfo(self.settings.timezone)).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        ops = list(session.scalars(select(Operation).where(Operation.mode == self.settings.mode)))
        spent = sum((o.spent for o in ops if o.completed_at and utc(o.completed_at) >= start), Decimal(0))
        reserved = sum((o.reserved for o in ops if o.status in ("reserved", "submitted", "unknown", "failed")), Decimal(0))
        provision = self.settings.storage_provision if self.settings.mode == "live" else Decimal(0)
        return {"limit": self.settings.monthly_budget, "spent": spent,
                "reserved": reserved, "storage_provision": provision,
                "available": max(Decimal(0), self.settings.monthly_budget-spent-reserved-provision)}

    def reserve(self, key: str, run_id: str | None, kind: str, amount: Decimal,
                model: str = "") -> Operation:
        amount = Decimal(amount)
        if amount < 0:
            raise ValueError("Reservation must be nonnegative")
        with self.transaction() as s:
            existing = s.scalar(select(Operation).where(Operation.key == key))
            if existing:
                if (existing.run_id, existing.kind, existing.model, existing.mode, existing.ceiling) != (
                        run_id, kind, model, self.settings.mode, amount):
                    raise ValueError("Idempotency key reused with different operation parameters")
                if existing.status == "failed":
                    raise UnresolvedOperation("El proveedor terminó esta operación con error; "
                                              "reserva conservada, sin reenvío automático")
                return existing
            if s.get(Control, 1).paused:
                raise BudgetExceeded("La fábrica está pausada")
            if self.budget(s)["available"] < amount:
                raise BudgetExceeded("Presupuesto mensual agotado")
            if run_id:
                ops = list(s.scalars(select(Operation).where(Operation.run_id == run_id)))
                committed = sum((o.spent + o.reserved for o in ops), Decimal(0))
                candidate_limit = self.settings.candidate_budget
                run = s.get(Run, run_id)
                if run and run.data.get("batch_ledger_key"):
                    batch = s.get(Control, 1).schedule.get("editorial_batches", {}).get(run.data["batch_ledger_key"])
                    if not batch or run_id not in batch["run_ids"] or batch["mode"] != self.settings.mode:
                        raise BudgetExceeded("Lote sin presupuesto persistido válido")
                    candidate_limit = min(candidate_limit, Decimal(batch["piece_limit_usd"]))
                    batch_ops = list(s.scalars(select(Operation).where(Operation.run_id.in_(batch["run_ids"]))))
                    batch_committed = sum((op.spent + op.reserved for op in batch_ops), Decimal(0))
                    if batch_committed + amount > Decimal(batch["max_cost_usd"]):
                        raise BudgetExceeded("Límite económico del lote alcanzado")
                if committed + amount > candidate_limit:
                    raise BudgetExceeded("Límite económico de esta pieza alcanzado")
            op = Operation(key=key, run_id=run_id, kind=kind, model=model,
                           mode=self.settings.mode, reserved=amount, ceiling=amount)
            s.add(op)
            s.flush()
            return op

    def operation(self, key: str) -> Operation | None:
        with Session(self.engine) as s:
            return s.scalar(select(Operation).where(Operation.key == key))

    def operation_submitted(self, key: str, external_id: str | None = None):
        with self.transaction() as s:
            op = s.scalar(select(Operation).where(Operation.key == key))
            if op.status == "failed":
                raise UnresolvedOperation("Una operación fallida requiere revisión antes de un nuevo intento")
            op.status = "submitted"
            op.external_id = external_id or op.external_id

    def operation_unknown(self, key: str, error: BaseException | None = None):
        with self.transaction() as s:
            op = s.scalar(select(Operation).where(Operation.key == key))
            # A final provider failure is known, but its bill can still be unknown.
            # Keep its reservation and ID; never turn a later retry error back into
            # an ambiguous operation that the automatic runner would reconcile.
            diagnostic = error_diagnostic(error) if error is not None else None
            if op.status == "failed":
                return
            op.status = "failed" if diagnostic and diagnostic.get("terminal") else "unknown"
            if error is not None:
                op.result = {**(op.result or {}), "error": diagnostic}

    def complete(self, key: str, result: dict, actual: Decimal | None = None):
        with self.transaction() as s:
            op = s.scalar(select(Operation).where(Operation.key == key))
            if op.status == "completed":
                return
            amount = op.reserved if actual is None else Decimal(actual)
            if amount < 0:
                raise ValueError("Cost cannot be negative")
            if amount > op.reserved:
                s.get(Control, 1).paused = True
                s.add(Audit(run_id=op.run_id, stage="budget", message="Costo superior a reserva: revisar tarifas"))
            op.spent, op.reserved = amount, Decimal(0)
            op.cost_basis = "upper_bound" if actual is None else "provider_usage"
            op.status, op.result, op.completed_at = "completed", result, now()

    def cost(self, run_id: str) -> Decimal:
        with Session(self.engine) as s:
            return sum((o.spent for o in s.scalars(select(Operation).where(Operation.run_id == run_id))), Decimal(0))

    def add_reference(self, **values) -> Reference:
        fingerprint = values.pop("fingerprint", hashlib.sha256(values["url"].encode()).hexdigest())
        with self.transaction() as s:
            existing = s.scalar(select(Reference).where(Reference.fingerprint == fingerprint))
            if existing:
                return existing
            ref = Reference(fingerprint=fingerprint, **values)
            s.add(ref)
            s.flush()
            return ref

    def references(self) -> list[Reference]:
        with Session(self.engine) as s:
            return list(s.scalars(select(Reference).order_by(Reference.created_at.desc())))

    def catalog_page(self, catalog: str, offset: int, limit: int) -> dict:
        scope = (CatalogItem.catalog == catalog, CatalogItem.mode == self.settings.mode)
        with Session(self.engine) as session:
            total = session.scalar(select(func.count()).select_from(CatalogItem).where(*scope))
            query = (select(CatalogItem.item).where(*scope)
                     .order_by(CatalogItem.selected_rank.asc().nulls_last(), CatalogItem.shortcode)
                     .offset(offset).limit(limit))
            return {"total": total, "offset": offset, "items": list(session.scalars(query))}

    def import_catalog(self, catalog: str, items: list[dict]) -> dict:
        """Upsert discovery records without granting media access or enqueueing analysis."""
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", catalog):
            raise ValueError("Identificador de catálogo inválido")
        added = updated = 0
        seen = set()
        with self.transaction() as session:
            query = select(CatalogItem).where(CatalogItem.catalog == catalog, CatalogItem.mode == self.settings.mode)
            existing = {entry.shortcode: entry for entry in session.scalars(query)}
            for item in items:
                code = item["shortcode"]
                url = urlsplit(item["url"])
                path = url.path.rstrip("/").split("/")
                if (not re.fullmatch(r"[A-Za-z0-9_-]{5,32}", code) or code in seen
                        or url.scheme != "https" or url.netloc not in ("www.instagram.com", "instagram.com")
                        or len(path) < 3 or path[-2] not in ("p", "reel", "reels") or path[-1] != code):
                    raise ValueError(f"Publicación de Instagram inválida o repetida: {code}")
                seen.add(code)
                entry = existing.get(code)
                if entry is None:
                    session.add(CatalogItem(mode=self.settings.mode, catalog=catalog, shortcode=code,
                                            selected_rank=item.get("selected_rank"), item=item))
                    added += 1
                elif entry.item != item:
                    entry.item, entry.selected_rank = item, item.get("selected_rank")
                    updated += 1
        return {"added": added, "updated": updated, "unchanged": len(seen) - added - updated}

    def director_references(self, style_id: str) -> list[dict]:
        """Freeze the active editorial selection for this brand, in its reviewed order."""
        with Session(self.engine) as session:
            key = f"{self.settings.mode}:{style_id}"
            selection = session.get(Control, 1).schedule.get("director_reference_selections", {}).get(key)
            if selection is not None:
                return selection["references"]
            references = session.scalars(select(Reference).order_by(Reference.created_at.desc()))
            return [ref.analysis for ref in references if ref.analysis
                    and not ref.metadata_.get("director_selection_only")
                    and ref.metadata_.get("analysis_mode", self.settings.mode) == self.settings.mode][:20]

    def save_analysis(self, reference_id: str, analysis: dict):
        with self.transaction() as s:
            s.get(Reference, reference_id).analysis = analysis

    def runs(self) -> list[Run]:
        with Session(self.engine) as s:
            return list(s.scalars(select(Run).where(Run.mode == self.settings.mode).order_by(Run.created_at.desc())))

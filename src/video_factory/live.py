"""Read-only, cursor-based view of work recorded by the factory."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db import Audit, Control, Run, Store, now, utc

# These are the boundaries of the actual ADK graph, including its local FFmpeg step.
STARTS = {
    "research": "Reúne las referencias y el perfil visual de la pieza.",
    "script": "Escribe el guion y prepara el storyboard.",
    "policy": "Revisa tema, originalidad y viabilidad antes de generar.",
    "production": "Prepara los archivos de las escenas y su audio.",
    "montage": "Monta los planos, sincroniza los subtítulos y comprueba el archivo.",
    "quality": "Evalúa el montaje final y los controles técnicos.",
}

# Older audit entries can contain provider errors, URLs, paths, prompts and human
# comments. Expose only independently meaningful, known outcomes.
FACTS = {
    "queued": ("system", "info", "La pieza entró a la cola de producción."),
    "claimed": ("system", "info", "El worker tomó la pieza."),
    "batch_pending": ("system", "info", "La pieza quedó en cola para su lote."),
    "ready": ("system", "completed", "Pieza aprobada y lista para publicar."),
    "rejected": ("system", "blocked", "La pieza fue descartada tras los controles."),
    "blocked": ("system", "blocked", "La ejecución quedó bloqueada."),
    "batch_provider_hold": ("production", "blocked", "La generación del lote quedó en espera del proveedor."),
    "budget": ("system", "blocked", "El costo superó la reserva. Hay que revisar las tarifas."),
    "research": ("research", "completed", "Referencias y estilo listos para guion."),
    "script": ("script", "completed", "El storyboard quedó listo para el control editorial."),
    "production": ("production", "completed", "Las escenas quedaron listas para montaje."),
    "montage": ("montage", "completed", "Terminó el montaje y se registró el control técnico."),
    "metrics": ("metrics", "info", "La consulta de métricas quedó pendiente."),
    "metrics_saved": ("metrics", "completed", "Se guardó una medición de la publicación."),
    "metrics_manual": ("metrics", "completed", "Se registró una lectura manual de Instagram."),
    "feedback_saved": ("system", "info", "Se recibió feedback para esta versión."),
    "feedback_prepared": ("script", "info", "Se preparó una revisión con feedback."),
    "feedback_blocked": ("script", "blocked", "La revisión de feedback quedó bloqueada."),
    "flow_review": ("quality", "info", "Se registró la revisión del video de Flow."),
    "editorial_rhythm": ("montage", "info", "Se registró una reedición del ritmo."),
    "local_edit_review": ("montage", "completed", "Se registró el montaje local con subtítulos."),
    "montage_correction": ("montage", "revision", "Se indicó una corrección para el próximo montaje."),
    "director_reference_selection": ("research", "info", "Se registró la selección editorial de referencias."),
    "publication_preparing": ("publication", "info", "Comenzó la preparación del archivo para Instagram."),
    "publication_sending": ("publication", "info", "Comenzó el envío del reel a Instagram."),
    "publication_waiting": ("publication", "info", "Instagram está procesando el archivo."),
    "publication_failed": ("publication", "blocked", "Instagram rechazó el archivo o venció el contenedor."),
}
POLICY_CHECKS = {"contenido o viabilidad", "originalidad", "claridad de política"}
QUALITY_CHECKS = {"apertura", "remate", "coherencia visual", "ejecución audiovisual", "control técnico", "política"}
START_KEYS = {f"{stage}_started": stage for stage in STARTS}
VISIBLE = set(FACTS) | set(START_KEYS) | {
    "policy", "quality", "policy_revision", "policy_blocked", "quality_revision",
    "manual_production", "publication", "human_review",
}


def _describe(stage: str, message: str) -> tuple[str, str, str]:
    if stage in START_KEYS:
        agent = START_KEYS[stage]
        return agent, "started", STARTS[agent]
    if stage in FACTS:
        return FACTS[stage]
    if stage in ("policy_revision", "policy_blocked", "quality_revision"):
        policy = stage.startswith("policy")
        checks = POLICY_CHECKS if policy else QUALITY_CHECKS
        reasons = [part for part in message.split(", ") if part in checks]
        action = {"policy_revision": "El guion vuelve a revisión", "policy_blocked": "Se rechazó el guion",
                  "quality_revision": "El montaje falló el control final"}[stage]
        detail = " por " + ", ".join(reasons) if reasons else ""
        return ("policy" if policy else "quality", "blocked" if stage == "policy_blocked" else "revision",
                action + detail + ".")
    if stage == "policy":
        if message == "Control editorial aprobado":
            return stage, "completed", "El guion pasó el control editorial."
        if message == "Control editorial rechazado":
            return stage, "revision", "El guion no pasó el control editorial."
        return stage, "info", "Se registró un control editorial."
    if stage == "quality":
        if message.startswith("Nueva revisión de voz aprobada"):
            return stage, "completed", "Se aprobó la nueva versión con la voz corregida."
        if message.startswith(("Calidad aprobada", "Master aprobado")):
            return stage, "completed", "El montaje pasó el control de calidad."
        if message.startswith("Calidad rechazada"):
            return stage, "revision", "El montaje no pasó el control de calidad."
        return stage, "info", "Se registró una evaluación del montaje."
    if stage == "manual_production":
        if message.startswith("Master generado"):
            return "production", "completed", "Se recibió el archivo generado."
        return "production", "info", "Se registró una operación de producción manual."
    if stage == "human_review":
        if message.startswith("Se retira la versión"):
            if "cambio de timbre" in message:
                return "quality", "revision", "Se retiró la versión por un cambio en el timbre de voz."
            return "quality", "revision", "La versión se retiró tras la revisión humana."
        return "quality", "info", "Se registró una revisión humana del video."
    if message.startswith(("Publicado en Instagram", "Publicación confirmada en Instagram")):
        return "publication", "completed", "Se confirmó la publicación en Instagram."
    if message.startswith("Publicación simulada"):
        return "publication", "completed", "Se completó la publicación de prueba."
    if message.startswith("Publicación detenida"):
        return "publication", "blocked", "La publicación quedó interrumpida."
    return "publication", "info", "Se registró una operación de publicación."


def live_feed(store: Store, after: int | None, limit: int) -> dict:
    """Return recent history on entry, then every newer event in commit order.

    All Store writers serialize their inserts through the same transaction lock.
    Readers don't take that lock or materialize run JSON, reports or media.
    """
    mode = store.settings.mode
    history = (select(Audit.id, Audit.run_id, Audit.stage, Audit.message, Audit.created_at, Run.title)
               .join(Run, Run.id == Audit.run_id).where(Run.mode == mode, Audit.stage.in_(VISIBLE)))
    with Session(store.engine) as session:
        if after is None:
            rows = list(reversed(session.execute(history.order_by(Audit.id.desc()).limit(limit)).all()))
            has_more = False
        else:
            rows = session.execute(history.where(Audit.id > after).order_by(Audit.id).limit(limit + 1)).all()
            has_more = len(rows) > limit
            rows = rows[:limit]
        events = []
        for row in rows:
            stage, status, message = _describe(row.stage, row.message)
            events.append({"id": row.id, "at": utc(row.created_at).isoformat(), "run_id": row.run_id,
                           "title": row.title, "stage": stage, "status": status, "message": message})

        # A last-seen start is live only while this run actually owns a valid
        # execution lease. Independent feedback may arrive while that agent works.
        boundaries = set(START_KEYS) | set(STARTS) | {
            "claimed", "blocked", "ready", "rejected", "policy_revision", "policy_blocked", "quality_revision"}
        latest = (select(func.max(Audit.id)).where(Audit.run_id == Run.id, Audit.stage.in_(boundaries))
                  .correlate(Run).scalar_subquery())
        active_rows = session.execute(select(Run.id, Run.title, Audit.stage, Audit.created_at)
            .select_from(Run).join(Audit, Audit.id == latest)
            .where(Run.mode == mode, Run.status == "running", Run.lease_until > now(),
                   Audit.stage.in_(START_KEYS)).order_by(Audit.id.desc()))
        active = [{"run_id": row.id, "title": row.title, "stage": START_KEYS[row.stage],
                   "since": utc(row.created_at).isoformat()} for row in active_rows]
        paused = session.scalar(select(Control.paused).where(Control.id == 1))
    return {"mode": mode, "paused": paused, "cursor": rows[-1].id if rows else (after or 0),
            "events": events, "has_more": has_more, "active": active}

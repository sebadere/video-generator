import hashlib
import re
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from .analytics import evaluate_experiment, follower_growth, relative_performance, summarize_metrics
from .config import Settings
from .contracts import MetricSnapshot, QualityReport
from .db import Audit, Control, Published, Reference, Snapshot, Store, now, uid, utc
from .feedback import visible_data, visible_video_path
from .learning import learning_context, pattern_report
from .workflow import Pipeline

SNAPSHOT_HOURS = (1, 6, 24, 72, 168)


class Factory:
    def __init__(self, settings: Settings, store: Store | None = None):
        self.settings = settings
        self.store = store or Store(settings)

    def capabilities(self) -> list[dict]:
        s = self.settings
        instagram = bool(s.instagram_token.get_secret_value() and s.instagram_account_id)
        storage = all((s.r2_endpoint, s.r2_bucket, s.r2_access_key.get_secret_value(), s.r2_secret_key.get_secret_value()))
        return [
            {"name": "Gemini", "available": bool(s.gemini_api_key.get_secret_value()),
             "detail": "Credenciales configuradas; verificar modelos con factory doctor --remote" if s.gemini_api_key.get_secret_value() else "Falta FACTORY_GEMINI_API_KEY"},
            {"name": "Instagram", "available": instagram,
             "detail": "Credenciales configuradas; los permisos se comprueban por API" if instagram else "Conectar cuenta profesional y token de Meta"},
            {"name": "Referencias de Instagram", "available": instagram and s.instagram_discovery_enabled,
             "detail": "Requiere Public Content Access; los archivos pueden no estar disponibles"},
            {"name": "Almacenamiento R2", "available": bool(storage), "detail": "Entrega temporal de archivos para publicar"},
            {"name": "Publicación automática", "available": s.mode == "live" and s.publishing_enabled and instagram and storage,
             "detail": "Se habilita con FACTORY_PUBLISHING_ENABLED; siempre exige calidad aprobada"},
            {"name": "TikTok", "available": False,
             "detail": "Pendiente acceso Organic y verificación del contrato de publicación; Instagram funciona de forma independiente"},
        ]

    def feedback_state(self, run_id: str) -> dict:
        from .feedback import feedback_state
        return feedback_state(self.store, run_id)

    def batch_state(self, batch_id: str) -> dict:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", batch_id):
            raise KeyError(batch_id)
        with Session(self.store.engine) as session:
            control = session.get(Control, 1)
            record = control.schedule.get("editorial_batches", {}).get(f"{self.settings.mode}:{batch_id}")
            if not record or record.get("mode") != self.settings.mode:
                raise KeyError(batch_id)
            ids = record["run_ids"]
            hold = control.schedule.get("editorial_batch_holds", {}).get(f"{self.settings.mode}:{batch_id}")
            paused = control.paused
            from .db import Operation
            operations = list(session.scalars(select(Operation).where(Operation.run_id.in_(ids))))
        pieces = []
        for position, run_id in enumerate(ids, 1):
            run = self.store.get_run(run_id)
            if run.mode != self.settings.mode or run.data.get("batch_id") != batch_id:
                raise KeyError(batch_id)
            feedback = self.feedback_state(run_id)
            video_url = None
            if visible_video_path(self.store, run):
                video_url = f"/api/runs/{run_id}/video?version={feedback['version']['video_sha256']}"
            visible = visible_data(run)
            quality = visible.get("quality")
            approved = bool((visible is not run.data or run.status in ("ready", "published")) and quality
                            and QualityReport.model_validate(quality).passed
                            and (visible.get("technical") or {}).get("passed"))
            pieces.append({"run_id": run.id, "position": position, "title": visible.get("title") or run.title,
                "category": run.data.get("editorial_draft", {}).get("category", ""),
                "status": run.status, "error": run.error, "approved": approved,
                "video_url": video_url, "version": feedback["version"], "feedback": feedback,
                "provider_issue": "quota" if run.status == "blocked" and
                    (run.data.get("last_error", {}).get("category") == "quota" or
                     any(op.run_id == run.id and (op.result or {}).get("error", {}).get("category") == "quota"
                         for op in operations)) else None})
        return {"batch_id": batch_id, "mode": self.settings.mode, "paused": paused,
            "provider_hold": hold, "total": len(pieces), "generation_only": record.get("generation_only", True),
            "approved_exports": sum(piece["approved"] and bool(piece["video_url"]) for piece in pieces),
            "status_counts": dict(Counter(piece["status"] for piece in pieces)),
            "spent_usd": str(sum(op.spent for op in operations)),
            "reserved_usd": str(sum(op.reserved for op in operations)),
            "max_cost_usd": record["max_cost_usd"], "pieces": pieces}

    async def process(self, run_id: str):
        try:
            await Pipeline(self.settings, self.store).run(run_id)
        except ValueError as exc:
            # Configuration errors occur before any provider is contacted.
            self.store.update_run(run_id, status="blocked", error=str(exc), lease_until=None)
        if self.settings.mode == "demo" and self.store.get_run(run_id).status == "ready":
            await self.publish(run_id)

    async def publish(self, run_id: str):
        from .providers.instagram import InstagramProvider
        from .providers.storage import R2Storage
        run = self.store.get_run(run_id)
        if run.mode != self.settings.mode:
            return
        if run.data.get("generation_only"):
            return
        if self.store.paused() or run.status not in ("ready", "publishing", "blocked"):
            return
        if not run.data.get("quality") or not QualityReport.model_validate(run.data["quality"]).passed:
            return
        if not run.data.get("technical", {}).get("passed"):
            return
        if self.settings.mode == "live" and not self.settings.publishing_enabled:
            return
        platform = "demo" if self.settings.mode == "demo" else "instagram"
        account = "local-demo" if platform == "demo" else self.settings.instagram_account_id
        key = f"{run_id}:{platform}"
        with self.store.transaction() as session:
            publication = session.scalar(select(Published).where(Published.key == key))
            if run.status == "blocked" and (not publication or publication.status != "unknown"):
                return
            if not publication:
                publication = Published(key=key, run_id=run_id, platform=platform, account_id=account)
                session.add(publication)
                session.flush()
            publication_id = publication.id
            status, container_id = publication.status, publication.container_id
        if status in ("published", "unknown", "failed"):
            if status == "unknown":
                self.store.update_run(run_id, status="blocked", error="Publicación de resultado incierto: reconciliación pendiente")
            if status == "unknown" and container_id:
                provider = InstagramProvider(self.settings)
                try:
                    result = await provider.reconcile(container_id)
                    with self.store.transaction() as session:
                        record = session.get(Published, publication_id)
                        record.data = {**record.data, "reconciliation": result}
                    # A PUBLISHED container without a media ID must never be resubmitted.
                finally:
                    await provider.close()
            return
        if platform == "demo":
            with self.store.transaction() as session:
                record = session.get(Published, publication_id)
                record.status, record.external_id, record.published_at = "published", f"simulated-{uid()}", now()
                record.data = {"simulated": True}
            self.store.update_run(run_id, status="published")
            self.store.audit(run_id, "publication", "Publicación simulada: no se envió a ninguna red social")
            return
        provider = InstagramProvider(self.settings)
        try:
            if not container_id:
                self.store.audit(run_id, "publication_preparing", "Se prepara el archivo para Instagram.")
                url = await R2Storage(self.settings).upload(Path(run.data["video_path"]), f"masters/{run_id}.mp4")
                # Before the irreversible boundary record intent; any ambiguity blocks automatic replay.
                with self.store.transaction() as session:
                    record = session.get(Published, publication_id)
                    if record.status != "pending":
                        return
                    record.status = "unknown"
                container_id = await provider.create_container(url, run.data["storyboard"]["caption"])
                with self.store.transaction() as session:
                    record = session.get(Published, publication_id)
                    record.container_id, record.status = container_id, "submitted"
                    session.add(Audit(run_id=run_id, stage="publication_waiting",
                                      message="Instagram está procesando el archivo."))
            state = await provider.container_status(container_id)
            if state.get("status_code") in ("ERROR", "EXPIRED"):
                with self.store.transaction() as session:
                    session.get(Published, publication_id).status = "failed"
                    session.add(Audit(run_id=run_id, stage="publication_failed",
                                      message="El contenedor de Instagram falló o venció."))
                self.store.update_run(run_id, status="blocked", error="Contenedor de Instagram fallido o vencido")
                return
            if state.get("status_code") != "FINISHED":
                return
            if self.store.paused():
                return
            with self.store.transaction() as session:
                record = session.get(Published, publication_id)
                if record.status != "submitted":
                    return
                record.status = "unknown"
                record.data = {**record.data, "attempted_at": now().isoformat()}
                session.add(Audit(run_id=run_id, stage="publication_sending", message="Se envía el reel a Instagram."))
            self.store.update_run(run_id, status="publishing")
            media_id = await provider.publish(container_id)
            with self.store.transaction() as session:
                record = session.get(Published, publication_id)
                record.external_id, record.status, record.published_at = media_id, "published", now()
            self.store.update_run(run_id, status="published", error=None)
            self.store.audit(run_id, "publication", "Publicado en Instagram con etiqueta de IA")
        except Exception as error:
            with Session(self.store.engine) as session:
                uncertain = session.get(Published, publication_id).status == "unknown"
            self.store.update_run(run_id, status="blocked" if uncertain else "ready", error=f"Publicación pendiente ({type(error).__name__}); consultar estado")
            self.store.audit(run_id, "publication", f"Publicación detenida: {type(error).__name__}")
        finally:
            await provider.close()

    async def collect_metrics(self):
        from .providers.instagram import InstagramProvider
        with Session(self.store.engine) as session:
            pubs = list(session.scalars(select(Published).where(Published.status == "published")))
            existing = set(session.scalars(select(Snapshot.key)))
        for pub in pubs:
            if pub.platform != "instagram" or self.settings.mode != "live" or not pub.external_id or not pub.published_at:
                continue
            if pub.account_id != self.settings.instagram_account_id:
                continue
            elapsed = (now() - utc(pub.published_at)).total_seconds() / 3600
            due = [h for h in SNAPSHOT_HOURS if elapsed >= h and f"{pub.id}:{h}" not in existing]
            if not due:
                continue
            provider = InstagramProvider(self.settings)
            try:
                values = await provider.metrics(pub.external_id)
                try:
                    followers = await provider.followers()
                except Exception:
                    followers = None
                    values.setdefault("missing_reasons", {})["followers"] = "account_metric_unavailable"
                run = self.store.get_run(pub.run_id)
                observed = now()
                # One observation can service overdue targets, but its real age remains unchanged.
                for target in due:
                    snapshot = MetricSnapshot(original_id=pub.run_id, platform=pub.platform,
                        account_id=pub.account_id, publication_id=pub.id,
                        published_at=utc(pub.published_at), observed_at=observed, target_hours=target,
                        reach=values.get("reach"), shares=values.get("shares"), views=values.get("views"),
                        average_watch_seconds=values.get("average_watch_seconds"),
                        duration_seconds=run.data["technical"].get("duration_seconds"), followers=followers,
                        provider_as_of=values.get("provider_as_of"), missing_reasons=values.get("missing_reasons", {}),
                        metric_definition_version=values["metric_definition_version"])
                    with self.store.transaction() as session:
                        key = f"{pub.id}:{target}"
                        if not session.scalar(select(Snapshot).where(Snapshot.key == key)):
                            session.add(Snapshot(key=key, publication_id=pub.id, target_hours=target,
                                observed_at=observed, data=snapshot.model_dump(mode="json")))
                            session.add(Audit(run_id=pub.run_id, stage="metrics_saved",
                                              message=f"Medición de {target} h guardada."))
            except Exception as error:
                self.store.audit(pub.run_id, "metrics", f"Lectura pendiente: {type(error).__name__}")
            finally:
                await provider.close()

    async def discover(self) -> int:
        from .providers.instagram import InstagramProvider
        provider = InstagramProvider(self.settings)
        try:
            candidates = await provider.discover(self.settings.hashtags, limit=100)
            for item in candidates:
                if not item.get("url"):
                    continue
                self.store.add_reference(url=item["url"], creator=item.get("creator") or "unknown",
                    caption=item.get("caption", ""), source="instagram_api", authorized=True,
                    media_url=item.get("media_url"), metadata_=item,
                    fingerprint=hashlib.sha256(f"instagram:{item['external_id']}".encode()).hexdigest())
            self.store.audit(None, "discovery", f"Investigación: {len(candidates)} candidatos observados")
            return len(candidates)
        finally:
            await provider.close()

    async def analyze_references(self):
        from .agents import AgentSuite
        from .media import MediaRenderer
        from .providers.http import download_media
        analyst = AgentSuite(self.settings, self.store)
        day = now().date().isoformat()
        with Session(self.store.engine) as session:
            completed_today = sum(1 for r in session.scalars(select(Reference))
                if r.metadata_.get("analysis_day") == day and r.metadata_.get("analysis_mode") == self.settings.mode)
        count = max(0, self.settings.daily_references - completed_today)
        pending = [r for r in self.store.references()
                   if not r.analysis or r.metadata_.get("analysis_mode") != self.settings.mode][:count]
        for ref in pending:
            if self.store.paused():
                return
            try:
                media = Path(ref.media_path) if ref.media_path and ref.authorized else None
                if media is None and ref.media_url and ref.authorized and self.settings.mode == "live":
                    media = self.settings.data_dir / "references" / f"{ref.id}.mp4"
                    await download_media(ref.media_url, media, max_bytes=60*1024*1024)
                if media:
                    renderer = MediaRenderer(self.settings)
                    if media.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                        from PIL import Image
                        with Image.open(media) as image:
                            image.verify()
                        coverage, features = "image", {}
                    else:
                        features = await renderer.analyze_reference(media, self.settings.data_dir / "references" / ref.id)
                        coverage = "video"
                    with self.store.transaction() as session:
                        saved = session.get(Reference, ref.id)
                        saved.media_path, saved.coverage = str(media), coverage
                        saved.metadata_ = {**saved.metadata_, "media_features": features}
                    ref.media_path, ref.coverage, ref.metadata_ = str(media), coverage, {**ref.metadata_, "media_features": features}
                analysis = await analyst.reference(ref, media)
                with self.store.transaction() as session:
                    saved = session.get(Reference, ref.id)
                    saved.analysis = analysis.model_dump(mode="json")
                    saved.metadata_ = {**saved.metadata_, "analysis_day": day, "analysis_mode": self.settings.mode}
            except Exception as error:
                self.store.audit(None, "reference", f"Referencia {ref.id}: análisis pendiente ({type(error).__name__})")

    async def tick(self):
        # Metrics continue even when new production is paused or its budget is exhausted.
        await self.collect_metrics()
        self.refresh_learning()
        if self.store.paused():
            return
        with Session(self.store.engine) as session:
            uncertain = list(session.scalars(select(Published).where(Published.status == "unknown", Published.platform == "instagram")))
        for pub in uncertain:
            if pub.account_id == self.settings.instagram_account_id and pub.container_id:
                try:
                    await self.publish(pub.run_id)
                except Exception:
                    pass  # Reconciliation is read-only; leave the unresolved record intact.
        local = now().astimezone(ZoneInfo(self.settings.timezone))
        day = local.date().isoformat()
        if self.settings.automation_enabled:
            with self.store.transaction() as session:
                control = session.get(Control, 1)
                research_due = control.schedule.get("research_day") != day
                if research_due:
                    control.schedule = {**control.schedule, "research_day": day}
            if research_due:
                try:
                    if self.settings.instagram_discovery_enabled:
                        await self.discover()
                    await self.analyze_references()
                    self.refresh_learning()
                except Exception as error:
                    self.store.audit(None, "research", f"Investigación pendiente ({type(error).__name__})")
            runs = self.store.runs()
            month_runs = [r for r in runs if utc(r.created_at).astimezone(ZoneInfo(self.settings.timezone)).strftime("%Y-%m") == local.strftime("%Y-%m") and r.status != "rejected"]
            with self.store.transaction() as session:
                control = session.get(Control, 1)
                make_due = (local.weekday() < 5 and control.schedule.get("production_day") != day
                            and len(month_runs) < self.settings.monthly_originals)
                if make_due:
                    control.schedule = {**control.schedule, "production_day": day}
            if make_due:
                self.store.create_run()
        candidates = [r for r in self.store.runs() if not r.data.get("batch_id") and
                      (r.status == "queued" or
                       (r.status == "running" and (not r.lease_until or utc(r.lease_until) < now())))]
        if candidates:
            await self.process(candidates[-1].id)
        if self.settings.publishing_enabled and local.hour >= self.settings.publish_hour and local.weekday() < 5:
            with Session(self.store.engine) as session:
                from datetime import datetime
                published_today = any((p.published_at and utc(p.published_at).astimezone(ZoneInfo(self.settings.timezone)).date() == local.date()) or
                    (p.data.get("attempted_at") and datetime.fromisoformat(p.data["attempted_at"]).astimezone(ZoneInfo(self.settings.timezone)).date() == local.date())
                    for p in session.scalars(select(Published).where(Published.platform == "instagram", Published.account_id == self.settings.instagram_account_id)))
            if not published_today:
                ready = [r for r in self.store.runs() if r.status in ("ready", "publishing")]
                if ready:
                    await self.publish(ready[-1].id)

    def refresh_learning(self) -> dict:
        runs = [run for run in self.store.runs() if not run.data.get("exclude_from_learning")]
        with Session(self.store.engine) as session:
            publications = list(session.scalars(select(Published).where(Published.run_id.in_([r.id for r in runs]))))
            if self.settings.mode == "live":
                publications = [p for p in publications if p.platform == "instagram"
                                and p.account_id == self.settings.instagram_account_id]
            snapshots = [s.data for s in session.scalars(select(Snapshot).where(Snapshot.publication_id.in_([p.id for p in publications])))]
        learned = learning_context(
            [{"id": r.id, "ordinal": r.ordinal, "mode": r.mode, "tone": r.tone,
              "family": r.family, "hook_variant": r.hook_variant} for r in runs],
            [{"id": p.id, "run_id": p.run_id, "platform": p.platform, "account_id": p.account_id,
              "status": p.status, "published_at": utc(p.published_at).isoformat() if p.published_at else None}
             for p in publications], snapshots)
        patterns = pattern_report([{"id": r.id, "created_at": utc(r.created_at).isoformat(),
                                    "analysis": r.analysis, "creator": r.creator}
                                   for r in self.store.references() if r.metadata_.get("analysis_mode") == self.settings.mode], now())
        learned["pattern_hypotheses"] = patterns["hypotheses"]
        learned["pattern_report"] = patterns
        with self.store.transaction() as session:
            control = session.get(Control, 1)
            key = f"learning:{self.settings.mode}:{self.settings.instagram_account_id}"
            previous = control.schedule.get(key, {})
            frozen = previous.get("frozen_baselines", {})
            for group in learned["baseline"]["groups"]:
                group_key = f"{group['platform']}:{group['account_id']}:{group['metric_definition_version']}"
                if group["ready_to_freeze"] and group_key not in frozen:
                    frozen[group_key] = {**group, "frozen_at": now().isoformat()}
            learned["frozen_baselines"] = frozen
            # Frozen observations, not a subsequently edited/imported baseline, govern labels.
            learned["high_performers"] = []
            ordinals = {r.id: r.ordinal for r in runs}
            for snapshot in snapshots:
                if snapshot.get("target_hours") != 168 or ordinals.get(snapshot.get("original_id"), -1) < 20:
                    continue
                group_key = f"{snapshot['platform']}:{snapshot['account_id']}:{snapshot.get('metric_definition_version', 'v1')}"
                if group_key in frozen:
                    performance = relative_performance(snapshot, frozen[group_key]["snapshots"])
                    if performance["high_relative_performance"]:
                        learned["high_performers"].append({"original_id": snapshot["original_id"], **performance})
            if learned["promoted_hook"] != previous.get("promoted_hook"):
                session.add(Audit(stage="learning", message="Decisión experimental actualizada; calidad y política sin cambios"))
            control.schedule = {**control.schedule, key: learned}
        return learned

    def state(self) -> dict:
        runs = self.store.runs()
        references = self.store.references()
        with Session(self.store.engine) as session:
            publications = list(session.scalars(select(Published).where(Published.run_id.in_([r.id for r in runs]))))
            snapshots = [s.data for s in session.scalars(select(Snapshot).where(Snapshot.publication_id.in_([p.id for p in publications])))]
            audits = list(session.scalars(select(Audit).order_by(Audit.created_at)))
            learned = session.get(Control, 1).schedule.get(f"learning:{self.settings.mode}:{self.settings.instagram_account_id}", {})
        experiment_records = []
        for run in runs:
            if run.data.get("exclude_from_learning") or not 20 <= run.ordinal < 60:
                continue
            for pub in publications:
                if pub.run_id != run.id or pub.status != "published":
                    continue
                experiment_records.append({"original_id": run.id, "tone": run.tone, "family": run.family,
                    "hook_variant": run.hook_variant, "platform": pub.platform, "account_id": pub.account_id,
                    "published_at": utc(pub.published_at).isoformat(), "simulated": self.settings.mode == "demo",
                    "snapshot": next((s for s in snapshots if s["publication_id"] == pub.id and s["target_hours"] == 168), None)})
        coverage = Counter(r.coverage for r in references)
        patterns = Counter((o["attribute"], o["value"].casefold()) for r in references if r.analysis
                           for o in r.analysis.get("observations", []) if o.get("confidence", 0) >= 0.7)
        return {"mode": self.settings.mode, "paused": self.store.paused(),
            "settings": {"monthly_budget": float(self.settings.monthly_budget),
                         "candidate_budget": float(self.settings.candidate_budget),
                         "monthly_originals": self.settings.monthly_originals,
                         "publishing_enabled": self.settings.publishing_enabled,
                         "automation_enabled": self.settings.automation_enabled},
            "budget": {k: float(v) for k, v in self.store.budget().items()},
            "capabilities": self.capabilities(), "coverage": {**coverage, "total": len(references),
                "analyzed": sum(bool(r.analysis) for r in references),
                "creators": len({r.creator for r in references if r.creator != "unknown"})},
            "patterns": [{"attribute": a, "value": v, "count": c} for (a, v), c in patterns.most_common(20)],
            "learning": learned,
            "runs": [{"id": r.id, "status": r.status, "title": visible_data(r).get("title") or r.title, "tone": r.tone, "family": r.family,
                "hook_variant": r.hook_variant, "created_at": utc(r.created_at).isoformat(),
                "error": r.error, "cost": float(self.store.cost(r.id)),
                "video_url": f"/api/runs/{r.id}/video" if visible_data(r).get("video_path") else None,
                "quality": visible_data(r).get("quality"),
                "events": [{"stage": a.stage, "message": a.message, "created_at": utc(a.created_at).isoformat()}
                           for a in audits if a.run_id == r.id]} for r in runs],
            "references": [{"id": r.id, "url": r.url, "creator": r.creator, "coverage": r.coverage,
                            "analysis": r.analysis, "created_at": utc(r.created_at).isoformat()} for r in references],
            "publications": [{"id": p.id, "original_id": p.run_id, "platform": p.platform,
                "status": p.status, "external_id": p.external_id, "account_id": p.account_id,
                "published_at": utc(p.published_at).isoformat() if p.published_at else None,
                "simulated": p.platform == "demo"} for p in publications],
            "metrics": snapshots, "metrics_summary": {**summarize_metrics(snapshots), "followers": follower_growth(snapshots)},
            "experiments": learned.get("experiments") or evaluate_experiment(experiment_records)}

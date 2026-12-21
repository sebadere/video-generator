"""ADK's graph controls the pipeline; the database controls all durable effects."""
import asyncio
import shutil
from contextlib import suppress
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from google.adk import Event, Runner, Workflow
from google.adk.sessions import InMemorySessionService
from google.adk.workflow import START
from google.genai import types

from .agents import AgentSuite
from .config import Settings
from .contracts import PolicyReport, QualityReport, Storyboard
from .db import BudgetExceeded, Store, UnresolvedOperation, now, uid
from .diagnostics import error_diagnostic, format_error
from .editorial import (
    ReviewBlocked,
    accept_review_board,
    batch_feedback_observations,
    guidance_for_run,
    mark_feedback_applied,
    prepare_review,
    provider_hold_reason,
    version_snapshot,
)
from .live import STARTS
from .media import MediaError, MediaRenderer
from .style import brand_asset_identity, character_reference, style_digest, style_for_run


class Paused(Exception):
    pass


class Pipeline:
    def __init__(self, settings: Settings, store: Store, *, agents=None, renderer=None, generator=None):
        self.settings, self.store = settings, store
        if renderer is None and (not shutil.which(settings.ffmpeg) or not shutil.which(settings.ffprobe)):
            raise ValueError("Instalar FFmpeg y ffprobe antes de generar contenido")
        self.agents = agents or AgentSuite(settings, store)
        self.renderer = renderer or MediaRenderer(settings)
        self.generator = generator

    def _check_pause(self, run_id: str | None = None):
        if self.store.paused():
            raise Paused("La fábrica está pausada")
        if run_id:
            reason = provider_hold_reason(self.store, self.store.get_run(run_id))
            if reason:
                raise Paused(reason)

    async def _artifact(self, run_id: str, key: str, kind: str, path: Path,
                        prompt=None, scene=None, reference=None):
        from .providers.gemini import IMAGE_RESERVATION_USD, GeminiProvider
        self._check_pause(run_id)
        if self.generator is None:
            self.generator = GeminiProvider(self.settings)
        op = self.store.operation(key)
        if op and op.status == "completed":
            saved = Path(op.result["artifact_path"])
            if not saved.is_file():
                if op.external_id:
                    self.store.audit(run_id, "production_started", STARTS["production"])
                    await self.generator.recover(op.external_id, saved, kind=kind)
                else:
                    raise UnresolvedOperation("Falta un artefacto ya facturado; restaurar respaldo")
            return saved
        operation_id = op.external_id if op else None
        if op and op.status in ("submitted", "unknown") and not operation_id:
            raise UnresolvedOperation("Generación incierta sin identificador; no se vuelve a cobrar automáticamente")
        if kind == "video" and self.settings.video_model != "gemini-omni-1.2-flash":
            raise ValueError("Actualizar tarifas y validación al cambiar modelo de video")
        if kind == "image" and self.settings.image_model != "gemini-nano-banana-3":
            raise ValueError("Actualizar tarifas y validación al cambiar modelo de imagen")
        maximum = IMAGE_RESERVATION_USD if kind == "image" else Decimal(scene.duration_seconds) * Decimal("0.08") + Decimal("0.10")
        self.store.reserve(key, run_id, kind, maximum,
                           self.settings.image_model if kind == "image" else self.settings.video_model)

        async def submitted(external_id):
            self.store.operation_submitted(key, external_id)

        self.store.audit(run_id, "production_started", STARTS["production"])
        self.store.operation_submitted(key, operation_id)
        try:
            if kind == "image":
                result = await self.generator.generate_image(prompt, path, operation_id=operation_id,
                                                               on_operation=submitted)
            else:
                result = await self.generator.generate_video(scene, reference, path,
                    operation_id=operation_id, on_operation=submitted)
            self.store.complete(key, {"artifact_path": result.artifact_path, "usage": result.usage}, result.cost_usd)
            return Path(result.artifact_path)
        except BaseException as error:
            self.store.operation_unknown(key, error)
            raise

    def graph(self, run_id: str) -> Workflow:
        directory = self.settings.data_dir / "runs" / run_id
        directory.mkdir(parents=True, exist_ok=True)

        async def research_context():
            self._check_pause(run_id)
            run = self.store.get_run(run_id)
            guide = guidance_for_run(self.settings, run)
            new_context = ("style_profile" not in run.data or "references" not in run.data
                           or (guide and not run.data.get("editorial_guidance")))
            if new_context:
                self.store.audit(run_id, "research_started", STARTS["research"])
            if guide and not run.data.get("editorial_guidance"):
                self.store.update_run(run_id, data={"editorial_guidance": guide})
            profile = style_for_run(self.settings, run.data)
            if "style_profile" not in run.data:
                fingerprint = style_digest(profile)
                self.store.update_run(run_id, data={"style_profile": profile.model_dump(mode="json"),
                                                    "style_profile_sha256": fingerprint})
                self.store.audit(run_id, "style", f"Perfil {profile.style_id} v{profile.version}; SHA256 {fingerprint}")
            if "references" not in run.data:
                refs = self.store.director_references(profile.style_id)
                self.store.update_run(run_id, data={"references": refs,
                    "models": {"analysis": self.settings.analysis_model,
                               "creative": self.settings.creative_model,
                               "image": self.settings.image_model, "video": self.settings.video_model}})
            if new_context:
                self.store.audit(run_id, "research", "Contexto congelado con cobertura y procedencia")
            return run_id

        async def screenplay():
            self._check_pause(run_id)
            run = self.store.get_run(run_id)
            revision = run.data.get("revision", 0)
            if run.data.get("storyboard_revision") == revision:
                mark_feedback_applied(self.store, run)
                return run_id
            self.store.audit(run_id, "script_started", STARTS["script"])
            if run.data.get("batch_feedback_observations", {}).get("storyboard_revision") != revision:
                observations = batch_feedback_observations(self.store, run)
                if observations:
                    self.store.update_run(run_id, data={"batch_feedback_observations": {
                        "storyboard_revision": revision, **observations}})
                    run = self.store.get_run(run_id)
            board = await self.agents.storyboard(run, run.data["references"], run.data.get("feedback", []), revision)
            review = accept_review_board(self.store, run, board, revision)
            self.store.update_run(run_id, title=board.brief.title, data={"storyboard": board.model_dump(mode="json"),
                "storyboard_revision": revision, "revision": revision,
                "storyboard_editorial_version": run.data.get("editorial_guidance", {}).get("version"), **review})
            mark_feedback_applied(self.store, self.store.get_run(run_id))
            self.store.audit(run_id, "script", f"Storyboard original; revisión {revision}")
            return run_id

        async def editorial_gate():
            self._check_pause(run_id)
            run = self.store.get_run(run_id)
            board = Storyboard.model_validate(run.data["storyboard"])
            revision = run.data["revision"]
            self.store.audit(run_id, "policy_started", STARTS["policy"])
            report = await self.agents.policy(run_id, board, revision)
            # Exact repetition is a deterministic veto independent of the model's opinion.
            signature = (board.brief.premise.casefold().strip(), board.brief.punchline.casefold().strip())
            for prior in self.store.runs():
                if prior.id != run_id and prior.status == "published" and prior.data.get("storyboard"):
                    other = prior.data["storyboard"]["brief"]
                    if self.settings.mode == "live" and signature == (other["premise"].casefold().strip(), other["punchline"].casefold().strip()):
                        report.original = False
                        report.reasons.append("Premisa y remate ya publicados por esta fábrica")
            self.store.update_run(run_id, data={"policy": report.model_dump(mode="json")})
            if report.passed:
                route = "produce"
            elif revision < self.settings.max_creative_revisions:
                self.store.update_run(run_id, data={"revision": revision + 1, "feedback": report.reasons})
                route = "rewrite"
            else:
                route = "reject"
            if report.passed:
                self.store.audit(run_id, "policy", "Control editorial aprobado")
            else:
                failed = [name for name, passed in (("contenido o viabilidad", report.allowed),
                    ("originalidad", report.original), ("claridad de política", report.unambiguous)) if not passed]
                self.store.audit(run_id, "policy_revision" if route == "rewrite" else "policy_blocked",
                                 ", ".join(failed))
            return Event(output=run_id, route=route)

        async def produce():
            self._check_pause(run_id)
            run = self.store.get_run(run_id)
            board = Storyboard.model_validate(run.data["storyboard"])
            if not PolicyReport.model_validate(run.data["policy"]).passed:
                raise ValueError("Producción bloqueada por política")
            versions = run.data.get("scene_versions", {})
            paths = []
            profile = style_for_run(self.settings, run.data)
            reference = character_reference(profile)
            if reference is None and self.settings.mode == "live":
                identity = brand_asset_identity(profile)
                reference = await self._artifact(run_id, f"brand:live:{identity}", "image",
                    self.settings.data_dir / f"brand-{identity}.png",
                    prompt=profile.character_reference_prompt + "\nVisual style: " + profile.visual_style)
            for scene in board.scenes:
                self._check_pause(run_id)
                attempt = versions.get(str(scene.index), 0)
                generation_revision = run.data.get("scene_generation_revision")
                suffix = f"-r{generation_revision}" if generation_revision is not None else ""
                key_suffix = f":revision:{generation_revision}" if generation_revision is not None else ""
                path = directory / f"scene-{scene.index}-{attempt}{suffix}.mp4"
                if self.settings.mode == "demo":
                    if not path.exists():
                        self.store.audit(run_id, "production_started", STARTS["production"])
                        await self.renderer.demo_scene(scene, path)
                else:
                    path = await self._artifact(run_id, f"{run_id}:scene:{scene.index}:{attempt}{key_suffix}",
                                               "video", path, scene=scene, reference=reference)
                paths.append(str(path))
                self.store.update_run(run_id, data={"scene_paths": paths, "scene_versions": versions})
            self.store.audit(run_id, "production", f"{len(paths)} escenas listas")
            return run_id

        async def montage():
            self._check_pause(run_id)
            run = self.store.get_run(run_id)
            board = Storyboard.model_validate(run.data["storyboard"])
            attempt = run.data.get("quality_attempt", 0)
            generation_revision = run.data.get("scene_generation_revision")
            suffix = f"-r{generation_revision}" if generation_revision is not None else ""
            output = directory / f"master-{attempt}{suffix}.mp4"
            media_error = False
            self.store.audit(run_id, "montage_started", STARTS["montage"])
            try:
                await self.renderer.assemble(board, [Path(p) for p in run.data["scene_paths"]], output,
                    caption_style=style_for_run(self.settings, run.data).caption_style)
                checks = await self.renderer.check(output, expected_duration=board.output_duration_seconds)
            except MediaError as error:
                checks = {"passed": False, "reasons": [str(error)]}
                media_error = True
            self.store.update_run(run_id, data={"video_path": str(output) if output.is_file() else None,
                                               "technical": checks, "media_error": media_error})
            self.store.audit(run_id, "montage", "Montaje, subtítulos y control técnico completados")
            return run_id

        async def quality_gate():
            self._check_pause(run_id)
            run = self.store.get_run(run_id)
            board = Storyboard.model_validate(run.data["storyboard"])
            attempt = run.data.get("quality_attempt", 0)
            if run.data.get("media_error"):
                report = QualityReport(hook_clarity=1, punchline_clarity=1, visual_coherence=1,
                    audiovisual_execution=1, technical_passed=False,
                    policy=PolicyReport.model_validate(run.data["policy"]),
                    reasons=run.data["technical"].get("reasons", []), repair_scene_indexes=[s.index for s in board.scenes])
            else:
                self.store.audit(run_id, "quality_started", STARTS["quality"])
                report = await self.agents.critic(run_id, board, Path(run.data["video_path"]), run.data["technical"], attempt)
            report.technical_passed = report.technical_passed and bool(run.data["technical"].get("passed"))
            self.store.update_run(run_id, data={"quality": report.model_dump(mode="json")})
            if report.passed:
                self.store.audit(run_id, "quality", "Calidad aprobada")
            else:
                failed = [name for name, passed in (("apertura", report.hook_clarity >= 4),
                    ("remate", report.punchline_clarity >= 4), ("coherencia visual", report.visual_coherence >= 4),
                    ("ejecución audiovisual", report.audiovisual_execution >= 4),
                    ("control técnico", report.technical_passed), ("política", report.policy.passed)) if not passed]
                if run.data.get("media_error"):
                    failed = ["control técnico"]
                self.store.audit(run_id, "quality_revision", ", ".join(failed))
            return Event(output=run_id, route="approve" if report.passed else "repair")

        async def repair():
            run = self.store.get_run(run_id)
            report = QualityReport.model_validate(run.data["quality"])
            board = Storyboard.model_validate(run.data["storyboard"])
            versions = dict(run.data.get("scene_versions", {}))
            targets = report.repair_scene_indexes or [s.index for s in board.scenes]
            if not report.policy.passed:
                return Event(output=run_id, route="reject")
            # The limit is per scene, not the number of whole-film evaluations.
            # Every repair increments at least one bounded scene version, so the
            # loop is finite even when successive reports target different scenes.
            if any(i < 0 or i >= len(board.scenes) or versions.get(str(i), 0) >= self.settings.max_scene_regenerations for i in targets):
                return Event(output=run_id, route="reject")
            for index in targets:
                versions[str(index)] = versions.get(str(index), 0) + 1
                # Incorporate concrete critic feedback into regenerated scenes only.
                board.scenes[index].visual_prompt += "\nCorregir: " + "; ".join(report.reasons)[:1500]
                board.scenes[index].audio_prompt += "\nCorregir: " + "; ".join(report.reasons)[:1500]
            self.store.update_run(run_id, data={"scene_versions": versions,
                "quality_attempt": run.data.get("quality_attempt", 0) + 1,
                "storyboard": board.model_dump(mode="json")})
            return Event(output=run_id, route="produce")

        async def approve():
            self.store.update_run(run_id, status="ready", error=None)
            approved = self.store.get_run(run_id)
            changes = {"approved_version": version_snapshot(approved)}
            if approved.data.get("feedback_revision"):
                changes["feedback_revision"] = {**approved.data["feedback_revision"], "state": "approved"}
            self.store.update_run(run_id, data=changes)
            self.store.audit(run_id, "ready", "Lista para el siguiente turno de publicación")
            return run_id

        async def reject():
            self.store.update_run(run_id, status="rejected", error="No superó los controles dentro del límite de revisiones")
            rejected = self.store.get_run(run_id)
            if rejected.data.get("feedback_revision"):
                self.store.update_run(run_id, data={"feedback_revision": {
                    **rejected.data["feedback_revision"], "state": "rejected"}})
            self.store.audit(run_id, "rejected", "Pieza descartada sin publicar")
            return run_id

        return Workflow(name="video_factory", max_concurrency=1, edges=[
            (START, research_context, screenplay, editorial_gate,
             {"produce": produce, "rewrite": screenplay, "reject": reject}),
            (produce, montage, quality_gate, {"approve": approve, "repair": repair}),
            (repair, {"produce": produce, "reject": reject}),
        ])

    async def run(self, run_id: str):
        original = self.store.get_run(run_id)
        if original.mode != self.settings.mode:
            raise ValueError("No se pueden mezclar ejecuciones demo y live")
        # A direct per-video run honors the same persisted hold as the batch runner.
        if provider_hold_reason(self.store, original):
            return
        pending = self.store.feedback_context(run_id)["pending"]
        if original.status in ("published", "rejected"):
            if pending:
                self.store.update_feedback_status([item["id"] for item in pending], "blocked",
                    blocked_reason="Esta pieza ya fue publicada o rechazada; no admite una nueva ejecución automática")
            return
        if original.status == "ready" and not pending:
            return  # A repeated job must not overwrite an already approved master.
        if not self.store.claim(run_id):
            return

        async def heartbeat():
            while True:
                await asyncio.sleep(30)
                self.store.update_run(run_id, lease_until=now() + timedelta(minutes=10))

        beating = asyncio.create_task(heartbeat())
        try:
            prepare_review(self.store, self.store.get_run(run_id), prior_status=original.status)
            sessions = InMemorySessionService()
            session_id = uid()
            await sessions.create_session(app_name="video_factory", user_id="local", session_id=session_id)
            runner = Runner(app_name="video_factory", node=self.graph(run_id), session_service=sessions)
            async for _ in runner.run_async(user_id="local", session_id=session_id,
                    new_message=types.Content(role="user", parts=[types.Part(text=run_id)])):
                pass
            if self.store.get_run(run_id).status == "running":
                pending = "batch_pending" if self.store.get_run(run_id).data.get("batch_id") else "queued"
                self.store.update_run(run_id, status=pending, error="Grafo interrumpido; pendiente de recuperación")
        except ReviewBlocked as error:
            # No new storyboard was accepted. Existing ready data is still aligned
            # with its approved media; a rejected new draft is stored separately.
            status = "ready" if original.status == "ready" else "blocked"
            self.store.update_run(run_id, status=status, error=None if status == "ready" else str(error))
        except (BudgetExceeded, UnresolvedOperation, Paused) as error:
            self.store.update_run(run_id, status="blocked", error=str(error))
            self.store.audit(run_id, "blocked", str(error))
        except asyncio.CancelledError:
            pending = "batch_pending" if self.store.get_run(run_id).data.get("batch_id") else "queued"
            self.store.update_run(run_id, status=pending, error="Ejecución interrumpida; se reconciliará al reanudar")
            raise
        except Exception as error:
            # Provider exception messages may contain URLs/tokens. Do not persist them.
            diagnostic = format_error(error)
            self.store.update_run(run_id, status="blocked", error=f"Etapa detenida ({diagnostic}); revisar configuración y operaciones",
                data={"last_error": error_diagnostic(error), "last_error_at": now().isoformat()})
            self.store.audit(run_id, "blocked", f"Error: {diagnostic}")
            if self.settings.mode == "demo":
                raise
        finally:
            beating.cancel()
            with suppress(asyncio.CancelledError):
                await beating
            self.store.update_run(run_id, lease_until=None)

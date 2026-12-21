import asyncio
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from video_factory.agents import AgentSuite
from video_factory.config import Settings
from video_factory.contracts import CaptionStyle, PolicyReport, QualityReport, Scene
from video_factory.db import Store, UnresolvedOperation
from video_factory.media import MediaError
from video_factory.providers.base import ProviderResult
from video_factory.style import character_reference, default_style, load_style, style_digest
from video_factory.workflow import Paused, Pipeline


@pytest.fixture
def setup(tmp_path):
    settings = Settings(
        _env_file=None,
        mode="demo",
        database_url=f"sqlite:///{tmp_path / 'factory.db'}",
        data_dir=tmp_path / "data",
        monthly_budget=Decimal("10"),
        candidate_budget=Decimal("4"),
        storage_provision=Decimal("0"),
    )
    store = Store(settings)
    yield settings, store
    store.engine.dispose()


class FakeAgents(AgentSuite):
    def __init__(
        self,
        settings,
        store,
        *,
        policy_pass=True,
        quality_pass=True,
        final_policy_pass=True,
        pause_after_storyboard=False,
    ):
        super().__init__(settings, store)
        self.policy_pass = policy_pass
        self.quality_pass = quality_pass
        self.final_policy_pass = final_policy_pass
        self.pause_after_storyboard = pause_after_storyboard
        self.storyboard_revisions = []
        self.policy_revisions = []
        self.critic_attempts = []

    async def storyboard(self, run, references, feedback, revision):
        self.storyboard_revisions.append(revision)
        board = await super().storyboard(run, references, feedback, revision)
        if self.pause_after_storyboard:
            self.store.pause(True)
        return board

    async def policy(self, run_id, board, revision):
        self.policy_revisions.append(revision)
        return PolicyReport(
            allowed=self.policy_pass,
            unambiguous=True,
            original=True,
            reasons=[] if self.policy_pass else ["Tema rechazado"],
        )

    async def critic(self, run_id, board, video, technical, attempt):
        self.critic_attempts.append(attempt)
        return QualityReport(
            hook_clarity=4 if self.quality_pass else 2,
            punchline_clarity=4,
            visual_coherence=4,
            audiovisual_execution=4,
            policy=PolicyReport(allowed=self.final_policy_pass, unambiguous=True, original=True),
            technical_passed=True,
            repair_scene_indexes=[0],
            reasons=[] if self.quality_pass else ["La apertura no se entiende"],
        )


class FakeRenderer:
    def __init__(self, *, technical_pass=True, interrupt_version=None):
        self.technical_pass = technical_pass
        self.interrupt_version = interrupt_version
        self.scene_paths = []
        self.master_paths = []
        self.caption_styles = []

    async def demo_scene(self, scene, path):
        if self.interrupt_version and path.name == self.interrupt_version:
            raise Paused("Pausa de prueba durante una reparación")
        self.scene_paths.append(path)
        path.write_bytes(b"fake-scene")

    async def assemble(self, board, paths, output, *, caption_style=None):
        assert all(path.exists() for path in paths)
        self.caption_styles.append(caption_style)
        self.master_paths.append(output)
        output.write_bytes(b"fake-master")

    async def check(self, output, expected_duration):
        assert output.exists()
        assert expected_duration == 12
        return {"passed": self.technical_pass}


class FakeGenerator:
    def __init__(self, *, fail=False, notify=True):
        self.fail = fail
        self.notify = notify
        self.calls = []
        self.recoveries = []

    async def generate_image(self, prompt, path, *, operation_id=None, on_operation=None):
        self.calls.append(("image", operation_id))
        if self.notify:
            await on_operation(operation_id or "provider-image-1")
        if self.fail:
            raise TimeoutError("Simulated request timeout")
        path.write_bytes(b"fake-image")
        return ProviderResult(str(path), operation_id="provider-image-1", cost_usd=Decimal("0.05"))

    async def generate_video(self, scene, reference, path, *, operation_id=None, on_operation=None):
        self.calls.append(("video", operation_id))
        if self.notify:
            await on_operation(operation_id or "provider-video-1")
        if self.fail:
            raise TimeoutError("Simulated request timeout")
        path.write_bytes(b"fake-video")
        return ProviderResult(str(path), operation_id="provider-video-1", cost_usd=Decimal("0.4"))

    async def recover(self, operation_id, path, *, kind):
        self.recoveries.append((operation_id, kind))
        path.write_bytes(b"recovered")


async def test_actual_adk_graph_rejects_policy_before_producing_any_video(setup):
    settings, store = setup
    run = store.create_run()
    agents = FakeAgents(settings, store, policy_pass=False)
    renderer, generator = FakeRenderer(), FakeGenerator()
    pipeline = Pipeline(settings, store, agents=agents, renderer=renderer, generator=generator)
    await pipeline.run(run.id)
    saved = store.get_run(run.id)
    assert saved.status == "rejected"
    assert saved.data["revision"] == 2
    assert agents.storyboard_revisions == [0, 1, 2]
    assert agents.policy_revisions == [0, 1, 2]
    assert renderer.scene_paths == []
    assert generator.calls == []
    assert store.cost(run.id) == 0
    await pipeline.run(run.id)
    assert agents.policy_revisions == [0, 1, 2]


async def test_successful_adk_graph_creates_ready_piece_with_quality_evidence(setup):
    settings, store = setup
    run = store.create_run()
    agents, renderer = FakeAgents(settings, store), FakeRenderer()
    await Pipeline(settings, store, agents=agents, renderer=renderer).run(run.id)
    saved = store.get_run(run.id)
    assert saved.status == "ready"
    assert Path(saved.data["video_path"]).exists()
    assert saved.data["policy"]["allowed"] is True
    assert saved.data["quality"]["technical_passed"] is True
    assert saved.lease_until is None
    assert len(renderer.scene_paths) == 2
    assert agents.critic_attempts == [0]


async def test_style_is_frozen_before_script_and_survives_restart_and_file_change(setup, tmp_path):
    settings, store = setup
    profile = default_style().model_copy(update={"visual_style": "Claymation en interiores cálidos.",
        "caption_style": CaptionStyle(font_family="mono_bold", background="none", uppercase=True)})
    settings.style_profile_path = tmp_path / "style.json"
    settings.style_profile_path.write_text(profile.model_dump_json())
    run = store.create_run()
    agents = FakeAgents(settings, store, pause_after_storyboard=True)
    await Pipeline(settings, store, agents=agents, renderer=FakeRenderer()).run(run.id)
    assert store.get_run(run.id).status == "blocked"
    newer = profile.model_copy(update={"version": 2, "visual_style": "Animación de papel.",
                                       "caption_style": CaptionStyle()})
    settings.style_profile_path.write_text(newer.model_dump_json())
    store.pause(False)
    resumed_renderer = FakeRenderer()
    await Pipeline(settings, store, agents=FakeAgents(settings, store), renderer=resumed_renderer).run(run.id)
    saved = store.get_run(run.id)
    assert saved.status == "ready"
    assert saved.data["style_profile"] == profile.model_dump(mode="json")
    assert saved.data["style_profile_sha256"] == style_digest(profile)
    assert resumed_renderer.caption_styles == [profile.caption_style]
    next_run = store.create_run()
    await Pipeline(settings, store, agents=FakeAgents(settings, store), renderer=FakeRenderer()).run(next_run.id)
    assert store.get_run(next_run.id).data["style_profile"] == newer.model_dump(mode="json")


async def test_series_still_reaches_director_every_generated_scene_and_final_critic(setup):
    settings, store = setup
    settings.style_profile_path = Path(__file__).resolve().parents[1] / "config/styles/retro-caba-30.json"
    profile = load_style(settings)
    still = character_reference(profile)
    assert still is not None
    agents = AgentSuite(settings, store)
    run = store.create_run()
    board = await agents.storyboard(run, [], [], 0)
    policy = await agents.policy(run.id, board, 0)
    quality = await agents.critic(run.id, board, Path("unused"), {"passed": True}, 0)
    settings.mode = "live"
    run = store.create_run()
    agents.ask = AsyncMock(side_effect=[board, policy, quality])
    generator = FakeGenerator()
    generator.generate_video = AsyncMock(wraps=generator.generate_video)
    await Pipeline(settings, store, agents=agents, renderer=FakeRenderer(), generator=generator).run(run.id)
    assert store.get_run(run.id).status == "ready"
    director, _, critic = agents.ask.await_args_list
    assert director.kwargs["character_still"] == critic.kwargs["character_still"] == still
    assert director.args[2]["style_profile"]["character_reference_sha256"] == still.stem
    assert critic.kwargs["media"].is_file()
    assert [call.args[1] for call in generator.generate_video.await_args_list] == [still, still]
    assert [kind for kind, _ in generator.calls] == ["video", "video"]


async def test_final_policy_failure_cannot_be_fixed_by_regenerating_until_approved(setup):
    settings, store = setup
    run = store.create_run()
    agents = FakeAgents(settings, store, final_policy_pass=False)
    renderer = FakeRenderer()
    await Pipeline(settings, store, agents=agents, renderer=renderer).run(run.id)
    assert store.get_run(run.id).status == "rejected"
    assert len(renderer.scene_paths) == 2
    assert agents.critic_attempts == [0]


async def test_technical_failure_cannot_be_overridden_by_an_approving_critic(setup):
    settings, store = setup
    run = store.create_run()
    agents, renderer = FakeAgents(settings, store), FakeRenderer(technical_pass=False)
    await Pipeline(settings, store, agents=agents, renderer=renderer).run(run.id)
    saved = store.get_run(run.id)
    assert saved.status == "rejected"
    assert saved.data["quality"]["technical_passed"] is False
    assert saved.data["quality_attempt"] == 2
    assert agents.critic_attempts == [0, 1, 2]


async def test_scene_repair_limit_survives_worker_restart(setup):
    settings, store = setup
    run = store.create_run()
    agents = FakeAgents(settings, store, quality_pass=False)
    renderer = FakeRenderer(interrupt_version="scene-0-1.mp4")
    await Pipeline(settings, store, agents=agents, renderer=renderer).run(run.id)
    saved = store.get_run(run.id)
    assert saved.status == "blocked"
    assert saved.data["quality_attempt"] == 1
    assert saved.data["scene_versions"]["0"] == 1

    reopened = Store(settings)
    try:
        agents2, renderer2 = FakeAgents(settings, reopened, quality_pass=False), FakeRenderer()
        await Pipeline(settings, reopened, agents=agents2, renderer=renderer2).run(run.id)
        final = reopened.get_run(run.id)
        assert final.status == "rejected"
        assert final.data["quality_attempt"] == 2
        assert final.data["scene_versions"]["0"] == 2
        repaired = final.data["storyboard"]["scenes"][0]
        assert "La apertura no se entiende" in repaired["visual_prompt"]
        assert "La apertura no se entiende" in repaired["audio_prompt"]
        assert "Corregir:" not in final.data["storyboard"]["scenes"][1]["audio_prompt"]
        assert agents2.storyboard_revisions == []
        assert agents2.critic_attempts == [1, 2]
        assert [p.name for p in renderer2.scene_paths] == ["scene-0-1.mp4", "scene-0-2.mp4"]
    finally:
        reopened.engine.dispose()


async def test_each_scene_has_its_own_repair_allowance(setup):
    settings, store = setup
    run = store.create_run()

    class AlternatingCritic(FakeAgents):
        async def critic(self, run_id, board, video, technical, attempt):
            report = await super().critic(run_id, board, video, technical, attempt)
            report.visual_coherence = 3 if attempt < 4 else 4
            report.repair_scene_indexes = [attempt % 2]
            return report

    agents, renderer = AlternatingCritic(settings, store), FakeRenderer()
    await Pipeline(settings, store, agents=agents, renderer=renderer).run(run.id)
    saved = store.get_run(run.id)
    assert saved.status == "ready"
    assert saved.data["scene_versions"] == {"0": 2, "1": 2}
    assert agents.critic_attempts == [0, 1, 2, 3, 4]
    assert len(renderer.scene_paths) == 6  # Two originals, then two repairs each.


async def test_paused_factory_does_not_start_or_continue_generation(setup):
    settings, store = setup
    run = store.create_run()
    agents, renderer = FakeAgents(settings, store, pause_after_storyboard=True), FakeRenderer()
    pipeline = Pipeline(settings, store, agents=agents, renderer=renderer)
    store.pause(True)
    await pipeline.run(run.id)
    assert store.get_run(run.id).status == "queued"
    assert agents.storyboard_revisions == []
    store.pause(False)
    await pipeline.run(run.id)
    assert store.get_run(run.id).status == "blocked"
    assert agents.storyboard_revisions == [0]
    assert renderer.scene_paths == []


async def test_unknown_generation_without_id_holds_budget_and_is_not_reissued(setup):
    settings, store = setup
    run = store.create_run()
    generator = FakeGenerator(fail=True, notify=False)
    pipeline = Pipeline(
        settings,
        store,
        agents=FakeAgents(settings, store),
        renderer=FakeRenderer(),
        generator=generator,
    )
    path = settings.data_dir / "character.png"
    with pytest.raises(TimeoutError):
        await pipeline._artifact(run.id, "uncertain-image", "image", path, prompt="character")
    assert store.operation("uncertain-image").status == "unknown"
    assert store.budget()["reserved"] == Decimal("2.50")
    with pytest.raises(UnresolvedOperation):
        await pipeline._artifact(run.id, "uncertain-image", "image", path, prompt="character")
    assert len(generator.calls) == 1


async def test_known_generation_resumes_provider_operation_without_new_submission(setup):
    settings, store = setup
    run = store.create_run()
    generator = FakeGenerator(fail=True)
    pipeline = Pipeline(
        settings,
        store,
        agents=FakeAgents(settings, store),
        renderer=FakeRenderer(),
        generator=generator,
    )
    path = settings.data_dir / "scene.mp4"
    scene = Scene(
        index=0, duration_seconds=6, visual_prompt="Original scene", audio_prompt="Original audio"
    )
    with pytest.raises(TimeoutError):
        await pipeline._artifact(run.id, "recover-video", "video", path, scene=scene)
    assert store.operation("recover-video").external_id == "provider-video-1"
    generator.fail = False
    result = await pipeline._artifact(run.id, "recover-video", "video", path, scene=scene)
    assert result == path
    assert generator.calls == [("video", None), ("video", "provider-video-1")]
    assert store.cost(run.id) == Decimal("0.4")
    assert store.budget()["reserved"] == 0
    await pipeline._artifact(run.id, "recover-video", "video", path, scene=scene)
    assert len(generator.calls) == 2


async def test_missing_completed_artifact_is_recovered_without_billing_again(setup):
    settings, store = setup
    run = store.create_run()
    generator = FakeGenerator()
    pipeline = Pipeline(
        settings,
        store,
        agents=FakeAgents(settings, store),
        renderer=FakeRenderer(),
        generator=generator,
    )
    path = settings.data_dir / "recover.png"
    await pipeline._artifact(run.id, "completed-image", "image", path, prompt="original character")
    path.unlink()
    await pipeline._artifact(run.id, "completed-image", "image", path, prompt="original character")
    assert path.exists()
    assert len(generator.calls) == 1
    assert generator.recoveries == [("provider-image-1", "image")]
    assert store.cost(run.id) == Decimal("0.05")


async def test_cancellation_releases_lease_without_discarding_durable_assignment(setup):
    settings, store = setup
    run = store.create_run()

    class CancelledAgents(FakeAgents):
        async def storyboard(self, *args, **kwargs):
            raise asyncio.CancelledError

    # ADK may consume the cancellation; the durable state must be retryable
    # regardless of whether its runner propagates the Python exception.
    try:
        await Pipeline(
            settings, store, agents=CancelledAgents(settings, store), renderer=FakeRenderer()
        ).run(run.id)
    except asyncio.CancelledError:
        pass
    saved = store.get_run(run.id)
    assert saved.status == "queued"
    assert saved.lease_until is None
    assert saved.data["assignment"] == run.data["assignment"]


async def test_montage_failure_once_repairs_before_calling_critic_and_becomes_ready(setup):
    settings, store = setup
    run = store.create_run()
    agents = FakeAgents(settings, store)

    class OnceFailingRenderer(FakeRenderer):
        assembly_attempts = 0

        async def assemble(self, board, paths, output, *, caption_style=None):
            self.assembly_attempts += 1
            if self.assembly_attempts == 1:
                raise MediaError("Montaje fallido de prueba")
            await super().assemble(board, paths, output, caption_style=caption_style)

    renderer = OnceFailingRenderer()
    await Pipeline(settings, store, agents=agents, renderer=renderer).run(run.id)
    saved = store.get_run(run.id)
    assert saved.status == "ready"
    assert saved.data["quality_attempt"] == 1
    assert saved.data["technical"]["passed"] is True
    assert saved.data["quality"]["technical_passed"] is True
    assert saved.data["media_error"] is False
    assert Path(saved.data["video_path"]).is_file()
    assert renderer.assembly_attempts == 2
    assert len(renderer.scene_paths) == 4
    assert agents.critic_attempts == [1]


async def test_permanent_montage_failure_rejects_after_two_repairs_without_critic_calls(setup):
    settings, store = setup
    run = store.create_run()
    agents = FakeAgents(settings, store)

    class AlwaysFailingRenderer(FakeRenderer):
        assembly_attempts = 0

        async def assemble(self, board, paths, output, *, caption_style=None):
            self.assembly_attempts += 1
            raise MediaError("Montaje fallido de prueba")

    renderer = AlwaysFailingRenderer()
    await Pipeline(settings, store, agents=agents, renderer=renderer).run(run.id)
    saved = store.get_run(run.id)
    assert saved.status == "rejected"
    assert saved.data["quality_attempt"] == 2
    assert saved.data["scene_versions"] == {"0": 2, "1": 2}
    assert saved.data["technical"]["passed"] is False
    assert saved.data["quality"]["technical_passed"] is False
    assert saved.data["quality"]["audiovisual_execution"] == 1
    assert saved.data["media_error"] is True
    assert saved.data["video_path"] is None
    assert renderer.assembly_attempts == 3
    assert len(renderer.scene_paths) == 6
    assert agents.critic_attempts == []


async def test_live_monitor_sees_editing_during_render_and_no_activity_afterward(setup):
    from video_factory.live import live_feed

    settings, store = setup
    run = store.create_run()
    editing, finish = asyncio.Event(), asyncio.Event()

    class ObservedRenderer(FakeRenderer):
        async def assemble(self, *args, **kwargs):
            editing.set()
            await finish.wait()
            await super().assemble(*args, **kwargs)

    execution = asyncio.create_task(Pipeline(settings, store, agents=FakeAgents(settings, store),
                                             renderer=ObservedRenderer()).run(run.id))
    try:
        await asyncio.wait_for(editing.wait(), timeout=10)
        feed = live_feed(store, None, 20)
        assert [(active["run_id"], active["stage"]) for active in feed["active"]] == [(run.id, "montage")]
        assert [(e["stage"], e["status"]) for e in feed["events"] if e["stage"] == "policy"] == [
            ("policy", "started"), ("policy", "completed")]
    finally:
        finish.set()
        await execution
    feed = live_feed(store, feed["cursor"], 20)
    assert not feed["active"]
    assert [(e["stage"], e["status"]) for e in feed["events"]] == [
        ("montage", "completed"), ("quality", "started"), ("quality", "completed"), ("system", "completed")]

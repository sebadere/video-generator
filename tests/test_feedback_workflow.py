from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from video_factory.agents import AgentSuite
from video_factory.config import Settings
from video_factory.contracts import PolicyReport, QualityReport
from video_factory.db import Control, Feedback, FeedbackEvent, Operation, Run, Store
from video_factory.editorial import (
    CABA_GUIDANCE,
    batch_feedback_observations,
    guidance_for_run,
    human_objective,
    needs_editorial_revision,
)
from video_factory.providers.base import ProviderResult
from video_factory.style import default_style, style_digest
from video_factory.workflow import Pipeline


class RecorderAgents:
    def __init__(self, settings, store, *, policy_reject_revision=None, pause_after_script=False, quality_pass=True):
        self.settings, self.store = settings, store
        self.demo = AgentSuite(settings.model_copy(update={"mode": "demo"}), store)
        self.director_calls, self.critic_calls = [], []
        self.policy_reject_revision = policy_reject_revision
        self.pause_after_script = pause_after_script
        self.quality_pass = quality_pass

    async def storyboard(self, run, references, feedback, revision):
        self.director_calls.append({"revision": revision, "human_feedback": human_objective(run)})
        board = await self.demo.storyboard(run, references, feedback, revision)
        board.brief.title = f"Draft {revision}"
        if self.pause_after_script:
            self.store.pause(True)
        return board

    async def policy(self, run_id, board, revision):
        allowed = revision != self.policy_reject_revision
        return PolicyReport(allowed=allowed, original=True, unambiguous=True,
                            reasons=[] if allowed else ["Reformular el conflicto antes de producir"])

    async def critic(self, run_id, board, video, technical, attempt):
        self.critic_calls.append({"attempt": attempt, "video": str(video),
                                 "human_feedback": human_objective(self.store.get_run(run_id))})
        return QualityReport(hook_clarity=4, punchline_clarity=4, visual_coherence=4,
            audiovisual_execution=4 if self.quality_pass else 2, technical_passed=True,
            policy=PolicyReport(allowed=True, original=True, unambiguous=True),
            reasons=[] if self.quality_pass else ["La oración se corta antes del remate"], repair_scene_indexes=[0])


class RecorderRenderer:
    def __init__(self):
        self.scenes, self.masters = [], []

    async def demo_scene(self, scene, path):
        self.scenes.append(path)
        path.write_bytes(path.name.encode())

    async def assemble(self, board, paths, output, *, caption_style=None):
        assert all(path.is_file() for path in paths)
        self.masters.append(output)
        output.write_bytes(board.brief.title.encode())

    async def check(self, output, expected_duration):
        return {"passed": output.is_file()}


@pytest.fixture
def setup(tmp_path):
    settings = Settings(_env_file=None, mode="demo", database_url=f"sqlite:///{tmp_path}/factory.db",
        data_dir=tmp_path / "data", monthly_budget=Decimal("150"), candidate_budget=Decimal("4"),
        storage_provision=0)
    store = Store(settings)
    yield settings, store
    store.engine.dispose()


async def approved(setup):
    settings, store = setup
    run = store.create_run()
    await Pipeline(settings, store, agents=RecorderAgents(settings, store), renderer=RecorderRenderer()).run(run.id)
    return store.get_run(run.id)


def comment(store, run_id):
    return store.add_feedback(run_id, "Se cortan las oraciones y el humor no da gracia; conflicto cotidiano y frases completas.",
                              store.feedback_version(run_id))


async def test_feedback_invalidates_board_and_assets_preserving_prior_approval(setup):
    settings, store = setup
    before = await approved(setup)
    original = deepcopy(before.data)
    old_bytes = Path(original["video_path"]).read_bytes()
    item = comment(store, before.id)
    assert store.get_run(before.id).data == original
    agents, renderer = RecorderAgents(settings, store), RecorderRenderer()
    await Pipeline(settings, store, agents=agents, renderer=renderer).run(before.id)
    current = store.get_run(before.id)
    assert current.status == "ready"
    assert [call["revision"] for call in agents.director_calls] == [1]
    assert agents.director_calls[0]["human_feedback"]["ids"] == [item["id"]]
    assert agents.critic_calls[0]["human_feedback"] == agents.director_calls[0]["human_feedback"]
    assert current.data["storyboard_revision"] == 1
    assert current.data["scene_versions"] == {"0": 1, "1": 1}
    assert set(current.data["scene_paths"]).isdisjoint(original["scene_paths"])
    assert current.data["video_path"] != original["video_path"]
    assert Path(original["video_path"]).read_bytes() == old_bytes
    assert current.data["version_history"][0]["quality"] == original["quality"]
    assert current.data["version_history"][0]["storyboard"] == original["storyboard"]
    assert current.data["approved_version"]["storyboard_revision"] == 1
    saved = store.list_feedback(before.id)[0]
    assert saved["status"] == "applied" and saved["applied_revision"] == 1
    # Repeated execution without new feedback must not overwrite approved files.
    await Pipeline(settings, store, agents=agents, renderer=renderer).run(before.id)
    assert len(agents.director_calls) == len(renderer.masters) == 1


async def test_policy_rewrite_keeps_first_applied_revision_and_human_objective(setup):
    settings, store = setup
    run = await approved(setup)
    item = comment(store, run.id)
    agents = RecorderAgents(settings, store, policy_reject_revision=1)
    await Pipeline(settings, store, agents=agents, renderer=RecorderRenderer()).run(run.id)
    result = store.get_run(run.id)
    assert result.status == "ready"
    assert result.data["storyboard_revision"] == 2
    assert [call["revision"] for call in agents.director_calls] == [1, 2]
    assert all(call["human_feedback"]["ids"] == [item["id"]] for call in agents.director_calls)
    assert agents.critic_calls[0]["human_feedback"]["ids"] == [item["id"]]
    assert store.list_feedback(run.id)[0]["applied_revision"] == 1
    assert result.data["feedback_revision"]["applied_revision"] == 1
    with Session(store.engine) as session:
        assert len(list(session.scalars(select(FeedbackEvent).where(FeedbackEvent.feedback_id == item["id"])))) == 2


async def test_restart_after_draft_does_not_consume_another_revision_or_approve_early(setup):
    settings, store = setup
    original = await approved(setup)
    item = comment(store, original.id)
    agents = RecorderAgents(settings, store, pause_after_script=True)
    await Pipeline(settings, store, agents=agents, renderer=RecorderRenderer()).run(original.id)
    draft = store.get_run(original.id)
    assert draft.status == "blocked"
    assert draft.data["quality"] is None and draft.data["policy"] is None and draft.data["video_path"] is None
    assert draft.data["approved_version"]["video_path"] == original.data["video_path"]
    assert store.list_feedback(original.id)[0]["status"] == "applied"  # Used by draft, not approved.
    assert draft.data["feedback_revision"]["state"] == "drafted"
    store.pause(False)
    reopened = Store(settings)
    try:
        resumed = RecorderAgents(settings, reopened)
        await Pipeline(settings, reopened, agents=resumed, renderer=RecorderRenderer()).run(original.id)
        assert reopened.get_run(original.id).status == "ready"
        assert resumed.director_calls == []
        assert resumed.critic_calls[0]["human_feedback"]["ids"] == [item["id"]]
        assert reopened.get_run(original.id).data["revision"] == 1
    finally:
        reopened.engine.dispose()


@pytest.mark.parametrize("blocker", ["creative_limit", "scene_limit", "piece_budget", "monthly_budget", "unknown", "submitted"])
async def test_blocked_review_keeps_approved_master_and_never_calls_agents(setup, blocker):
    settings, store = setup
    run = await approved(setup)
    if blocker == "creative_limit":
        store.update_run(run.id, data={"revision": 2, "storyboard_revision": 2})
    elif blocker == "scene_limit":
        store.update_run(run.id, data={"scene_versions": {"0": 2}})
    elif blocker == "piece_budget":
        store.reserve("prior-spend", run.id, "test", Decimal("2.60"))
        store.complete("prior-spend", {}, Decimal("2.60"))
    elif blocker == "monthly_budget":
        settings.monthly_budget = Decimal("1.40")
    else:
        store.reserve("uncertain-call", run.id, "director", Decimal("0.20"))
        store.operation_submitted("uncertain-call")
        if blocker == "unknown":
            store.operation_unknown("uncertain-call")
    before = store.get_run(run.id)
    budget = store.budget()
    item = comment(store, run.id)
    agents, renderer = RecorderAgents(settings, store), RecorderRenderer()
    await Pipeline(settings, store, agents=agents, renderer=renderer).run(run.id)
    current = store.get_run(run.id)
    assert current.status == "ready"
    for key in ("storyboard", "storyboard_revision", "quality", "video_path", "scene_versions"):
        assert current.data.get(key) == before.data.get(key)
    assert Path(current.data["video_path"]).read_bytes() == b"Draft 0"
    saved = next(row for row in store.list_feedback(run.id) if row["id"] == item["id"])
    assert saved["status"] == "blocked" and saved["blocked_reason"]
    assert agents.director_calls == renderer.scenes == renderer.masters == []
    assert store.budget() == budget


@pytest.mark.parametrize("blocker", ["pause", "provider_hold"])
async def test_operational_holds_leave_feedback_pending_without_claiming_ready(setup, blocker):
    settings, store = setup
    run = await approved(setup)
    comment(store, run.id)
    if blocker == "pause":
        store.pause(True)
    else:
        store.update_run(run.id, data={"batch_ledger_key": "demo:held"})
        with store.transaction() as session:
            control = session.get(Control, 1)
            control.schedule = {"editorial_batch_holds": {"demo:held": {"status": "active"}}}
    agents = RecorderAgents(settings, store)
    await Pipeline(settings, store, agents=agents, renderer=RecorderRenderer()).run(run.id)
    assert store.get_run(run.id).status == "ready"
    assert store.list_feedback(run.id)[0]["status"] == "pending"
    assert agents.director_calls == []


async def test_unaffordable_new_board_is_separate_and_does_not_mix_old_quality_with_new_script(setup):
    settings, store = setup
    original = await approved(setup)
    # Pass minimum feasibility (1.50) but fail this 12-second/two-source board (1.56).
    store.reserve("prior-spend", original.id, "test", Decimal("2.48"))
    store.complete("prior-spend", {}, Decimal("2.48"))
    comment(store, original.id)
    agents, renderer = RecorderAgents(settings, store), RecorderRenderer()
    await Pipeline(settings, store, agents=agents, renderer=renderer).run(original.id)
    saved = store.get_run(original.id)
    assert saved.status == "ready"
    assert saved.data["storyboard"] == original.data["storyboard"]
    assert saved.data["quality"] == original.data["quality"]
    assert saved.data["video_path"] == original.data["video_path"]
    assert saved.data["blocked_feedback_draft"]["storyboard_revision"] == 1
    assert saved.data["revision"] == 1  # The screenplay attempt is never reset.
    assert store.list_feedback(original.id)[0]["status"] == "blocked"
    assert len(agents.director_calls) == 1 and renderer.scenes == []


async def test_critic_can_reject_applied_feedback_and_old_master_remains_available(setup):
    settings, store = setup
    original = await approved(setup)
    comment(store, original.id)
    await Pipeline(settings, store, agents=RecorderAgents(settings, store, quality_pass=False),
                   renderer=RecorderRenderer()).run(original.id)
    failed = store.get_run(original.id)
    assert failed.status == "rejected"
    assert failed.data["quality"]["audiovisual_execution"] == 2
    assert failed.data["approved_version"]["video_path"] == original.data["video_path"]
    assert Path(original.data["video_path"]).read_bytes() == b"Draft 0"
    assert failed.data["scene_versions"]["0"] == 2
    assert store.list_feedback(original.id)[0]["status"] == "applied"


async def test_pending_caba_cache_is_revised_once_without_mutating_frozen_profile(setup):
    settings, store = setup
    run = await approved(setup)
    profile = default_style().model_copy(update={"style_id": "retro-caba-30"})
    store.update_run(run.id, status="batch_pending", data={"exclude_from_learning": True,
        "style_profile": profile.model_dump(mode="json"), "style_profile_sha256": style_digest(profile),
        "editorial_draft": {"premise": "Frozen draft", "punchline": "Frozen punchline"}})
    original = store.get_run(run.id)
    assert needs_editorial_revision(settings, original)
    agents = RecorderAgents(settings, store, pause_after_script=True)
    await Pipeline(settings, store, agents=agents, renderer=RecorderRenderer()).run(run.id)
    intermediate = store.get_run(run.id)
    assert intermediate.data["storyboard_editorial_version"] == CABA_GUIDANCE["version"]
    assert not needs_editorial_revision(settings, intermediate)
    store.pause(False)
    resumed = RecorderAgents(settings, store)
    await Pipeline(settings, store, agents=resumed, renderer=RecorderRenderer()).run(run.id)
    final = store.get_run(run.id)
    assert final.status == "ready" and resumed.director_calls == []
    assert final.data["revision"] == 1
    for key in ("style_profile", "style_profile_sha256", "editorial_draft"):
        assert final.data[key] == original.data[key]
    assert (final.tone, final.family, final.hook_variant) == (original.tone, original.family, original.hook_variant)


async def test_guidance_does_not_change_non_editorial_experiments(setup):
    settings, store = setup
    run = await approved(setup)
    profile = default_style().model_copy(update={"style_id": "retro-caba-30"})
    store.update_run(run.id, status="queued", data={"style_profile": profile.model_dump(mode="json"),
                                                  "style_profile_sha256": style_digest(profile)})
    assert guidance_for_run(settings, store.get_run(run.id)) == {}
    assert not needs_editorial_revision(settings, store.get_run(run.id))


async def test_real_agent_payloads_share_human_objective_and_require_complete_master_audio(setup, tmp_path):
    settings, store = setup
    run = await approved(setup)
    comment(store, run.id)
    await Pipeline(settings, store, agents=RecorderAgents(settings, store, pause_after_script=True),
                   renderer=RecorderRenderer()).run(run.id)
    run = store.get_run(run.id)
    suite = AgentSuite(settings, store)
    board = await suite.storyboard(run, [], [], 1)
    report = QualityReport(hook_clarity=4, punchline_clarity=4, visual_coherence=4,
        audiovisual_execution=4, technical_passed=True,
        policy=PolicyReport(allowed=True, original=True, unambiguous=True))
    suite.settings = settings.model_copy(update={"mode": "live"})
    suite.ask = AsyncMock(side_effect=[board, report])
    await suite.storyboard(run, [], [], 1)
    await suite.critic(run.id, board, tmp_path / "master.mp4", {"passed": True}, 1)
    director, critic = suite.ask.await_args_list
    assert director.args[2]["human_feedback"] == critic.args[2]["human_feedback"] == human_objective(run)
    assert "frase completa" in director.kwargs["instruction"]
    assert "oración del master" in critic.kwargs["instruction"]
    assert "Subtítulos completos no" in critic.kwargs["instruction"]
    assert "quality" not in critic.args[2]
    assert critic.kwargs["key"].endswith(":revision:1")


async def test_new_scene_operations_have_distinct_keys_and_do_not_reuse_approved_assets(setup):
    settings, store = setup
    run = await approved(setup)
    settings.mode = "live"  # Everything below uses injected fakes, no external client.
    store.update_run(run.id, mode="live")
    brand = settings.data_dir / "brand-v1.png"
    brand.write_bytes(b"brand-reference")
    store.reserve("brand:live:v1", run.id, "image", Decimal("2.50"), settings.image_model)
    store.complete("brand:live:v1", {"artifact_path": str(brand)}, Decimal("0.05"))
    comment(store, run.id)

    class Generator:
        async def generate_video(self, scene, reference, path, *, operation_id=None, on_operation=None):
            assert operation_id is None
            await on_operation(f"new-{scene.index}")
            path.write_bytes(b"new-scene")
            return ProviderResult(str(path), cost_usd=Decimal("0.05"))

    await Pipeline(settings, store, agents=RecorderAgents(settings, store), renderer=RecorderRenderer(),
                   generator=Generator()).run(run.id)
    assert store.get_run(run.id).status == "ready"
    with Session(store.engine) as session:
        keys = list(session.scalars(select(Operation.key).where(Operation.kind == "video")))
    assert set(keys) == {f"{run.id}:scene:0:1:revision:1", f"{run.id}:scene:1:1:revision:1"}
    assert store.cost(run.id) == Decimal("0.15")
    assert Path(run.data["video_path"]).read_bytes() == b"Draft 0"


async def test_blocked_feedback_informs_only_new_scripts_in_same_editorial_batch(setup):
    settings, store = setup
    source = await approved(setup)
    store.update_run(source.id, data={"batch_id": "caba", "exclude_from_learning": True,
                                     "revision": 2, "storyboard_revision": 2})
    item = comment(store, source.id)
    await Pipeline(settings, store, agents=RecorderAgents(settings, store), renderer=RecorderRenderer()).run(source.id)
    assert store.list_feedback(source.id)[0]["status"] == "blocked"
    target = store.create_run()
    store.update_run(target.id, data={"batch_id": "caba", "exclude_from_learning": True})
    # Different batch, non-editorial, own-piece and wrong-mode comments cannot leak.
    for batch, editorial, mode in (("other", True, "demo"), ("caba", False, "demo"), ("caba", True, "live")):
        with store.transaction() as session:  # Seed new immutable rows in the temporary test database.
            other = Run(mode=mode, ordinal=-1, tone="broad", family="absurd_daily", hook_variant="calibration",
                        data={"batch_id": batch, "exclude_from_learning": editorial})
            session.add(other)
            session.flush()
            session.add(Feedback(run_id=other.id, mode=mode, comment="Must not leak", version={}))
    store.add_feedback(target.id, "Own objective", store.feedback_version(target.id))
    target = store.get_run(target.id)
    observed = batch_feedback_observations(store, target)
    assert [row["feedback_id"] for row in observed["observations"]] == [item["id"]]
    assert observed["observations"][0]["original_id"] == source.id
    assert "oraciones" in observed["observations"][0]["comment"]
    suite = AgentSuite(settings, store)
    board = await suite.storyboard(target, [], [], 0)
    suite.settings = settings.model_copy(update={"mode": "live"})
    suite.ask = AsyncMock(return_value=board)
    # The store remains in offline demo mode: context isolation uses its ledger mode.
    await suite.storyboard(target, [], [], 0)
    assert suite.ask.call_args.args[2]["batch_feedback_observations"] == observed
    assert store.list_feedback(source.id)[0]["status"] == "blocked"
    assert store.list_feedback(target.id)[0]["status"] == "pending"
    store.update_run(target.id, data={"exclude_from_learning": False})
    assert batch_feedback_observations(store, store.get_run(target.id)) == {}


async def test_batch_observations_are_bounded_and_snapshotted_per_new_script(setup):
    settings, store = setup
    source, target = store.create_run(), store.create_run()
    for run in (source, target):
        store.update_run(run.id, data={"batch_id": "caba", "exclude_from_learning": True})
    for index in range(8):
        store.add_feedback(source.id, f"Comment {index}: " + "x"*1000, store.feedback_version(source.id))
    await Pipeline(settings, store, agents=RecorderAgents(settings, store), renderer=RecorderRenderer()).run(target.id)
    notes = store.get_run(target.id).data["batch_feedback_observations"]
    assert notes["storyboard_revision"] == 0
    assert len(notes["observations"]) == 6
    assert all(len(row["comment"]) == 600 and row["truncated"] for row in notes["observations"])
    assert all(row["status"] == "pending" for row in store.list_feedback(source.id))

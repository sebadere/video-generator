import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from video_factory.agents import AgentSuite
from video_factory.config import Settings
from video_factory.contracts import EditShot, PolicyReport, QualityReport, Storyboard, StyleProfile
from video_factory.db import Store
from video_factory.style import (
    brand_asset_identity,
    default_style,
    load_style,
    style_digest,
    style_for_run,
)


@pytest.fixture
def setup(tmp_path):
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path}/factory.db",
                        data_dir=tmp_path / "data", storage_provision=0)
    store = Store(settings)
    yield settings, store
    store.engine.dispose()


def write_profile(path: Path, **changes) -> StyleProfile:
    data = default_style().model_dump(mode="json") | changes
    profile = StyleProfile.model_validate(data)
    path.write_text(profile.model_dump_json())
    return profile


def test_invalid_profile_cannot_smuggle_policy_or_spending_overrides(setup, tmp_path):
    settings, _ = setup
    settings.style_profile_path = tmp_path / "style.json"
    settings.style_profile_path.write_text(default_style().model_dump_json()[:-1] + ',"candidate_budget":99}')
    with pytest.raises(ValidationError, match="candidate_budget"):
        load_style(settings)
    with pytest.raises(ValidationError):
        StyleProfile.model_validate(default_style().model_dump() | {"original_characters": [""]})


def test_snapshot_survives_removed_file_and_legacy_storyboard_keeps_its_brand(setup, tmp_path):
    settings, _ = setup
    settings.style_profile_path = tmp_path / "style.json"
    custom = write_profile(settings.style_profile_path, visual_style="Stop motion de papel.")
    snapshot = {"style_profile": custom.model_dump(mode="json"),
                "style_profile_sha256": style_digest(custom)}
    settings.style_profile_path.unlink()
    assert style_for_run(settings, snapshot) == custom
    assert style_for_run(settings, {"storyboard": {"brief": {}}}) == default_style()
    snapshot["style_profile"]["visual_style"] = "Cambio no registrado"
    with pytest.raises(ValueError, match="hash"):
        style_for_run(settings, snapshot)


def test_brand_cache_does_not_reuse_an_image_when_content_changes_without_version_bump():
    original = default_style()
    changed = StyleProfile.model_validate(original.model_dump() | {"visual_style": "Claymation"})
    assert brand_asset_identity(original) == "v1"
    assert brand_asset_identity(changed) != brand_asset_identity(original)
    assert style_digest(changed) == style_digest(StyleProfile.model_validate_json(changed.model_dump_json()))


def test_snapshot_before_caption_style_was_added_keeps_its_valid_hash(setup):
    settings, _ = setup
    legacy = default_style().model_dump(mode="json")
    legacy.pop("caption_style")
    digest = hashlib.sha256(json.dumps(legacy, sort_keys=True,
        separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    profile = style_for_run(settings, {"style_profile": legacy, "style_profile_sha256": digest})
    assert profile.caption_style == default_style().caption_style
    assert brand_asset_identity(profile) == "v1"


async def test_director_and_independent_critic_receive_same_frozen_profile(setup, tmp_path):
    settings, store = setup
    run = store.create_run()
    agents = AgentSuite(settings, store)
    board = await agents.storyboard(run, [], [], 0)
    profile = write_profile(tmp_path / "style.json", visual_style="Stop motion de papel.")
    store.update_run(run.id, data={"style_profile": profile.model_dump(mode="json"),
                                   "style_profile_sha256": style_digest(profile)})
    settings.style_profile_path = tmp_path / "style.json"
    write_profile(settings.style_profile_path, visual_style="Archivo cambiado después de empezar.")
    settings.mode = "live"  # Inject all inference: no client construction or external calls.
    report = QualityReport(hook_clarity=4, punchline_clarity=4, visual_coherence=4,
                           audiovisual_execution=4, technical_passed=True,
                           policy=PolicyReport(allowed=True, unambiguous=True, original=True))
    agents.ask = AsyncMock(side_effect=[board, report])
    await agents.storyboard(store.get_run(run.id), [], [], 0)
    await agents.critic(run.id, board, tmp_path / "master.mp4", {"passed": True}, 0)
    director, critic = agents.ask.await_args_list
    assert director.args[2]["style_profile"] == critic.args[2]["style_profile"] == profile.model_dump(mode="json")
    assert "quality" not in critic.args[2]  # No producer's self-evaluation leaks to the critic.
    assert store.cost(run.id) == 0


async def test_unrenderable_captions_revise_before_paid_editorial_or_generation(setup):
    settings, store = setup
    run = store.create_run()
    agents = AgentSuite(settings, store)
    board = await agents.storyboard(run, [], [], 0)
    board.scenes[0].caption = "demasiado " * 21
    settings.mode = "live"
    agents.ask = AsyncMock()
    report = await agents.policy(run.id, board, 0)
    assert not report.passed
    assert "caption_cues" in report.reasons[0]
    agents.ask.assert_not_awaited()
    assert store.cost(run.id) == 0


async def test_audio_guidance_rejects_unverified_trims_before_generation(setup):
    settings, store = setup
    run = store.create_run()
    agents = AgentSuite(settings, store)
    board = await agents.storyboard(run, [], [], 0)
    board = Storyboard.model_validate(board.model_dump() | {"edit_shots": [
        EditShot(source_scene_index=0, source_start_seconds=0.1, source_end_seconds=6),
        EditShot(source_scene_index=1, source_start_seconds=0, source_end_seconds=6),
    ]})
    store.update_run(run.id, data={"production_guidance": {"preserve_full_source_audio": True}})
    settings.mode = "live"
    agents.ask = AsyncMock()
    report = await agents.policy(run.id, board, 0)
    assert not report.passed
    assert "Conservar el intervalo completo" in report.reasons[0]
    agents.ask.assert_not_awaited()

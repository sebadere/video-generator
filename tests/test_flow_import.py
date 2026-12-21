import json
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select

from video_factory.batch import EditorialItem, prepare_batch
from video_factory.config import Settings
from video_factory.contracts import PolicyReport, QualityReport
from video_factory.db import Operation, Store
from video_factory.flow_import import FlowReview, _digest, import_flow
from video_factory.style import default_style


@pytest.fixture
def fixture(tmp_path):
    store = Store(Settings(_env_file=None, mode="demo", database_url=f"sqlite:///{tmp_path}/test.db",
                           data_dir=tmp_path / "data"))
    items = [EditorialItem(index=i, title=f"Original {i}", category="CABA", premise="Discusión",
        dialogue=[{"speaker": "Nora", "text": "¿Otra vez?"}], visual_hook="Una mirada",
        punchline="Remate", setting="CABA", family="absurd_daily") for i in range(20)]
    ids = prepare_batch(store, "caba-test", items, default_style(), Path("fixture.json"))
    video = tmp_path / "06.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        "color=c=yellow:s=720x1280:r=24", "-f", "lavfi", "-i", "sine=frequency=440",
        "-t", "10", "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", str(video)], check=True)
    # A test-only attestation; a real import must describe what an independent reviewer observed.
    review = FlowReview(position=6, original_id=ids[5], asset_id="isolated-fixture", sha256=_digest(video),
        model="Offline fixture", flow_credits=30, title="Original 6", prompt="Prompt original",
        reviewer="Fixture", visual_evidence="Campo amarillo", heard_dialogue="Onda de prueba",
        ending_observed="Termina el tono", complete_dialogue=True, quality=QualityReport(hook_clarity=4,
            punchline_clarity=4, visual_coherence=4, audiovisual_execution=4, technical_passed=True,
            policy=PolicyReport(allowed=True, original=True, unambiguous=True)))
    store.pause(True)
    yield store, ids, video, review
    store.engine.dispose()


async def test_import_preserves_original_id_pause_and_costs_and_is_idempotent(fixture):
    store, ids, video, review = fixture
    store.update_run(ids[5], data={"revision": 1, "scene_versions": {"0": 0}, "storyboard": {"old": True}})
    plan = await import_flow(store, "caba-test", video, review, apply=False)
    assert plan["passed"] and not plan["applied"]
    assert store.get_run(ids[5]).status == "batch_pending"
    result = await import_flow(store, "caba-test", video, review, apply=True)
    assert result["passed"] and store.paused()
    run = store.get_run(ids[5])
    assert run.status == "ready" and run.id == ids[5]
    assert run.data["revision"] == 2 and run.data["scene_versions"]["0"] == 1
    assert run.data["version_history"][0]["storyboard"] == {"old": True}
    assert run.data["flow_attempts"][0]["flow_credits"] == 30
    assert _digest(Path(run.data["video_path"])) == review.sha256
    assert _digest(store.settings.data_dir / "exports/caba-test/06.mp4") == review.sha256
    report = json.loads((store.settings.data_dir / "exports/caba-test/report.json").read_bytes())
    assert report["flow_credits"] == report["pieces"][5]["flow_credits"] == 30
    assert float(report["spent_usd"]) == float(report["reserved_usd"]) == 0
    result = await import_flow(store, "caba-test", video, review, apply=True)
    assert result["already_recorded"] and len(store.get_run(ids[5]).data["flow_attempts"]) == 1
    with store.transaction() as session:
        assert session.scalar(select(Operation.id)) is None
    duplicate = review.model_copy(update={"position": 7, "original_id": ids[6]})
    with pytest.raises(ValueError, match="ya tiene"):
        await import_flow(store, "caba-test", video, duplicate, apply=True)


async def test_wrong_original_missing_audio_evidence_and_bad_hash_cannot_approve(fixture):
    store, ids, video, review = fixture
    for changes, error in (({"position": 7}, "posición"), ({"sha256": "a"*64}, "SHA256")):
        with pytest.raises(ValueError, match=error):
            await import_flow(store, "caba-test", video, review.model_copy(update=changes), apply=True)
    rejected = review.model_copy(update={"complete_dialogue": False})
    result = await import_flow(store, "caba-test", video, rejected, apply=True)
    assert not result["passed"]
    run = store.get_run(ids[5])
    assert run.status == "batch_pending" and not run.data.get("video_path")
    assert run.data["flow_attempts"][0]["flow_credits"] == 30
    assert not (store.settings.data_dir / "exports/caba-test/06.mp4").exists()

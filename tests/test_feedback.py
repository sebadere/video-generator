from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from video_factory.batch import EditorialItem, prepare_batch
from video_factory.config import Settings
from video_factory.db import Feedback, FeedbackEvent, Operation, Store
from video_factory.service import Factory
from video_factory.style import default_style
from video_factory.web import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, mode="demo", database_url=f"sqlite:///{tmp_path}/factory.db",
        data_dir=tmp_path / "data", automation_enabled=False, publishing_enabled=False)
    monkeypatch.setattr(Factory, "tick", AsyncMock())
    app = create_app(settings)
    with TestClient(app) as value:
        yield value
    app.state.factory.store.engine.dispose()


def video_run(client):
    store = client.app.state.factory.store
    run = store.create_run()
    path = store.settings.data_dir / "runs" / run.id / "master-0.mp4"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"original-visible-version")
    store.update_run(run.id, status="ready", data={"video_path": str(path),
        "storyboard_revision": 0, "quality_attempt": 0, "scene_versions": {"0": 2}})
    return store, run.id, path


def post_comment(client, run_id, text="Más rápido y con un remate porteño.", version=None):
    version = version or client.get(f"/api/runs/{run_id}/feedback").json()["version"]
    return client.post(f"/api/runs/{run_id}/feedback", json={"comment": text, "expected_version": version})


def test_feedback_is_saved_while_paused_without_changing_approved_video_or_starting_work(client):
    store, run_id, path = video_run(client)
    store.pause(True)
    before = deepcopy(store.get_run(run_id).data)
    response = post_comment(client, run_id, "  Más rápido.  ")
    assert response.status_code == 201
    state = response.json()
    assert state["latest"]["comment"] == "Más rápido."
    assert state["latest"]["status"] == "pending"
    assert state["pending_count"] == 1
    assert state["iteration_blockers"][0]["code"] == "factory_paused"
    assert state["latest"]["version"]["video_sha256"]
    assert store.get_run(run_id).data == before
    assert store.get_run(run_id).status == "ready"
    assert path.read_bytes() == b"original-visible-version"
    with store.transaction() as session:
        assert list(session.scalars(select(Operation))) == []
    reopened = Store(store.settings)
    try:
        assert reopened.list_feedback(run_id)[0]["comment"] == "Más rápido."
    finally:
        reopened.engine.dispose()


@pytest.mark.parametrize("comment", ["", " \n \t ", "x"*4001])
def test_empty_or_overlong_comments_are_rejected(client, comment):
    _, run_id, _ = video_run(client)
    assert post_comment(client, run_id, comment).status_code == 422
    assert client.get(f"/api/runs/{run_id}/feedback").json()["history"] == []


def test_version_conflicts_cover_metadata_and_overwritten_bytes_without_relabeling_comment(client):
    store, run_id, path = video_run(client)
    old = store.feedback_version(run_id)
    store.update_run(run_id, data={"quality_attempt": 1})
    assert post_comment(client, run_id, version=old).status_code == 409
    current = store.feedback_version(run_id)
    path.write_bytes(b"different-montage-same-path")
    assert post_comment(client, run_id, version=current).status_code == 409
    assert client.get(f"/api/runs/{run_id}/video", params={"version": old["video_sha256"]}).status_code == 409
    assert store.list_feedback(run_id) == []
    assert post_comment(client, run_id).status_code == 201


def test_snapshot_follows_the_preserved_approved_video_during_a_new_revision(client):
    store, run_id, old_path = video_run(client)
    approved = store.feedback_version(run_id)
    new_path = old_path.with_name("master-1.mp4")
    new_path.write_bytes(b"unapproved-next-montage")
    store.update_run(run_id, status="running", data={"approved_version": approved,
        "storyboard_revision": 1, "quality_attempt": 1, "video_path": str(new_path)})
    assert store.feedback_version(run_id) == approved
    assert client.get(f"/api/runs/{run_id}/video").content == b"original-visible-version"
    result = post_comment(client, run_id, version=approved)
    assert result.status_code == 201
    assert result.json()["latest"]["version"] == approved


def test_mode_and_origin_cannot_be_spoofed_on_feedback_routes(client):
    store, run_id, _ = video_run(client)
    version = store.feedback_version(run_id)
    for origin in ("http://other.example", "https://testserver", "http://testserver:9999", "null"):
        response = client.post(f"/api/runs/{run_id}/feedback", headers={"Origin": origin},
                              json={"comment": "Comentario", "expected_version": version})
        assert response.status_code == 403
    assert client.post(f"/api/runs/{run_id}/feedback", headers={"Origin": "http://testserver"},
        json={"comment": "Comentario", "expected_version": version}).status_code == 201
    assert client.post(f"/api/runs/{run_id}/feedback", json={"comment": "X", "expected_version": version,
                                                          "mode": "live"}).status_code == 422
    store.update_run(run_id, mode="live")
    assert client.get(f"/api/runs/{run_id}/feedback").status_code == 404
    assert client.post(f"/api/runs/{run_id}/feedback", json={"comment": "X", "expected_version": version}).status_code == 404
    assert client.get(f"/api/runs/{run_id}/video").status_code == 404
    assert client.get("/api/runs/nonexistent/feedback").status_code == 404


def test_append_only_history_and_applied_status_require_a_persisted_later_revision(client):
    store, run_id, _ = video_run(client)
    first = post_comment(client, run_id, "Primer comentario").json()["latest"]
    second = post_comment(client, run_id, "Segundo comentario").json()["latest"]
    with pytest.raises(ValueError, match="revisión"):
        store.update_feedback_status([first["id"]], "applied")
    with pytest.raises(ValueError, match="persistida"):
        store.update_feedback_status([first["id"]], "applied", applied_revision=1)
    store.update_run(run_id, data={"storyboard_revision": 1, "storyboard": {"brief": {"title": "Nueva versión"}}})
    store.update_feedback_status([first["id"]], "applied", applied_revision=1)
    store.update_feedback_status([first["id"]], "applied", applied_revision=1)
    store.update_feedback_status([second["id"]], "blocked", blocked_reason="Se alcanzó el límite por pieza")
    history = store.list_feedback(run_id)
    assert history[0]["status"] == "blocked"
    assert history[1]["status"] == "applied"
    assert history[1]["applied_revision"] == 1
    assert store.get_run(run_id).status == "ready"  # Status event never approves or discards media.
    with store.transaction() as session:
        assert len(list(session.scalars(select(FeedbackEvent)))) == 4
    with pytest.raises(ValueError, match="append-only"):
        with store.transaction() as session:
            session.get(Feedback, first["id"]).comment = "Reescrito"
    with pytest.raises(ValueError, match="pendiente"):
        store.update_feedback_status([first["id"]], "pending")
    assert store.list_feedback(run_id)[1]["comment"] == "Primer comentario"


def test_agent_context_is_bounded_without_marking_omitted_comments_as_applied(client):
    store, run_id, _ = video_run(client)
    for i in range(11):
        assert post_comment(client, run_id, f"{i:02d}" + "x"*3998).status_code == 201
    context = store.feedback_context(run_id)
    assert len(context["pending"]) == 3
    assert sum(len(item["comment"]) for item in context["pending"]) == 12000
    assert context["omitted_pending_count"] == 8
    assert all(item["status"] == "pending" for item in store.list_feedback(run_id))


def seed_batch(client):
    store = client.app.state.factory.store
    items = [EditorialItem(index=i, title=f"Video {i}", category="programacion", premise=f"Premisa {i}",
        dialogue=[{"speaker": "Nora", "text": "Una frase."}], visual_hook="Un objeto absurdo",
        punchline=f"Remate {i}", setting="CABA", family="absurd_daily") for i in range(20)]
    ids = prepare_batch(store, "feedback-demo", items, default_style(), Path("manifest.json"))
    return store, ids


def test_batch_api_returns_only_same_origin_registered_media_and_durable_feedback(client, tmp_path):
    store, ids = seed_batch(client)
    response = client.get("/api/batches/feedback-demo")
    assert response.status_code == 200
    state = response.json()
    assert state["total"] == 20
    assert state["pieces"][0]["feedback"]["pending_count"] == 0
    assert state["pieces"][0]["video_url"] is None
    assert post_comment(client, ids[0], "Más remate").status_code == 201
    assert client.get("/api/batches/feedback-demo").json()["pieces"][0]["feedback"]["latest"]["comment"] == "Más remate"
    outside = tmp_path / "private.mp4"
    outside.write_bytes(b"private-content")
    store.update_run(ids[0], data={"video_path": str(outside)})
    assert client.get("/api/batches/feedback-demo").json()["pieces"][0]["video_url"] is None
    assert client.get(f"/api/runs/{ids[0]}/video").status_code == 404
    assert client.get("/api/batches/missing").status_code == 404
    store.update_run(ids[0], mode="live")
    assert client.get("/api/batches/feedback-demo").status_code == 404


def test_landing_batch_redirects_only_to_a_valid_local_slug(client):
    store, _ = seed_batch(client)
    with pytest.raises(ValueError, match="inválido"):
        create_app(store.settings, landing_batch_id="../../private")
    app = create_app(store.settings, landing_batch_id="feedback-demo")
    with TestClient(app) as gallery:
        response = gallery.get("/", follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"] == "/batches/feedback-demo"
        assert gallery.get("/dashboard").status_code == 200
        assert gallery.get("/batches/missing").status_code == 404
    app.state.factory.store.engine.dispose()

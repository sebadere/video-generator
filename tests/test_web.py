"""HTTP boundary tests: local access, durable actions, and safe file serving."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from video_factory.config import Settings
from video_factory.service import Factory
from video_factory.web import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        mode="demo",
        data_dir=tmp_path / "data",
        database_url=f"sqlite:///{tmp_path / 'factory.db'}",
        admin_token=SecretStr(""),
        gemini_api_key=SecretStr("test-gemini-secret"),
        instagram_token=SecretStr("test-instagram-secret"),
        instagram_account_id="",
        r2_access_key=SecretStr("test-storage-access"),
        r2_secret_key=SecretStr("test-storage-secret"),
        publishing_enabled=False,
        automation_enabled=False,
    )


@pytest.fixture
def client(settings, monkeypatch):
    # Exercise lifespan startup and shutdown without starting media production.
    monkeypatch.setattr(Factory, "tick", AsyncMock())
    application = create_app(settings)
    with TestClient(application) as test_client:
        yield test_client
    application.state.factory.store.engine.dispose()


def test_empty_state_is_honest_and_does_not_expose_secrets(client):
    response = client.get("/api/state")
    assert response.status_code == 200
    state = response.json()
    assert state["mode"] == "demo"
    assert state["runs"] == []
    assert state["references"] == []
    assert state["metrics"] == []
    assert state["publications"] == []
    assert state["budget"]["spent"] == 0
    assert state["budget"]["limit"] == 150
    assert state["settings"]["publishing_enabled"] is False
    for secret in ("test-gemini-secret", "test-instagram-secret", "test-storage-access", "test-storage-secret"):
        assert secret not in response.text
    assert response.headers["cache-control"] == "no-store"


def test_dashboard_and_static_assets_are_available(client):
    response = client.get("/")
    assert response.status_code == 200
    assert 'lang="es"' in response.text
    assert 'id="create-form"' in response.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/style.css").status_code == 200
    assert client.get("/health").json() == {"status": "ok", "mode": "demo"}
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"


def test_catalog_inventory_is_paged_and_separate_from_production(client):
    store = client.app.state.factory.store
    ordinary = store.add_reference(url="https://www.instagram.com/reel/abcde/", coverage="video",
                                   authorized=True, analysis={"summary": "Análisis previo"})
    def item(code, rank=None):
        return {"shortcode": code, "url": f"https://www.instagram.com/reel/{code}/", "selected_rank": rank,
                "source_files": ["festival.json"]}
    rows = [item("abcde"), item("fghij", 1)]
    assert store.import_catalog("modo-absurdo", rows) == {"added": 2, "updated": 0, "unchanged": 0}
    assert store.import_catalog("modo-absurdo", rows)["unchanged"] == 2
    assert client.get("/api/catalogs/modo-absurdo?limit=1").json() == {"total": 2, "offset": 0, "items": [rows[1]]}
    assert client.get("/api/catalogs/modo-absurdo?limit=1&offset=1").json()["items"] == [rows[0]]
    assert client.get("/api/catalogs/otro").json()["total"] == 0
    with pytest.raises(ValueError):
        store.import_catalog("modo-absurdo", [item("klmno"), item("klmno")])
    assert client.get("/api/catalogs/modo-absurdo").json()["total"] == 2
    assert [r.id for r in store.references()] == [ordinary.id]
    assert store.director_references("otro") == [ordinary.analysis]
    assert store.references()[0].authorized


def test_create_pause_resume_and_durable_assignment(client):
    created = client.post("/api/runs", json={"topic": "Un carpincho organiza una reunión"})
    assert created.status_code == 202
    original_id = created.json()["id"]
    state = client.get("/api/state").json()
    assert len(state["runs"]) == 1
    assert state["runs"][0]["id"] == original_id
    assert state["runs"][0]["status"] == "queued"
    assert state["runs"][0]["hook_variant"] == "calibration"
    assert client.post("/api/control", json={"paused": True}).json() == {"paused": True}
    assert client.post("/api/runs", json={}).status_code == 409
    assert client.get("/api/state").json()["paused"] is True
    assert client.post("/api/control", json={"paused": False}).status_code == 200
    assert client.post("/api/runs", json={}).status_code == 202
    assert len(client.get("/api/state").json()["runs"]) == 2


@pytest.mark.parametrize("topic", ["", "x" * 1001])
def test_invalid_topics_do_not_create_runs(client, topic):
    assert client.post("/api/runs", json={"topic": topic}).status_code == 422
    assert client.get("/api/state").json()["runs"] == []


def test_retry_retains_revision_limits_and_refuses_finished_runs(client):
    original_id = client.post("/api/runs", json={}).json()["id"]
    store = client.app.state.factory.store
    assert client.post(f"/api/runs/{original_id}/retry").status_code == 409
    store.update_run(original_id, status="blocked", error="Provider unavailable", data={"revision": 2, "quality_attempt": 2})
    response = client.post(f"/api/runs/{original_id}/retry")
    assert response.status_code == 202
    run = store.get_run(original_id)
    assert run.status == "queued"
    assert run.error is None
    assert run.data["revision"] == 2
    assert run.data["quality_attempt"] == 2
    store.update_run(original_id, status="published")
    assert client.post(f"/api/runs/{original_id}/retry").status_code == 409
    assert client.post("/api/runs/missing/retry").status_code == 404


def test_metadata_reference_is_deduplicated_without_claiming_video_coverage(client):
    payload = {"url": "https://example.com/reference", "creator": "test-creator", "caption": "Una animación de referencia"}
    first = client.post("/api/references", json=payload)
    second = client.post("/api/references", json=payload)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert first.json()["coverage"] == "metadata"
    refs = client.get("/api/state").json()["references"]
    assert len(refs) == 1
    assert refs[0]["analysis"] is None


@pytest.mark.parametrize("url", ["", "file:///tmp/video.mp4", "javascript:alert(1)", "https://user:password@example.com/reference", "missing-scheme"])
def test_invalid_reference_urls_are_rejected(client, url):
    assert client.post("/api/references", json={"url": url}).status_code == 422
    assert client.get("/api/state").json()["references"] == []


def test_local_reference_requires_available_file_and_explicit_authorization(client, settings):
    path = settings.data_dir / "references" / "test.png"
    path.write_bytes(b"test-image-placeholder")
    payload = {"url": "https://example.com/authorized", "media_path": str(path)}
    assert client.post("/api/references", json=payload).status_code == 422
    response = client.post("/api/references", json={**payload, "authorized": True})
    assert response.status_code == 201
    assert response.json()["coverage"] == "image"


def test_reference_path_must_remain_inside_library_even_through_symlinks(client, settings, tmp_path):
    private_file = tmp_path / "outside.png"
    private_file.write_bytes(b"not-a-reference")
    alias = settings.data_dir / "references" / "alias.png"
    alias.symlink_to(private_file)
    for path in (private_file, alias, settings.data_dir / "references" / "missing.png"):
        response = client.post("/api/references", json={"url": "https://example.com/reference", "media_path": str(path), "authorized": True})
        assert response.status_code == 422
    assert client.get("/api/state").json()["references"] == []


def test_video_serving_is_scoped_to_run_artifacts(client, settings, tmp_path):
    original_id = client.post("/api/runs", json={}).json()["id"]
    store = client.app.state.factory.store
    route = f"/api/runs/{original_id}/video"
    assert client.get(route).status_code == 404
    outside = tmp_path / "private.mp4"
    outside.write_bytes(b"private-file")
    store.update_run(original_id, data={"video_path": str(outside)})
    response = client.get(route)
    assert response.status_code == 404
    assert b"private-file" not in response.content
    alias = settings.data_dir / "runs" / "alias.mp4"
    alias.symlink_to(outside)
    store.update_run(original_id, data={"video_path": str(alias)})
    assert client.get(route).status_code == 404
    artifact = settings.data_dir / "runs" / "master.mp4"
    artifact.write_bytes(b"local-artifact")
    store.update_run(original_id, data={"video_path": str(artifact)})
    response = client.get(route)
    assert response.status_code == 200
    assert response.content == b"local-artifact"
    assert response.headers["content-type"] == "video/mp4"
    assert client.get("/api/runs/missing/video").status_code == 404


def test_configured_token_protects_reads_writes_and_media(settings, monkeypatch):
    monkeypatch.setattr(Factory, "tick", AsyncMock())
    application = create_app(settings.model_copy(update={"admin_token": SecretStr("local-test-token")}))
    with TestClient(application) as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/state").status_code == 401
        assert client.get("/api/state", headers={"X-Factory-Token": "incorrect"}).status_code == 401
        assert client.post("/api/runs", json={}).status_code == 401
        assert client.get("/api/runs/missing/video").status_code == 401
        assert client.get("/api/state", headers={"X-Factory-Token": "local-test-token"}).status_code == 200
        assert client.post("/api/runs", json={}, headers={"X-Factory-Token": "local-test-token"}).status_code == 202
    application.state.factory.store.engine.dispose()


@pytest.mark.parametrize("origin", ["https://other.example", "http://testserver:9999", "null"])
def test_cross_origin_mutations_are_rejected(client, origin):
    response = client.post("/api/control", json={"paused": True}, headers={"Origin": origin})
    assert response.status_code == 403
    assert client.get("/api/state").json()["paused"] is False


def test_same_origin_mutations_and_trusted_local_host(client):
    assert client.post("/api/control", json={"paused": True}, headers={"Origin": "http://testserver"}).status_code == 200
    assert client.get("/health", headers={"Host": "unexpected.example"}).status_code == 400


def test_discovery_respects_pause_and_surfaces_provider_failure(client, monkeypatch):
    discover = AsyncMock(return_value=3)
    monkeypatch.setattr(client.app.state.factory, "discover", discover)
    assert client.post("/api/references/discover").json() == {"count": 3}
    client.post("/api/control", json={"paused": True})
    assert client.post("/api/references/discover").status_code == 409
    assert discover.await_count == 1
    client.post("/api/control", json={"paused": False})
    discover.side_effect = RuntimeError("test secret should not be returned")
    response = client.post("/api/references/discover")
    assert response.status_code == 409
    assert "test secret" not in response.text


def test_live_feed_is_bounded_scoped_and_resumable(client):
    from video_factory.db import Run

    store = client.app.state.factory.store
    assert client.get("/api/live/events").json() == {
        "mode": "demo", "paused": False, "active": [], "cursor": 0, "events": [], "has_more": False}
    visible = store.create_run()
    other = store.create_run()
    with store.transaction() as session:
        session.get(Run, other.id).mode = "live"
    for stage, message in [("manual_production", "Reserva manual para una escena"),
                           ("human_review", "Se retira la versión por cambio de timbre"),
                           ("quality", "Nueva revisión de voz aprobada: no-mostrar-hash"),
                           ("publication", "Publicación confirmada en Instagram web: https://private/?token=abc")]:
        store.audit(visible.id, stage, message)
    store.audit(other.id, "quality", "Calidad aprobada")
    store.audit(None, "worker", "error privado de servicio")
    initial = client.get("/api/live/events?limit=2").json()
    assert [e["stage"] for e in initial["events"]] == ["quality", "publication"]
    assert all(e["run_id"] == visible.id for e in initial["events"])
    assert not initial["has_more"] and initial["active"] == []
    assert initial["events"][0]["at"].endswith("+00:00")
    assert "no-mostrar" not in str(initial) and "token=abc" not in str(initial)
    assert client.get(f"/api/live/events?after={initial['cursor']}").json()["events"] == []

    cursor, seen = 0, []
    while True:
        page = client.get(f"/api/live/events?after={cursor}&limit=2").json()
        seen.extend(page["events"])
        cursor = page["cursor"]
        if not page["has_more"]:
            break
    assert [e["status"] for e in seen] == ["info", "info", "revision", "completed", "completed"]
    assert [e["id"] for e in seen] == sorted({e["id"] for e in seen})
    assert cursor == initial["cursor"]
    assert client.get("/api/live/events?after=-1").status_code == 422


def test_live_feed_shows_only_active_owned_work(client):
    from datetime import timedelta

    from video_factory.db import now

    store = client.app.state.factory.store
    run = store.create_run()
    assert store.claim(run.id)
    store.audit(run.id, "policy_started", "Comienza")
    store.audit(run.id, "feedback_saved", "Comentario privado")
    feed = client.get("/api/live/events?limit=1").json()
    assert feed["active"] == [{"run_id": run.id, "title": run.title, "stage": "policy",
                              "since": feed["active"][0]["since"]}]
    store.audit(run.id, "policy_revision", "originalidad, https://private/?token=abc")
    feed = client.get(f"/api/live/events?after={feed['cursor']}").json()
    assert feed["active"] == []
    assert feed["events"][0]["message"] == "El guion vuelve a revisión por originalidad."
    store.audit(run.id, "script_started", "")
    store.update_run(run.id, lease_until=now() - timedelta(minutes=1))
    assert client.get("/api/live/events").json()["active"] == []
    assert store.claim(run.id)
    assert client.get("/api/live/events").json()["active"] == []

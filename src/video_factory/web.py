import asyncio
import hmac
import re
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import Settings
from .feedback import FeedbackRequest, FeedbackVersionConflict, visible_video_path
from .live import live_feed
from .service import Factory

PACKAGE = Path(__file__).parent


class RunRequest(BaseModel):
    topic: str = Field(default="Humor visual absurdo", min_length=1, max_length=1000)


class ControlRequest(BaseModel):
    paused: bool


class ReferenceRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    creator: str = Field(default="unknown", max_length=200)
    caption: str = Field(default="", max_length=10000)
    media_path: str | None = None
    authorized: bool = False


def create_app(settings: Settings | None = None, landing_batch_id: str | None = None) -> FastAPI:
    if landing_batch_id is not None and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", landing_batch_id):
        raise ValueError("Identificador de lote inválido")
    settings = settings or Settings()
    factory = Factory(settings)

    async def local_worker():
        while True:
            try:
                await factory.tick()
            except Exception as error:
                factory.store.audit(None, "worker", f"Ciclo detenido: {type(error).__name__}")
            await asyncio.sleep(2)

    @asynccontextmanager
    async def lifespan(app):
        task = None
        if settings.mode == "demo" and settings.database_url.startswith("sqlite"):
            task = asyncio.create_task(local_worker())
        yield
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="Fábrica de videos", lifespan=lifespan)
    app.state.factory = factory
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]", "testserver"])

    @app.middleware("http")
    async def local_access(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            token = settings.admin_token.get_secret_value()
            supplied = request.headers.get("X-Factory-Token", "")
            if token and not hmac.compare_digest(token, supplied):
                return JSONResponse({"detail": "Ingresá el token local del panel"}, status_code=401)
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                origin = request.headers.get("origin")
                if origin and (urlsplit(origin).scheme, urlsplit(origin).netloc) != (
                        request.url.scheme, request.headers.get("host")):
                    return JSONResponse({"detail": "Origen no permitido"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    app.mount("/static", StaticFiles(directory=PACKAGE / "static"), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index():
        if landing_batch_id:
            return RedirectResponse(f"/batches/{landing_batch_id}")
        return (PACKAGE / "templates" / "index.html").read_text()

    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard():
        return (PACKAGE / "templates" / "index.html").read_text()

    @app.get("/live", response_class=HTMLResponse)
    def live():
        return (PACKAGE / "templates" / "live.html").read_text()

    @app.get("/api/live/events")
    def live_events(after: int | None = Query(None, ge=0, le=9223372036854775807),
                    limit: int = Query(80, ge=1, le=200)):
        return live_feed(factory.store, after, limit)

    @app.get("/batches/{batch_id}", response_class=HTMLResponse)
    def batch_page(batch_id: str):
        try:
            factory.batch_state(batch_id)
        except KeyError:
            raise HTTPException(404, "Lote inexistente") from None
        return (PACKAGE / "templates" / "batch.html").read_text()

    @app.get("/api/batches/{batch_id}")
    def batch_state(batch_id: str):
        try:
            return factory.batch_state(batch_id)
        except KeyError:
            raise HTTPException(404, "Lote inexistente") from None

    @app.get("/health")
    def health():
        return {"status": "ok", "mode": settings.mode}

    @app.get("/api/state")
    def state():
        return factory.state()

    @app.get("/api/catalogs/{catalog}")
    def catalog_page(catalog: str, offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
        return factory.store.catalog_page(catalog, offset, limit)

    @app.post("/api/runs", status_code=202)
    def create_run(body: RunRequest):
        if factory.store.paused():
            raise HTTPException(409, "Reanudá la fábrica antes de crear una pieza")
        run = factory.store.create_run(body.topic)
        return {"id": run.id, "status": run.status}

    @app.post("/api/control")
    def control(body: ControlRequest):
        factory.store.pause(body.paused)
        return {"paused": body.paused}

    @app.post("/api/runs/{run_id}/retry", status_code=202)
    def retry(run_id: str):
        try:
            run = factory.store.get_run(run_id)
        except KeyError:
            raise HTTPException(404, "Pieza inexistente") from None
        if run.mode != settings.mode:
            raise HTTPException(404, "Pieza inexistente")
        if run.status not in ("blocked", "failed"):
            raise HTTPException(409, "Solo se pueden reanudar piezas bloqueadas")
        factory.store.update_run(run_id, status="queued", error=None)
        return {"id": run_id, "status": "queued"}

    @app.get("/api/runs/{run_id}/video")
    def video(run_id: str, version: str | None = None):
        try:
            run = factory.store.get_run(run_id)
        except KeyError:
            raise HTTPException(404, "Pieza inexistente") from None
        if run.mode != settings.mode:
            raise HTTPException(404, "Pieza inexistente")
        path = visible_video_path(factory.store, run)
        if path is None:
            raise HTTPException(404, "Video no disponible")
        if version is not None and version != factory.store.feedback_version(run_id)["video_sha256"]:
            raise HTTPException(409, "El video cambió; actualizá la versión visible")
        return FileResponse(path, media_type="video/mp4", filename=f"{run_id}.mp4")

    @app.get("/api/runs/{run_id}/feedback")
    def feedback(run_id: str):
        try:
            return factory.feedback_state(run_id)
        except KeyError:
            raise HTTPException(404, "Pieza inexistente") from None

    @app.post("/api/runs/{run_id}/feedback", status_code=201)
    def save_feedback(run_id: str, body: FeedbackRequest):
        try:
            factory.store.add_feedback(run_id, body.comment, body.expected_version.model_dump(mode="json"))
            return factory.feedback_state(run_id)
        except KeyError:
            raise HTTPException(404, "Pieza inexistente") from None
        except FeedbackVersionConflict:
            raise HTTPException(409, "El video cambió; revisá la versión actual antes de guardar") from None

    @app.post("/api/references", status_code=201)
    def add_reference(body: ReferenceRequest):
        parsed = urlsplit(body.url)
        if parsed.scheme not in ("https", "http") or not parsed.netloc or parsed.username or parsed.password:
            raise HTTPException(422, "Usá una URL de referencia sin credenciales")
        media_path = None
        coverage = "metadata"
        if body.media_path:
            candidate = Path(body.media_path).resolve()
            if not candidate.is_relative_to((settings.data_dir / "references").resolve()) or not candidate.is_file():
                raise HTTPException(422, "Importá el archivo dentro de data/references")
            if not body.authorized:
                raise HTTPException(422, "Confirmá que la referencia está habilitada para análisis")
            media_path = str(candidate)
            coverage = "image" if candidate.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") else "video"
        ref = factory.store.add_reference(url=body.url, creator=body.creator, caption=body.caption,
            media_path=media_path, authorized=body.authorized, coverage=coverage)
        return {"id": ref.id, "coverage": ref.coverage}

    @app.post("/api/references/discover", status_code=202)
    async def discover():
        if factory.store.paused():
            raise HTTPException(409, "La fábrica está pausada")
        try:
            count = await factory.discover()
            return {"count": count}
        except Exception as error:
            raise HTTPException(409, f"Descubrimiento no disponible ({type(error).__name__}); verificá la integración") from None

    return app

import asyncio
import json
import shutil
from pathlib import Path

import typer
import uvicorn

from .config import Settings
from .db import Store
from .service import Factory

app = typer.Typer(help="Fábrica local de videos originales con ADK")


@app.command()
def init():
    """Crear el esquema inicial y, si aplica, la cola PostgreSQL."""
    settings = Settings()
    Store(settings)
    if settings.database_url.startswith("postgresql"):
        from .jobs import initialize_queue
        asyncio.run(initialize_queue(settings))
    typer.echo("Base de datos inicializada")


@app.command()
def serve(port: int = 8765, host: str = "127.0.0.1"):
    """Abrir panel local. El worker demo está incluido si se usa SQLite."""
    from .web import create_app
    uvicorn.run(create_app(), host=host, port=port)


@app.command()
def worker():
    """Ejecutar la cola persistente y el calendario."""
    from .jobs import worker as run_worker
    asyncio.run(run_worker(Settings()))


@app.command()
def demo():
    """Producir un MP4 real con evaluación/publicación simuladas y costo cero."""
    settings = Settings()
    if settings.mode != "demo":
        raise typer.BadParameter("Usar FACTORY_MODE=demo para ejecutar esta prueba")
    factory = Factory(settings)
    run = factory.store.create_run("Prueba local: el cactus que pidió vacaciones")
    asyncio.run(factory.process(run.id))
    result = factory.store.get_run(run.id)
    typer.echo(json.dumps({"id": result.id, "status": result.status,
                           "video": result.data.get("video_path"), "error": result.error}, ensure_ascii=False))
    if result.status != "published":
        raise typer.Exit(1)


@app.command()
def create(topic: str = "Humor visual absurdo"):
    """Encolar una pieza; el worker respeta presupuesto y gates."""
    typer.echo(Store(Settings()).create_run(topic).id)


@app.command()
def discover():
    """Descubrir referencias por la API oficial de Instagram."""
    factory = Factory(Settings())
    typer.echo(f"Candidatos observados: {asyncio.run(factory.discover())}")


@app.command()
def analyze():
    """Analizar hasta el límite diario de referencias importadas."""
    asyncio.run(Factory(Settings()).analyze_references())


@app.command("import-reference")
def import_reference(file: Path, url: str, creator: str, caption: str = ""):
    """Importar un archivo propio/habilitado para análisis, sin reutilizarlo en producción."""
    settings = Settings()
    store = Store(settings)
    if not file.is_file() or file.suffix.lower() not in (".mp4", ".mov", ".webm", ".png", ".jpg", ".jpeg", ".webp"):
        raise typer.BadParameter("Seleccionar un archivo audiovisual compatible")
    import hashlib
    fingerprint = hashlib.sha256(file.read_bytes()).hexdigest()
    target = settings.data_dir / "references" / (fingerprint + file.suffix.lower())
    if file.resolve() != target.resolve():
        shutil.copyfile(file, target)
    ref = store.add_reference(url=url, creator=creator, caption=caption, authorized=True,
        media_path=str(target), fingerprint=fingerprint,
        coverage="image" if file.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") else "video")
    typer.echo(ref.id)


@app.command("import-catalog")
def import_catalog(file: Path, catalog: str = "modo-absurdo"):
    """Registrar el inventario editorial de Instagram sin enviar material al analista."""
    items = json.loads(file.read_text(encoding="utf-8"))["items"]
    typer.echo(json.dumps(Store(Settings()).import_catalog(catalog, items)))


@app.command()
def pause():
    """Pausar nuevas generaciones/publicaciones; conservar métricas y reservas."""
    Store(Settings()).pause(True)


@app.command()
def resume():
    Store(Settings()).pause(False)


@app.command()
def doctor(remote: bool = False):
    """Comprobar configuración; --remote realiza solo consultas de acceso/modelos."""
    settings = Settings()
    checks = {"mode": settings.mode, "ffmpeg": bool(shutil.which(settings.ffmpeg)),
              "ffprobe": bool(shutil.which(settings.ffprobe)), "capabilities": Factory(settings).capabilities()}

    async def check_remote():
        result = {}
        if settings.gemini_api_key.get_secret_value():
            from .providers.gemini import GeminiProvider
            try:
                available = await GeminiProvider(settings).available_models()
                wanted = [settings.analysis_model, settings.creative_model, settings.image_model, settings.video_model]
                result["models"] = {name: name in available or "models/"+name in available for name in wanted}
            except Exception as error:
                result["gemini"] = type(error).__name__
        if settings.instagram_token.get_secret_value():
            from .providers.instagram import InstagramProvider
            provider = InstagramProvider(settings)
            try:
                result["instagram"] = await provider.verify_access()
            except Exception as error:
                result["instagram"] = type(error).__name__
            finally:
                await provider.close()
        return result
    if remote:
        checks["remote"] = asyncio.run(check_remote())
    typer.echo(json.dumps(checks, ensure_ascii=False, indent=2))


@app.command()
def evaluate():
    """Evaluar el revisor editorial real con casos etiquetados; consume el presupuesto IA."""
    from .evaluation import evaluate_editorial
    settings = Settings()
    if settings.mode != "live":
        raise typer.BadParameter("La evaluación semántica requiere modo live y credenciales; demo no valida modelos")
    report = asyncio.run(evaluate_editorial(settings, Store(settings)))
    typer.echo(json.dumps(report, ensure_ascii=False, indent=2))
    if not report.get("passed", False):
        raise typer.Exit(1)


if __name__ == "__main__":
    app()

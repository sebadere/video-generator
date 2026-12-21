"""PostgreSQL-backed periodic work. One lock spans production and publication."""
import asyncio
import logging
from contextlib import suppress

import procrastinate
from procrastinate.jobs import Status
from sqlalchemy import create_engine, text

from .config import Settings
from .service import Factory


def queue_app(settings: Settings | None = None):
    settings = settings or Settings()
    if not settings.database_url.startswith("postgresql"):
        raise ValueError("Procrastinate requires PostgreSQL")
    dsn = settings.database_url.replace("postgresql+psycopg://", "postgresql://")
    app = procrastinate.App(connector=procrastinate.PsycopgConnector(conninfo=dsn, min_size=1, max_size=4))
    factory = Factory(settings)

    @app.periodic(cron="* * * * *")
    @app.task(name="factory_tick", queue="factory", lock="factory_tick", queueing_lock="factory_tick", retry=False)
    async def tick(timestamp: int = 0):
        await factory.tick()

    return app


async def initialize_queue(settings: Settings):
    app = queue_app(settings)
    async with app.open_async():
        # Only apply the initial schema if the dedicated queue tables do not exist.
        engine = create_engine(settings.database_url)
        with engine.connect() as connection:
            exists = connection.execute(text("SELECT to_regclass('procrastinate_jobs')")).scalar()
        engine.dispose()
        if not exists:
            await app.schema_manager.apply_schema_async()


async def recover_stalled_ticks(app) -> int:
    jobs = await app.job_manager.get_stalled_jobs(
        queue="factory", task_name="factory_tick", seconds_since_heartbeat=600)
    recovered = 0
    for job in jobs:
        await app.job_manager.finish_job(job, status=Status.FAILED, delete_job=False)
        recovered += 1
    return recovered


async def worker(settings: Settings):
    if settings.database_url.startswith("sqlite"):
        factory = Factory(settings)
        while True:
            await factory.tick()
            await asyncio.sleep(5)
    else:
        app = queue_app(settings)
        async with app.open_async():
            async def recover_stalled():
                while True:
                    # A dead periodic tick may hold the serial queue lock forever. End only
                    # ticks owned by workers whose heartbeat is stale. Domain checkpoints
                    # are resumed by the next tick; external calls are never blindly replayed.
                    try:
                        await recover_stalled_ticks(app)
                    except Exception as error:
                        logging.getLogger(__name__).warning("Queue recovery deferred: %s", type(error).__name__)
                    await asyncio.sleep(30)
            recovery = asyncio.create_task(recover_stalled())
            try:
                await app.run_worker_async(concurrency=1, queues=["factory"], stalled_worker_timeout=600)
            finally:
                recovery.cancel()
                with suppress(asyncio.CancelledError):
                    await recovery

from types import SimpleNamespace
from unittest.mock import AsyncMock, call

from procrastinate.jobs import Status

from video_factory.jobs import recover_stalled_ticks


async def test_recovery_only_finishes_dead_ticks_without_replaying_provider_calls():
    jobs = [SimpleNamespace(id=17), SimpleNamespace(id=19)]
    manager = SimpleNamespace(get_stalled_jobs=AsyncMock(return_value=jobs), finish_job=AsyncMock())
    assert await recover_stalled_ticks(SimpleNamespace(job_manager=manager)) == 2
    manager.get_stalled_jobs.assert_awaited_once_with(
        queue="factory", task_name="factory_tick", seconds_since_heartbeat=600)
    assert manager.finish_job.await_args_list == [call(job, status=Status.FAILED, delete_job=False) for job in jobs]

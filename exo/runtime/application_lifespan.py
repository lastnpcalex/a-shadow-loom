"""Main's startup and shutdown order.

``server.py`` composes the collaborators (reconciliation, schedulers, model
warm-up, supervisor factory) and passes them in; this module owns the order.

Startup reconciles the previous process before anything can launch: orphan
reaping precedes stale-draft cleanup and lease release, and queued launch
claims are reset before the scheduler starts. Shutdown closes admission first,
stops schedulers before draining providers so no new work is claimed, and
closes the database as the final act.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from exo.runtime.application_state import ApplicationState
from exo.runtime.background_tasks import finish_owned

AsyncFn = Callable[[], Awaitable[Any]]


@dataclass(frozen=True)
class LifespanDeps:
    state: ApplicationState
    database: Any
    cron_service: Any
    reap_orphan_generations: AsyncFn
    cleanup_stale_drafts: AsyncFn
    reload_pending_permissions: AsyncFn
    ensure_llama: AsyncFn
    warm_model_caches: AsyncFn
    update_model_ids: AsyncFn
    refresh_remote_models: AsyncFn
    queued_generation_scheduler: AsyncFn
    create_agent_supervisor: Callable[[], Any]
    close_generation_admission: AsyncFn
    drain_active_generations: AsyncFn


@asynccontextmanager
async def application_lifespan(deps: LifespanDeps):
    state, db, tasks = deps.state, deps.database, deps.state.tasks
    tasks.start()
    cron_scheduler_task = queued_generation_scheduler_task = None
    try:
        await db.init_db()
        await deps.cron_service.initialize()
        # Reap orphan CC/LLM subprocesses from prior server instances.
        await deps.reap_orphan_generations()
        # Clean up stale draft messages (empty assistant msgs older than 30 min)
        await deps.cleanup_stale_drafts()
        # Release only leases whose provider rows were successfully reaped. A
        # process tree that resisted termination keeps its row and serial lane.
        await db.release_stale_generation_leases()
        # Any launch claim belonged to the previous process. The durable queued
        # message remains canonical and will be picked up by the new scheduler.
        await db.reset_launching_queued_generations()
        # Re-broadcast pending permission requests from DB (server restart)
        await deps.reload_pending_permissions()
        # Ensure Llama Server is reachable (warns if not)
        tasks.spawn(deps.ensure_llama(), "ensure llama")
        # Warm the local-model caches in the background so a slow Llama
        # Server probe does not block startup.
        tasks.spawn(deps.warm_model_caches(), "warm model caches")
        # Sync model IDs from the running Llama Server into config
        tasks.spawn(deps.update_model_ids(), "sync model ids")
        tasks.spawn(deps.refresh_remote_models(), "refresh remote models")
        cron_scheduler_task = tasks.spawn(deps.cron_service.scheduler_loop(), "cron scheduler")
        queued_generation_scheduler_task = tasks.spawn(
            deps.queued_generation_scheduler(), "generation queue scheduler"
        )
        state.agent_supervisor = deps.create_agent_supervisor()
        await state.agent_supervisor.start()
        # Snapshot retention takes a SQLite write lock. Finish recovery first.
        from exo.metrics.usage_activity import activity

        tasks.spawn(activity.run(), "usage activity snapshots")
        yield
    finally:
        async def cleanup():
            # Share an admission barrier with launch admission. Once this lock
            # is released every launch that began earlier is registered as an
            # active generation, and every later launch sees shutdown=True.
            await deps.close_generation_admission()
            # Stop schedulers first so teardown cannot claim queued work or create
            # another generation while the existing providers are being drained.
            await tasks.cancel(cron_scheduler_task, "cron scheduler")
            await tasks.cancel(queued_generation_scheduler_task, "generation queue scheduler")
            if state.agent_supervisor:
                try:
                    await state.agent_supervisor.stop()
                except Exception as exc:
                    print(f"[SHUTDOWN] Agent supervisor cleanup failed: {exc}")
                state.agent_supervisor = None
            await tasks.drain()
            try:
                await deps.drain_active_generations()
            except Exception as exc:
                print(f"[SHUTDOWN] Generation drain failed: {exc}")
            # Generation finalizers can schedule cancellation-safe lease releases;
            # drain that final wave before disabling database access.
            await tasks.drain()
            # Nothing may open/reopen the process-global SQLite connection after
            # this point. The close and WAL checkpoint are the final lifecycle act.
            db.begin_shutdown()
            try:
                await db.close_db()
            except Exception as exc:
                print(f"[SHUTDOWN] Database close failed: {exc}")

        await finish_owned(asyncio.create_task(cleanup(), name="loom:application cleanup"))

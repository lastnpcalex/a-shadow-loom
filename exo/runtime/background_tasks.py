"""Application-owned auxiliary tasks, including schedulers and teardown work."""

import asyncio


async def finish_owned(task):
    """Drain owned cleanup despite repeated cancellation, then propagate it."""
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


class BackgroundTasks:
    def __init__(self):
        self.tasks: set[asyncio.Task] = set()
        self.stopping = False

    def start(self):
        if any(not task.done() for task in self.tasks):
            raise RuntimeError("Application tasks from the previous lifetime are still running")
        self.tasks.clear()
        self.stopping = False

    def spawn(self, coroutine, label, *, allow_during_shutdown=False):
        if self.stopping and not allow_during_shutdown:
            coroutine.close()
            return None
        task = asyncio.create_task(coroutine, name=f"loom:{label}")
        self.tasks.add(task)

        def finished(done):
            self.tasks.discard(done)
            if not done.cancelled() and (error := done.exception()) is not None:
                print(f"[BACKGROUND] {label} failed: {error}")

        task.add_done_callback(finished)
        return task

    @staticmethod
    async def cancel(task, label):
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            print(f"[SHUTDOWN] {label} cleanup failed: {exc}")

    async def drain(self):
        """Include work created by finalizers before SQLite closes."""
        async def finish():
            while tasks := [task for task in self.tasks if not task.done()]:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

        await finish_owned(asyncio.create_task(finish(), name="loom:drain background tasks"))

"""Manages background scan state and progress notifications."""

import asyncio
import threading
from typing import Optional

from pydantic import BaseModel


class ScanProgress(BaseModel):
    source_id: int
    phase: str = "idle"  # idle, discovering, processing, checking, converting, complete, error
    current: int = 0
    total: int = 0
    added: int = 0
    skipped: int = 0
    errors: int = 0
    sidecars_added: int = 0
    sidecars_changed: int = 0
    sidecars_removed: int = 0
    renamed: int = 0
    message: str = ""


class ScanManager:
    """Tracks scan state per source, notifies SSE subscribers."""

    def __init__(self, *, concurrent: bool = True) -> None:
        self._concurrent = concurrent
        self._progress: dict[int, ScanProgress] = {}
        self._events: dict[int, asyncio.Event] = {}
        self._loops: dict[int, asyncio.AbstractEventLoop] = {}
        self._global_lock = threading.Lock()

    def is_running(self, source_id: int) -> bool:
        p = self._progress.get(source_id)
        return p is not None and p.phase in ("discovering", "processing", "checking", "converting")

    def any_running(self) -> bool:
        return any(self.is_running(sid) for sid in self._progress)

    def can_start(self, source_id: int) -> bool:
        if self.is_running(source_id):
            return False
        if not self._concurrent and self.any_running():
            return False
        return True

    def start(self, source_id: int) -> ScanProgress:
        progress = ScanProgress(source_id=source_id, phase="discovering")
        self._progress[source_id] = progress
        self._events[source_id] = asyncio.Event()
        try:
            self._loops[source_id] = asyncio.get_running_loop()
        except RuntimeError:
            self._loops.pop(source_id, None)
        return progress

    def update(self, source_id: int, **kwargs: object) -> None:
        p = self._progress.get(source_id)
        if p is None:
            return
        changes = {key: value for key, value in kwargs.items() if hasattr(p, key)}
        # Replace rather than mutate: an SSE reader sends the object it has,
        # and must not find it changed (or already complete) when it decides
        # whether there is a newer state to send.
        self._progress[source_id] = p.model_copy(update=changes)
        self._notify(source_id)

    def _notify(self, source_id: int) -> None:
        """Wake SSE waiters. Safe to call from a worker thread: the event is
        owned by the loop captured at start(), so we set it via that loop."""
        event = self._events.get(source_id)
        if event is None:
            return
        loop = self._loops.get(source_id)
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(event.set)
        else:
            event.set()

    def complete(self, source_id: int, **kwargs: object) -> None:
        self.update(source_id, phase="complete", **kwargs)

    def fail(self, source_id: int, message: str = "") -> None:
        self.update(source_id, phase="error", message=message)

    def get_progress(self, source_id: int) -> Optional[ScanProgress]:
        """The state as it is now. Every update replaces it, so the object
        returned here does not change afterwards."""
        return self._progress.get(source_id)

    async def wait_for_update(self, source_id: int, timeout: float = 5.0) -> Optional[ScanProgress]:
        """Wait for a progress update, returning the current state."""
        event = self._events.get(source_id)
        if event is None:
            return None
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            event.clear()
        except asyncio.TimeoutError:
            pass
        return self._progress.get(source_id)

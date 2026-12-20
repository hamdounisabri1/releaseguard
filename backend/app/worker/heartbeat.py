"""The worker's heartbeat and GitHub reachability check (SCRUM-131).

Runs as its **own asyncio task** beside ``Worker.run_forever`` (see ``__main__``), never as a hook
inside it: jobs run one after the other and a slow one can hold that loop for minutes, while a
beat has to land every 15 s. Every 15 s it upserts this process's ``worker_heartbeats`` row;
every 5 minutes (and at start) it asks GitHub ``GET /app`` with the App's key and stores
``reachable`` / ``unreachable`` / ``not_configured`` with a reason code (``http_401``,
``timeout``, ``network``, ``error``), never exception text or a token.

A failure here (database or GitHub) is logged with the exception class only and never ends the
loop or the worker. The GitHub call runs in a sibling task, so a 10 s timeout never delays a beat.
"""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from app.core.logging import get_logger
from app.models.integrations import GitHubReachability
from app.repositories import system_status
from app.worker.runner import Clock, SessionFactory, error_name, utc_now

logger = get_logger(__name__)

HEARTBEAT_INTERVAL = timedelta(seconds=15)
GITHUB_CHECK_INTERVAL = timedelta(minutes=5)
PING_TIMEOUT_SECONDS = 10.0
WAKE_SECONDS = 5.0
WORKER_ID_MAX = 128


class Pingable(Protocol):
    async def ping(self) -> str | None: ...


def make_worker_id(hostname: str, pid: int, started_at: datetime) -> str:
    """``<host>:<pid>:<start epoch>``: a restart in a container (same host, same pid) is a new
    row, so a stale ``started_at`` is never reused. Cut to the column's width.
    """
    suffix = f":{pid}:{int(started_at.timestamp())}"
    return hostname[: WORKER_ID_MAX - len(suffix)] + suffix


@dataclass
class Heartbeat:
    session: SessionFactory
    github: Callable[[], Pingable | None]  # the CURRENT client: the settings reload swaps it
    worker_id: str
    clock: Clock = utc_now
    interval_seconds: float = WAKE_SECONDS
    started_at: datetime = field(init=False)
    _last_beat: datetime | None = field(default=None, init=False)
    _last_check: datetime | None = field(default=None, init=False)
    _check_task: asyncio.Task[None] | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.started_at = self.clock()

    async def beat(self) -> None:
        """One wake-up: write the beat if 15 s have passed, start the GitHub check if due."""
        now = self.clock()
        if self._last_beat is None or now - self._last_beat >= HEARTBEAT_INTERVAL:
            await asyncio.to_thread(self._write_beat, now)
            self._last_beat = now
        due = self._last_check is None or now - self._last_check >= GITHUB_CHECK_INTERVAL
        if due and (self._check_task is None or self._check_task.done()):
            self._check_task = asyncio.create_task(self._check_github(now))

    async def wait_idle(self) -> None:
        """Wait for a running GitHub check (tests, shutdown)."""
        if self._check_task is not None:
            await asyncio.shield(self._check_task)

    async def run(self, stop: asyncio.Event) -> None:
        try:
            while not stop.is_set():
                try:
                    await self.beat()
                except Exception as exc:
                    # Never fatal: a database blip must not stop the worker or this loop.
                    logger.warning("worker heartbeat failed", error=error_name(exc))
                with suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), self.interval_seconds)
        finally:
            if self._check_task is not None and not self._check_task.done():
                self._check_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._check_task

    # --- the two writes -----------------------------------------------------------------------

    def _write_beat(self, now: datetime) -> None:
        with self.session() as db:
            system_status.upsert_heartbeat(db, self.worker_id, started_at=self.started_at, now=now)
            db.commit()

    def _write_github(self, now: datetime, status: GitHubReachability, reason: str | None) -> None:
        with self.session() as db:
            # The row may have been pruned since the last beat: make sure it exists.
            system_status.upsert_heartbeat(db, self.worker_id, started_at=self.started_at, now=now)
            system_status.record_github(
                db, self.worker_id, status=status.value, reason=reason, now=now
            )
            db.commit()

    async def _check_github(self, now: datetime) -> None:
        """Ask GitHub and store the answer. Never raises (apart from cancellation)."""
        try:
            status, reason = await self._probe()
            await asyncio.to_thread(self._write_github, now, status, reason)
            self._last_check = now
        except Exception as exc:
            logger.warning("worker github check failed", error=error_name(exc))

    async def _probe(self) -> tuple[GitHubReachability, str | None]:
        client = self.github()
        if client is None:
            return GitHubReachability.NOT_CONFIGURED, None
        try:
            async with asyncio.timeout(PING_TIMEOUT_SECONDS):
                reason = await client.ping()
        except TimeoutError:
            reason = "timeout"
        except Exception as exc:
            logger.info("github ping failed", error=error_name(exc))
            reason = "error"
        if reason is None:
            return GitHubReachability.REACHABLE, None
        return GitHubReachability.UNREACHABLE, reason[:50]

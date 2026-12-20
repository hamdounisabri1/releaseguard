"""Worker entrypoint: ``python -m app.worker``. Stops cleanly on SIGINT/SIGTERM (Ctrl+C on
Windows), finishing the job in hand; a job cut off by a hard kill is re-run after its lease.

The settings the jobs run with are the environment's plus the credentials kept in
``instance_settings`` (ADR-0009). A GitHub App created through the manifest flow (SCRUM-143) is
stored while the worker runs, so ``SettingsReloader`` re-reads the store every
``RELOAD_INTERVAL_SECONDS`` and swaps the job registry when it changed: no restart needed.
"""

import asyncio
import os
import signal
import socket
from contextlib import suppress
from datetime import datetime

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.db.session import create_db_engine, create_session_factory
from app.services import instance_settings_service
from app.services.github_client import GitHubAppClient
from app.worker.heartbeat import Heartbeat, make_worker_id
from app.worker.registry import build_registry
from app.worker.runner import Worker, WorkerConfig, error_name, utc_now
from app.worker.sweeps import default_sweeps

logger = get_logger(__name__)

RELOAD_INTERVAL_SECONDS = 15.0

Fingerprint = tuple[int, datetime | None]


def _check_instance_settings(session_factory: sessionmaker[Session], settings: Settings) -> None:
    with session_factory() as db:
        instance_settings_service.check_key(db, settings)


class SettingsReloader:
    """Keeps the worker's job registry in step with the stored credentials."""

    def __init__(
        self,
        worker: Worker,
        session_factory: sessionmaker[Session],
        env_settings: Settings,
        github: GitHubAppClient | None,
        fingerprint: Fingerprint | None,
    ) -> None:
        self.worker = worker
        self._session_factory = session_factory
        self._env_settings = env_settings
        self.github = github
        self.fingerprint = fingerprint
        # Replaced clients stay open: a job still running may hold one. Closed at shutdown.
        self._retired: list[GitHubAppClient] = []

    def _read_fingerprint(self) -> Fingerprint:
        with self._session_factory() as db:
            return instance_settings_service.fingerprint(db)

    def _read_effective(self) -> Settings:
        with self._session_factory() as db:
            return instance_settings_service.effective_settings(db, self._env_settings)

    async def reload_once(self) -> bool:
        """Swap in the registry for the current store when it changed; ``True`` if it did."""
        fingerprint = await asyncio.to_thread(self._read_fingerprint)
        if fingerprint == self.fingerprint:
            return False
        settings = await asyncio.to_thread(self._read_effective)
        github = GitHubAppClient.from_settings(settings)
        self.worker.jobs = build_registry(settings, github)
        if self.github is not None:
            self._retired.append(self.github)
        self.github = github
        self.fingerprint = fingerprint
        logger.info("instance settings reloaded", github_configured=github is not None)
        return True

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), RELOAD_INTERVAL_SECONDS)
            if stop.is_set():
                return
            try:
                await self.reload_once()
            except Exception as exc:  # never stop the worker over a reload
                logger.error("instance settings reload failed", error=error_name(exc))

    async def aclose(self) -> None:
        for client in (*self._retired, *([self.github] if self.github is not None else [])):
            await client.aclose()


async def main() -> None:
    env_settings = get_settings()
    configure_logging(env_settings.log_level)
    engine = create_db_engine(env_settings.database_url)
    session_factory = create_session_factory(engine)
    # A wrong or missing SECRETS_ENCRYPTION_KEY with rows stored raises SecretsKeyError (fixed
    # message, no values) and the worker doesn't start. The API process does the rotation.
    await asyncio.to_thread(_check_instance_settings, session_factory, env_settings)

    def load() -> tuple[Fingerprint, Settings]:
        with session_factory() as db:
            fingerprint = instance_settings_service.fingerprint(db)
            return fingerprint, instance_settings_service.effective_settings(db, env_settings)

    fingerprint, settings = await asyncio.to_thread(load)
    github = GitHubAppClient.from_settings(settings)
    worker = Worker(
        session=session_factory,
        jobs=build_registry(settings, github),
        sweeps=default_sweeps(settings),
        config=WorkerConfig.from_settings(settings),
    )
    reloader = SettingsReloader(worker, session_factory, env_settings, github, fingerprint)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        # Not available on Windows' event loop; Ctrl+C then raises KeyboardInterrupt instead.
        with suppress(NotImplementedError):
            loop.add_signal_handler(signum, stop.set)
    reload_task = asyncio.create_task(reloader.run(stop))
    # Its own task, so a job that runs for minutes never delays a beat; it reads the CURRENT
    # client each time, since the reload swaps it (SCRUM-131).
    started_at = utc_now()
    heartbeat = Heartbeat(
        session=session_factory,
        github=lambda: reloader.github,
        worker_id=make_worker_id(socket.gethostname(), os.getpid(), started_at),
        clock=utc_now,
    )
    heartbeat_task = asyncio.create_task(heartbeat.run(stop))
    try:
        await worker.run_forever(stop)
    finally:
        stop.set()
        for task in (reload_task, heartbeat_task):
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await reloader.aclose()
        engine.dispose()


if __name__ == "__main__":
    with suppress(KeyboardInterrupt):
        asyncio.run(main())

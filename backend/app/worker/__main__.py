"""Worker entrypoint: ``python -m app.worker``. Stops cleanly on SIGINT/SIGTERM (Ctrl+C on
Windows), finishing the job in hand; a job cut off by a hard kill is re-run after its lease.
"""

import asyncio
import signal
from contextlib import suppress

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.session import create_db_engine, create_session_factory
from app.services import instance_settings_service
from app.services.github_client import GitHubAppClient
from app.worker.registry import build_registry
from app.worker.runner import Worker, WorkerConfig
from app.worker.sweeps import default_sweeps


def _check_instance_settings(session_factory: sessionmaker[Session], settings: Settings) -> None:
    with session_factory() as db:
        instance_settings_service.check_key(db, settings)


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = create_db_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    # A wrong or missing SECRETS_ENCRYPTION_KEY with rows stored raises SecretsKeyError (fixed
    # message, no values) and the worker doesn't start. The API process does the rotation.
    await asyncio.to_thread(_check_instance_settings, session_factory, settings)
    github = GitHubAppClient.from_settings(settings)
    worker = Worker(
        session=session_factory,
        jobs=build_registry(settings, github),
        sweeps=default_sweeps(settings),
        config=WorkerConfig.from_settings(settings),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        # Not available on Windows' event loop; Ctrl+C then raises KeyboardInterrupt instead.
        with suppress(NotImplementedError):
            loop.add_signal_handler(signum, stop.set)
    try:
        await worker.run_forever(stop)
    finally:
        if github is not None:
            await github.aclose()
        engine.dispose()


if __name__ == "__main__":
    with suppress(KeyboardInterrupt):
        asyncio.run(main())

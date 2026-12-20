"""The worker heartbeat and the GitHub reachability check (SCRUM-131). A frozen clock decides what
a wake-up writes; the GitHub side is a fake client (the real ``ping`` is in test_github_client).
"""

import asyncio
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.models import WorkerHeartbeat
from app.repositories import system_status
from app.schemas.jobs import JobKind, VerifyInstallationPayload
from app.services.jobs import enqueue
from app.worker import heartbeat as heartbeat_module
from app.worker.heartbeat import Heartbeat, make_worker_id
from app.worker.runner import ClaimedJob, JobContext, JobSpec, Worker, WorkerConfig
from tests.factories import make_workspace

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
WORKER = "host:1:1"
SECRET = "ghs_secret123"  # noqa: S105 (a fake token the reason code must never carry)


class StepClock:
    """Moves on by ``step`` seconds each time it is read (0: stands still until ``advance``)."""

    def __init__(self, step: float = 0.0) -> None:
        self.now = NOW
        self.step = step

    def __call__(self) -> datetime:
        current = self.now
        self.now += timedelta(seconds=self.step)
        return current

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class FakeGitHub:
    def __init__(self, outcome: str | BaseException | None = None) -> None:
        self.outcome = outcome
        self.calls = 0

    async def ping(self) -> str | None:
        self.calls += 1
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


_DB_LOCK = threading.Lock()


@contextmanager
def _shared(db: Session) -> Iterator[Session]:
    """The test's one Session, used by one thread at a time (the worker opens one per call)."""
    with _DB_LOCK:
        yield db


def _no_dead(db: Session, job: ClaimedJob) -> None:
    return None


class HangingGitHub:
    async def ping(self) -> str | None:
        await asyncio.Event().wait()
        return None


def _heartbeat(db: Session, client: Any, clock: StepClock) -> Heartbeat:
    return Heartbeat(
        session=lambda: _shared(db),
        github=lambda: client,
        worker_id=WORKER,
        clock=clock,
    )


def _row(db: Session) -> WorkerHeartbeat:
    db.expire_all()
    row = db.get(WorkerHeartbeat, WORKER)
    assert row is not None
    return row


async def _beat(heartbeat: Heartbeat) -> None:
    await heartbeat.beat()
    await heartbeat.wait_idle()


async def test_the_first_beat_stores_the_row_and_the_github_answer(db: Session) -> None:
    clock = StepClock()
    await _beat(_heartbeat(db, FakeGitHub(), clock))

    row = _row(db)
    assert row.started_at == NOW
    assert row.last_seen_at == NOW
    assert (row.github_status, row.github_reason) == ("reachable", None)
    assert row.github_checked_at == NOW


async def test_a_beat_lands_every_fifteen_seconds_and_not_before(db: Session) -> None:
    clock = StepClock()
    heartbeat = _heartbeat(db, FakeGitHub(), clock)
    await _beat(heartbeat)

    clock.advance(14)
    await _beat(heartbeat)
    assert _row(db).last_seen_at == NOW

    clock.advance(1)
    await _beat(heartbeat)
    assert _row(db).last_seen_at == NOW + timedelta(seconds=15)
    assert _row(db).started_at == NOW


async def test_github_is_asked_every_five_minutes_not_every_beat(db: Session) -> None:
    clock, github = StepClock(), FakeGitHub()
    heartbeat = _heartbeat(db, github, clock)

    await _beat(heartbeat)
    clock.advance(20)
    await _beat(heartbeat)
    assert github.calls == 1

    clock.advance(300)
    await _beat(heartbeat)
    assert github.calls == 2
    assert _row(db).github_checked_at == NOW + timedelta(seconds=320)


@pytest.mark.parametrize(
    ("outcome", "status", "reason"),
    [
        (None, "reachable", None),
        ("http_401", "unreachable", "http_401"),
        ("http_503", "unreachable", "http_503"),
        ("network", "unreachable", "network"),
        (TimeoutError(), "unreachable", "timeout"),
        (RuntimeError(f"boom {SECRET}"), "unreachable", "error"),
    ],
)
async def test_github_answers_become_a_status_and_a_reason_code(
    db: Session, outcome: str | BaseException | None, status: str, reason: str | None
) -> None:
    await _beat(_heartbeat(db, FakeGitHub(outcome), StepClock()))

    row = _row(db)
    assert (row.github_status, row.github_reason) == (status, reason)
    assert SECRET not in (row.github_reason or "")


async def test_a_github_call_that_hangs_is_unreachable_with_reason_timeout(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(heartbeat_module, "PING_TIMEOUT_SECONDS", 0.01)

    await asyncio.wait_for(_beat(_heartbeat(db, HangingGitHub(), StepClock())), timeout=5)

    row = _row(db)
    assert (row.github_status, row.github_reason) == ("unreachable", "timeout")
    assert row.last_seen_at == NOW  # the beat itself never waited for GitHub


async def test_no_github_app_is_not_configured(db: Session) -> None:
    await _beat(_heartbeat(db, None, StepClock()))

    row = _row(db)
    assert (row.github_status, row.github_reason) == ("not_configured", None)
    assert row.github_checked_at == NOW


async def test_a_client_that_appears_after_a_reload_is_picked_up(db: Session) -> None:
    clock, current = StepClock(), {"client": None}
    heartbeat = Heartbeat(
        session=lambda: _shared(db),
        github=lambda: current["client"],
        worker_id=WORKER,
        clock=clock,
    )
    await _beat(heartbeat)
    assert _row(db).github_status == "not_configured"

    current["client"] = FakeGitHub()  # type: ignore[assignment]
    clock.advance(301)
    await _beat(heartbeat)
    assert _row(db).github_status == "reachable"


async def test_a_database_error_never_ends_the_heartbeat_loop(db: Session) -> None:
    clock, opened = StepClock(step=16), []

    def session() -> Any:
        opened.append(1)
        if len(opened) == 1:
            raise ConnectionError("postgresql://user:hunter2@db")
        return _shared(db)

    heartbeat = Heartbeat(
        session=session, github=lambda: None, worker_id=WORKER, clock=clock, interval_seconds=0.01
    )
    stop = asyncio.Event()
    task = asyncio.create_task(heartbeat.run(stop))
    try:
        async with asyncio.timeout(5):
            while len(opened) < 4:  # noqa: ASYNC110 (failed once, then kept beating)
                await asyncio.sleep(0.01)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=5)

    assert _row(db).github_status == "not_configured"


async def test_a_failing_github_check_never_ends_the_heartbeat_loop(db: Session) -> None:
    clock, github = StepClock(step=16), MagicMock()

    async def ping() -> str | None:
        raise RuntimeError(SECRET)

    github.ping = ping
    heartbeat = Heartbeat(
        session=lambda: _shared(db),
        github=lambda: github,
        worker_id=WORKER,
        clock=clock,
        interval_seconds=0.01,
    )
    stop = asyncio.Event()
    task = asyncio.create_task(heartbeat.run(stop))
    await asyncio.sleep(0.1)
    assert not task.done()
    stop.set()
    await asyncio.wait_for(task, timeout=5)
    assert _row(db).github_reason == "error"


@pytest.fixture
def fake_store(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[datetime]]:
    """The heartbeat's two writes, recorded instead of stored: the worker below keeps using the
    shared session, and one Session never serves two threads at once.
    """
    beats: list[datetime] = []
    monkeypatch.setattr(
        system_status,
        "upsert_heartbeat",
        lambda db, worker_id, *, started_at, now: beats.append(now),
    )
    monkeypatch.setattr(system_status, "record_github", lambda *args, **kwargs: None)
    yield beats


async def test_beats_keep_landing_while_a_job_is_running(
    db: Session, fake_store: list[datetime]
) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_job(context: JobContext) -> None:
        started.set()
        await release.wait()

    kind = JobKind.VERIFY_GITHUB_INSTALLATION
    enqueue(
        db,
        make_workspace(db).id,
        kind,
        VerifyInstallationPayload(integration_id=uuid.uuid4()),
        run_after=datetime.now(UTC) - timedelta(seconds=1),
    )
    db.commit()
    worker = Worker(
        session=lambda: _shared(db),
        jobs={kind.value: JobSpec(slow_job, lambda db, job: _no_dead(db, job))},
        config=WorkerConfig(lease_seconds=60, backoff_base_seconds=5, backoff_max_seconds=600),
    )
    heartbeat = Heartbeat(
        session=lambda: nullcontext(MagicMock()),
        github=lambda: None,
        worker_id=WORKER,
        clock=StepClock(step=16),
        interval_seconds=0.01,
    )
    stop = asyncio.Event()
    async with asyncio.timeout(10):
        worker_task = asyncio.create_task(worker.run_forever(stop))
        beat_task = asyncio.create_task(heartbeat.run(stop))
        try:
            await started.wait()
            seen = len(fake_store)
            while len(fake_store) < seen + 3:  # noqa: ASYNC110 (the job still holds on)
                await asyncio.sleep(0.01)
            assert not release.is_set()
        finally:
            release.set()
            stop.set()
            await asyncio.gather(worker_task, beat_task)


def test_a_worker_id_names_the_process_and_fits_the_column() -> None:
    assert make_worker_id("api-1", 7, NOW) == f"api-1:7:{int(NOW.timestamp())}"
    long = make_worker_id("h" * 500, 7, NOW)
    assert len(long) == 128
    assert long.endswith(f":7:{int(NOW.timestamp())}")

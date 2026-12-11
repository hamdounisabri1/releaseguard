"""``health.check`` (SCRUM-68): one scheduled health check of an environment (or, with
``payload.test``, a one-off test of its URL that never changes the health, SCRUM-126).

Read what to check in one short transaction → request with no transaction open (the SSRF-guarded
``ssrf.probe`` does the guard and the request together) → record the result in a new one.
"""

import asyncio

from app.core.logging import get_logger
from app.core.ssrf import Resolver, probe, system_resolver
from app.schemas.jobs import HealthCheckPayload
from app.services import health_check_service
from app.worker.runner import JobContext, JobSpec

logger = get_logger(__name__)


def scheduled_check_spec(*, allow_private: bool, resolver: Resolver = system_resolver) -> JobSpec:
    async def handler(context: JobContext) -> None:
        job = context.job
        if job.workspace_id is None:
            raise ValueError("health check job without a workspace")
        workspace_id = job.workspace_id
        payload = HealthCheckPayload.model_validate(job.payload)
        environment_id = payload.environment_id
        record = (
            health_check_service.record_test_check
            if payload.test
            else health_check_service.record_scheduled_check
        )

        def read() -> health_check_service.CheckRequest | None:
            with context.session() as db:
                request = health_check_service.prepare_check(db, workspace_id, environment_id)
                db.commit()
                return request

        request = await asyncio.to_thread(read)
        if request is None:
            return
        result = await probe(
            request.url,
            expected_status=request.expected_status,
            timeout_ms=request.timeout_ms,
            allow_private=allow_private,
            resolver=resolver,
        )

        def write() -> bool:
            with context.session() as db:
                recorded = record(
                    db,
                    workspace_id,
                    environment_id,
                    url=request.url,
                    result=result,
                    now=context.now,
                )
                db.commit()
                return recorded

        recorded = await asyncio.to_thread(write)
        logger.info(
            "health check finished",
            environment_id=str(environment_id),
            outcome=result.outcome,
            recorded=recorded,
        )

    return JobSpec(handler)

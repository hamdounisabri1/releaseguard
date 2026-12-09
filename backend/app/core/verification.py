"""Timing of a deployment's verification (SCRUM-69). Kept free of service imports so both the
health check service and the environment settings can use it.
"""

import math
from datetime import timedelta

# Pause between two verification checks of one deployment.
VERIFY_CHECK_INTERVAL_SECONDS = 10
VERIFY_CHECK_INTERVAL = timedelta(seconds=VERIFY_CHECK_INTERVAL_SECONDS)


def minimum_verify_timeout_seconds(verify_successes: int, timeout_ms: int) -> int:
    """The shortest ``verify_timeout_seconds`` in which ``verify_successes`` consecutive passes
    can happen: the pauses between the checks plus each probe's worst case.
    """
    return (verify_successes - 1) * VERIFY_CHECK_INTERVAL_SECONDS + math.ceil(
        verify_successes * timeout_ms / 1000
    )

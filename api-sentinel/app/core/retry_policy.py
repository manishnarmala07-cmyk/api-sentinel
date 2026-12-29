import random


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
RETRYABLE_STATUSES = frozenset({500, 502, 503, 504})


def request_is_retryable(method: str, headers: dict[str, str]) -> bool:
    if method.upper() in SAFE_METHODS:
        return True
    return any(
        name.lower() == "idempotency-key" and value.strip()
        for name, value in headers.items()
    )


def retry_delay_seconds(
    failed_attempt: int,
    *,
    base_delay_seconds: float,
    max_delay_seconds: float,
    jitter_seconds: float,
) -> float:
    backoff = min(base_delay_seconds * (2 ** max(failed_attempt - 1, 0)), max_delay_seconds)
    return backoff + random.uniform(0, jitter_seconds)

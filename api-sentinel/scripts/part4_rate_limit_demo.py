import argparse
import asyncio
from uuid import uuid4

from redis.asyncio import Redis

from app.core.config import get_settings
from app.core.rate_limiting import RateLimiter


async def run(
    algorithm: str,
    capacity: int,
    window: int,
    refill_rate: int,
    requests: int,
    wait_after_reject: bool,
) -> None:
    redis = Redis.from_url(get_settings().redis_url, decode_responses=True)
    limiter = RateLimiter(redis)
    policy_id, organization_id, api_key_id, service_id = (uuid4() for _ in range(4))
    try:
        retried_after_wait = False
        for number in range(1, requests + 1):
            decision = await limiter.evaluate(
                algorithm,
                policy_id,
                organization_id,
                api_key_id,
                service_id,
                capacity,
                window,
                refill_rate if algorithm == "token_bucket" else None,
            )
            outcome = "allowed" if decision.allowed else "rejected"
            print(
                f"request={number} result={outcome} remaining={decision.remaining} "
                f"retry_after={decision.retry_after_seconds}s"
            )
            if not decision.allowed and wait_after_reject and not retried_after_wait:
                retried_after_wait = True
                await asyncio.sleep(max(decision.retry_after_seconds, 1))
                retry = await limiter.evaluate(
                    algorithm,
                    policy_id,
                    organization_id,
                    api_key_id,
                    service_id,
                    capacity,
                    window,
                    refill_rate if algorithm == "token_bucket" else None,
                )
                print(
                    f"after_wait result={'allowed' if retry.allowed else 'rejected'} "
                    f"remaining={retry.remaining} retry_after={retry.retry_after_seconds}s"
                )
    finally:
        await redis.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Demonstrate Redis-backed rate-limit algorithms")
    parser.add_argument(
        "--algorithm",
        choices=["fixed_window", "sliding_window", "token_bucket"],
        required=True,
    )
    parser.add_argument("--capacity", type=int, default=10)
    parser.add_argument("--window-seconds", type=int, default=60)
    parser.add_argument("--refill-rate", type=int, default=10)
    parser.add_argument("--requests", type=int, default=15)
    parser.add_argument("--wait-after-reject", action="store_true")
    args = parser.parse_args()
    if min(args.capacity, args.window_seconds, args.requests) <= 0 or args.refill_rate <= 0:
        parser.error("capacity, window, refill rate, and requests must be positive")
    asyncio.run(
        run(
            args.algorithm,
            args.capacity,
            args.window_seconds,
            args.refill_rate,
            args.requests,
            args.wait_after_reject,
        )
    )


if __name__ == "__main__":
    main()

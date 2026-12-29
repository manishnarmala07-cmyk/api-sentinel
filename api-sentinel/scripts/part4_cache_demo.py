import argparse
import os
import statistics
import time

import httpx


def main() -> None:
    parser = argparse.ArgumentParser(description="Demonstrate gateway response caching")
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000/gateway/product-service/products",
    )
    parser.add_argument("--requests", type=int, default=3)
    parser.add_argument("--invalidate-url")
    args = parser.parse_args()
    api_key = os.getenv("API_SENTINEL_API_KEY")
    if not api_key:
        parser.error("Set API_SENTINEL_API_KEY in the environment")
    if args.requests < 1:
        parser.error("requests must be positive")

    latencies = []
    with httpx.Client(timeout=30) as client:
        for index in range(1, args.requests + 1):
            started = time.perf_counter()
            response = client.get(
                args.url,
                headers={
                    "X-API-Key": api_key,
                    "X-Correlation-ID": f"cache-demo-{index}",
                },
            )
            latency_ms = (time.perf_counter() - started) * 1000
            latencies.append(latency_ms)
            print(
                f"request={index} status={response.status_code} "
                f"cache={response.headers.get('X-Cache', 'BYPASS')} latency={latency_ms:.2f}ms"
            )
            if response.headers.get("X-Backend-Instance"):
                print(f"backend_instance={response.headers['X-Backend-Instance']}")
            if response.headers.get("X-Cache") == "MISS":
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
                backend_count = (
                    payload.get("invocation_count")
                    if isinstance(payload, dict)
                    else None
                )
                if backend_count is not None:
                    print(f"backend_invocation_count={backend_count}")
            if response.status_code >= 400:
                print(response.text)

        if args.invalidate_url:
            token = os.getenv("API_SENTINEL_JWT")
            if not token:
                parser.error("Set API_SENTINEL_JWT to use --invalidate-url")
            invalidated = client.post(
                args.invalidate_url,
                headers={"Authorization": f"Bearer {token}"},
            )
            print(f"invalidation_status={invalidated.status_code}")
            if invalidated.status_code < 300:
                refreshed = client.get(args.url, headers={"X-API-Key": api_key})
                print(
                    "after_invalidation "
                    f"status={refreshed.status_code} "
                    f"cache={refreshed.headers.get('X-Cache', 'BYPASS')}"
                )

    if len(latencies) > 0:
        print(f"average_latency_ms={statistics.mean(latencies):.2f}")


if __name__ == "__main__":
    main()

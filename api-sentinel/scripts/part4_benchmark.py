import argparse
import statistics
import time

import httpx


def run(url: str, api_key: str, requests: int) -> dict:
    latencies = []
    cache_hits = 0
    cache_misses = 0
    statuses: dict[int, int] = {}
    backend_invocations = 0
    with httpx.Client(timeout=30) as client:
        for _ in range(requests):
            started = time.perf_counter()
            response = client.get(
                url,
                headers={"X-API-Key": api_key},
            )
            latencies.append((time.perf_counter() - started) * 1000)
            statuses[response.status_code] = statuses.get(response.status_code, 0) + 1
            cache = response.headers.get("X-Cache", "BYPASS")
            if cache == "HIT":
                cache_hits += 1
            elif cache == "MISS":
                cache_misses += 1
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and isinstance(payload.get("invocation_count"), int):
                    backend_invocations = max(backend_invocations, payload["invocation_count"])

    sorted_latencies = sorted(latencies)
    p95_index = max(int(len(sorted_latencies) * 0.95) - 1, 0)
    return {
        "requests": requests,
        "statuses": statuses,
        "accepted_requests": sum(count for status, count in statuses.items() if status < 400),
        "rejected_requests": sum(count for status, count in statuses.items() if status >= 400),
        "cache_hits": cache_hits,
        "cache_misses": cache_misses,
        "cache_hit_ratio": round(cache_hits / requests, 4) if requests else 0,
        "backend_invocation_count_from_payload": backend_invocations,
        "average_ms": round(statistics.mean(latencies), 2),
        "p95_ms": round(sorted_latencies[p95_index], 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare gateway cache latency")
    parser.add_argument("--url", default="http://127.0.0.1:8000/gateway/product-service/products")
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--requests", type=int, default=30)
    args = parser.parse_args()
    if args.requests < 1:
        parser.error("requests must be positive")

    result = run(args.url, args.api_key, args.requests)
    print(result)


if __name__ == "__main__":
    main()

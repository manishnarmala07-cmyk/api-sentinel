import argparse
import os

import httpx


def main() -> None:
    parser = argparse.ArgumentParser(description="Send requests through the API Sentinel gateway")
    parser.add_argument("--gateway-url", default="http://127.0.0.1:8000")
    parser.add_argument("--api-key", default=os.getenv("API_SENTINEL_API_KEY", ""))
    parser.add_argument("--organization-slug", default="product-service")
    parser.add_argument("--requests", type=int, default=30)
    args = parser.parse_args()

    if not args.api_key:
        raise SystemExit("Set API_SENTINEL_API_KEY or pass --api-key")

    url = f"{args.gateway_url.rstrip('/')}/gateway/{args.organization_slug}/products"
    distribution: dict[str, int] = {}
    with httpx.Client(timeout=10) as client:
        for index in range(1, args.requests + 1):
            response = client.get(
                url,
                headers={"X-API-Key": args.api_key, "X-Correlation-ID": f"demo-{index}"},
            )
            instance = response.headers.get("X-Backend-Instance", "unknown")
            distribution[instance] = distribution.get(instance, 0) + 1
            print(f"{index:3d} status={response.status_code} instance={instance}")

    print("\nDistribution:")
    for instance, count in sorted(distribution.items()):
        print(f"{instance}: {count}")


if __name__ == "__main__":
    main()

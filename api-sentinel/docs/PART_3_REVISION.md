# API Sentinel - Part 3 Interview Revision

## 1. Part 3 Summary

Part 3 implements the application-level API gateway data plane.

Implemented capabilities:

- API-key-authenticated gateway routing
- Tenant-isolated service resolution
- HTTPX asynchronous forwarding
- Connection reuse and pooling
- Round-robin instance selection
- Redis atomic counters with local fallback
- Backend health monitoring
- Safe URL construction and SSRF validation
- Hop-by-hop header stripping
- Correlation ID propagation
- Gateway timing and routing logs
- Reusable mock backend instances
- HTTPX MockTransport and routing tests

## 2. Gateway API

```text
GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS
/gateway/{service_slug}/{path}
```

Required header:

```http
X-API-Key: aps_<public-prefix>_<secret>
```

Example:

```powershell
curl.exe -H "X-API-Key: $apiKey" `
  "http://127.0.0.1:8000/gateway/product-service/products?category=tools"
```

## 3. Gateway Flow

```text
Client
  |
  | X-API-Key
  v
API key verification
  |
  v
Organization identified
  |
  v
Service slug resolved inside organization
  |
  v
Active and healthy instances selected
  |
  v
Redis-backed round robin
  |
  v
Destination validated
  |
  v
HTTPX AsyncClient forwards request
  |
  v
Upstream status, body, and headers returned
```

No organization-specific slug lookup occurs outside the API key organization.

## 4. Control Plane and Data Plane

The control plane manages configuration:

- Users
- Organizations
- API keys
- Services
- Instances
- Rate-limit policies

The data plane handles live traffic:

- Authentication
- Tenant resolution
- Instance selection
- HTTP forwarding
- Health checks
- Traffic metadata

Separating them keeps configuration APIs independent of request forwarding hot paths and makes scaling and ownership clearer.

## 5. Forward Proxy versus Reverse Proxy

A forward proxy represents a client to the internet. A reverse proxy represents backend servers to clients.

API Sentinel is a reverse proxy and application gateway:

- The public URL is controlled by API Sentinel.
- API Sentinel selects a registered backend.
- Internal origins are hidden from clients.

## 6. HTTPX AsyncClient

The application creates one reusable `httpx.AsyncClient` during lifespan.

Benefits:

- TCP connection reuse
- HTTP keep-alive
- A bounded connection pool
- Lower per-request allocation
- Asynchronous network I/O

The client is closed during application shutdown.

## 7. Connection Pooling

The pool limits:

- 100 total connections
- 40 keep-alive connections
- 20-second keep-alive expiry

This reduces repeated TCP and TLS setup for repeated backend requests.

## 8. Header Handling

Forwarded headers exclude:

- `Host`
- `Connection`
- `Keep-Alive`
- `Proxy-*`
- `TE`
- `Trailer`
- `Transfer-Encoding`
- `Upgrade`
- `Authorization`
- `Cookie`
- `X-API-Key`

The downstream request receives:

- A generated or supplied correlation ID
- `X-Forwarded-For`
- `X-Forwarded-Proto`
- Appropriate application headers

The upstream response forwards status and content, while hop-by-hop and gateway-specific headers are filtered.

## 9. Request and Response Limits

Default limits:

- Request body: 10 MB
- Response body: 10 MB
- Connection timeout: 2 seconds
- Read timeout: 30 seconds

Oversized requests return HTTP `413`. Oversized upstream responses return HTTP `502`.

## 10. Round Robin

Round robin selects instances in deterministic order.

Example:

```text
Request 1: instance 1
Request 2: instance 2
Request 3: instance 3
Request 4: instance 1
```

The Redis key is organization-and-service-specific:

```text
api-sentinel:rr:<organization-id>:<service-id>
```

Redis `INCR` is atomic, so concurrent gateway workers receive sequential counters.

An in-process fallback counter is used only if Redis is temporarily unavailable.

The fallback is not a distributed routing guarantee after process restarts or across multiple gateway workers.

## 11. Concurrency and Race Conditions

The Redis counter prevents lost increments that could occur with read-modify-write logic in application memory.

A race can still exist between routing selection and instance failure. Health status and routing queries provide the best available snapshot, not a guarantee that the instance remains healthy through forwarding.

## 12. Least Connections

Least connections selects the instance with the fewest active requests.

Advantages:

- Better handling of uneven upstream latency
- Adapts to partially slow instances

Limitations:

- Needs accurate active-request counters
- Distributed counters require atomic operations
- Counters must be decremented on success, timeout, cancellation, and connection failure

Part 3 implements round robin only. Least connections is deferred to avoid an unreliable approximation.

## 13. Health Checks

The health monitor:

- Runs a local single scheduler
- Queries active instances
- Limits checks with a semaphore
- Resolves and validates destinations
- Calls the configured health path
- Records status, latency, and last-check time
- Updates healthy or unhealthy status

Only active instances are probed. Only healthy instances are returned to the gateway.

## 14. Health Metadata

`service_instances` includes:

- `health_status`
- `health_check_path`
- `last_health_check_at`
- `last_health_status_code`
- `health_check_latency_ms`

Supported states:

- `unknown`
- `healthy`
- `unhealthy`

A newly registered instance starts as `unknown` until health monitoring evaluates it.

## 15. SSRF Protection

The implementation validates:

- HTTP or HTTPS protocol
- URL origin without query or fragment
- No embedded credentials
- No private or loopback destination for public domains
- DNS resolution results
- Development-only localhost allowlist

Local development permits only:

```text
http://127.0.0.1:8001
http://127.0.0.1:8002
http://127.0.0.1:8003
```

The allowlist is disabled outside `development` or `test`.

For hostnames, DNS resolution is rechecked before forwarding. Private or loopback resolved addresses are rejected.

This reduces DNS rebinding risk, although strict production deployments should also pin the resolved address or use a restricted egress network.

## 16. Redirect Handling

The HTTPX client disables automatic redirect following.

An upstream `3xx` can be preserved to the client without sending the client to an unchecked destination. Future redirect support should validate every destination again.

## 17. Gateway Errors

| Scenario | Status |
|---|---|
| Missing API key | 401 |
| Invalid or revoked API key | 401 |
| Expired API key | 401 |
| Unknown or cross-tenant service | 404 |
| Inactive service | 503 |
| No healthy instances | 503 |
| Connection failure | 502 |
| Disallowed destination | 502 |
| Timeout | 504 |
| Response size exceeded | 502 |
| Request size exceeded | 413 |

Public error responses do not expose upstream addresses or exception traces.

## 18. Traffic Metadata

Gateway logs include:

- Correlation ID
- Organization ID
- API key ID, never the secret
- Service ID
- Instance ID
- HTTP method
- Normalized gateway path
- Response status
- Gateway response time
- Upstream response time
- Routing outcome
- Error category
- Timestamp

Query values, request bodies, response bodies, JWTs, and complete API keys are not logged.

## 19. Layer 4 versus Layer 7

Layer 4 load balancing uses transport properties such as IP and TCP port.

Layer 7 routing uses application information such as:

- Host
- Path
- Headers
- HTTP method
- API key tenant

API Sentinel performs application-level Layer 7 routing.

## 20. Stateless Services

Gateway workers are stateless when the round-robin counter is stored in Redis.

Instance selection, health status, and routing configuration are derived from shared infrastructure or the database.

Stateless workers are easier to add or remove during horizontal scaling.

## 21. Mock Backends

Start three instances:

```powershell
$env:INSTANCE_NAME="mock-service-1"
uvicorn sample_services.mock_service:app --host 127.0.0.1 --port 8001

$env:INSTANCE_NAME="mock-service-2"
uvicorn sample_services.mock_service:app --host 127.0.0.1 --port 8002

$env:INSTANCE_NAME="mock-service-3"
uvicorn sample_services.mock_service:app --host 127.0.0.1 --port 8003
```

Start the gateway:

```powershell
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Run the distribution script:

```powershell
$env:API_SENTINEL_API_KEY="<complete-api-key>"
python scripts/gateway_demo.py --organization-slug product-service --requests 30
```

## 22. Actual Verification

- Existing and Part 3 tests: 19 passed
- Mock live instances: 8001, 8002, and 8003
- Live gateway: HTTP 200
- 30 live requests: 10 to each mock instance
- Initial live cycle: no healthy instances until the health check completed
- PostgreSQL and Redis: healthy

This is functional routing validation, not a performance benchmark.

## 23. Interview Questions

### What is an API gateway?

An application-level entry point that authenticates clients, routes requests to services, applies cross-cutting policies, and translates downstream responses.

### Reverse proxy versus API gateway?

A reverse proxy mainly forwards HTTP traffic. An API gateway adds tenant-aware authentication, service resolution, routing policies, and traffic management.

### How does HTTPX connection pooling improve performance?

It reuses TCP connections and HTTP connections, avoiding repeated connection setup and allowing bounded concurrent network I/O.

### Why strip hop-by-hop headers?

Those headers describe one connection or intermediary and should not be blindly copied to another network hop.

### Why disable redirects?

Automatic redirects could send gateway traffic to an unvalidated destination. Each redirect requires independent destination approval.

### How does round robin use Redis?

`INCR` atomically increments a service-specific counter. The gateway maps the resulting counter minus one to a deterministic instance index.

### What happens if Redis is unavailable?

The gateway uses a bounded in-process fallback counter. This preserves local continuity but is not shared across workers.

### How are unknown instances handled?

They are not routed until health monitoring marks them healthy.

### What prevents cross-tenant routing?

The API key organization ID is included in the service lookup, so a slug outside that organization cannot be resolved.

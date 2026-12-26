# API Sentinel - Part 2 Interview Revision

## 1. What Part 2 Implemented

Part 2 adds the security and database foundation:

- PostgreSQL relational models
- Alembic migrations
- Argon2 password hashing
- JWT registration, login, and authenticated user retrieval
- Organization multi-tenancy
- Owner, Admin, and Viewer authorization
- Secure API key generation and revocation
- Backend service and instance registry
- Backend URL and private-network validation
- Database-backed rate-limit policy configuration

API forwarding, runtime rate limiting, caching, and analytics remain future parts.

## 2. Important APIs

### Authentication

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/auth/register` | Create a user |
| `POST` | `/api/v1/auth/login` | Exchange credentials for a JWT |
| `GET` | `/api/v1/auth/me` | Retrieve the authenticated user |

Registration example:

```json
{
  "full_name": "Demo Owner",
  "email": "owner@example.com",
  "password": "StrongPassword123!"
}
```

Login example:

```json
{
  "email": "owner@example.com",
  "password": "StrongPassword123!"
}
```

Login response:

```json
{
  "access_token": "<JWT>",
  "token_type": "bearer"
}
```

### Organizations

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/organizations` | Create organization |
| `GET` | `/api/v1/organizations` | List memberships |
| `GET` | `/api/v1/organizations/{id}` | Retrieve organization |
| `POST` | `/api/v1/organizations/{id}/members` | Add existing user |
| `GET` | `/api/v1/organizations/{id}/members` | List members |
| `PATCH` | `/api/v1/organizations/{id}/members/{user_id}` | Update role |
| `DELETE` | `/api/v1/organizations/{id}/members/{user_id}` | Remove member |

Organization creation assigns the creator the `owner` role.

### API Keys

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/organizations/{id}/api-keys` | Create key |
| `GET` | `/api/v1/organizations/{id}/api-keys` | List keys |
| `DELETE` | `/api/v1/organizations/{id}/api-keys/{key_id}` | Revoke key |

The complete API key is returned only once. Listings contain only the public prefix and metadata.

### Services

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/organizations/{id}/services` | Register service |
| `GET` | `/api/v1/organizations/{id}/services` | List services |
| `GET` | `/api/v1/organizations/{id}/services/{service_id}` | Retrieve service |
| `PATCH` | `/api/v1/organizations/{id}/services/{service_id}` | Update or deactivate |
| `DELETE` | `/api/v1/organizations/{id}/services/{service_id}` | Deactivate service |
| `POST` | `/api/v1/organizations/{id}/services/{service_id}/instances` | Register instance |
| `GET` | `/api/v1/organizations/{id}/services/{service_id}/instances` | List instances |
| `PATCH` | `/api/v1/organizations/{id}/services/{service_id}/instances/{instance_id}` | Update instance |

### Rate-limit policies

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/organizations/{id}/rate-limit-policies` | Create policy |
| `GET` | `/api/v1/organizations/{id}/rate-limit-policies` | List policies |
| `GET` | `/api/v1/organizations/{id}/rate-limit-policies/{policy_id}` | Retrieve policy |
| `PATCH` | `/api/v1/organizations/{id}/rate-limit-policies/{policy_id}` | Update policy |
| `DELETE` | `/api/v1/organizations/{id}/rate-limit-policies/{policy_id}` | Deactivate policy |

Supported algorithms:

- `fixed_window`
- `sliding_window`
- `token_bucket`

Token bucket policies require `refill_rate`.

## 3. Database Tables

- `users`
- `organizations`
- `memberships`
- `api_keys`
- `services`
- `service_instances`
- `rate_limit_policies`
- `alembic_version`

UUID primary keys provide globally unique identifiers and reduce the chance of exposing predictable integer resources. Integer keys are simpler and more compact, while UUIDs are better suited for distributed systems.

UTC timestamps use timezone-aware SQLAlchemy `DateTime(timezone=True)` values.

## 4. Important Relationships

- A user can belong to multiple organizations.
- An organization can contain multiple users through memberships.
- Each membership has one organization-level role.
- Organizations own API keys, services, and rate-limit policies.
- A service belongs to one organization.
- A service has zero or more service instances.
- A policy belongs to an organization and may optionally target one service.

Unique constraints prevent duplicate:

- Emails
- Organization slugs
- User and organization membership pairs
- Service slugs within an organization

Foreign keys use cascading deletion where child records should be removed with their parent.

## 5. JWT Authentication Flow

1. The user submits email and password.
2. The application looks up the user by normalized email.
3. Argon2 verifies the submitted password against the stored hash.
4. The application creates a JWT containing:
   - `sub`: user UUID
   - `iat`: issued-at timestamp
   - `exp`: expiration timestamp
5. The JWT is signed using `JWT_SECRET_KEY` and `JWT_ALGORITHM`.
6. Protected routes use the HTTP bearer dependency.
7. The dependency verifies the signature and expiration.
8. The `sub` claim identifies the current user.
9. The application checks that the user exists and is active.

Example authorization header:

```http
Authorization: Bearer <JWT>
```

## 6. JWT Claims

- **Header:** algorithm and token type
- **Payload:** claims such as subject and expiration
- **Signature:** cryptographic proof of integrity

The signature is not encryption. JWT contents are readable by anyone possessing the token.

## 7. Password Hashing

Argon2 is used for password hashing.

Hashing:

- Is one-way
- Is intentionally expensive
- Includes a generated salt
- Protects passwords even if password hashes are leaked

Encryption:

- Is reversible
- Requires a key
- Is not the correct default mechanism for password storage

## 8. API Keys

API keys use a recognizable prefix:

```text
aps_<public prefix>_<secret>
```

The database stores:

- Public key prefix
- SHA-256 hash of the complete key
- Metadata and expiration

The complete key is returned once at creation and never logged or listed.

JWT authentication is for interactive or dashboard users. API key authentication is for programmatic gateway clients.

## 9. Role-Based Access Control

Role hierarchy:

```text
viewer < admin < owner
```

Rules:

- Owner: complete organization management
- Admin: manage API keys, services, and policies
- Viewer: read-only access

Every organization-specific query:

1. Uses the organization ID.
2. Confirms the current user's membership.
3. Checks the required role.

This prevents cross-tenant access.

## 10. Multi-Tenancy

The system uses organization-scoped database rows.

Each tenant-specific route must verify membership before querying organization data.

The organization ID supplied by a client is never trusted until membership and role checks succeed.

## 11. SQLAlchemy and Transactions

An engine owns pooled connections. A session represents a unit of work.

Important operations:

- `await session.commit()` commits one transaction.
- `await session.rollback()` restores a transaction after failure.
- `await session.flush()` assigns database-generated values without ending the transaction.
- `await session.refresh()` reloads server-generated values.

Transactions prevent partial organization and membership changes.

## 12. Alembic

Alembic manages schema evolution.

```powershell
alembic revision --autogenerate -m "describe change"
alembic upgrade head
alembic downgrade -1
alembic current
alembic history
```

Alembic compares SQLAlchemy model metadata with the database. It does not infer every data migration or every rename correctly, so generated migrations must be reviewed.

`create_all()` creates missing tables but does not provide reliable versioned upgrades or downgrades.

## 13. Pydantic Validation

Pydantic validates request bodies, types, lengths, and algorithm-specific fields.

Examples:

- Password minimum length
- Positive timeout
- Positive policy capacity
- Requiring `refill_rate` for token bucket
- Rejecting private and loopback backend destinations outside development

## 14. SSRF Protection

Backend destinations are validated before registration.

The implementation rejects:

- Non-HTTP schemes
- Embedded credentials
- Private network destinations
- Loopback destinations outside development/test

Localhost destinations are allowed only in development/test environments.

## 15. Repository and Architecture Decisions

The implemented structure separates:

- Routers: HTTP transport and status codes
- Schemas: request and response validation
- Models: relational database structure
- Core security: hashing and JWT utilities
- Dependencies: authentication and membership checks

Direct repository operations remain in route modules for this part to avoid unnecessary abstraction.

## 16. Testing

The suite contains 15 passing tests covering:

- Password hashing
- User registration and login
- JWT generation and verification
- Organization RBAC
- Cross-tenant denial
- API key creation and listing
- API key revocation
- Service registration
- Private URL rejection
- Rate-limit validation
- Active policy conflict
- Original Part 1 endpoints

PostgreSQL migration is tested against Docker PostgreSQL. Integration tests use an isolated async SQLite database.

## 17. Interview Questions

### Hashing versus encryption?

Password hashing is one-way and intentionally slow. Encryption is reversible and suitable for data that must later be decrypted.

### Where should JWT secrets come from?

They belong in environment variables or a secret manager. Never in source control or API responses.

### Why use short JWT expiration?

Shorter expiration limits damage from token leakage. Revocation, refresh, and session management would require additional design.

### Why store API key hashes?

Storing the complete key allows a database compromise to expose usable credentials. A secure hash prevents key recovery.

### What is the API key prefix for?

It supports identification and efficient lookup while not revealing the complete secret.

### How is multi-tenancy isolated?

Organization-scoped foreign keys and mandatory membership checks restrict database access to authorized tenants.

### What happens if duplicate membership is inserted?

The database unique constraint rejects it, and the route returns HTTP 409.

### Why prevent removing the final owner?

It avoids leaving an organization without a principal administrator or owner.

### Why use UUID primary keys?

They are globally unique and difficult to enumerate. Integer keys are smaller and simpler but may expose sequential resource identifiers.

### What is an active policy conflict?

Two active policies for the same organization and service scope could create ambiguous precedence. Service-specific policies take precedence over organization-wide policies in the documented policy model.

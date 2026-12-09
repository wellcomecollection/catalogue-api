# Identifiers API

A read-only lookup over the catalogue **ID Registry** (the RFC 083 store the ID
Minter writes to): it resolves a **canonical** identifier to its **source**
identifier(s) and back. The mapping is **one-to-many** — a single canonical id
can carry several source identifiers (an original plus "predecessor" aliases
inherited when records migrate between source systems). It never mints and never
writes.

It is deployed to prod and stage, and served at
`api.wellcomecollection.org/identifiers/v1/` and
`api-stage.wellcomecollection.org/identifiers/v1/`. Each environment's gateway
also has its own hostname, `identifiers.api-<env>.wellcomecollection.org`. Whether
and where to cache it is still open on
[platform#6536](https://github.com/wellcomecollection/platform/issues/6536).
To run it locally, see below.

It also stands as the proposed **"service" answer** to the identifier-translation
open question in the `folio-api` requesting prototype (see
[Requesting integration](#requesting-integration)).

The authoritative contract is [`spec/openapi.yaml`](spec/openapi.yaml).

**See also**: [RFC 089](https://github.com/wellcomecollection/docs/tree/main/rfcs/089-identifiers-api),
which carries the problem and consumers
([Context](https://github.com/wellcomecollection/docs/tree/main/rfcs/089-identifiers-api#context)),
the AWS shape and data model
([Proposed architecture](https://github.com/wellcomecollection/docs/tree/main/rfcs/089-identifiers-api#proposed-architecture)),
API auth
([Authentication and cost](https://github.com/wellcomecollection/docs/tree/main/rfcs/089-identifiers-api#authentication-and-cost))
and the caching question
([Caching](https://github.com/wellcomecollection/docs/tree/main/rfcs/089-identifiers-api#caching)).

## Quick start

```bash
cd identifiers

# Run the test suite (contract + highlights + validation + ETag/304)
uv run pytest

# Start the API against the seeded in-memory DB (defaults to port 8000)
uv run python src/adapters/run_local.py
# PORT=8731 uv run python src/adapters/run_local.py   # to pick a port
```

The local server is a thin stdlib invoker: it turns each HTTP request into an
API-Gateway Lambda-proxy event, calls the same `handler` a Lambda would, and
writes the proxy response back as HTTP. No web framework, so local runs stay
faithful to the production shape (Python Lambda behind API Gateway).

## Calling the deployed API

Every request needs an `x-api-key` header, and one without it gets
`403 {"message":"Forbidden"}` from the gateway rather than reaching the Lambda.
`GET /management/manifest` is the exception, and is readable without a key:
Backplane reads it to confirm which commit is live and holds no credentials
for the services it checks.

### API keys

Each consumer has its own key, so that one consumer's key can be rotated without
affecting the others and so that load can be attributed through `api_key_id` in
the logs. Internal consumers are on the `internal` usage plan, which imposes no
limit. External consumers are on the `external` usage plan, throttled to 10
requests per second with a burst of 20 as a placeholder until the load test sets
real values
([platform#6536](https://github.com/wellcomecollection/platform/issues/6536)).

| Consumer | Usage plan | Secret | Account | Read by |
|---|---|---|---|---|
| development | internal | `identifiers_api/development/<env>/api_key` | catalogue (756629837203) | people, for our own testing |
| items | internal | `identifiers_api/items/<env>/api_key` | catalogue (756629837203) | planned: the items service, through its ECS `secrets` in `terraform/modules/stack/services.tf` |
| requests | internal | `identifiers_api/requests/<env>/api_key` | identity (770700576653) | planned: the requests service, through its ECS `secrets` in the [identity](https://github.com/wellcomecollection/identity) repo |
| digirati | external | `wellcome/identifiers_api/digirati/<env>/api_key` | digirati (653428163053) | planned: the DDS, through `secret_env_vars` in [iiif-builder-infrastructure](https://github.com/wellcomecollection/iiif-builder-infrastructure) |

`<env>` is `prod` or `stage`, matching the two deployments of this API. The
"planned" consumers do not read their secrets yet; wiring them up is tracked on
[platform#6404](https://github.com/wellcomecollection/platform/issues/6404). The
Digirati secret is prefixed with `wellcome/` because Digirati control that
account, matching the secrets the identity repo writes there.

The keys, usage plans and all four secrets are managed by `terraform/identifiers`,
which writes each secret into the account of the service that reads it. Don't
edit the secrets by hand, since the next apply would overwrite them. How each
consumer reads its secret is configured where that consumer's service is
defined, as listed in the table.

To rotate one consumer's key, replace its key resource and apply, for example:

```bash
terraform apply -replace='module.identifiers_prod.aws_api_gateway_api_key.items'
```

This creates a new key value and rewrites that consumer's secret in the same
apply, without redeploying the API or touching the other keys. Terraform deletes
the old key before creating the new one, and ECS reads secrets only when a task
starts, so the consumer gets 403s until its service is redeployed. Redeploy it
straight after the apply, or for Digirati, tell them to restart the DDS services
that call this API.

## Logging

The handler writes structured JSON logs with structlog, following the setup in
catalogue_graph (`catalogue-pipeline/catalogue_graph/src/utils/logger.py`).
Logging is configured once when `handler.py` is imported, and each request
clears and rebinds its own fields, because a warm Lambda container serves many
requests in the same process.

Every request, including `/management/manifest`, logs one `Request completed`
line:

```json
{"event": "Request completed", "status": 200, "duration_ms": 0.04,
 "gateway_request_id": "...", "api_key_id": "...",
 "resource": "/identifiers/v1/{canonicalId}", "level": "info", "timestamp": "..."}
```

- `gateway_request_id` is API Gateway's request id, the same value as
  `$context.requestId` in the gateway access logs, so a Lambda line can be
  joined to its access log line.
- `api_key_id` is the id of the caller's API key, which attributes load to a
  consumer. The key value itself is never logged.

A request that fails unexpectedly also logs `Lookup failed` at error level, with
the exception message in `error` and the traceback. Requests rejected with a 400
or 404 do not, since those are the caller's problem rather than ours.

`LOG_LEVEL` sets the level (default `INFO`). Logs go to
`/aws/lambda/identifiers-api-<environment>`, which `terraform-aws-lambda` keeps
for one day and forwards to the logging cluster, so look in Kibana for anything
older.

## Architecture (the seam that matters)

```
src/
  core/         framework- AND storage-agnostic
    validation.py   canonicalId regex + type/include enums
    models.py       SourceRow, SourceIdentifier, IdentifierSet, CanonicalIdRef,
                    SourceSystem, SourceSystemList
    source_systems.py  the curated list GET /identifiers/v1/source-systems serves
    repository.py   Repository Protocol (get_by_canonical, get_by_source)
    service.py      ordering, isAlias, ETag, cache policy, 404 rules
  adapters/
    sqlite_repo.py    Repository impl over the seeded SQLite DB (default)
    rds_data_repo.py  Repository impl over Aurora via the RDS Data API (read-only)
    handler.py        Lambda proxy handler: HTTP <-> core; picks the backend
    logger.py         structlog setup, called once when handler.py is imported
    run_local.py      stdlib HTTP invoker for the live demo
    db/
      schema.sql      portable rendering of the RFC 083 two-table model
      seed.sql        fixtures exercising every interesting case
```

The SQL sits next to the one module that reads it, so copying `src/` into the
image carries it along.

`core` has **no** FastAPI and **no** SQLite imports. The production target is a
Python Lambda reading Aurora via the **RDS Data API**; that swap is just a second
`Repository` implementation — nothing in `core` changes. Both backends ship here
(see [AWS backend](#aws-backend-rds-data-api)).

## AWS backend (RDS Data API)

By default the API runs against the seeded SQLite store. Set
`IDENTIFIERS_BACKEND=rds` to read the **real Aurora ID Registry**
(`identifiers-v2-serverless-2026-07-03`) over the RDS Data API instead —
`adapters/rds_data_repo.py`, selected by `adapters/handler.py`. The Lambda image
sets that variable, so the deployed API always uses the RDS backend.

> **READ-ONLY. NEVER WRITE OR SEED THIS DATABASE.** This API is a read-only
> projection; all writes belong to the ID Minter (RFC 083). `RdsDataRepository`
> issues **only `SELECT`** statements and refuses anything else via an
> `_assert_read_only` guard (covered by tests). Do not add write methods.

**Easiest:** copy the env template, then run the wrapper script:

```bash
cp .env.rds.local.example .env.rds.local   # ARNs are pre-filled; adjust if needed
./run-local-rds.sh                          # PORT=8731 ./run-local-rds.sh to pick a port
```

`.env.rds.local` is gitignored (the repo's `.env*.local` convention);
`run-local-rds.sh` sources it, forces `IDENTIFIERS_BACKEND=rds`, and starts the
local invoker.

Equivalent manual form:

```bash
export AWS_PROFILE=platform-developer            # IAM-gated; dev account 760097843905
export AWS_REGION=eu-west-1
export IDENTIFIERS_BACKEND=rds
export RDS_RESOURCE_ARN="arn:aws:rds:eu-west-1:760097843905:cluster:identifiers-v2-serverless-2026-07-03"
export RDS_SECRET_ARN="<cluster managed master-user secret ARN>"   # Secrets Manager, user 'wellcome'
export RDS_DATABASE=identifiers

uv run python src/adapters/run_local.py
```

The ARNs are infrastructure identifiers, not secrets; access is gated by IAM
(the secret value is fetched by the Data API service, never by this code).

### Real-data findings

Discovered by read-only inspection of `identifiers-v2-serverless-test`:

- **Column case.** Table names are snake_case (`canonical_ids`, `identifiers`)
  but the **columns are PascalCase** per RFC 083 (`CanonicalId`, `OntologyType`,
  `SourceSystem`, `SourceId`, `CreatedAt`, `Status`). The Data API repo uses an
  explicit PascalCase column list; the portable SQLite DDL uses snake_case.
- **Timestamp shape.** `CreatedAt` returns as MySQL `"YYYY-MM-DD HH:MM:SS"`
  (tz-naive); the repo normalises it to the contract's ISO-8601 `…TZ` so
  ordering / `isAlias` / `ETag` match the SQLite store.
- **Ontology types are broader than the contract enum.** The live registry holds
  types beyond `Work`/`Image`/`Item` (e.g. `Concept`). The reverse lookup rejects
  a non-enum `type` with `400`. When building an identifier set, a canonical id
  whose original row has a non-enum type is a `404`; otherwise non-enum rows are
  omitted from the set. The original is chosen before omitting rows, so an alias
  is never reported as the original.
- **Indexed lookups only.** The table is large — a full `COUNT(*)` times out on
  the serverless cluster. The repo issues only point/`idx_canonical` reads
  (matching the contract's two operations), which return promptly.

### Verified live (read-only)

```text
GET /identifiers/v1/r5ky3c4e
  → 200  ETag: W/"1-2026-05-11T15:35:48Z"
    {"canonicalId":"r5ky3c4e","type":"Work","sourceIdentifiers":[
      {"type":"Work","sourceSystem":"axiell-guid",
       "value":"0002acb1-5945-4ffa-9b7f-2e5f226636e9","isAlias":false,
       "createdAt":"2026-05-11T15:35:48Z"}]}

GET /identifiers/v1/by-source/axiell-guid/0002acb1-5945-4ffa-9b7f-2e5f226636e9?type=Work
  → 200  {"canonicalId":"r5ky3c4e"}        # reverse round-trips to the same id
```

## Selecting a registry per request

Forward and reverse lookups take an optional `idDatabase` query parameter naming
another registry to read instead of the default. The aliases come from the
`IDENTIFIERS_EXTRA_DATABASES` environment variable, a JSON object of alias to
`resource_arn`, `secret_arn` and optional `assume_role_arn`, set from
`extra_registries` in `terraform/identifiers/main.tf`. An empty value reads the
default, and an unknown alias is a `400`. Each alias's repository is built on its
first request, so a broken alias fails only its own requests.

Today `folio` reads the FOLIO pipeline's registry (`2026-10-20`), so the toggled
FOLIO requesting and items flows can resolve `folio-item` UUIDs in production
before the catalogue switches to FOLIO (wellcomecollection/platform#6658). If
that registry is respun, point the alias at the new one in Terraform; no code
changes.

The registry needs its own `identifiers_api_read` user, created with
`create_identifiers_api_user.sh` in catalogue-pipeline's `infrastructure/critical`.
A restore from a production backup carries production's user and password, so
re-run the script after every respin.

### Removing the `folio` alias at the catalogue FOLIO switchover

Once the production registry holds the FOLIO rows:

1. Stop the requesting v2 and items v3 configuration sending `idDatabase=folio`.
2. Remove `folio` from `extra_registries` in `terraform/identifiers/main.tf` and
   apply. Requests still sending it then get a `400`.
3. Drop the Identifiers API roles from the FOLIO registry's
   `data_api_consumer_role_arns` in catalogue-pipeline's
   `infrastructure/critical/rds_id_minter.tf`, which removes its read role and
   credential.

No code deploy is needed.

## Monitoring

The gateway writes one JSON access log line per request to
`/aws/apigateway/identifiers-api-<environment>`, kept for 30 days. Each line has
the request id, the caller's API key id, the status and, for requests the
gateway rejected itself, the reason in `errorType` (for example `THROTTLED` or
`INVALID_API_KEY`). These include requests that never reach the Lambda, such as
a missing key or a throttled consumer.

The `identifiers-api-<environment>` CloudWatch dashboard shows requests by API
key and responses by status and error type, from the access logs. The logs and
the dashboard show a key's id, not its name. To find which consumer an id
belongs to:

```bash
aws apigateway get-api-key --api-key <apiKeyId> --query name --output text
```

In production only, these alarms post to Slack:

| Alarm | Fires when | Goes to |
|---|---|---|
| `identifiers-api-prod-latency-alarm` | p99 latency over 3s for 3 minutes | Chatbot |
| `identifiers-api-prod-throttled-requests-alarm` | any 429 in a minute | Chatbot |
| `lambda-identifiers-api-prod-errors` | the Lambda crashes, times out or fails to start | the catalogue Lambda error alerts topic |

5xxs are alarmed on by the `api.wellcomecollection.org` CloudFront distribution,
which covers `/identifiers/*`
(`platform-infrastructure/cloudfront/api.wellcomecollection.org/alerting.tf`).
A lookup that fails inside the handler returns a 500 rather than raising, so it
shows up there, not in the Lambda errors alarm. The latency threshold is a
placeholder until the load test in wellcomecollection/platform#6536.

## Endpoints

| Endpoint | Returns |
|----------|---------|
| `GET /identifiers/v1/{canonicalId}` | Full `IdentifierSet` (always, no aliases toggle). |
| `GET /identifiers/v1/by-source/{sourceSystem}/{value}?type=Work` | Bare `{ "canonicalId": "..." }`. |
| `…?type=Work&include=siblings` | The same full `IdentifierSet`. |
| `GET /identifiers/v1/source-systems` | `{ "results": [...] }`: the source systems you can name in a by-source lookup, each with its `id`, `label` and the `types` it identifies. |

`type` is `Work` \| `Image` \| `Item`, defaults to `Work`, and is a real key
component. The set is ordered by `createdAt` descending, most recent first.
`isAlias` is `false` for the earliest-`createdAt` row (the original, so last in
the set) and `true` for later (inherited) rows. An `IdentifierSet` also carries a top-level `type`,
copied from the original (`isAlias=false`) row, so a caller can read the
canonical id's type without scanning the set. Element shape (`SourceIdentifier`)
is identical across both endpoints; the queried tuple is always included in any
returned set.

## Transcripts

Captured against the running prototype (`src/adapters/db/seed.sql`).

### Forward lookup — full set, ordered, with `isAlias`

```http
GET /identifiers/v1/a2345bcd
```
```http
HTTP/1.0 200 OK
Cache-Control: public, max-age=300
ETag: W/"2-2026-02-10T12:00:00Z"
Content-Type: application/json

{"canonicalId": "a2345bcd", "type": "Work", "sourceIdentifiers": [
  {"type": "Work", "sourceSystem": "axiell-collections-id", "value": "12345",     "isAlias": true,  "createdAt": "2026-02-10T12:00:00Z"},
  {"type": "Work", "sourceSystem": "sierra-system-number",  "value": "b1161044x", "isAlias": false, "createdAt": "2019-03-04T10:14:22Z"}
]}
```

### Reverse lookup — bare (immutable, long TTL, no ETag)

```http
GET /identifiers/v1/by-source/sierra-system-number/b1161044x?type=Work
```
```http
HTTP/1.0 200 OK
Cache-Control: public, max-age=86400
Content-Type: application/json

{"canonicalId": "a2345bcd"}
```

### Reverse lookup — `include=siblings` (same set as forward)

```http
GET /identifiers/v1/by-source/sierra-system-number/b1161044x?type=Work&include=siblings
```
```json
{"canonicalId": "a2345bcd", "type": "Work", "sourceIdentifiers": [
  {"type": "Work", "sourceSystem": "axiell-collections-id", "value": "12345",     "isAlias": true,  "createdAt": "2026-02-10T12:00:00Z"},
  {"type": "Work", "sourceSystem": "sierra-system-number",  "value": "b1161044x", "isAlias": false, "createdAt": "2019-03-04T10:14:22Z"}
]}
```

### Reverse lookup — the requesting case (FOLIO item UUID → canonical item id)

```http
GET /identifiers/v1/by-source/folio-item/3f2a...uuid?type=Item
```
```json
{"canonicalId": "ka345678"}
```

### Conditional GET — `If-None-Match` → `304`

```http
GET /identifiers/v1/a2345bcd
If-None-Match: W/"2-2026-02-10T12:00:00Z"
```
```http
HTTP/1.0 304 Not Modified
Cache-Control: public, max-age=300
ETag: W/"2-2026-02-10T12:00:00Z"
```

### Source systems

```http
GET /identifiers/v1/source-systems
```
```http
HTTP/1.0 200 OK
Cache-Control: public, max-age=86400
ETag: "5a333ab242f83355"
Content-Type: application/json

{"results": [
  {"id": "axiell-guid",          "label": "Axiell GUID",          "types": ["Work"]},
  ...
  {"id": "sierra-system-number", "label": "Sierra system number", "types": ["Work", "Item"]},
  {"id": "tei-manuscript-id",    "label": "Tei manuscript id",    "types": ["Work"]}
]}
```

The list is static, curated in `core/source_systems.py` to the systems the
registry holds for `Work`, `Image` and `Item`. Its `ETag` is a hash of the body,
so it changes only when the list does. A by-source lookup naming a system not in
the list still gets a `404`, not a `400`.

### Not found / bad request

```http
GET /identifiers/v1/abcdefgh        →  404  {"error": "notFound",   "message": "no mapping found"}
GET /identifiers/v1/zzz             →  400  {"error": "badRequest", "message": "canonicalId does not match the required format"}
```

A canonical id that the registry has pre-generated but not yet assigned has no
`identifiers` rows either, so it collapses into the same `404` as an unknown id.

## Status codes

- `200`: mapping found, or the source-system list. The list endpoint only
  returns `200`, `304` or `500`.
- `304` — conditional GET, unchanged since the supplied `ETag`.
- `400` — malformed `canonicalId` (regex `^[a-hjkmnp-z][a-hjkmnp-z2-9]{7}$`) or
  an unsupported `type`/`include` enum value. `sourceSystem`/`value` are **not**
  pattern-validated (formats are heterogeneous) — unknowns fall to `404`.
- `404` — no mapping (unknown id, unknown tuple, unassigned canonical id, or a
  canonical id whose original identifier is not a `Work`, `Image` or `Item`).

## Caching / ETag

`ETag` is a weak validator derived from `(row_count, max(createdAt))` of the
returned identifiers, so it changes exactly when a returned alias is added.
Revalidation is a cheap `304` until the returned set actually grows. The bare
reverse lookup is immutable once minted, so it is cached hard (long TTL, no
ETag); forward and `include=siblings` carry the mutable set (bounded TTL + ETag).
A request with `idDatabase` gets the alias inside its ETag (`W/"folio:2-…"`), so a
validator from one registry never revalidates against another, and a 300 second
TTL on every lookup, since an aliased registry can be respun.

## Prototype defaults (chosen to run; **not** contract decisions)

The design doc leaves these open; the prototype picks a value and flags it so
they aren't mistaken for committed contract:

- **TTLs** — `max-age=300` for forward / `include=siblings`; `max-age=86400` for
  the immutable bare reverse lookup. (`core/service.py`)
- **Weak `ETag`** form `W/"{row_count}-{max(createdAt)}"`.
- **`createdAt` tie-break** — order by `createdAt` then `sourceSystem`, both
  descending; the earliest row is the original (`isAlias=false`).
- **DB** — a fresh in-memory SQLite seeded from `adapters/db/` on each run, for
  reproducibility.
- **`If-None-Match`** — exact-token match (the client echoes the issued ETag); a
  production gateway applies full weak-comparison semantics.

## Notes & findings (for the RFC)

- **Error body shape.** This API's contract uses `{"error": "...", "message":
  "..."}` (per its `Error` schema). That differs from `folio-api`'s `{"message":
  "..."}`; the new OpenAPI is this API's source of truth and the contract tests
  validate against it.
- **Spec clarification.** The reverse `200` is `oneOf: [CanonicalIdRef,
  IdentifierSet]`. As originally written, `CanonicalIdRef` had no
  `additionalProperties: false`, so an `IdentifierSet` body also validated
  against it — `oneOf` then matches *both* and machine-validation of the
  `include=siblings` response fails. The prototype's spec copy pins
  `CanonicalIdRef` to exactly `{canonicalId}` (commented in `spec/openapi.yaml`).
  **Feedback for the spec authors.**

### Validating the running app against the spec (bonus)

```bash
uv run python src/adapters/run_local.py        # in one shell, on :8000
uvx schemathesis run spec/openapi.yaml --url http://127.0.0.1:8000 \
  --checks response_schema_conformance,status_code_conformance,content_type_conformance
# → 151 generated, all passed (responses conform to the contract)
```

The `apiKey` security checks are intentionally skipped. API Gateway enforces keys
and throttling before a request reaches the handler (see [API keys](#api-keys)),
so the local server does not enforce them.

## Requesting integration

This API is the proposed resolution to the identifier-translation open question
in `folio-api` (see [RFC 088](https://github.com/wellcomecollection/docs/tree/main/rfcs/088-folio-identity-requesting-migration)),
whose requesting routes currently stub translation with a hard-coded
`WORK_ID_BY_ITEM` table. The consumption pattern — **without changing `folio-api`
in this pass**:

- **`POST …/item-requests`** receives a **canonical** `itemId`. To place the hold
  on FOLIO it needs the FOLIO item UUID, so it calls the **forward** lookup
  `GET /identifiers/v1/{itemId}` and picks the `folio-item` source row.
- **`GET …/item-requests`** lists FOLIO holds carrying FOLIO item UUIDs. It calls
  the **reverse** lookup
  `GET /identifiers/v1/by-source/folio-item/{uuid}?type=Item` to recover the
  canonical item id, then queries the **catalogue API in canonical** for `workId`
  / `workTitle` (explicitly **not** this API's job — this API does id translation
  only).

This demonstrates the **"service"** option for the open question's access
mechanism (vs a direct DB read or a sync); which mechanism production adopts
remains the platform workstream's decision. It also carries the unchanged
dependency: FOLIO item identifiers only reach the registry once the catalogue
pipeline ingests FOLIO-sourced items (item-level predecessor inheritance).

## Out of scope (deliberately)

No Auth0 or other per-user auth (callers are services identified by API key);
no WAF; no `workId` / `workTitle` (catalogue API's job); no `aliases` toggle; no writes /
minting; no bare-value reverse lookup without `sourceSystem` (an RFC 085 wish,
not the committed contract). `Cache-Control` / `ETag` are set as response
headers, but nothing in front of the API caches on them yet
([platform#6536](https://github.com/wellcomecollection/platform/issues/6536)).

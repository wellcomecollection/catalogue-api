# Items API v3

The items of a work, with their current availability. Items come from the
index, and each one FOLIO still holds takes its access condition from
FOLIO's current state.

The service is being built
([platform#6932](https://github.com/wellcomecollection/platform/issues/6932))
and is not called by the website yet.
[What is built so far](#what-is-built-so-far) says how far it has got. This
contract is
[platform#6607](https://github.com/wellcomecollection/platform/issues/6607),
and it replaces the v2 items service in [`items/`](../items), which reads
Sierra. The contract is [`spec/openapi.yaml`](spec/openapi.yaml). This file
explains what it leaves implicit.

## What a request does

`GET /catalogue/v3/works/{workId}/items` returns the same shape as v2 at the
same path, with `v3` in place of `v2`. The website is the only consumer, and
will move from one to the other by changing that segment
([platform#6638](https://github.com/wellcomecollection/platform/issues/6638)).
It is served at `api.wellcomecollection.org` and
`api-stage.wellcomecollection.org`.

Two paths run in parallel:

- **The availability path** makes three calls. The first reads the work and
  all its items, physical and digital, from the catalogue API, as v2 does.
  This is the data the response is built from, and it carries the FOLIO ids
  the other two calls need: a `folio-instance` identifier on the work and a
  `folio-item` identifier on each item FOLIO holds. The other two need only
  the instance ids, so they run in parallel. One asks FOLIO for the current
  state of the items on those instances: status, location and whether each is
  suppressed. The other asks for the open requests on those instances, which
  is how the service learns that someone else has already requested an item. A work with no
  `folio-instance` identifier, or no item with a `folio-item` one, makes no
  FOLIO calls.
- **The opening times path** reads the opening times of the library and of
  Deepstore from the Content API, in one call. The call does not depend on
  the work, so it starts immediately and runs alongside the availability
  path. Getting both locations up front costs nothing extra, even if one may not be used.

When both have finished, the service combines them. Every item FOLIO
returns takes a fresh access condition, worked out by the same rules the
pipeline used to index it, and those that are then requestable gain the dates
on which they could be viewed. [Updating access
conditions](#updating-access-conditions) has the details. The list is
returned in catalogue order.

The response takes as long as the slowest path, not the sum of all the calls.

## When an upstream fails

The work is the one thing the response cannot do without. If the catalogue
API cannot return it, the request fails with a `500`. Every other
upstream degrades in a set way.

**FOLIO.** If either FOLIO call fails, or runs out of time, the service
returns the items as indexed, with the access conditions from the last
indexing run and no `availableDates`, and sets `Cache-Control: no-store`.
The body has the same shape as a full response, so the page still renders.
The access conditions may be out of date, so an item shown as requestable
may have been requested since the last indexing run. A reader cannot act on
that: without `availableDates` the website does not let a request be
confirmed, and shows an error message instead.

The client cannot tell a degraded response from a full one, so the service
logs a warning with the work id, the upstream that failed and the error.
Metrics and alarms on degraded responses are still to be decided.

**The Content API.** If opening times cannot be read in time, no item carries
`availableDates`. The access conditions are still current, so the response
is cached as normal.

A `500` therefore means the work could not be read in time or the service
itself failed. The FOLIO and Content API clients are built only when they are
needed, so missing settings for either degrade like any other failure of that
upstream, and a work with no FOLIO ids needs no FOLIO settings at all. The handler logs the exception and answers with the spec's
error body, rather than raising and leaving the gateway to answer `502`.

Each call is retried once if it fails in a way a second attempt might not:
a `5xx`, a timeout or a lost connection. A `4xx`, or a body the service
cannot read, would fail the same way again, so is not retried. Nor is a call
with less than a second of the deadline left, since the retry could not
finish in time. A FOLIO `401` is not counted: the client logs in again once,
as before.

## Caching

The edge already caches `/catalogue/*` for ten seconds, as a guard against
request floods. That is the behaviour's maximum TTL, and CloudFront clamps
whatever the origin asks for to it, so a longer `max-age` from the service
would still be cached for ten seconds. Raising it means changing the edge
configuration in platform-infrastructure. The contract therefore says
`public, max-age=10` on a full response, which records what happens today,
and `no-store` on a degraded response.

A cached response can be up to ten seconds old. The change most likely in
that time is a hold placed by someone else. A reader who then requests the
item is refused by FOLIO, and sees an error message as they would from a
degraded response.

## Timeouts

API Gateway stops waiting after 29 seconds, and a request cut off there is a
failure, not a degraded response. The service must give up on its upstreams
before then and answer with what it has.

One deadline covers both paths, since they run in parallel and there is
no point in abandoning one while still waiting for another. Provisionally it
is 5 seconds, and each call also has its own timeout of 2 seconds, so a hung
call leaves time for its retry or for the calls after it. The constants are
in `src/runtime.py`. When it passes, the service builds the response from whatever
has arrived: items whose availability has not come back keep their indexed
access conditions without `availableDates` and the response carries
`no-store`, opening times that have not come back leave every item without
`availableDates`, and a work that has not come back fails the request
with a `500`. The Lambda's own timeout must be a little longer than the
deadline, or the function is terminated before it can answer. It is 10
seconds.

The calls run in worker threads, and the service stops waiting for a thread
at the deadline rather than stopping the thread, which Python cannot do. A
call still running then is left to finish or time out on its own, and its
result is thrown away.

The figure is provisional. The calls on the availability path were measured
from a laptop:

- Catalogue API: a work took roughly 130 ms. A Lambda in `eu-west-1` should
  get it faster, but that has not been measured.
- FOLIO items: fifteen `items-and-holdings` lookups for single instances
  had a median of about 95 ms, between 79 and 157 ms, and a call for eight
  instances cost the same as a call for one.
- FOLIO open requests: ten lookups for single items had a median of about
  95 ms, between 78 and 165 ms, and a call for five items took 127 ms. The
  cost is per call, not per item. These were by item id; the service now
  queries by instance, which has not been timed.

The two FOLIO calls run in parallel, so a warm request on the availability
path should cost about 230 ms. A cold start adds the secret read and a FOLIO
login, which the two FOLIO calls share.

## Assumptions

- **The endpoint is not patron-aware.** "Could be requested" means by a reader in
  general, not by the caller. Whether per-reader requestability belongs here
  is [platform#6622](https://github.com/wellcomecollection/platform/issues/6622).
- **v3 is a new route on the gateway that serves v2.** The website's toggle
  changes only the version segment of a URL whose hostname is fixed per
  environment, so v3 has to answer where v2 does. The shape is confirmed in
  [platform#6637](https://github.com/wellcomecollection/platform/issues/6637).
- **A merged work is a `410`.** The catalogue API redirects a merged work
  with a `302`. v2 has no case for that status and returns a `500`. The
  website follows the redirect before it asks for items, so the case is rare.
- **`availableDates` stays.** The website uses it to offer viewing dates. The
  v2 rule that tells on site from Deepstore reads the Sierra location codes
  `harop` and `hgboo`. The service takes FOLIO's equivalent to be the
  Offsite (DS) library, which was confirmed with Collections Information
  ([Slack thread](https://wellcome.slack.com/archives/C08Q333CG4C/p1796124009062389)).
- **The manifest follows v2.** The gateway exposes it at
  `/catalogue/management/items-v3/manifest`, as v2's is at
  `/catalogue/management/items/manifest`. The gateway passes the path to the
  Lambda unchanged, so the service answers `/management/items-v3/manifest`,
  where v2's route rewrites it to `/management/manifest`. The route is part
  of platform#6932.

## Where the FOLIO ids come from

The work the catalogue API returns with `include=identifiers,items` carries
them, so there is no separate lookup to fail. The FOLIO pipeline writes a
`folio-instance` identifier on each work and a `folio-item` identifier on each
item. A merged work carries the identifiers of every record merged into it, so
it can have several `folio-instance` identifiers. One `items-and-holdings` call
covers them all. Usually that is a physical bib and its e-bib, the Sierra
record for the digitised copy, and the e-bib's instance has no holdings or
items: on `a2239muq`, instance `3bbf5972-492e-5ac2-ae0e-eb5550941d4f` was empty
in the pipeline's inventory store on 2026-11-10.

Only the items the catalogue has are updated. An item FOLIO has gained since
the last indexing run is left out, since the update never adds an item, and its
state is not fetched.

The service reads the work through the catalogue API rather than
from the works index directly. The data is the same, since the API serves
the index's document, and the API moves to each new pipeline without any change
here. A direct read would need its own index name, secrets and API key, kept in
step with the catalogue API at every pipeline change, and the Lambda is not in
the VPC that reaches the cluster's private endpoint. The cost is one more hop
and a dependency on the search service.

Until the FOLIO cutover, FOLIO works are only in the `2026-10-20` pipeline,
which the catalogue API previews as `folio-testing`. Both stage and prod pass
`elasticCluster=folio-testing` until then.

## A work's items

`fetch_availability` and `folio_states` in `src/items.py` are the availability path
([platform#6653](https://github.com/wellcomecollection/platform/issues/6653)).
They return every item on the work, in catalogue order, and the FOLIO state of
each one with a `folio-item` identifier, keyed by FOLIO item UUID: the item as
the `folio_inventory` package parses it, its location typed as the pipeline
types it, and whether another reader has an open request on it. A record the
package rejects, such as an item whose holdings record is missing, is logged
and skipped, so its items stay as indexed. A work the catalogue API does not
return as visible makes no FOLIO
calls. A `404` raises `WorkNotFound`, and a `410` or a `302` for a merged work,
whose redirect is not followed, raises `WorkGone`, so the handler can answer
`404` or `410` as v2 does. Timeouts, retries and degrading when a call fails
are described under [When an upstream fails](#when-an-upstream-fails) and
[Timeouts](#timeouts).

`src/runtime.py` builds the catalogue API client from `CATALOGUE_API_URL` and
`CATALOGUE_API_ELASTIC_CLUSTER`, the preview cluster to read until cutover.
Leave the second unset to read the API's default.

`CATALOGUE_API_URL` is the gateway's regional domain,
`https://catalogue.api-<env>.wellcomecollection.org/catalogue/v2`, not the
CloudFront host v2 uses. The Lambda and the gateway are both in `eu-west-1`, so
the call stays in the region instead of going out to an edge location and back,
and it does not depend on how the distribution caches or routes `/catalogue/*`.
The edge cache would not help much anyway: a work changes only when the
pipeline reindexes it, and the request carries `include=identifiers,items`,
which the website's work pages do not ask for.

## Available dates

`src/available_dates.py` ports v2's rules
([platform#6655](https://github.com/wellcomecollection/platform/issues/6655)).
An item in the library can be viewed from the library's next opening, or the
one after if the request comes at or after 10am London time, or on a day the
library is closed. The cutoff is a London wall-clock rule, so it moves to 09:00
UTC during British Summer Time. The code converts the current time and each
opening (which the Content API gives in UTC) to Europe/London explicitly, so
the Lambda's own time zone never comes into it. A deep store item takes ten deep store working days to
arrive, then can be viewed on any later library opening. An item is in deep
store when its FOLIO effective location's library is Offsite (DS), the library
the catalogue pipeline types the same way, by name. Where v2 would fail, on an
empty library list or fewer than eleven deep store openings, the item gets no
dates instead. An item without a location gets none either, as in v2.
Whether an item is requestable, and so gets dates at all, is decided by the
update ([platform#6654](https://github.com/wellcomecollection/platform/issues/6654)).

`fetch_availability` in `src/items.py` runs the two paths in parallel
threads and returns the work's items with their FOLIO state and the opening
times. `src/clients/content_api.py` reads the opening times from `CONTENT_API_URL`, the
Content API's regional domain,
`https://content.api-<env>.wellcomecollection.org/content/v0`, for the same
reason the catalogue API is called on its regional domain.

## Updating access conditions

`updated_items` in `src/update.py` builds the response's items
([platform#6654](https://github.com/wellcomecollection/platform/issues/6654)).
An item the index shows as requestable and the items API shows as not, or the
reverse, is a bug in one of them, so the two share the code that decides. The
parsing, the location typing and the decision table live in the
[`folio_inventory`](https://github.com/wellcomecollection/catalogue-pipeline/tree/main/catalogue_graph/packages/folio_inventory)
package in catalogue-pipeline, which the pipeline uses as a path dependency.
This service pins it to a commit in `pyproject.toml`. A rule change reaches the
index at the next reindex and this service when the pin is bumped, so the two
should be released together.

Every catalogue item FOLIO returns is updated. v2 updated only the items
whose indexed access condition looked stale. Here the state of every item
comes back in the one `items-and-holdings` call anyway, so an update costs no
extra call, and skipping it would only risk showing an out of date condition.
For each item:

- **Suppressed, or with the status Order closed.** The item is not requestable
  and gets no dates. The index holds neither, so this happened since the last
  indexing run, and the next run drops the item. v2 does not read Sierra's
  suppressed or deleted flags, so it keeps showing whatever the index says.
- **On order, or at a location the pipeline does not type.** The pipeline gives
  these no access condition, so the item is left as indexed, as v2 leaves an
  item it cannot work one out for.
- **Anything else.** The package's decision table gives the access condition.
  The service also sets its `open_request` input, which the pipeline cannot see,
  so an item another reader has requested shows as temporarily unavailable with
  the in-use note.

The new condition replaces the access conditions on the item's physical
locations. As in v2, a location is never added, so an item with no physical
location is left as indexed. Nor is an on-order location updated. An item
indexed while on order has one with the label "Ordered for Wellcome
Collection" and no shelfmark, and only the access condition would change, so
an item received since would show as requestable under that label. It stays
as indexed until the next reindex gives it its real location. An item gains `availableDates` when its method is
online request and its status is open, open with advisory or restricted. This
is v2's rule, except that v2 also counts an online request with no status. The
decision table gives every online request a status, so one without would be a
gap in the table, and it gets no dates.

The package returns access method and status types such as `OnlineRequest`.
`src/display.py` maps them to the ids and labels the index holds, copied from
the pipeline ingestor, since they apply to every source and not only FOLIO. A
test checks that every method and status in the decision table has a mapping.

`lambda.Dockerfile` installs `git`, which uv needs to fetch the pinned package.

## The FOLIO client

`src/folio_client` is a copy of the prototype client in
[location-movement-control-docs](https://github.com/wellcomecollection/location-movement-control-docs/tree/main/prototypes/folio-client),
cut down to the two calls this service makes. `items_and_holdings` reads the
holdings and items of any number of instances in one call to
`inventory-hierarchy/items-and-holdings`, the endpoint the catalogue pipeline
indexes from, so the service sees items in the same shape the index was built
from. It replaces the prototype's `items_for_instance`, which made two calls
and returns a different shape, and so has a different name: the identity API's
copy still uses the old one. `held_item_ids` replaces the prototype's
`open_request_item_ids`, and queries by instance where that queried by item
(below). The user and hold calls stay with the identity API's copy.

`src/runtime.py` keeps one client per tenant in each Lambda container, so its
token is reused across warm invocations, and replaces it only when the
tenant's settings change or FOLIO rejects its login (below). The client logs
in again once on a `401`. The service's two FOLIO calls run in parallel, so the first
login is behind a lock: on a cold container they share one login rather than
making one each.

### Choosing a tenant

FOLIO has three tenants: prod, test and dev. Both environments read prod by
default, and a request can ask for another with `?folioTenant=test` or
`?folioTenant=dev`, so the service can be checked against test data from
either environment. `folioTenant=prod` is the same as leaving it out, and any
other value is a `400`, so that a mistyped tenant doesn't quietly read
production. The edge forwards query strings and caches on them, so a response
for one tenant is never served for another. Only FOLIO changes: the catalogue
index is the same whichever tenant is chosen.

Each tenant's settings are SSM parameters under
`/catalogue_api/items_v3/folio/<tenant>/`: `okapi_url`, `okapi_tenant` and
`okapi_credentials`, a SecureString holding the service account's `username`
and `password` as JSON. They are shared by both environments and created by
hand, since the AWS provider this stack is locked to has no write-only value
and a managed SecureString would read the secret back into state. The Lambda
is given the prefix as `FOLIO_SSM_PREFIX` and may read anything under it. The
service reads a tenant's three parameters in one call, inside the request's
deadline, and a tenant without them degrades like any other FOLIO failure.

A changed value takes effect without a redeploy. A container reads a tenant's
parameters on its first use of the tenant, and again when either of these
happens:

- **They are ten minutes old** (`FOLIO_SETTINGS_MAX_AGE_SECONDS`). This picks
  up any change within ten minutes. If the values are unchanged, the container
  keeps its client and token, so this costs one SSM call and no login.
- **FOLIO rejects the login with a `4xx`.** This picks up new credentials on
  the next request, which matters when the old password stops working before
  the new one is in SSM. Until it is, every request for that tenant reads SSM
  and tries to log in, and is degraded. A `5xx` or a timeout is FOLIO's own
  trouble, so the settings are kept.

If SSM can't be read when the parameters are ten minutes old, the container
keeps using the client it has, logs a `FOLIO settings not reread` warning and
tries SSM again on the next request. After a rejected login there is no
working client to fall back on, so the request degrades.

The index is built from prod. Where another tenant's instance or item ids
differ, nothing fails, but those items are returned as indexed. When the
tenant doesn't return all of a work's FOLIO items, the service logs a
`FOLIO items not found` warning with how many it found of how many.

### Open requests by instance

`held_item_ids` asks for the open requests on the work's instances, with
`instanceId==("<a>" or "<b>") and status==Open*`, and returns the ids of the
items they are on. A title-level request with no item yet holds nothing, so
is left out.

The prototype asked by item id instead, at about 51 characters an item in
the GET query string. Vert.x, which OKAPI runs on, limits the request line to
4,096 bytes by default and answers a longer one with a `414`, so a work with
more than about 75 items would have been degraded on every request. Instance
`64125966-52e5-5a7f-9572-0bd80ea6980e`, a serial, has 61 items and a query of
3,094 characters. By instance, the query has one id per FOLIO instance on the
work, so its length does not grow with the items, and the call can run
alongside `items_and_holdings` since it no longer waits for the item ids.

FOLIO requests have carried `instanceId` since title-level requests were
introduced. The query ran without error against the test tenant from stage
on 2026-12-08; whether it finds every open request has not been checked.

## What is built so far

`src/handler.py` answers the manifest and serves a work's items
([platform#6961](https://github.com/wellcomecollection/platform/issues/6961)):
it calls `fetch_availability`, passes the result to `updated_items` and returns
the list as an `ItemsList`. A malformed or unknown work id is a `404` and a
deleted or merged work a `410`, with v2's descriptions. The deadline, retries
and degraded responses are as described above
([platform#6656](https://github.com/wellcomecollection/platform/issues/6656)).

CI builds the image from `lambda.Dockerfile` and publishes it on a merge to
main, and then deploys it to the `items-v3-api-stage` Lambda. The same image
goes to `items-v3-api-prod` once someone on the team approves the deploy.
Both gateways route `/catalogue/v3/works/{workId}/items` and
`/catalogue/management/items-v3/manifest` to their Lambda.

Each deploy ends with [`scripts/smoke_test.sh`](scripts/smoke_test.sh), run
against the environment's public host. It fails the deploy unless the manifest
reports the commit that was deployed, the items route refuses a request with
no API key, and the same route with a key reaches the handler. The last check
asks for a work id that cannot exist and expects the handler's `404`, so it
does not depend on what the service reads. A fourth asks for an unknown
`folioTenant` and expects the handler's `400`, which shows the gateway passes
the query string on. The last asks for a work that has items, `a2239muq`, and
expects an `ItemsList` whose `totalResults` matches its non-empty `results`.
A degraded response passes, since its shape is the same and an upstream
outage is not the deploy's fault, but the job logs a warning. A failure on
stage stops the
production deploy being offered. The key is the deploy's own, in the items
usage plan, and reaches the job as a secret of its GitHub environment that
`terraform/github` copies from Secrets Manager, so the stage job cannot read
the production key. A manual run can skip
the check with `skip_smoke_test`, for a rollback while stage is failing it
for another reason.

```sh
uv sync --all-groups
uv run pytest
```

## Comparing with v2

[`parity/parity.py`](parity/parity.py) asks v2 and v3 for the items of each
work in [`parity/works.json`](parity/works.json) and prints where they differ
([platform#6657](https://github.com/wellcomecollection/platform/issues/6657)).
Unit tests show the service does what we meant; this shows it agrees with the
Scala service on real works, which is what the cutover rests on. By default it
compares production's v2, which reads Sierra, with stage's v3, which reads the
FOLIO index and FOLIO. Work and item ids are the same in both indexes, so items
are matched by id, and those without one (digital items) by their order.

```sh
export ITEMS_V2_API_KEY=... ITEMS_V3_API_KEY=...
./parity/parity.py
./parity/parity.py --work a2239muq --v2 https://api-stage.wellcomecollection.org/catalogue/v2
```

It writes a Markdown report to a timestamped file in `parity/reports/`, or to
`--output`, ready to paste into the issue. Reports are git-ignored, since the
issue is where they are kept. Each opens with the run's time, both base URLs and
the response times, then lists each work's differences.

An API key works for every items route in its own environment, v2 and v3
alike, since both are in the gateway's one items usage plan, but not in the
other environment. The defaults compare across environments, so
`ITEMS_V2_API_KEY` is a production key and `ITEMS_V3_API_KEY` a stage one; to
compare within one environment, set both to its key.

Both requests for a work are made at once, since available dates depend on the
time. Both versions answering `404`, or both `410`, is parity. Any other error
counts as an unexpected `status` difference, including one both sides share,
so an expired key or a shared outage can't read as parity. A request that gets
no answer at all, such as a timeout or a DNS failure, is recorded as one with
its error, and the run carries on. Errors are left out of the response times. A field that one side has and the other
doesn't is shown as `<absent>`, and `accessConditions` and `availableDates`
are compared whole, so a changed condition is one difference rather than one
per field. A work that v3 answers with `no-store` is flagged as degraded: its
items are as indexed, so its differences say nothing about the live update.

Every difference is either a bug or a divergence we agreed to, and the agreed
ones go in [`parity/expected_differences.json`](parity/expected_differences.json)
so they don't hide the rest. Each entry has a `reason` and a `path`, where `*`
matches one segment and `**` any number, and can narrow itself with `works` (a
list of ids) and with `v2` and `v3` values, which match if the actual value has
every field they name:

```json
{
  "reason": "Suppressed in FOLIO since the last reindex: not requestable (platform#6589)",
  "path": "items.*.locations.*.accessConditions",
  "works": ["<work id>"],
  "v3": [{ "method": { "id": "not-requestable" } }]
}
```

The script exits `1` if any difference is unexpected. `--quiet` leaves the
values of the expected ones out of the report.

It also times each request, from sending it to reading the whole body, and
the report gives the median, 95th percentile and slowest for each version. v3's
degraded answers are summarised apart, since they skip FOLIO's calls or wait
out its timeout. `--repeat N` asks for each work N times for a steadier
figure, comparing only the first answers. The first request to a cold Lambda
includes its start-up, and the two versions run on different infrastructure,
so the figures compare what a reader would wait for, not the code alone.

## Checking the spec

```sh
yarn install
yarn lint:openapi
```

CI runs the same check on every change under `items_v3/`.

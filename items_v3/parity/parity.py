#!/usr/bin/env python3
"""Diffs the items v3 service against v2 for a set of works (platform#6657).

Usage: ITEMS_V2_API_KEY=... ITEMS_V3_API_KEY=... parity.py [--works works.json] [--expected expected_differences.json]

Writes a Markdown report of every difference, with the expected ones marked by
their reason, and exits 1 if any is unexpected. Standard library only, so it runs without the service's
environment.
"""

import argparse
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
REPORTS = HERE / "reports"

# v2 reads the prod index and Sierra; v3 on stage reads the FOLIO index and FOLIO.
DEFAULT_V2 = "https://api.wellcomecollection.org/catalogue/v2"
DEFAULT_V3 = "https://api-stage.wellcomecollection.org/catalogue/v3"

TIMEOUT_SECONDS = 15

# Compared as one value, so a changed condition is one difference, not one per field.
ATOMIC_FIELDS = {"accessConditions", "availableDates"}

# How an absent field is written, in the report and in expected differences.
ABSENT = "<absent>"

# Answers both versions can rightly agree on. Any other error is never parity.
MATCHING_ERRORS = {404, 410}

# A request that got no HTTP answer.
NO_ANSWER = 0


@dataclass
class Response:
    status: int
    body: Any
    cache_control: str | None
    # From sending the request to reading the whole body.
    seconds: float
    # Why there's no answer, when status is NO_ANSWER.
    error: str | None = None

    @property
    def answered(self) -> bool:
        """An answer worth comparing and timing: a 200 or one of MATCHING_ERRORS."""
        return self.status == 200 or self.status in MATCHING_ERRORS


@dataclass
class Difference:
    path: str
    v2: Any
    v3: Any
    reason: str | None = None


def fetch(base_url: str, work_id: str, api_key: str) -> Response:
    request = urllib.request.Request(f"{base_url}/works/{work_id}/items")
    request.add_header("x-api-key", api_key)
    start = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            body = json.load(response)
            return Response(
                response.status,
                body,
                response.headers.get("Cache-Control"),
                time.monotonic() - start,
            )
    except urllib.error.HTTPError as error:
        try:
            body = json.load(error)
        except ValueError:
            body = None
        return Response(
            error.code,
            body,
            error.headers.get("Cache-Control"),
            time.monotonic() - start,
        )
    except (OSError, ValueError) as error:
        # No answer, or a 200 that isn't JSON: recorded so one work can't end the run.
        return Response(
            NO_ANSWER,
            None,
            None,
            time.monotonic() - start,
            f"{type(error).__name__}: {error}",
        )


def keyed_items(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Items by id. Those without one (digital items) by their order among them."""
    keyed = {}
    unidentified = 0
    for item in items:
        if item.get("id"):
            keyed[item["id"]] = item
        else:
            keyed[f"unidentified-{unidentified}"] = item
            unidentified += 1
    return keyed


def compare(path: list[str], v2: Any, v3: Any) -> list[Difference]:
    if path and path[-1] in ATOMIC_FIELDS:
        return [] if v2 == v3 else [Difference(".".join(path), v2, v3)]
    if isinstance(v2, dict) and isinstance(v3, dict):
        return [
            difference
            for key in sorted(v2.keys() | v3.keys())
            for difference in compare(
                [*path, key], v2.get(key, ABSENT), v3.get(key, ABSENT)
            )
        ]
    if isinstance(v2, list) and isinstance(v3, list) and len(v2) == len(v3):
        return [
            difference
            for i, (a, b) in enumerate(zip(v2, v3, strict=True))
            for difference in compare([*path, str(i)], a, b)
        ]
    return [] if v2 == v3 else [Difference(".".join(path), v2, v3)]


def compare_responses(v2: Response, v3: Response) -> list[Difference]:
    if v2.status != 200 or v3.status != 200:
        # A shared 403 or 500 is a broken run, not parity.
        if v2.status == v3.status and v2.status in MATCHING_ERRORS:
            return []
        return [Difference("status", status(v2), status(v3))]
    return compare(
        ["items"],
        keyed_items(v2.body.get("results", [])),
        keyed_items(v3.body.get("results", [])),
    )


def path_matches(pattern: str, path: str) -> bool:
    """``*`` matches one segment and ``**`` any number, so item ids can be wildcards."""

    def match(p: list[str], s: list[str]) -> bool:
        if not p:
            return not s
        if p[0] == "**":
            return any(match(p[1:], s[i:]) for i in range(len(s) + 1))
        return bool(s) and p[0] in ("*", s[0]) and match(p[1:], s[1:])

    return match(pattern.split("."), path.split("."))


def contains(expected: Any, actual: Any) -> bool:
    """Whether ``actual`` has everything ``expected`` names, so rules can leave out fields."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        return all(k in actual and contains(v, actual[k]) for k, v in expected.items())
    if isinstance(expected, list) and isinstance(actual, list):
        return len(expected) == len(actual) and all(
            contains(e, a) for e, a in zip(expected, actual, strict=True)
        )
    return bool(expected == actual)


def expected_reason(
    work_id: str, difference: Difference, rules: list[dict[str, Any]]
) -> str | None:
    for rule in rules:
        if "works" in rule and work_id not in rule["works"]:
            continue
        if not path_matches(rule["path"], difference.path):
            continue
        if "v2" in rule and not contains(rule["v2"], difference.v2):
            continue
        if "v3" in rule and not contains(rule["v3"], difference.v3):
            continue
        return str(rule["reason"])
    return None


def status(response: Response) -> int | str:
    """The status, or why there wasn't one."""
    if response.status == NO_ANSWER:
        return response.error or "no answer"
    return response.status


def show(value: Any) -> str:
    return value if value == ABSENT else json.dumps(value, ensure_ascii=False)


@dataclass
class Timings:
    v2: list[float]
    v3: list[float]
    # v3 answers faster or slower when degraded, so these are kept apart.
    v3_degraded: list[float]


def is_degraded(response: Response) -> bool:
    # The service answers no-store when FOLIO failed.
    return response.cache_control == "no-store"


def fetch_both(
    work_id: str, args: argparse.Namespace, timings: Timings
) -> tuple[Response, Response]:
    # Both at once, so available dates are worked out at the same moment.
    with ThreadPoolExecutor(2) as pool:
        v2_future = pool.submit(fetch, args.v2, work_id, args.v2_key)
        v3_future = pool.submit(fetch, args.v3, work_id, args.v3_key)
        v2, v3 = v2_future.result(), v3_future.result()
    # Errors aren't how long a reader waits for items, so they aren't timed.
    if v2.answered:
        timings.v2.append(v2.seconds)
    if v3.answered:
        (timings.v3_degraded if is_degraded(v3) else timings.v3).append(v3.seconds)
    return v2, v3


@dataclass
class WorkResult:
    work: dict[str, Any]
    v2: Response
    v3: Response
    differences: list[Difference]

    @property
    def unexpected(self) -> int:
        return sum(1 for d in self.differences if d.reason is None)


def check_work(
    work: dict[str, Any],
    args: argparse.Namespace,
    rules: list[dict[str, Any]],
    timings: Timings,
) -> WorkResult:
    work_id = work["id"]
    v2, v3 = fetch_both(work_id, args, timings)
    # Extra rounds only for timing; the first answers are the ones compared.
    for _ in range(args.repeat - 1):
        fetch_both(work_id, args, timings)

    differences = compare_responses(v2, v3)
    for difference in differences:
        difference.reason = expected_reason(work_id, difference, rules)
    print(f"{work_id}: {len(differences)} difference(s)", file=sys.stderr)
    return WorkResult(work, v2, v3, differences)


def summary(seconds: list[float]) -> list[str]:
    """Median, 95th percentile, slowest and count, in ms, as table cells."""
    if not seconds:
        return ["", "", "", "0"]
    ms = sorted(s * 1000 for s in seconds)
    p95 = (
        statistics.quantiles(ms, n=20, method="inclusive")[-1] if len(ms) > 1 else ms[0]
    )
    return [
        f"{statistics.median(ms):.0f}",
        f"{p95:.0f}",
        f"{ms[-1]:.0f}",
        str(len(ms)),
    ]


def code(value: Any) -> str:
    return f"`{show(value)}`"


def report(
    results: list[WorkResult],
    timings: Timings,
    args: argparse.Namespace,
    started: datetime,
) -> str:
    """The run as Markdown, to attach to the GitHub issue."""
    unexpected = sum(r.unexpected for r in results)
    expected = sum(len(r.differences) for r in results) - unexpected
    lines = [
        f"## Items parity run, {started:%Y-%m-%d %H:%M} UTC",
        "",
        f"- v2: {args.v2}",
        f"- v3: {args.v3}",
        f"- {len(results)} work(s), each asked for {args.repeat} time(s)",
        f"- {unexpected} unexpected and {expected} expected difference(s)",
        "",
        "### Response times",
        "",
        "| | median ms | p95 ms | max ms | responses |",
        "| --- | ---: | ---: | ---: | ---: |",
        "| v2 | " + " | ".join(summary(timings.v2)) + " |",
        "| v3 | " + " | ".join(summary(timings.v3)) + " |",
    ]
    if timings.v3_degraded:
        lines.append(
            "| v3 degraded | " + " | ".join(summary(timings.v3_degraded)) + " |"
        )
    lines += ["", "### Works"]
    for result in results:
        v2, v3 = result.v2, result.v3
        lines += [
            "",
            f"#### `{result.work['id']}`, {result.work['category']}",
            "",
            f"v2: {code(status(v2))} in {v2.seconds * 1000:.0f} ms. "
            f"v3: {code(status(v3))} in {v3.seconds * 1000:.0f} ms.",
        ]
        if is_degraded(v3):
            lines.append(
                "v3 was degraded, so its items are as indexed, not live from FOLIO."
            )
        if not result.differences:
            lines += ["", "No differences."]
        lines.append("")
        for difference in result.differences:
            mark = (
                f"expected: {difference.reason}"
                if difference.reason
                else "**unexpected**"
            )
            lines.append(f"- `{difference.path}`, {mark}")
            if not (difference.reason and args.quiet):
                lines += [
                    f"  - v2: {code(difference.v2)}",
                    f"  - v3: {code(difference.v3)}",
                ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--works", type=Path, default=HERE / "works.json")
    parser.add_argument(
        "--expected", type=Path, default=HERE / "expected_differences.json"
    )
    parser.add_argument("--v2", default=DEFAULT_V2, help="v2 base URL")
    parser.add_argument("--v3", default=DEFAULT_V3, help="v3 base URL")
    parser.add_argument("--work", action="append", help="only this work id")
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="each work this many times, for timing",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="report path; a timestamped file in reports/ if not given",
    )
    parser.add_argument(
        "--quiet", action="store_true", help="omit values of expected differences"
    )
    args = parser.parse_args()

    # Keys are per environment, and the defaults compare production with stage.
    args.v2_key = os.environ["ITEMS_V2_API_KEY"]
    args.v3_key = os.environ["ITEMS_V3_API_KEY"]

    works = json.loads(args.works.read_text())
    if args.work:
        known = {w["id"]: w for w in works}
        works = [known.get(w, {"id": w, "category": "ad hoc"}) for w in args.work]
    rules = json.loads(args.expected.read_text())

    started = datetime.now(UTC)
    timings = Timings([], [], [])
    results = [check_work(work, args, rules, timings) for work in works]

    output = args.output or REPORTS / f"{started:%Y-%m-%dT%H%M%SZ}.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(report(results, timings, args, started))
    unexpected = sum(r.unexpected for r in results)
    print(f"{unexpected} unexpected difference(s); report in {output}", file=sys.stderr)
    return 1 if unexpected else 0


if __name__ == "__main__":
    sys.exit(main())

"""Report per-test E2E flake rates from Playwright JSON reports (#2670 F5).

Playwright marks a test ``flaky`` when it passes only after a retry. The JSON
reporter writes one structured result per test; this script aggregates those
results across shards and prints each test's flake rate (flaky / runs) together
with a machine-readable JSON summary. It also validates ``e2e/quarantine.json``
so a quarantine entry is never a silent skip and always names a ticket.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterator

QUARANTINE_PATH = Path("e2e/quarantine.json")
ISSUE_PATTERN = re.compile(r"#\d+")


def iter_tests(report: dict[str, Any]) -> Iterator[dict[str, Any]]:
    def walk(suites: list[dict[str, Any]], prefix: str = "") -> Iterator[dict[str, Any]]:
        for suite in suites:
            title = suite.get("title") or ""
            location = f"{prefix} > {title}".strip(" >")
            for spec in suite.get("specs") or []:
                for test in spec.get("tests") or []:
                    yield {
                        "id": f"{location} :: {spec.get('title', '')}",
                        "status": test.get("status", "unknown"),
                    }
            yield from walk(suite.get("suites") or [], location)

    yield from walk(report.get("suites") or [])


def aggregate(reports: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = defaultdict(
        lambda: {"runs": 0, "flaky": 0, "expected": 0, "unexpected": 0, "skipped": 0}
    )
    for report in reports:
        for test in iter_tests(report):
            row = counts[test["id"]]
            status = test["status"]
            if status == "skipped":
                row["skipped"] += 1
                continue
            row["runs"] += 1
            if status in row:
                row[status] += 1
    return counts


def render(rows: dict[str, dict[str, int]]) -> str:
    lines = ["E2E flake rate per test (flaky / runs):"]
    for test_id, row in sorted(rows.items()):
        rate = row["flaky"] / row["runs"] if row["runs"] else 0.0
        lines.append(
            f"{rate:6.1%}  {row['flaky']}/{row['runs']}  "
            f"expected={row['expected']} unexpected={row['unexpected']}  {test_id}"
        )
    return "\n".join(lines)


def validate_quarantine(path: Path) -> list[str]:
    if not path.is_file():
        return [f"missing quarantine list {path}"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"{path}: invalid JSON ({exc})"]
    errors: list[str] = []
    tests = data.get("tests")
    if not isinstance(tests, list):
        return [f"{path}: 'tests' must be a list"]
    seen: set[str] = set()
    for index, entry in enumerate(tests, start=1):
        if not isinstance(entry, dict):
            errors.append(f"{path}: entry #{index} must be an object")
            continue
        test_id = entry.get("test")
        issue = str(entry.get("issue") or "")
        owner = entry.get("owner")
        if not isinstance(test_id, str) or not test_id:
            errors.append(f"{path}: entry #{index} needs a test id")
        elif test_id in seen:
            errors.append(f"{path}: duplicate quarantine entry {test_id!r}")
        elif test_id:
            seen.add(test_id)
        if not ISSUE_PATTERN.search(issue):
            errors.append(f"{path}: entry #{index} needs an issue reference (#N)")
        if not isinstance(owner, str) or not owner.strip():
            errors.append(f"{path}: entry #{index} needs an owner")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="*", type=Path)
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--quarantine", type=Path, default=QUARANTINE_PATH)
    args = parser.parse_args(argv)
    errors = validate_quarantine(args.quarantine)
    if errors:
        for error in errors:
            print(f"E2E-QUARANTINE: {error}", file=sys.stderr)
        return 1
    reports = []
    for path in args.reports:
        reports.append(json.loads(path.read_text(encoding="utf-8")))
    rows = aggregate(reports)
    print(render(rows))
    if args.json_out:
        payload = {
            test_id: {
                **row,
                "flake_rate": (row["flaky"] / row["runs"]) if row["runs"] else 0.0,
            }
            for test_id, row in sorted(rows.items())
        }
        args.json_out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Generate the §2 tool-group table of ``docs/api/MCP-SURFACE.md`` (#2318).

``docs/agent-templates/tool-manifest.json`` is the authoritative catalogue;
``docs/api/MCP-SURFACE.md`` §2 is its human-readable mirror. Until #2318 that
mirror was maintained by hand and had drifted in **15 of 50 groups** — same group
set both sides, but the wrong tool count and the wrong tool names (``icd`` had 4
rows listed against 9 in the manifest, ``workspace`` 10 against 16, and so on).
A reader who builds an MCP allowlist from that table silently omits tools.

So the table is generated, never edited:

* ``render_table(manifest)`` — the exact table block, from the manifest alone;
* ``replace_table(text, manifest)`` — the document with §2's table replaced;
* ``python3 scripts/generate_mcp_surface_table.py --write`` — rewrite the doc;
* ``python3 scripts/generate_mcp_surface_table.py --check`` — exit 1 when stale.

The guard is ``docs/agent-templates/test_mcp_group_table_drift.py`` (CI job
``agent-templates-test``, which collects ``pytest docs/agent-templates``). It
compares the *written* table against the manifest and never rewrites it, so CI
cannot silently "fix" a drifted claim — the same rule
``scripts/generate_doc_counts.py`` follows.

Why a separate script and not the ``export_tool_manifest`` command
------------------------------------------------------------------
Extending the command is the obvious-looking option and it is the wrong one
here. Three reasons, in order of weight:

1. ``--out`` is a documented parameter (``--out /tmp/tool-manifest.json`` is the
   example in MCP-SURFACE.md §1 and in the drift test's failure message). A
   command that also rewrote a *fixed* repository path as a side effect of
   writing somewhere else would surprise every one of those callers.
2. ``mcp_server/tests/test_export_tool_manifest.py`` calls the command four
   times with ``--out tmp_path``. If the command also wrote the doc, a test run
   would mutate the working tree — and, worse, a stale doc would be repaired by
   running the suite instead of failing it.
3. The command's contract was explicitly corrected to "updates only the
   manifest" (``docs/plans/2026-10-21-korrekturauftraege.md`` KA-ALL-03;
   ``docs/reviews/PLAN_QUERREVIEW_2026-10-21_TECHNISCH.md`` QR-T08/QR-T22 record
   the earlier claim as a defect). Re-widening it would undo a reviewed fix.

The command also cannot host the guard: it is a Django command, while the CI job
that runs this test installs nothing but pytest and PyYAML. This module is
stdlib-only and importable by file path, exactly like
``scripts/generate_doc_counts.py``.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Mapping, Sequence

# scripts/generate_mcp_surface_table.py -> parents[1] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[1]

MANIFEST_REL = Path("docs") / "agent-templates" / "tool-manifest.json"
SURFACE_REL = Path("docs") / "api" / "MCP-SURFACE.md"

#: The §2 heading whose table this module owns.
SECTION_HEADING = "## 2. Tool groups"

#: The exact table header and alignment row of §2.
TABLE_HEADER = "| Group | Tools | Names |"
TABLE_SEPARATOR = "|-------|------:|-------|"

#: One generated row. Group is a bare prefix (no dot), the names are backticked.
_ROW_RE = re.compile(
    r"^\| `(?P<group>[a-z][a-z0-9_]*)` \| (?P<count>\d+) \| (?P<names>.*) \|$"
)

#: A backticked tool name inside a row's ``Names`` column. One *or more* dotted
#: segments: ``requirement.acceptance_criteria.check`` is a single tool name, and
#: an exactly-one-dot pattern would silently drop it and report a false drift.
_NAME_RE = re.compile(
    r"`(?P<name>[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+)`"
)


def group_tools(manifest: Mapping[str, object]) -> Dict[str, List[str]]:
    """Return ``{prefix: [tool_name, ...]}``, both sides sorted.

    The grouping rule is the manifest's own: ``build_manifest`` derives
    ``prefix`` as ``name.split(".", 1)[0]``, so the prefix is by construction the
    part before the first dot. A name without a dot is a manifest defect (no
    tool can be called without a prefix) and raises rather than being folded
    into a bogus group.
    """
    groups: Dict[str, List[str]] = {}
    for tool in manifest["tools"]:  # type: ignore[index]
        name = tool["name"]
        if "." not in name:
            raise ValueError(
                f"tool {name!r} has no '<prefix>.<name>' shape; the manifest is "
                "malformed (see build_manifest in export_tool_manifest)."
            )
        groups.setdefault(name.split(".", 1)[0], []).append(name)
    for names in groups.values():
        names.sort()
    return groups


def render_table(manifest: Mapping[str, object]) -> str:
    """Return the complete §2 table block (header, separator, one row per group)."""
    groups = group_tools(manifest)
    lines = [TABLE_HEADER, TABLE_SEPARATOR]
    for group in sorted(groups):
        names = groups[group]
        rendered = ", ".join(f"`{name}`" for name in names)
        lines.append(f"| `{group}` | {len(names)} | {rendered} |")
    return "\n".join(lines)


def _table_span(lines: Sequence[str]) -> tuple[int, int]:
    """Return ``(start, end)`` of the group table inside the document's lines.

    Scoped to §2 on purpose: the section carries two more tables (the
    ``workflow_default`` tool list, and the prefix-sharing prose table), so a
    document-wide search for the header would be one lazy edit away from
    rewriting the wrong block.
    """
    try:
        section = list(lines).index(SECTION_HEADING)
    except ValueError as exc:
        raise ValueError(
            f"{SURFACE_REL} has no {SECTION_HEADING!r} heading — the generator "
            "cannot locate the table it owns."
        ) from exc

    next_heading = next(
        (
            index
            for index in range(section + 1, len(lines))
            if lines[index].startswith("## ")
        ),
        len(lines),
    )

    start = next(
        (
            index
            for index in range(section, next_heading)
            if lines[index] == TABLE_HEADER
        ),
        None,
    )
    if start is None:
        raise ValueError(
            f"{SURFACE_REL} §2 has no {TABLE_HEADER!r} header row — the "
            "generator cannot locate the table it owns."
        )

    end = start + 1
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    return start, end


def replace_table(text: str, manifest: Mapping[str, object]) -> str:
    """Return ``text`` with §2's group table replaced by the manifest's table."""
    lines = text.splitlines()
    start, end = _table_span(lines)
    new_lines = lines[:start] + render_table(manifest).splitlines() + lines[end:]
    rewritten = "\n".join(new_lines)
    if text.endswith("\n"):
        rewritten += "\n"
    return rewritten


def parse_table(text: str) -> Dict[str, List[str]]:
    """Return ``{group: [tool_name, ...]}`` as *written* in §2, order preserved.

    Reads what the document says, not what it should say — that is the whole
    point of the guard. Only rows whose first cell is a dotted-free backticked
    prefix and whose second cell is an integer are group rows, which is what
    keeps the neighbouring ``| Tool | Kind | Mirrors |`` table out of the parse.
    """
    lines = text.splitlines()
    start, end = _table_span(lines)
    groups: Dict[str, List[str]] = {}
    for line in lines[start + 1 : end]:
        match = _ROW_RE.match(line)
        if match is None:
            continue
        groups[match.group("group")] = [
            name.group("name") for name in _NAME_RE.finditer(match.group("names"))
        ]
    return groups


def find_table_drift(
    manifest: Mapping[str, object], text: str
) -> List[str]:
    """Return one problem per §2↔manifest deviation; empty means consistent.

    Three classes, as #2318's acceptance criteria ask: the group *set*, the
    per-group tool *count*, and the per-group tool *names*.
    """
    documented = parse_table(text)
    expected = group_tools(manifest)

    problems: List[str] = []
    only_doc = sorted(set(documented) - set(expected))
    only_manifest = sorted(set(expected) - set(documented))
    if only_doc:
        problems.append(
            f"§2 documents group(s) the manifest does not have: {only_doc}"
        )
    if only_manifest:
        problems.append(
            f"§2 is missing group(s) the manifest has: {only_manifest}"
        )

    for group in sorted(set(documented) & set(expected)):
        written = documented[group]
        wanted = expected[group]
        if len(written) != len(wanted):
            problems.append(
                f"§2 lists {len(written)} tool(s) for group {group!r}, the "
                f"manifest has {len(wanted)}: documented {written}, "
                f"manifest {wanted}"
            )
        if written != wanted:
            missing = [name for name in wanted if name not in written]
            extra = [name for name in written if name not in wanted]
            problems.append(
                f"§2 tool names for group {group!r} do not match the manifest "
                f"(missing {missing}, unexpected {extra})"
                + (
                    ""
                    if missing or extra
                    else " — same set, different order"
                )
            )
    return problems


def load_manifest(path: Path = REPO_ROOT / MANIFEST_REL) -> Dict[str, object]:
    """Read the manifest from ``path`` (JSON object with a ``tools`` list)."""
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: Sequence[str] | None = None) -> int:
    """``--write`` regenerates the doc; the default (and ``--check``) only verifies.

    Writing is the destructive direction, so it needs the explicit flag — a bare
    invocation must never repair a drifted table, or a CI step that forgot its
    flag would silently hide the drift it was added to catch.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--write",
        action="store_true",
        help=f"rewrite §2 of {SURFACE_REL.as_posix()} from the manifest",
    )
    mode.add_argument(
        "--check",
        action="store_true",
        help="verify §2 against the manifest and write nothing (the default)",
    )
    parser.add_argument("--manifest", default=str(REPO_ROOT / MANIFEST_REL))
    parser.add_argument("--surface", default=str(REPO_ROOT / SURFACE_REL))
    args = parser.parse_args(argv)

    manifest = load_manifest(Path(args.manifest))
    surface_path = Path(args.surface)
    text = surface_path.read_text(encoding="utf-8")

    problems = find_table_drift(manifest, text)
    if not args.write:
        if problems:
            detail = "; ".join(problems)
            print(
                f"DOCS-DRIFT: {SURFACE_REL.as_posix()} §2 deviates from the manifest "
                f"({len(problems)}): {detail}; regenerate: "
                "python3 scripts/generate_mcp_surface_table.py --write",
                file=sys.stderr,
            )
            return 1
        print(f"{SURFACE_REL.as_posix()} §2 matches the manifest.")
        return 0

    rewritten = replace_table(text, manifest)
    if rewritten == text:
        print(f"{SURFACE_REL.as_posix()} §2 is already current.")
        return 0

    surface_path.write_text(rewritten, encoding="utf-8")
    print(f"Rewrote {SURFACE_REL.as_posix()} §2 from the manifest.")
    if problems:
        print(f"Fixed {len(problems)} deviation(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

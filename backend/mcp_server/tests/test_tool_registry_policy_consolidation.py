"""S4.2 / R2C-009 — the consolidated tool-policy sets must never drift.

`tool_registry.py` now declares each tool group once (`_GroupSpec`) and DERIVES
the eight historical policy collections from those specs at import time. They
are kept as module-level aliases because ~17 tests and the manifest drift gate
import them. The security case for this refactor rests on the derived values
being ALGEBRAICALLY IDENTICAL to the pre-consolidation literals: a future edit
to `GROUP_SPECS` that places a write tool in `_READ_ONLY_TOOL_NAMES` would make
`_is_write_tool()` return False and silently bypass the write-RBAC gate.

These frozen baselines were captured from the pre-consolidation literals (HEAD
`517fa897`) and independently verified byte-equal to the derived sets. They are
only extended when a genuinely new tool lands in `GROUP_SPECS` afterwards —
e.g. #2016 added the state-mutating `change_request.submit_for_review` write
tool, which is correctly gated as WRITE and therefore belongs in both the
derived catalogue and this baseline (146 -> 147), and P1.8/M-11 added the
tenant-wide `workflow_default` group (2 reads, 7 writes, a governance
namespace: 147 -> 154 writes, 98 -> 100 read names, +1 governance namespace;
P2.8 added the two work_item soft-delete writes: 154 -> 156; ADR-032 declared
the three `suggestion.*` writes explicitly, which the fail-closed default had
already gated: 156 -> 159; REQ-216 S2 added the three read-only
`change_request.impact_*` tools: 100 -> 103 read names; S4.9 added the
`change_request.analyze_impact` write: 159 -> 160 writes; #2264 added the three
read-only `prompt_template` validation stages: 103 -> 106 read names; #2233
added the five generic `artifact.*` lifecycle tools - one write
(`artifact.transition`: 160 -> 161 writes) and four reads: 106 -> 110 read
names; the #2233 follow-ups added the workspace create/clone twins
(`workspace.create`, `workspace.clone`: 161 -> 163 writes), the Adopt tool
`audit.remediate` (163 -> 164 writes) and `change_request.adopt_finding`
(164 -> 165 writes); #2214 added the `glossary.reference_insert` write
(165 -> 166 writes), its two reference reads (110 -> 112 read names) and the
three `saved_view.*` writes (166 -> 169 writes). #2214 also declared
`audit.se_audit` read-only, which the fail-closed default had been gating as a
write: that moves a name into `_READ_ONLY_TOOL_NAMES` (112 -> 113) but leaves
the *write catalogue* untouched, because the tool was never declared there.
"""
from __future__ import annotations

import json
from pathlib import Path

import mcp_server.tool_registry as registry

BASELINE = json.loads(
    (Path(__file__).with_name("fixtures") / "tool_policy_baselines.json").read_text(
        encoding="utf-8"
    )
)

# The fail-closed use is `_READ_ONLY_TOOL_NAMES` (+ suffixes); `_WRITE_TOOL_PREFIXES`
# is a documented catalogue / test oracle. All eight are pinned regardless.
POLICY_SETS = (
    "_READ_ONLY_TOOL_NAMES",
    "_READ_ONLY_TOOL_SUFFIXES",
    "_WRITE_TOOL_PREFIXES",
    "_GOVERNANCE_TOOL_NAMESPACES",
    "_GOVERNANCE_TOOL_NAMES",
    "_INSTANCE_LEVEL_TOOLS",
    "_ALWAYS_VISIBLE_TOOLS",
    "_TENANT_ADMIN_ELEVATED_USER_TOOLS",
)


def test_derived_policy_sets_match_frozen_baseline() -> None:
    for name in POLICY_SETS:
        derived = getattr(registry, name)
        expected = BASELINE[name]
        assert sorted(derived) == sorted(expected), (
            f"{name} drifted from the pre-consolidation baseline "
            f"(derived={len(derived)}, baseline={len(expected)})"
        )


def test_fail_closed_write_default_preserved() -> None:
    """Unknown tool names must still be treated as WRITE (RBAC-gated)."""
    from mcp_server.tool_registry import ToolRegistry

    reg = ToolRegistry()
    unknown = "totally.unknown.tool"
    assert unknown not in registry._READ_ONLY_TOOL_NAMES
    assert not any(unknown.endswith(s) for s in registry._READ_ONLY_TOOL_SUFFIXES)
    # Fail-closed: an unrecognised name is NOT granted a read bypass.
    assert reg._is_write_tool(unknown) is True


def test_write_tool_names_are_pinned() -> None:
    """The WRITE catalogue (an import-time tuple) is pinned too.

    The 326-tool count itself is already gated by ``test_tool_manifest_drift``;
    this test only guards the policy set that consolidation rewrote.
    """
    assert isinstance(registry._WRITE_TOOL_PREFIXES, tuple)
    # 146 consolidation-era writes + #2016's change_request.submit_for_review
    # + P1.8/M-11's seven workflow_default writes + P2.8's work_item.outdate/
    # work_item.reactivate + ADR-032's three suggestion.* writes + #2233's
    # generic artifact.transition write (160 -> 161). #2264 added only reads.
    # The #2233 follow-ups added workspace.create and workspace.clone
    # (161 -> 163 writes), audit.remediate (163 -> 164 writes) and
    # change_request.adopt_finding (164 -> 165 writes). #2214 added the
    # glossary.reference_insert write (165 -> 166), its two reference reads
    # (110 -> 112 read names) and the three saved_view writes (166 -> 169).
    # The `audit.se_audit` reclassification added no write: it was gated as a
    # write by the fail-closed default, never declared in this catalogue.
    # #2233 wave 2 added 21 writes (test run update, comment/milestone delete,
    # memory entry update, adr supersede, prompt reset/slot delete, release x2,
    # trace-link bulk/delete, canvas strokes, artifact CRUD x3, icd x5,
    # document.confirm_projection): 169 -> 190.
    # #2214 wave 3 added 8 writes (the six workspace configuration tools plus
    # the two accept halves of the AI previews): 190 -> 198.
    # #2334 added 8 REST-DELETE aliases (architecture/diagram/document/icd/
    # requirement/test/work_item delete plus the tenant-wide link_type delete;
    # needs.delete already existed in the catalogue as a policy entry):
    # 198 -> 206.
    # #2329 added the five TestPlan CRUD writes (create/delete/outdate/
    # reactivate/update): 206 -> 211. AUD-043 retired the duplicate delete
    # spellings of the five generic groups (adr/risk/issue/glossary/
    # change_request; goal writes are fail-closed, not catalogued) and the
    # generic group no longer publishes TestPlan's delete spelling either:
    # 211 -> 205.
    # #2592 added the `interview.transition` write (the generic
    # single-transition tool, same engine path as `artifact.transition`):
    # 205 -> 206.
    assert len(registry._WRITE_TOOL_PREFIXES) == 206


def test_read_only_tool_names_are_pinned() -> None:
    """The read-exempt allowlist is the fail-closed gate's other half.

    A name that silently *leaves* this set is re-gated as a write, which is how
    ``audit.se_audit`` ended up unreachable for read-tier API keys until #2214.
    Pinned by count so a reclassification is a deliberate edit of this number.
    """
    assert isinstance(registry._READ_ONLY_TOOL_NAMES, frozenset)
    # 112 after the #2214 glossary/saved_view batch; +1 for the audit.se_audit
    # correction (it was classified write by the fail-closed default); +3 for
    # AUD-034, which reclassified context.related, traceability.coverage and
    # traceability.vcrm from the fail-closed WRITE default to reads; +1 for
    # #2592's `interview.transitions` (the generic transitions read, classified
    # like `artifact.transitions` rather than by the fail-closed WRITE default);
    # reaction rules added the two read-only `reaction_rule.*` tools (117 -> 119).
    assert len(registry._READ_ONLY_TOOL_NAMES) == 119
    assert "audit.se_audit" in registry._READ_ONLY_TOOL_NAMES
    assert "audit.se_audit" not in registry._WRITE_TOOL_PREFIXES

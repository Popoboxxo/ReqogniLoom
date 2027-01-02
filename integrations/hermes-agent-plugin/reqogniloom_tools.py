"""Tool catalogue for the full ReqogniLoom MCP surface.

The plugin is a thin client over ReqogniLoom's native MCP server: every
operation is a ``tools/call`` against the full server surface (``tools/list``),
never a hardcoded subset. The surface measured on 2026-10-18, server
``1.8.0-beta.21``, was 248 tools in 39 groups; the current catalogue is
whatever the committed manifest says
(``docs/agent-templates/tool-manifest.json``: 317 tools, 50 groups at
``1.9.0-beta.9``). Two things this module adds on top of the raw list:

1. **A runtime catalogue.** :func:`fetch_catalogue` reads ``tools/list`` from
   the configured server and classifies every entry, cached per server with a
   TTL. Nothing is hardcoded: a server-side tool added tomorrow shows up in the
   dashboard without touching this plugin.

2. **A risk classification, because MCP does not ship one.** ``tools/list``
   returns ``name``/``description``/``inputSchema`` — there is no ``is_write``
   flag on the wire (the repo's generated ``docs/agent-templates/tool-manifest.json``
   has one, but that is a build artifact, not the protocol). The dashboard needs
   to know, per tool, whether it needs a confirmation dialog (state change),
   a plain spinner (an LLM/expensive computation that mutates nothing), or
   nothing at all (a read). :func:`classify` derives that from the tool name —
   deterministically and testably, not by guesswork at runtime:

   * ``mutate``  — changes server state (create/update/delete/link/approve/…);
   * ``compute`` — runs an LLM or a heavy analysis without changing state
     (``requirement.validate``, ``traceability.coverage``, …);
   * ``read``    — everything else.

   ``tests/test_tools_catalog.py`` pins this against the repo manifest (every
   tool) with two invariants: no tool the server marks as a write is classified
   ``read``, and no tool the server marks as a read is classified ``mutate`` or
   ``compute``. Classification drift therefore fails in CI instead of surfacing
   as a missing confirmation dialog.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: Seconds a fetched catalogue stays fresh in process memory. Short enough that
#: a server upgrade shows up on its own, long enough that opening a few dashboard
#: views does not re-fetch the whole tool schema set every time.
CATALOGUE_TTL_SECONDS = 300

#: Verb segments (single words and whole compound verbs) that mark a tool as
#: state-changing. Calibrated against the repo's ``tool-manifest.json``: with the
#: ``*_EXACT`` sets below, every manifest tool classifies identically to the server's own
#: write/read split (invariant-tested, see ``tests/test_tools_catalog.py``).
MUTATE_VERBS = frozenset(
    {
        "create", "update", "delete", "set", "reset", "link", "unlink", "transition",
        "approve", "reject", "accept", "formalize", "write", "promote", "import", "apply",
        "rollback", "revoke", "add", "remove", "start", "stop", "complete", "deactivate",
        "activate", "suspend", "close", "abandon", "outdate", "reactivate", "mark", "waive",
        "replay", "deprecate", "reorder", "forget", "commit", "restore", "generate", "derive",
        "decompose", "seed", "publish", "finalize", "assign", "grant", "rename", "merge",
        "split", "archive", "reply", "clear", "answer", "chat", "consolidate",
        # ADR-032: capture persists open suggestions (write-gated server-side).
        "capture",
        # Phase G / #1374 S3: adopting a repository document mutates ownership.
        "adopt",
        # `workflow_default.initialize` materialises the preset's workflow
        # definition (states + transitions) as persisted rows, so the verb is
        # state-changing; without it the call would run past a closed write gate.
        "initialize",
        # #1793 S6: refreshing a stored summary writes a new state.
        "refresh",
        # `artifact.move` / `group.move_member` reparent, reorder and re-key
        # persisted rows; the verb names the mutation, so it belongs here
        # rather than in MUTATE_EXACT (every current *.move.* tool is a write).
        "move",
        # destructive verbs that were missing: an unrecognised verb falls back to
        # "read", which would have run a wipe without a dialog or a gate.
        "purge", "wipe", "destroy", "erase",
        # compound verbs — the verb segment as a whole, not a single word
        "report_results", "run_create", "run_complete", "run_report_results", "mark_reviewed",
        "derive_requirements", "derive_from_requirement", "create_version", "create_manual",
        "decompose_commit", "request_changes", "remember_interaction", "backup_create",
        "submit_for_review",
        # #2233: the ADR-028 release cascade transitions a whole subtree into
        # the release state.
        "release",
    }
)

#: State-changing tools whose verb does not say so — because the tool *persists*
#: something (an open suggestion, a decomposition draft, a memory fact) without
#: a verb this table knows. Getting one of these wrong means running a mutation
#: with no confirmation dialog and past a closed write gate, so the default for
#: a persisting tool is `mutate`.
MUTATE_EXACT = frozenset(
    {
        "requirement.acceptance_criteria.check",  # sets fulfilled/text (#1288)
        "requirement.decompose",  # AI decomposition, persists derived requirements
        "requirement.suggest_level",  # persists an open suggestion
        "comment.resolve",
        # Plan F F3-T6: persists a Checkpoint work item without a write verb.
        "work_item.checkpoint",
        # Plan B B6-T2: both persist without a recognised mutation verb.
        "milestone.bind_baseline",  # binds a baseline reference
        "milestone.record_audit",  # freezes the audit counts on the milestone
        "memory.forget",  # deletes a memory entry
        "memory.evidence_ask",  # server classifies it as write (LLM-spending)
        "memory.retry_derivation",  # triggers backend consolidation retry
        "memory.reconcile_artifact_index",  # enqueues artifact index reconcile
        "traceability.suggest_links",  # persists the top candidate + an inbox receipt
        "ai_derivation.decompose_requirement_next_level",  # mode='write' persists drafts
        "ai_derivation.suggest_architecture_for_requirement",  # mode='write' persists
        "ai_derivation.derive_adr_from_decision",
        "ai_derivation.derive_glossary_from_workspace",
        "ai_derivation.derive_requirements_from_need",
        "ai_derivation.derive_risks_from_architecture",
        "quality.assess",  # LLM assessment run, persists the assessment history
        # REQ-216: the manual impact run walks the workspace graph and persists
        # an analysis result (and spends the tenant's LLM budget); `analyze_impact`
        # is not a known mutation verb, so it must be named here or the call
        # would run past the write gate without a confirmation dialog.
        "change_request.analyze_impact",
        # #2233 follow-up: applying a finding's automatic fix rewrites content.
        # `remediate` is not a mutation verb, so the manifest's `is_write: true`
        # would otherwise be classified read and the dialog would never open.
        "audit.remediate",
        # #2214 glossary references: `reference_insert` splits into
        # {reference_insert, reference, insert} and none of those is a mutation
        # verb, yet the call creates the usage TraceLink. Named here so the
        # write keeps its confirmation dialog and its write gate.
        "glossary.reference_insert",
        # `workspace.clone` copies a whole workspace into a sandbox (SN-33).
        # `clone` is not a mutation verb, so without this entry the manifest's
        # `is_write: true` would be classified read and nothing would confirm.
        "workspace.clone",
        # #2233: verbs below say nothing this table recognises, but each call
        # persists (a projection hash, a workflow transition, a canvas version).
        "document.confirm_projection",  # records the written SHA-256
        "adr.supersede",  # transitions to Superseded + creates the successor link
        "diagram.canvas_strokes",  # appends a canvas version
        # #2214 wave 3: the two context-graph workspace tools persist
        # configuration/state without a verb this table knows — `settings` and
        # `rebuild` are both nouns-ish segments and neither appears in
        # MUTATE_VERBS. Without these entries the manifest's `is_write: true`
        # would be classified read, so the call would run past a closed write
        # gate and without a confirmation dialog.
        "workspace.context_graph_settings",  # upserts the per-workspace settings row
        "workspace.rebuild_context_graph",  # enqueues a rebuild (persists state)
    }
)

#: Read-only tools whose verb *does* look like a mutation — the mirror image of
#: :data:`MUTATE_EXACT`. A preview is the usual shape: ``rollback_preview``
#: splits into ``{rollback_preview, rollback, preview}`` and ``rollback`` is a
#: mutation verb, yet the call computes a plan through the GET route and writes
#: nothing (the manifest marks it ``is_write: false``). Only name-verified
#: entries belong here: the verb heuristic must not be loosened for a whole
#: verb or compound just because one preview is harmless, so every entry is a
#: deliberate, reviewable decision.
READ_EXACT = frozenset(
    {
        # computes what an additive rollback to a baseline would change; the
        # write path is rollback_request + rollback_apply, both MUTATE.
        "baseline.rollback_preview",
        # table view slice 3: `apply` here means "run the stored filter document
        # and return a page". The manifest marks it `is_write: false`, and the
        # server keeps it in `_READ_ONLY_TOOL_NAMES`; the verb is inherited from
        # the saved-view vocabulary, not from a write.
        "saved_view.apply",
        # The SE-Auditor now runs read-only and returns its findings directly
        # (backend `audit.se_audit`, no persistence). It used to be COMPUTE, but
        # the manifest marks it `is_write: false` and the server declares it in
        # `_READ_ONLY_TOOL_NAMES`, so it must classify exactly like every other
        # read (the invariant forbids a read demanding a confirmation spinner).
        "audit.se_audit",
    }
)

#: Non-mutating tools that are nevertheless expensive or admin-only, so the UI
#: shows a spinner and a note instead of nothing. **Every entry must persist
#: nothing** — that is the whole point of the class. A tool that writes belongs
#: in :data:`MUTATE_EXACT`, and ``tests/test_tools_catalog.py`` pins both the
#: membership of this set against the manifest's write flag and its persist-free
#: character, so a persisting tool cannot hide in here unnoticed.
COMPUTE_EXACT = frozenset(
    {
        "memory.ask",  # generative answer, mutates nothing
        "memory.overview",  # admin read
        "memory.settings",  # admin read
        "memory.projection",  # admin read (PCA of embeddings)
        "memory.export",  # produces a bundle
        "requirement.validate",  # LLM validation, MCP-only (#1362d)
        "requirement.check_consistency_status",  # poll a dispatched task
        "traceability.coverage",  # computes the coverage table
        "traceability.vcrm",  # computes the VCRM export
        "context.related",  # machine-derived edges, never TraceLinks
        "attribute_definition.count_usages",  # admin counter
        "interview.grounding_context",  # structural duplicate check
        "attribute_migration.dry_run",  # preview of a migration
        "attribute_definition.export",
        "attribute_definition.export_workspace",
    }
)

#: Seconds a confirm token stays valid. Issued by ``/write/preview``, consumed by
#: the following ``/write`` — see :func:`issue_confirm_token`.
CONFIRM_TOKEN_TTL_SECONDS = 300

#: Why each compute-class entry is *not* a mutation. The dict must cover
#: COMPUTE_EXACT exactly (asserted in the tests): this is the place a persisting
#: tool would hide, so every entry states its justification and a reviewer can
#: check the claim against the tool's own description.
COMPUTE_JUSTIFICATIONS: Dict[str, str] = {
    "memory.ask": "generative answer, mutates nothing",
    "memory.overview": "admin read of per-workspace counts",
    "memory.settings": "admin read of the effective configuration",
    "memory.projection": "admin read: PCA of the embeddings",
    "memory.export": "produces a bundle, stores nothing",
    "requirement.validate": "LLM validation, MCP-only (#1362d), no persistence",
    "requirement.check_consistency_status": "polls a task dispatched elsewhere",
    "traceability.coverage": "computes the coverage table",
    "traceability.vcrm": "computes the VCRM export",
    "context.related": "machine-derived edges, never TraceLinks",
    "attribute_definition.count_usages": "admin counter, call-before-delete",
    "interview.grounding_context": "structural duplicate check of a session title",
    "attribute_migration.dry_run": "preview of a migration, commits nothing",
    "attribute_definition.export": "produces an export bundle",
    "attribute_definition.export_workspace": "produces an export bundle",
}

#: Tools that decide a *human* question — a proposal, a review, an approval.
#: The server refuses these for an agent principal (``PERMISSION_DENIED``: an
#: agent may not accept its own proposal), so the plugin needs the per-server
#: ``user_api_key`` for them and says so instead of failing opaquely.
HUMAN_TOOLS = frozenset(
    {
        "review.approve",
        "review.reject",
        "review.request_changes",
        "suggestion.accept",
        "suggestion.reject",
        "main_goal.approve",
        "goal.transition",
    }
)

#: Tools that destroy or irreversibly reshape data. They additionally require
#: the typed confirmation (the user types the tool name) in the dashboard.
DESTRUCTIVE_TOOLS = frozenset(
    {
        "workspace.delete",
        "workspace.close",
        "admin.restore",
        "attribute_migration.apply",
        "attribute_migration.rollback",
        "attribute_definition.reset",
        "link_type.reset",
        "events.dlq_replay",
        "permissions.revoke",
        "user.deactivate",
        "user.suspend_role",
        "user.revoke_tenant_admin",
    }
)

#: Any tool whose name ends in this is destructive, named in the set or not.
DESTRUCTIVE_SUFFIX = ".delete"

#: Risk classes used by the write gate.
RISK_NONE = "none"
RISK_NORMAL = "normal"
RISK_DESTRUCTIVE = "destructive"

CLASS_READ = "read"
CLASS_COMPUTE = "compute"
CLASS_MUTATE = "mutate"

#: Group prefix assumed for a tool name without a dot (defensive only).
_UNGROUPED = "other"


# --------------------------------------------------------------------------
# classification
# --------------------------------------------------------------------------


def verb_of(tool_name: str) -> str:
    """The action segment of ``group.action`` (``a.b.c`` keeps its dots)."""
    parts = tool_name.split(".", 1)
    return parts[1] if len(parts) > 1 else tool_name


def group_of(tool_name: str) -> str:
    """The group prefix of ``group.action``."""
    parts = tool_name.split(".", 1)
    return parts[0] if len(parts) > 1 else _UNGROUPED


def classify(tool_name: str) -> str:
    """``read`` | ``compute`` | ``mutate`` — see the module docstring."""
    if tool_name in COMPUTE_EXACT:
        return CLASS_COMPUTE
    if tool_name in MUTATE_EXACT:
        return CLASS_MUTATE
    if tool_name in READ_EXACT:
        return CLASS_READ
    verb = verb_of(tool_name).replace(".", "_")
    candidates = {verb} | set(verb.split("_"))
    return CLASS_MUTATE if candidates & MUTATE_VERBS else CLASS_READ


def classify_tool(tool: Dict[str, Any]) -> str:
    """Prefer the server's own hint when the tool carries one.

    The MCP wire format has no ``is_write`` flag, but a server *may* publish the
    standard MCP ``annotations`` (``readOnlyHint`` / ``destructiveHint``). When it
    does, that is authoritative and beats the name heuristic — otherwise this
    plugin would keep overriding a fact it can be told, which is how a heuristic
    goes stale silently.

    One exception, in one direction only: a name listed in :data:`MUTATE_EXACT` or
    :data:`COMPUTE_EXACT` was verified by hand against the server's own tool
    description, so a ``readOnlyHint`` may not downgrade a *persisting* tool out
    of its confirmation dialog. Annotations may add a mutation signal, never
    remove an explicit one.
    """
    name = str(tool.get("name") or "")
    if name in MUTATE_EXACT:
        return CLASS_MUTATE
    if name in COMPUTE_EXACT:
        return CLASS_COMPUTE
    annotations = tool.get("annotations")
    if isinstance(annotations, dict):
        if annotations.get("destructiveHint") is True:
            return CLASS_MUTATE
        if annotations.get("readOnlyHint") is True:
            return CLASS_READ
    return classify(name)


def is_mutating(tool_name: str) -> bool:
    return classify(tool_name) == CLASS_MUTATE


def is_compute(tool_name: str) -> bool:
    return classify(tool_name) == CLASS_COMPUTE


def requires_human(tool_name: str) -> bool:
    """True when the tool decides a human question and needs the user key."""
    return tool_name in HUMAN_TOOLS


#: Tool-name segments that mean the call destroys something. Matched per dot
#: segment *and* on the first underscore part of a segment, so both spellings the
#: catalogue uses are covered: ``workspace.delete`` and
#: ``memory.delete_workspace`` / ``attribute_definition.delete_workspace`` — the
#: latter two are a GDPR wipe of every memory tier a workspace owns, and a
#: ``.delete``-suffix test missed them, leaving them with a plain yes/no
#: confirmation. Verified against the full tool manifest: 12 names match, all of
#: them hard deletes or resets.
DESTRUCTIVE_SEGMENTS = frozenset({"delete", "purge", "destroy", "wipe", "reset", "drop"})


def _name_looks_destructive(tool_name: str) -> bool:
    for segment in tool_name.split("."):
        if segment in DESTRUCTIVE_SEGMENTS:
            return True
        if segment.split("_")[0] in DESTRUCTIVE_SEGMENTS:
            return True
    return False


def is_destructive(tool_name: str) -> bool:
    if tool_name in DESTRUCTIVE_TOOLS:
        return True
    if tool_name.endswith(DESTRUCTIVE_SUFFIX):
        return True
    return _name_looks_destructive(tool_name)


def risk_class(tool_name: str) -> str:
    """``none`` (read/compute) | ``normal`` | ``destructive`` (typed confirm)."""
    if classify(tool_name) != CLASS_MUTATE:
        return RISK_NONE
    return RISK_DESTRUCTIVE if is_destructive(tool_name) else RISK_NORMAL


# --------------------------------------------------------------------------
# arguments: validation, canonical form, confirmation token
# --------------------------------------------------------------------------


def canonical_arguments(arguments: Optional[Dict[str, Any]]) -> str:
    """Stable JSON for hashing and comparison (sorted keys, no whitespace)."""
    return json.dumps(arguments or {}, sort_keys=True, separators=(",", ":"), default=str)


def confirm_token(server_id: str, tool_name: str, arguments: Optional[Dict[str, Any]]) -> str:
    """Token binding preview and execution to *exactly* server+tool+arguments.

    Deliberately not a security boundary — the dashboard plugin has no
    credential of its own and shares the host's session cookie, so this cannot
    authenticate a browser. It is an anti-fat-finger guard that lives in the
    backend (not in the browser) so the UI cannot skip the preview step by
    accident: an argument set that changed between preview and execution
    invalidates the token.

    On its own the digest is deterministic and therefore replayable by anyone
    who can call ``/write`` twice; :func:`issue_confirm_token` /
    :func:`consume_confirm_token` add the missing half — a token has to have been
    issued by a preview and can be used exactly once.
    """
    material = f"{server_id}|{tool_name}|{canonical_arguments(arguments)}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


#: Issued-but-unconsumed tokens: token -> monotonic issue time. Process-local on
#: purpose: the preview and the execution of one human interaction hit the same
#: process, and a restart should invalidate unspent tokens rather than keep them.
_ISSUED_TOKENS: Dict[str, float] = {}


def reset_issued_tokens() -> None:
    """Drop every issued token (tests, and a deliberate fresh start)."""
    _ISSUED_TOKENS.clear()


def issue_confirm_token(
    server_id: str, tool_name: str, arguments: Optional[Dict[str, Any]]
) -> str:
    """Record a freshly previewed call and return its token."""
    token = confirm_token(server_id, tool_name, arguments)
    now = time.monotonic()
    expired = [
        stored
        for stored, issued_at in _ISSUED_TOKENS.items()
        if now - issued_at > CONFIRM_TOKEN_TTL_SECONDS
    ]
    for stored in expired:
        _ISSUED_TOKENS.pop(stored, None)
    _ISSUED_TOKENS[token] = now
    return token


def consume_confirm_token(
    server_id: str, tool_name: str, arguments: Optional[Dict[str, Any]], token: str
) -> Tuple[bool, str]:
    """Validate one token for execution: ``(ok, reason)``.

    Three refusals, each with its own message: the arguments no longer match the
    token, the token was never issued (the preview was skipped) or was already
    used (a replay or a double submit), or it has expired.
    """
    expected = confirm_token(server_id, tool_name, arguments)
    if not token or token != expected:
        return False, (
            "confirmation mismatch: the arguments changed since the preview "
            "(or the preview was skipped) — preview again"
        )
    issued_at = _ISSUED_TOKENS.pop(token, None)
    if issued_at is None:
        return False, "no preview issued this confirmation (or it was already used) — preview again"
    if time.monotonic() - issued_at > CONFIRM_TOKEN_TTL_SECONDS:
        return False, f"this confirmation expired after {CONFIRM_TOKEN_TTL_SECONDS}s — preview again"
    return True, ""


def declared_properties(input_schema: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The ``properties`` map of a tool's input schema (``{}`` when absent)."""
    if not isinstance(input_schema, dict):
        return {}
    properties = input_schema.get("properties")
    return properties if isinstance(properties, dict) else {}


def declared_parameter_names(input_schema: Optional[Dict[str, Any]]) -> List[str]:
    return sorted(declared_properties(input_schema).keys())


def required_parameters(input_schema: Optional[Dict[str, Any]]) -> List[str]:
    if not isinstance(input_schema, dict):
        return []
    required = input_schema.get("required")
    return [str(name) for name in required] if isinstance(required, list) else []


def validate_arguments(
    input_schema: Optional[Dict[str, Any]], arguments: Optional[Dict[str, Any]]
) -> List[str]:
    """Problems with one argument set, as readable strings (empty = fine).

    Checks what the schema declares: missing required parameters, empty values
    for required parameters, an unknown parameter name (a likely typo — the
    server rejects unknown names for most tools), and a scalar type mismatch.

    Deliberately *not* checked: parameters the server accepts without declaring
    them (a known backend finding, #1376). The UI must not offer them, and this
    validator must not encourage passing them.
    """
    problems: List[str] = []
    props = declared_properties(input_schema)
    args = arguments or {}
    for name in required_parameters(input_schema):
        if name not in args:
            problems.append(f"missing required parameter '{name}'")
        elif args[name] in ("", None):
            problems.append(f"required parameter '{name}' is empty")
    for name, value in args.items():
        if name not in props:
            problems.append(f"unknown parameter '{name}'")
            continue
        expected = props[name].get("type") if isinstance(props[name], dict) else None
        if expected == "string" and not isinstance(value, str):
            problems.append(f"parameter '{name}' expects a string")
        elif expected == "boolean" and not isinstance(value, bool):
            problems.append(f"parameter '{name}' expects true/false")
        elif expected == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
            # bool is an int subclass in Python; a JSON true is not an integer.
            problems.append(f"parameter '{name}' expects an integer")
        elif expected == "number" and (isinstance(value, bool) or not isinstance(value, (int, float))):
            problems.append(f"parameter '{name}' expects a number")
        elif expected == "array" and not isinstance(value, list):
            problems.append(f"parameter '{name}' expects a list")
        elif expected == "object" and not isinstance(value, dict):
            problems.append(f"parameter '{name}' expects an object")
    return problems


def summarise_arguments(
    arguments: Optional[Dict[str, Any]], *, limit: int = 3, max_length: int = 120
) -> str:
    """Compact ``k=v`` rendering of the arguments, for the confirm dialog.

    Empty values are skipped (they carry no meaning in a summary) and the result
    is bounded: a confirmation dialog must stay readable.
    """
    parts: List[str] = []
    args = arguments or {}
    for key in sorted(args.keys()):
        value = args[key]
        if value in ("", None, [], {}):
            continue
        if isinstance(value, (dict, list)):
            rendered = json.dumps(value, ensure_ascii=False, default=str)
        else:
            rendered = str(value)
        if len(rendered) > 40:
            rendered = rendered[:37] + "…"
        parts.append(f"{key}={rendered}")
        if len(parts) >= limit:
            break
    summary = " ".join(parts)
    return summary if len(summary) <= max_length else summary[: max_length - 1] + "…"


# --------------------------------------------------------------------------
# catalogue (tools/list, cached)
# --------------------------------------------------------------------------

#: server key -> (fetched_at_epoch, payload). In-process only: the dashboard's
#: handlers and the slash command share the host process; a fresh process simply
#: fetches once.
_CATALOGUE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def invalidate(server_key: Optional[str] = None) -> None:
    """Drop the cached catalogue (one server, or all of them)."""
    if server_key is None:
        _CATALOGUE_CACHE.clear()
    else:
        _CATALOGUE_CACHE.pop(server_key, None)


def describe_tool(tool: Dict[str, Any]) -> Dict[str, Any]:
    """One catalogue entry as the dashboard consumes it."""
    name = str(tool.get("name") or "")
    schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {}
    tool_class = classify_tool(tool)
    risk = (
        RISK_DESTRUCTIVE
        if tool_class == CLASS_MUTATE and is_destructive(name)
        else RISK_NORMAL
        if tool_class == CLASS_MUTATE
        else RISK_NONE
    )
    return {
        "name": name,
        "group": group_of(name),
        "description": str(tool.get("description") or ""),
        "class": tool_class,
        "risk": risk,
        "requires_human": requires_human(name),
        "destructive": is_destructive(name),
        "required": required_parameters(schema),
        "parameters": declared_parameter_names(schema),
        "input_schema": schema,
    }


def build_catalogue(raw_tools: Sequence[Dict[str, Any]], *, server_key: str) -> Dict[str, Any]:
    """Assemble the catalogue payload from a raw ``tools/list`` result."""
    described = [describe_tool(tool) for tool in raw_tools if isinstance(tool, dict)]
    described.sort(key=lambda entry: entry["name"])
    groups: Dict[str, int] = {}
    for entry in described:
        groups[entry["group"]] = groups.get(entry["group"], 0) + 1
    counts = {CLASS_READ: 0, CLASS_COMPUTE: 0, CLASS_MUTATE: 0}
    for entry in described:
        counts[entry["class"]] = counts.get(entry["class"], 0) + 1
    return {
        "server": server_key,
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "tool_count": len(described),
        "group_count": len(groups),
        "counts": counts,
        "groups": [{"name": name, "tool_count": count} for name, count in sorted(groups.items())],
        "tools": described,
    }


def fetch_catalogue(
    client: Any, *, server_key: Optional[str] = None, refresh: bool = False
) -> Dict[str, Any]:
    """The catalogue of one server, from cache or from ``tools/list``.

    ``client`` is any object with ``tools_list()`` / ``base_url`` — the
    ReqogniLoom client, or a double in tests. Errors propagate as
    ``ReqogniLoomError``; the callers (dashboard API, slash command) render them.
    """
    key = server_key or getattr(client, "server_id", None) or getattr(client, "base_url", "?")
    now = time.monotonic()
    cached = _CATALOGUE_CACHE.get(key)
    if cached is not None and not refresh and (now - cached[0]) < CATALOGUE_TTL_SECONDS:
        payload = dict(cached[1])
        payload["cached"] = True
        return payload
    raw = client.tools_list()
    payload = build_catalogue(raw, server_key=str(key))
    payload["cached"] = False
    _CATALOGUE_CACHE[key] = (now, payload)
    return payload


def find_tool(catalogue: Dict[str, Any], tool_name: str) -> Optional[Dict[str, Any]]:
    for entry in catalogue.get("tools", []):
        if entry.get("name") == tool_name:
            return entry
    return None

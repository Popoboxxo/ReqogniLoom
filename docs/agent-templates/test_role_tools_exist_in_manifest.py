"""Every tool referenced in a shipped role's frontmatter must be a real,
current MCP tool, and each thinned role must point at the process skill
that documents how to use those tools."""
import json
import re
from pathlib import Path

import yaml

TEMPLATES_DIR = Path(__file__).resolve().parent
MANIFEST_PATH = TEMPLATES_DIR / "tool-manifest.json"
REPO_ROOT = TEMPLATES_DIR.parent.parent
DIST_AGENTS_DIR = REPO_ROOT / "dist" / "plugins" / "claude-code" / "reqogniloom" / "agents"
# build_claude_plugin.py rewrites "interview.chat" into this MCP tool name.
CLAUDE_CODE_TOOL_PREFIX = "mcp__plugin_reqogniloom_reqogniloom__"

EXPECTED_TOOLS_BY_ROLE = {
    "requirements-architecture-manager": {
        "needs.read", "needs.create", "needs.update", "needs.get_traces",
        "needs.derive_requirements", "requirement.get", "requirement.query",
        "requirement.create", "requirement.update", "requirement.decompose",
        "requirement.validate", "requirement.derive", "requirement.check_consistency",
        "ai_derivation.derive_requirements_from_need",
        "ai_derivation.decompose_requirement_next_level",
        "ai_derivation.suggest_architecture_for_requirement",
        "traceability.query", "traceability.suggest_links", "traceability.create_link",
        "artifact.search", "artifact.get_tree", "workspace.get_context", "glossary.read",
        "prompt_template.get", "prompt_template.list",
        "goal.read", "goal.query", "main_goal.read",
        "requirement_bundle.export", "requirement_bundle.attribute_schema",
        "requirement_bundle.compression_status",
        "interview.start", "interview.get_state", "interview.answer", "interview.chat",
        "interview.get", "interview.list", "interview.grounding_context",
        "interview.set_target", "interview.propose", "interview.formalize",
        "interview.abandon",
    },
    "test-engineer": {
        "test.get", "test.query", "test.create", "test.update", "test.link",
        "test.run_create", "test.run_get", "test.run_report_results",
        "test.derive_from_requirement", "requirement.get", "requirement.query",
        "traceability.query", "artifact.search", "workspace.get_context",
    },
    "risk-analyst": {
        "risk.read", "risk.create", "risk.update", "risk.delete",
        "architecture.get", "architecture.query", "diagram.get", "diagram.query",
        "requirement.get", "requirement.query", "traceability.query",
        "traceability.create_link", "artifact.search", "workspace.get_context",
        "ai_derivation.derive_risks_from_architecture",
    },
    "change-manager": {
        "adr.read", "adr.create", "adr.update", "adr.delete", "adr.outdate", "adr.reactivate",
        "issue.read", "issue.create", "issue.update", "issue.delete", "issue.outdate",
        "issue.reactivate",
        "change_request.read", "change_request.create", "change_request.update",
        "change_request.outdate", "change_request.reactivate", "change_request.query",
        "change_request.impact_context", "change_request.analyze_impact",
        "change_request.adopt_finding",
        "change_request.impact_findings", "change_request.impact_run",
        "review.list_pending", "review.approve", "review.reject", "review.request_changes",
        "baseline.create", "baseline.list", "baseline.get", "baseline.compare",
        "diagram.create", "diagram.get", "diagram.update", "diagram.query",
        "diagram.outdate", "diagram.reactivate",
        "requirement.update", "architecture.update", "traceability.query",
        "traceability.suggest_links", "traceability.create_link", "artifact.search",
        "workspace.get_context",
    },
    "quality-auditor": {
        "requirement.get", "requirement.query", "architecture.get", "architecture.query",
        "diagram.get", "diagram.query", "test.get", "test.query", "traceability.query",
        "artifact.search", "artifact.get_tree", "workspace.get_context", "glossary.read",
        "adr.read", "risk.read", "issue.read", "goal.read", "goal.query", "main_goal.read",
        "baseline.list", "baseline.get", "baseline.compare", "change_request.read",
        "change_request.query", "review.list_pending",
    },
    "document-steward": {
        "document.read", "document.query", "document.versions", "document.diff",
        "document.project", "document.projection_status", "document.adopt",
        "document.update", "artifact.search", "traceability.query",
        "workspace.get_context",
    },
    "reqogniloom-support": {
        "workspace.get_context", "workspace.list", "workspace.get_preferences",
        "artifact.search", "artifact.get_tree", "document.read", "document.query",
        "metrics.get", "metrics.catalog",
    },
}

ROLE_TO_SKILL = {
    "requirements-architecture-manager": "vmodell-decomposition",
    "test-engineer": "test-lifecycle",
    "risk-analyst": "risk-derivation",
    "change-manager": "ccb-approval-and-baseline",
    "quality-auditor": "traceability-audit",
    "document-steward": "document-projection",
    "reqogniloom-support": "reqogniloom-support",
}


def _parse_frontmatter(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    end = raw.index("\n---\n", 4)
    return yaml.safe_load(raw[4:end])


def test_every_role_tool_exists_in_manifest():
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    known_tools = {t["name"] for t in manifest["tools"]}

    for role_name, expected in EXPECTED_TOOLS_BY_ROLE.items():
        frontmatter = _parse_frontmatter(TEMPLATES_DIR / f"{role_name}.md")
        role_tools = set(frontmatter["tools"])
        unknown = role_tools - known_tools
        assert not unknown, f"{role_name}.md references unknown tool(s): {sorted(unknown)}"
        assert role_tools == expected, (
            f"{role_name}.md tools drifted from spec: "
            f"missing={sorted(expected - role_tools)} extra={sorted(role_tools - expected)}"
        )


def test_requirements_architecture_manager_can_chat_in_interview_template_and_dist():
    """Issue #2081: ``interview.chat`` must be whitelisted for the role in BOTH
    the canonical template and the generated Claude Code plugin agent.

    The dist half is the regression guard for "template changed, dist not
    rebuilt": a template-only edit leaves a shipped plugin whose agent cannot
    drive a conversational interview turn, and no other check compares the two
    whitelists.
    """
    frontmatter = _parse_frontmatter(TEMPLATES_DIR / "requirements-architecture-manager.md")
    assert "interview.chat" in frontmatter["tools"], (
        "requirements-architecture-manager.md must whitelist interview.chat (#2081)"
    )

    dist_agent = DIST_AGENTS_DIR / "requirements-architecture-manager.md"
    dist_tool = CLAUDE_CODE_TOOL_PREFIX + "interview_chat"
    assert dist_agent.exists(), f"generated dist agent is missing: {dist_agent}"
    listed = {
        line.strip().removeprefix("- ")
        for line in dist_agent.read_text(encoding="utf-8").splitlines()
    }
    assert dist_tool in listed, (
        f"{dist_agent} does not list {dist_tool} — the generated plugin is stale "
        f"relative to the template. Re-run "
        f"`python3 dist/plugins/claude-code/build_claude_plugin.py` and commit the result."
    )


def test_quality_auditor_stays_strictly_read_only():
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    is_write = {t["name"]: t["is_write"] for t in manifest["tools"]}
    frontmatter = _parse_frontmatter(TEMPLATES_DIR / "quality-auditor.md")
    write_tools = [t for t in frontmatter["tools"] if is_write.get(t)]
    assert not write_tools, f"quality-auditor must stay read-only, found write tool(s): {write_tools}"


def test_support_agent_stays_strictly_read_only():
    """The support role files issues outside Loom; it must never mutate a workspace."""
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    is_write = {t["name"]: t["is_write"] for t in manifest["tools"]}
    frontmatter = _parse_frontmatter(TEMPLATES_DIR / "reqogniloom-support.md")
    write_tools = [t for t in frontmatter["tools"] if is_write.get(t)]
    assert not write_tools, f"reqogniloom-support must stay read-only, found write tool(s): {write_tools}"


def test_every_role_points_at_its_process_skill():
    for role_name, skill_name in ROLE_TO_SKILL.items():
        frontmatter = _parse_frontmatter(TEMPLATES_DIR / f"{role_name}.md")
        assert frontmatter.get("process_skill") == skill_name, (
            f"{role_name}.md should declare process_skill: {skill_name}"
        )
        skill_path = TEMPLATES_DIR / "skills" / skill_name / "SKILL.md"
        assert skill_path.exists(), f"{role_name}.md points at missing skill {skill_path}"


def test_no_tool_appears_in_a_role_without_appearing_in_its_skill_refs():
    """A tool in a role's whitelist with no explanation anywhere in its
    process skill is drift by another name — see this plan's Global
    Constraints."""
    refs = json.loads((TEMPLATES_DIR / "skills-tool-refs.json").read_text(encoding="utf-8"))
    for role_name, skill_name in ROLE_TO_SKILL.items():
        frontmatter = _parse_frontmatter(TEMPLATES_DIR / f"{role_name}.md")
        role_tools = set(frontmatter["tools"])
        documented = set(refs[skill_name])
        undocumented = role_tools - documented
        assert not undocumented, (
            f"{role_name}.md whitelists tool(s) not documented in "
            f"skills/{skill_name}/SKILL.md: {sorted(undocumented)}"
        )


def test_every_whitelisted_tool_is_named_in_its_skill_prose():
    """skills-tool-refs.json is a hand-authored sidecar — it can list a tool
    without the skill's actual prose ever naming it, which lets an
    unexplained tool slip through test_no_tool_appears_in_a_role_without_
    appearing_in_its_skill_refs undetected. This test greps the real
    SKILL.md body text (not the sidecar) for a backtick-quoted occurrence
    of every tool in the role's whitelist — the same `` `tool.name` ``
    pattern every skill already uses throughout its prose — so a tool that
    is whitelisted but never actually explained anywhere in the skill's
    markdown body fails here even if the sidecar was (incorrectly) kept in
    sync with the whitelist alone.
    """
    for role_name, skill_name in ROLE_TO_SKILL.items():
        frontmatter = _parse_frontmatter(TEMPLATES_DIR / f"{role_name}.md")
        role_tools = set(frontmatter["tools"])

        skill_path = TEMPLATES_DIR / "skills" / skill_name / "SKILL.md"
        raw = skill_path.read_text(encoding="utf-8")
        body_end = raw.index("\n---\n", 4) + len("\n---\n")
        body = raw[body_end:]

        unexplained = {
            tool for tool in role_tools
            if not re.search(r"`" + re.escape(tool) + r"`", body)
        }
        assert not unexplained, (
            f"{role_name}.md whitelists tool(s) never named in the actual prose of "
            f"skills/{skill_name}/SKILL.md (not just missing from skills-tool-refs.json): "
            f"{sorted(unexplained)}"
        )

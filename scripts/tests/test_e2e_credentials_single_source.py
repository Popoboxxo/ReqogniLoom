"""Keep the E2E admin credential in exactly one place (#2148).

Background: the suite carried the demo password ``admin12345`` as a literal in
four places (two spec files, the review-workflow signature dialogs, and the
seed command in ``preconditions.ts``). That made a local ``.env`` with its own
``SYSTEM_ADMIN_PASSWORD`` fail as an unrelated 401 deep inside a spec, and it
meant the "source" of the credential was wherever someone last copied it.

The fix is one source — ``e2e/helpers/auth.ts``, entirely environment-driven,
no literal fallback — and this guard so a new literal cannot creep back in.

Scope: TypeScript/ESM under ``e2e/`` only. Documentation (``e2e/TESTING.md``)
and the CI workflow legitimately name the demo default, because they tell an
operator how to set the variable; a *spec* must never embed it.

Stdlib only; runs from the repo root.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
E2E_ROOT = REPO_ROOT / "e2e"

# Generated/installed trees are not repo content.
EXCLUDED_DIRS = {
    "node_modules",
    "test-results",
    "playwright-report",
    ".auth",
    "proof",
    "__pycache__",
}

# The seed_demo default that used to be copy-pasted into specs.
FORBIDDEN_LITERAL = re.compile(r"admin12345")


def _iter_source_files() -> list[Path]:
    files: list[Path] = []
    for path in E2E_ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in EXCLUDED_DIRS for part in path.parts):
            continue
        if path.suffix not in {".ts", ".mjs"}:
            continue
        files.append(path)
    return files


def test_no_spec_embeds_the_demo_password() -> None:
    offenders = [
        str(path.relative_to(REPO_ROOT))
        for path in _iter_source_files()
        if FORBIDDEN_LITERAL.search(path.read_text(encoding="utf-8", errors="replace"))
    ]
    assert not offenders, (
        "The E2E admin password must come from E2E_ADMIN_PASSWORD via "
        "e2e/helpers/auth.ts (TEST_USER), never from a literal. Offending "
        f"file(s): {', '.join(sorted(offenders))}"
    )


def test_credential_source_has_no_literal_fallback() -> None:
    """`TEST_USER.password` must fail fast, not fall back to a default."""
    auth_source = (E2E_ROOT / "helpers" / "auth.ts").read_text(encoding="utf-8")
    assert "resolveAdminPassword" in auth_source, (
        "e2e/helpers/auth.ts must resolve the password through "
        "resolveAdminPassword() so an unset E2E_ADMIN_PASSWORD fails loudly"
    )
    assert not FORBIDDEN_LITERAL.search(auth_source), (
        "e2e/helpers/auth.ts must not carry a literal password fallback"
    )

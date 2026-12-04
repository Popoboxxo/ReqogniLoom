"""Unit tests for scripts/release_digests.py (#2076)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "release_digests", Path(__file__).with_name("release_digests.py")
)
release_digests = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(release_digests)

DIGEST = "sha256:" + "a" * 64
COMPOSE = f"""
services:
  backend:
    image: ghcr.io/popoboxxo/reqogniloom-backend:1.9.0-beta.8@sha256:{'b' * 64}
  frontend:
    image: ghcr.io/popoboxxo/reqogniloom-frontend:1.9.0-beta.8@sha256:{'c' * 64}
"""


def test_manifest_digest_reads_the_verbose_single_manifest_shape() -> None:
    """A single-arch OCI image only exposes its digest via --verbose."""
    assert release_digests._digest_of({"Descriptor": {"digest": DIGEST}, "Raw": "…"}) == DIGEST


def test_manifest_digest_reads_the_verbose_manifest_list_shape() -> None:
    payload = [{"Descriptor": {"digest": DIGEST}, "Ref": "…"}]
    assert release_digests._digest_of(payload) == DIGEST


def test_manifest_digest_plain_manifest_has_no_digest() -> None:
    assert release_digests._digest_of({"schemaVersion": 2, "layers": []}) is None


def test_resolve_rewrites_tag_and_digest() -> None:
    calls: list[str] = []

    def digest_for(image: str) -> str:
        calls.append(image)
        return DIGEST

    updated = release_digests.resolve(COMPOSE, "1.9.0-beta.9", digest_for)

    assert "reqogniloom-backend:1.9.0-beta.9@" + DIGEST in updated
    assert "reqogniloom-frontend:1.9.0-beta.9@" + DIGEST in updated
    assert "1.9.0-beta.8" not in updated
    assert calls == [
        "ghcr.io/popoboxxo/reqogniloom-backend:1.9.0-beta.9",
        "ghcr.io/popoboxxo/reqogniloom-frontend:1.9.0-beta.9",
    ]


ENV_COMPOSE = f"""
services:
  backend:
    image: ghcr.io/popoboxxo/reqogniloom-backend:${{REQOGNILOOM_VERSION:-1.9.0-beta.8}}@sha256:{'b' * 64}
  frontend:
    image: ghcr.io/popoboxxo/reqogniloom-frontend:${{REQOGNILOOM_VERSION:-1.9.0-beta.8}}@sha256:{'c' * 64}
"""


def test_resolve_preserves_the_env_var_form() -> None:
    """#2137: resolving must not collapse the deploy-time tag override."""
    updated = release_digests.resolve(ENV_COMPOSE, "1.9.0-beta.9", lambda image: DIGEST)

    assert "${REQOGNILOOM_VERSION:-1.9.0-beta.9}@" + DIGEST in updated
    assert "REQOGNILOOM_VERSION:-1.9.0-beta.8" not in updated


def test_check_accepts_the_env_var_form() -> None:
    text = release_digests.resolve(ENV_COMPOSE, "1.9.0-beta.9", lambda image: DIGEST)

    assert release_digests.check(text, "1.9.0-beta.9", lambda image: DIGEST) == []


def test_update_env_example_moves_the_active_value() -> None:
    text = (
        "# 1.9.0-beta.9; keep REQOGNILOOM_VERSION in step with the release you deploy.\n"
        "REQOGNILOOM_VERSION=1.9.0-beta.8\n"
    )

    updated = release_digests.update_env_example(text, "1.9.0-beta.9")

    assert "REQOGNILOOM_VERSION=1.9.0-beta.9" in updated
    assert "1.9.0-beta.8" not in updated


def test_check_reports_a_tag_that_does_not_match_version() -> None:
    problems = release_digests.check(
        COMPOSE, "1.9.0-beta.9", lambda image: DIGEST, registry=False
    )
    assert any("tagged '1.9.0-beta.8'" in problem for problem in problems)


def test_check_reports_a_stale_digest() -> None:
    def digest_for(image: str) -> str:
        return DIGEST

    text = COMPOSE.replace("1.9.0-beta.8", "1.9.0-beta.9")
    problems = release_digests.check(text, "1.9.0-beta.9", digest_for)
    assert any("registry manifest is" in problem for problem in problems)


def test_check_accepts_a_fully_consistent_pin() -> None:
    text = release_digests.resolve(COMPOSE, "1.9.0-beta.9", lambda image: DIGEST)
    assert release_digests.check(text, "1.9.0-beta.9", lambda image: DIGEST) == []


def test_write_record_clears_the_exemption_and_keeps_the_comment(tmp_path) -> None:
    """#2135: resolving a release records it as published, exemption cleared."""
    path = tmp_path / "first-party-release.json"
    path.write_text(
        json.dumps(
            {
                "_comment": ["contract text"],
                "version": "1.9.0-beta.8",
                "unpublished_version": "1.9.0-beta.9",
                "images": {},
            }
        ),
        encoding="utf-8",
    )

    release_digests.write_record("1.9.0-beta.9", lambda image: DIGEST, path=path)

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["_comment"] == ["contract text"]
    assert payload["version"] == "1.9.0-beta.9"
    assert payload["unpublished_version"] is None
    assert payload["images"] == {
        "reqogniloom-backend": DIGEST,
        "reqogniloom-frontend": DIGEST,
    }

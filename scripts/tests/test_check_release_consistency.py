"""Tests for the release version/digest consistency guard (#2707).

Covers the static (no-network) logic and the live-check logic via injected
fakes — no real registry, no docker, no network.
"""

from __future__ import annotations

import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_release_consistency as guard  # noqa: E402
import image_pin_registry  # noqa: E402


BACKEND_DIGEST = "sha256:" + "a" * 64
FRONTEND_DIGEST = "sha256:" + "b" * 64
WRONG_DIGEST = "sha256:" + "f" * 64


def _compose(version: str, backend: str = BACKEND_DIGEST, frontend: str = FRONTEND_DIGEST) -> str:
    return f"""services:
  backend:
    image: ghcr.io/popoboxxo/reqogniloom-backend:${{REQOGNILOOM_VERSION:-{version}}}@{backend}
  frontend:
    image: ghcr.io/popoboxxo/reqogniloom-frontend:${{REQOGNILOOM_VERSION:-{version}}}@{frontend}
"""


def _write_state(tmp_path: Path, *, version: str = "1.9.0-beta.18",
                 compose_version: str | None = None,
                 record_version: str | None = None,
                 record_backend: str = BACKEND_DIGEST,
                 record_frontend: str = FRONTEND_DIGEST,
                 env_version: str | None = None,
                 compose_backend: str = BACKEND_DIGEST,
                 compose_frontend: str = FRONTEND_DIGEST) -> dict[str, Path]:
    compose_version = version if compose_version is None else compose_version
    record_version = version if record_version is None else record_version
    env_version = version if env_version is None else env_version
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    (deploy / "docker-compose.yml").write_text(
        _compose(compose_version, compose_backend, compose_frontend), encoding="utf-8"
    )
    (deploy / "docker-compose.minimal.yml").write_text(
        _compose(compose_version, compose_backend, compose_frontend), encoding="utf-8"
    )
    (deploy / "first-party-release.json").write_text(
        json.dumps({
            "version": record_version,
            "unpublished_version": None,
            "images": {
                "reqogniloom-backend": record_backend,
                "reqogniloom-frontend": record_frontend,
            },
        }),
        encoding="utf-8",
    )
    (tmp_path / "VERSION").write_text(version + "\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text(
        f"REQOGNILOOM_VERSION={env_version}\n", encoding="utf-8"
    )
    return {
        "deploy_dir": deploy,
        "record": deploy / "first-party-release.json",
        "version_file": tmp_path / "VERSION",
        "env_example": tmp_path / ".env.example",
    }


def _check_static(paths: dict[str, Path], version: str = "1.9.0-beta.18", note: str = "") -> list[str]:
    return guard.check_static(
        version,
        record_path=paths["record"],
        version_file=paths["version_file"],
        env_example_path=paths["env_example"],
        deploy_dir=paths["deploy_dir"],
        note=note,
    )


def test_static_happy_path(tmp_path: Path) -> None:
    assert _check_static(_write_state(tmp_path)) == []


def test_static_catches_compose_default_tag_mismatch(tmp_path: Path) -> None:
    paths = _write_state(tmp_path, compose_version="1.9.0-beta.15")
    problems = _check_static(paths)
    assert problems
    assert any("1.9.0-beta.15" in p and "1.9.0-beta.18" in p for p in problems)


def test_static_catches_record_version_mismatch(tmp_path: Path) -> None:
    paths = _write_state(tmp_path, record_version="1.9.0-beta.15")
    problems = _check_static(paths)
    assert any("first-party-release.json" in p and "version" in p for p in problems)


def test_static_catches_record_digest_mismatch(tmp_path: Path) -> None:
    paths = _write_state(tmp_path, record_backend=WRONG_DIGEST)
    problems = _check_static(paths)
    assert any("images.reqogniloom-backend" in p and WRONG_DIGEST in p for p in problems)


def test_static_catches_env_example_mismatch(tmp_path: Path) -> None:
    paths = _write_state(tmp_path, env_version="1.9.0-beta.15")
    problems = _check_static(paths)
    assert any(".env.example" in p and "1.9.0-beta.15" in p for p in problems)


def test_static_catches_cross_file_disagreement(tmp_path: Path) -> None:
    paths = _write_state(tmp_path)
    # Make minimal file disagree with full compose.
    (paths["deploy_dir"] / "docker-compose.minimal.yml").write_text(
        _compose("1.9.0-beta.18", backend=WRONG_DIGEST), encoding="utf-8"
    )
    problems = _check_static(paths)
    assert any("disagrees" in p or "images.reqogniloom-backend" in p for p in problems)


class FakeLabelFetcher:
    def __init__(self, labels_by_ref: dict[str, dict[str, str]] | None = None,
                 error: Exception | None = None):
        self.labels_by_ref = labels_by_ref or {}
        self.error = error
        self.calls: list[str] = []

    def __call__(self, image_ref: str) -> dict[str, str]:
        self.calls.append(image_ref)
        if self.error is not None:
            raise self.error
        return self.labels_by_ref.get(image_ref, {})


def test_registry_label_check_passes_when_version_matches(tmp_path: Path) -> None:
    paths = _write_state(tmp_path)
    fetcher = FakeLabelFetcher({
        f"ghcr.io/popoboxxo/reqogniloom-backend@{BACKEND_DIGEST}": {
            "org.opencontainers.image.version": "1.9.0-beta.18",
        },
        f"ghcr.io/popoboxxo/reqogniloom-frontend@{FRONTEND_DIGEST}": {
            "org.opencontainers.image.version": "1.9.0-beta.18",
        },
    })
    problems = guard.check_registry_labels(
        "1.9.0-beta.18", deploy_dir=paths["deploy_dir"], label_fetcher=fetcher,
    )
    assert problems == []


def test_registry_label_check_catches_wrong_version_label(tmp_path: Path) -> None:
    """#2707: digest exists but image self-reports a different version."""
    paths = _write_state(tmp_path)
    fetcher = FakeLabelFetcher({
        f"ghcr.io/popoboxxo/reqogniloom-backend@{BACKEND_DIGEST}": {
            "org.opencontainers.image.version": "1.9.0-beta.15",  # wrong
        },
        f"ghcr.io/popoboxxo/reqogniloom-frontend@{FRONTEND_DIGEST}": {
            "org.opencontainers.image.version": "1.9.0-beta.18",
        },
    })
    problems = guard.check_registry_labels(
        "1.9.0-beta.18", deploy_dir=paths["deploy_dir"], label_fetcher=fetcher,
    )
    assert len(problems) == 1
    assert "1.9.0-beta.15" in problems[0]
    assert "1.9.0-beta.18" in problems[0]
    assert "org.opencontainers.image.version" in problems[0]


def test_registry_label_check_strict_fails_on_unavailable(tmp_path: Path) -> None:
    paths = _write_state(tmp_path)
    fetcher = FakeLabelFetcher(error=RuntimeError("network down"))
    problems = guard.check_registry_labels(
        "1.9.0-beta.18", deploy_dir=paths["deploy_dir"], label_fetcher=fetcher, strict=True,
    )
    assert problems
    assert any("cannot read OCI config labels" in p for p in problems)


def test_registry_label_check_non_strict_warns_on_unavailable(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paths = _write_state(tmp_path)
    fetcher = FakeLabelFetcher(error=RuntimeError("network down"))
    problems = guard.check_registry_labels(
        "1.9.0-beta.18", deploy_dir=paths["deploy_dir"], label_fetcher=fetcher, strict=False,
    )
    assert problems == []
    assert "WARNING" in capsys.readouterr().err


def test_deployed_version_check_passes() -> None:
    payload = json.dumps({"app_version": "1.9.0-beta.18", "commit_short": "abc1234"}).encode()
    opener = lambda req, timeout=15.0: io.BytesIO(payload)  # noqa: E731
    assert guard.check_deployed_version("1.9.0-beta.18", "http://example.test/api/v1/version/", opener=opener) == []


def test_deployed_version_check_catches_mismatch() -> None:
    payload = json.dumps({"app_version": "1.9.0-beta.15", "commit_short": "abc1234"}).encode()
    opener = lambda req, timeout=15.0: io.BytesIO(payload)  # noqa: E731
    problems = guard.check_deployed_version("1.9.0-beta.18", "http://example.test/api/v1/version/", opener=opener)
    assert len(problems) == 1
    assert "1.9.0-beta.15" in problems[0]
    assert "1.9.0-beta.18" in problems[0]


def test_deployed_version_check_reports_fetch_error() -> None:
    def opener(req, timeout=15.0):
        raise urllib.error.URLError("nope")
    problems = guard.check_deployed_version("1.9.0-beta.18", "http://example.test/api/v1/version/", opener=opener)
    assert problems
    assert "cannot fetch" in problems[0]


def test_main_static_ok_on_repo(capsys: pytest.CaptureFixture[str]) -> None:
    assert guard.main([]) == 0
    assert "OK" in capsys.readouterr().out


def test_main_static_fails_on_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    paths = _write_state(tmp_path, compose_version="1.9.0-beta.15")
    monkeypatch.setattr(guard, "RECORD_FILE", paths["record"])
    monkeypatch.setattr(guard, "VERSION_FILE", paths["version_file"])
    monkeypatch.setattr(guard, "ENV_EXAMPLE", paths["env_example"])
    monkeypatch.setattr(guard, "DEPLOY_DIR", paths["deploy_dir"])
    # Also patch the release_compose module-level paths used by compose_check_files/expected_version
    import release_compose
    monkeypatch.setattr(release_compose, "RECORD", paths["record"])
    monkeypatch.setattr(release_compose, "VERSION_FILE", paths["version_file"])
    monkeypatch.setattr(release_compose, "DEPLOY_DIR", paths["deploy_dir"])
    rc = guard.main(["--version", "1.9.0-beta.18"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "ERROR" in out


def test_main_reports_missing_version(capsys: pytest.CaptureFixture[str]) -> None:
    rc = guard.main(["--version", "not-a-version"])
    assert rc == 2


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_opener(payloads: dict[str, object]):
    """Return an opener that maps URL substrings to JSON payloads (no network)."""

    def opener(req, timeout=15.0):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        for needle, payload in payloads.items():
            if needle in url:
                if isinstance(payload, Exception):
                    raise payload
                return _FakeResponse(json.dumps(payload).encode("utf-8"))
        raise AssertionError(f"unexpected URL: {url}")

    return opener


def test_request_token_uses_monkeypatched_opener_no_network() -> None:
    opener = _fake_opener({"https://ghcr.io/token?": {"token": "tok-123"}})
    token = guard._request_token("popoboxxo/reqogniloom-backend", None, 5.0, opener)
    assert token == "tok-123"


def test_ghcr_config_labels_reads_version_label_monkeypatched() -> None:
    """Registry path: _request_token + ghcr_config_labels, no network."""
    digest = BACKEND_DIGEST
    config_digest = "sha256:" + "c" * 64
    opener = _fake_opener({
        "https://ghcr.io/token?": {"token": "tok-123"},
        f"/manifests/{digest}": {
            "schemaVersion": 2,
            "config": {"digest": config_digest, "mediaType": "application/vnd.oci.image.config.v1+json"},
        },
        f"/blobs/{config_digest}": {
            "config": {
                "Labels": {
                    "org.opencontainers.image.version": "1.9.0-beta.18",
                    "org.opencontainers.image.revision": "abc",
                }
            }
        },
    })
    labels = guard.ghcr_config_labels(
        f"ghcr.io/popoboxxo/reqogniloom-backend@{digest}", timeout=5.0, token=None, opener=opener,
    )
    assert labels["org.opencontainers.image.version"] == "1.9.0-beta.18"


def test_ghcr_config_labels_resolves_manifest_list() -> None:
    """Registry path handles manifest list (multi-arch) selection."""
    digest = BACKEND_DIGEST
    amd64_digest = "sha256:" + "d" * 64
    config_digest = "sha256:" + "e" * 64
    opener = _fake_opener({
        "https://ghcr.io/token?": {"token": "tok-123"},
        f"/manifests/{digest}": {
            "manifests": [
                {"digest": "sha256:" + "1" * 64, "platform": {"os": "linux", "architecture": "arm64"}},
                {"digest": amd64_digest, "platform": {"os": "linux", "architecture": "amd64"}},
            ]
        },
        f"/manifests/{amd64_digest}": {
            "config": {"digest": config_digest},
        },
        f"/blobs/{config_digest}": {
            "config": {"Labels": {"org.opencontainers.image.version": "1.9.0-beta.18"}},
        },
    })
    labels = guard.ghcr_config_labels(
        f"ghcr.io/popoboxxo/reqogniloom-backend@{digest}", timeout=5.0, token=None, opener=opener,
    )
    assert labels["org.opencontainers.image.version"] == "1.9.0-beta.18"


def test_main_deployed_url_path(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Deployed-version path via --deployed-url uses opener and no network."""
    payload = json.dumps({"app_version": "1.9.0-beta.18"}).encode()

    def fake_urlopen(req, timeout=15.0):
        return _FakeResponse(payload)

    monkeypatch.setattr(guard.urllib.request, "urlopen", fake_urlopen)
    rc = guard.main(["--version", "1.9.0-beta.18", "--deployed-url", "http://example.test/api/v1/version/"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "deployed-version" in out
    assert "OK" in out


def test_main_deployed_url_mismatch(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    payload = json.dumps({"app_version": "1.9.0-beta.15"}).encode()

    def fake_urlopen(req, timeout=15.0):
        return _FakeResponse(payload)

    monkeypatch.setattr(guard.urllib.request, "urlopen", fake_urlopen)
    rc = guard.main(["--version", "1.9.0-beta.18", "--deployed-url", "http://example.test/api/v1/version/"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "1.9.0-beta.15" in out

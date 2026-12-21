"""Regression: the unauthenticated Qdrant artifact probe must stay bounded.

``GET /health/`` is the compose healthcheck (``interval: 30s``) and is
reachable without authentication; the backend port is published. The
artifact-index probe used to issue ``1 + 2N`` authenticated Qdrant calls *per
request* (``get_collections`` plus a ``count`` and a ``get_collection`` per
collection), each with the 5 s ``DEFAULT_QDRANT_TIMEOUT`` and no cache. That
turned an anonymous HTTP request into a fan-out against the shared store and
could hang a worker past Gunicorn's ``--timeout``; a slow or partitioned Qdrant
could also make the container unhealthy although the service itself works.

These tests pin the properties of the fix:

* a second request inside the TTL performs **no** additional Qdrant calls,
* the fan-out is ``1 + N`` — one ``get_collection`` per collection, never a
  ``count`` call (issue #2587),
* a slow Qdrant degrades to an advisory warning (HTTP 200, never ``degraded``),
* the "holds no points" log line waits for the second consecutive zero,
* both WARNING lines are emitted once per probe run, never once per request —
  the payload carries the signal on every poll, the log does not grow with it,
* a run inspects at most ``QDRANT_ARTIFACT_PROBE_MAX_COLLECTIONS_PER_RUN``
  collections and rotates its window across runs, so a large store is covered
  over several TTL intervals *without* turning every response into a warning —
  a partial run reports ``complete=false`` and stays advisory-only (#2587).
"""
from __future__ import annotations

import logging
import time
from types import SimpleNamespace

import pytest
from django.test import Client

pytestmark = pytest.mark.django_db

_COLLECTION = (
    "reqlo_00000000-0000-0000-0000-000000000001_"
    "11111111-1111-1111-1111-111111111111_artifacts_v2"
)


def _collection_name(index: int) -> str:
    """Return the ``index``-th artifact collection name (sorted order = index)."""
    return (
        "reqlo_00000000-0000-0000-0000-000000000001_"
        f"{index:08d}-1111-1111-1111-111111111111_artifacts_v2"
    )


def _collection_response(*names: str) -> SimpleNamespace:
    """``CollectionsResponse``-shaped answer for exactly the given names."""
    return SimpleNamespace(
        collections=[SimpleNamespace(name=name) for name in names]
    )


def _collection_info(
    *, points: int | None = 42, sparse: bool = True
) -> SimpleNamespace:
    """One ``CollectionInfo``-shaped answer: count *and* sparse config.

    ``get_collection`` carries both signals, which is why the probe no longer
    needs a second ``count`` request per collection (#2587).
    """
    return SimpleNamespace(
        points_count=points,
        config=SimpleNamespace(
            params=SimpleNamespace(
                sparse_vectors={"bm25": SimpleNamespace()} if sparse else {}
            )
        ),
    )


class _FakeQdrantClient:
    """Minimal Qdrant double that counts the calls it receives."""

    def __init__(
        self,
        *,
        points: int | None = 42,
        delay: float = 0.0,
        collection_delay: float | None = None,
        names: tuple[str, ...] = (_COLLECTION,),
        list_error: Exception | None = None,
        sparse: bool = True,
    ) -> None:
        self.points = points
        self.delay = delay
        self.collection_delay = delay if collection_delay is None else collection_delay
        self.names = names
        self.list_error = list_error
        self.sparse = sparse
        self.calls = 0
        #: Collection names the probe inspected, in call order.
        self.inspected: list[str] = []

    def get_collections(self, **_kwargs) -> SimpleNamespace:
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.list_error is not None:
            raise self.list_error
        return _collection_response(*self.names)

    def get_collection(self, **_kwargs) -> SimpleNamespace:
        self.calls += 1
        self.inspected.append(_kwargs.get("collection_name"))
        if self.collection_delay:
            time.sleep(self.collection_delay)
        return _collection_info(points=self.points, sparse=self.sparse)

    def count(self, **_kwargs) -> SimpleNamespace:
        raise AssertionError(
            "the probe must not call count(): get_collection already carries "
            "points_count (#2587)"
        )

    def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _clean_probe_cache() -> None:
    """Keep the module-level TTL cache from leaking across tests."""
    from reqogniloom import health

    health._reset_artifact_probe_cache()
    yield
    health._reset_artifact_probe_cache()


def _configure(monkeypatch: pytest.MonkeyPatch, client: _FakeQdrantClient) -> None:
    """Pin the read-only advisory signals and point the probe at *client*."""
    from reqogniloom import health

    monkeypatch.setattr(
        health,
        "_run_required_checks",
        lambda: {name: "ok" for name in health._REQUIRED_CHECK_NAMES},
    )
    monkeypatch.setattr(health, "_embedding_dimension_mismatches", lambda: [])
    monkeypatch.setattr(health, "_artifact_probe_client", lambda _config: client)
    monkeypatch.setattr(
        "application.vector_port.vector_backend_diagnostic",
        lambda: {"requested": "qdrant", "active": "qdrant", "reason": ""},
    )
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    # The config resolver needs an address; the client seam never dials it.
    monkeypatch.setenv("QDRANT_BASE_URL", "http://qdrant.invalid:6333")
    monkeypatch.delenv("ARTIFACT_VECTOR_BACKEND", raising=False)
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)


class TestProbeResultIsCached:
    def test_second_request_inside_the_ttl_makes_no_new_qdrant_calls(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake = _FakeQdrantClient()
        _configure(monkeypatch, fake)

        first = Client().get("/health/")
        second = Client().get("/health/")

        assert first.status_code == 200
        assert second.status_code == 200
        # get_collections + one get_collection: exactly one round trip, in spite
        # of two anonymous requests (#2587 halved the per-collection fan-out).
        assert fake.calls == 2
        assert (
            first.json()["advisory"]["qdrant_artifact_points"]
            == second.json()["advisory"]["qdrant_artifact_points"]
            == "collections=1,points=42"
        )

    def test_cache_is_shared_by_the_ready_and_the_alias_path(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake = _FakeQdrantClient()
        _configure(monkeypatch, fake)

        Client().get("/health/ready")
        Client().get("/health/")

        assert fake.calls == 2


class TestSlowQdrantIsAdvisoryOnly:
    def test_deadline_turns_a_slow_store_into_a_warning_not_unhealthy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from reqogniloom import health

        # A 10 ms budget against a client that takes 50 ms per call: the first
        # step consumes the budget, so the probe aborts before the next call.
        monkeypatch.setattr(health, "QDRANT_ARTIFACT_PROBE_DEADLINE_SECONDS", 0.01)
        fake = _FakeQdrantClient(delay=0.05)
        _configure(monkeypatch, fake)

        started = time.monotonic()
        response = Client().get("/health/")
        elapsed = time.monotonic() - started
        body = response.json()

        # An optional dependency must never become a readiness criterion.
        assert response.status_code == 200
        assert body["status"] != "degraded"
        assert "qdrant_artifact_points" not in body["advisory"]
        assert any("artifact index probe failed" in w for w in body["warnings"])
        # One bounded client call, not a 5 s-per-collection fan-out. The budget
        # expired before the *first* collection result, which is the one case
        # that still raises (real unavailability, #2587).
        assert fake.calls == 1
        assert elapsed < 2.0

    def test_failure_is_cached_so_a_flapping_store_is_not_hammered(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        from reqogniloom import health

        monkeypatch.setattr(health, "QDRANT_ARTIFACT_PROBE_DEADLINE_SECONDS", 0.01)
        fake = _FakeQdrantClient(delay=0.05)
        _configure(monkeypatch, fake)

        with caplog.at_level(logging.WARNING, logger="reqogniloom.health"):
            first = Client().get("/health/")
            second = Client().get("/health/")

        # The second request replays the cached failure instead of probing again.
        assert fake.calls == 1
        # The advisory stays in both payloads ...
        assert any("artifact index probe failed" in w for w in first.json()["warnings"])
        assert any("artifact index probe failed" in w for w in second.json()["warnings"])
        # ... but the WARNING is logged once per probe run, not once per request:
        # ``/health/`` is unauthenticated, so a per-request log line would let an
        # anonymous caller drive log volume.
        assert caplog.text.count("artifact index probe failed") == 1


class TestZeroPointsWarningIsTwoStrike:
    def test_first_zero_is_silent_second_zero_warns(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        from reqogniloom import health

        fake = _FakeQdrantClient(points=0)
        _configure(monkeypatch, fake)

        with caplog.at_level(logging.WARNING, logger="reqogniloom.health"):
            first = Client().get("/health/")
            assert "holds no points" not in caplog.text
            assert not any("holds no points" in w for w in first.json()["warnings"])

            # Expire only the TTL entry: the streak is the state under test.
            health._artifact_probe_cache = None
            second = Client().get("/health/")

        assert "holds no points" in caplog.text
        # The operator signal rides in the payload on a plain poll (HTTP 200,
        # never degraded): an empty index is advisory, not a failure.
        assert second.status_code == 200
        assert second.json()["status"] != "degraded"
        assert any("holds no points" in w for w in second.json()["warnings"])

    def test_zero_points_log_is_once_per_probe_run_not_per_request(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Item 3: a cached empty store must not re-log on every request."""
        from reqogniloom import health

        fake = _FakeQdrantClient(points=0)
        _configure(monkeypatch, fake)

        with caplog.at_level(logging.WARNING, logger="reqogniloom.health"):
            Client().get("/health/")
            health._artifact_probe_cache = None
            Client().get("/health/")
            # Two more requests replay the cached payload inside the TTL.
            Client().get("/health/")
            Client().get("/health/")

        assert caplog.text.count("holds no points") == 1


class TestProbeWindowIsBoundedAndRotates:
    """#2587: a large store must not turn every run into a warning.

    ``QDRANT_ARTIFACT_PROBE_MAX_COLLECTIONS_PER_RUN`` caps how many collections
    one run inspects, and the rotation cursor walks that window forward over the
    sorted name list, so the whole instance is covered over consecutive TTL
    intervals. A partial run is *not* a defect: it reports ``complete=false``
    (plus the inspected counter) and never reaches ``warnings`` — the permanent
    warning that this behaviour used to cause is exactly the bug.
    """

    def test_collection_cap_bounds_the_calls(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from reqogniloom import health

        monkeypatch.setattr(
            health, "QDRANT_ARTIFACT_PROBE_MAX_COLLECTIONS_PER_RUN", 5
        )
        fake = _FakeQdrantClient(
            names=tuple(_collection_name(index) for index in range(100))
        )
        _configure(monkeypatch, fake)

        response = Client().get("/health/")
        body = response.json()

        # 1 listing + exactly 5 collections, not 1 + 100.
        assert fake.calls == 6
        assert len(fake.inspected) == 5
        assert response.status_code == 200
        assert body["status"] != "degraded"
        assert body["advisory"]["qdrant_artifact_points"] == (
            "collections=5,points=210"
        )
        assert body["advisory"]["qdrant_artifact_index_complete"] == "false"
        assert body["advisory"]["qdrant_artifact_collections_inspected"] == "5/100"
        # A deliberately partial window is an operator fact, not a failure
        # signal: warning here is what pinned ``/health/`` to ``warning`` for good.
        assert not any("artifact index" in warning for warning in body["warnings"])

    def test_two_runs_inspect_different_windows_and_cover_the_instance(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from reqogniloom import health

        monkeypatch.setattr(
            health, "QDRANT_ARTIFACT_PROBE_MAX_COLLECTIONS_PER_RUN", 2
        )
        fake = _FakeQdrantClient(
            names=tuple(_collection_name(index) for index in range(4))
        )
        _configure(monkeypatch, fake)

        first = Client().get("/health/")
        first_window = list(fake.inspected)

        # Expire only the TTL entry: the rotation cursor is the state under test.
        health._artifact_probe_cache = None
        second = Client().get("/health/")
        second_window = fake.inspected[len(first_window) :]

        assert first_window == [_collection_name(0), _collection_name(1)]
        assert second_window == [_collection_name(2), _collection_name(3)]
        # Neither run is complete on its own, and neither of them warns.
        for response in (first, second):
            advisory = response.json()["advisory"]
            assert advisory["qdrant_artifact_index_complete"] == "false"
            assert advisory["qdrant_artifact_collections_inspected"] == "2/4"
            assert not any(
                "artifact index" in warning for warning in response.json()["warnings"]
            )

    def test_deadline_mid_loop_returns_a_partial_result_not_a_warning(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from reqogniloom import health

        # The listing is instant, every collection read costs 30 ms and the whole
        # run gets 200 ms: the loop must stop somewhere in the middle. The exact
        # count is machine-dependent, so only the invariants are asserted.
        monkeypatch.setattr(health, "QDRANT_ARTIFACT_PROBE_DEADLINE_SECONDS", 0.2)
        fake = _FakeQdrantClient(
            names=tuple(_collection_name(index) for index in range(10)),
            collection_delay=0.03,
        )
        _configure(monkeypatch, fake)

        response = Client().get("/health/")
        body = response.json()
        inspected = len(fake.inspected)

        assert 0 < inspected < 10
        assert response.status_code == 200
        assert body["status"] != "degraded"
        assert fake.calls == 1 + inspected
        # Partial, and honest about it: no warning, an unknown sparse verdict
        # and a window that names itself.
        assert not any(
            "artifact index probe failed" in warning for warning in body["warnings"]
        )
        assert body["advisory"]["qdrant_artifact_index_complete"] == "false"
        assert body["advisory"]["qdrant_sparse_ready"] == "unknown"
        assert body["advisory"]["qdrant_artifact_collections_inspected"] == (
            f"{inspected}/10"
        )
        assert body["advisory"]["qdrant_artifact_points"] == (
            f"collections={inspected},points={inspected * 42}"
        )

    def test_none_points_count_reads_as_zero_and_stays_complete(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``points_count`` is ``None`` until Qdrant has an estimate (#2587)."""
        fake = _FakeQdrantClient(points=None)
        _configure(monkeypatch, fake)

        body = Client().get("/health/").json()

        assert body["advisory"]["qdrant_artifact_points"] == "collections=1,points=0"
        assert body["advisory"]["qdrant_artifact_index_complete"] == "true"
        # One zero is not yet evidence (two-strike rule).
        assert not any("holds no points" in warning for warning in body["warnings"])


class TestRealUnavailabilityStillWarns:
    """Only a probe that could not run at all stays a warning (#2587)."""

    def test_listing_failure_is_a_warning_and_publishes_no_index_keys(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        fake = _FakeQdrantClient(
            list_error=RuntimeError("qdrant unreachable: ConnectionError")
        )
        _configure(monkeypatch, fake)

        with caplog.at_level(logging.WARNING, logger="reqogniloom.health"):
            response = Client().get("/health/")

        body = response.json()

        # Never a readiness failure, but always the operator signal.
        assert response.status_code == 200
        assert body["status"] != "degraded"
        assert any(
            "artifact index probe failed" in warning for warning in body["warnings"]
        )
        # Nothing was measured, so nothing is claimed — not even "incomplete".
        assert "qdrant_artifact_points" not in body["advisory"]
        assert "qdrant_sparse_ready" not in body["advisory"]
        assert "qdrant_artifact_index_complete" not in body["advisory"]
        assert fake.calls == 1
        # CWE-209: the raw cause stays in the log, never in the anonymous body.
        assert not any("ConnectionError" in warning for warning in body["warnings"])
        assert caplog.text.count("artifact index probe failed") == 1

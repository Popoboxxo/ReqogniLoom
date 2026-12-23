"""
Tests for COMP-RA-001 — IcdViewSet.create / partial_update error mapping.

leaf_id : COMP-RA-001
req_id  : REQ-L2-ICD-001, REQ-L2-ICD-002

Covers #104 (see docs/ANALYSE_SYSENG20_TESTBERICHT_FIXLISTE.md): IcdViewSet
builds the IcdCreateDTO/IcdUpdateDTO straight from request.data — there is no
DRF serializer in this path, so the only guard against unbounded free-text
(``semantic_description``) is ContractValidator.validate_syntax(), which
raises ValueError via icd.services.create_icd()/update_icd(). Before this
fix that ValueError fell through to the generic ``except Exception`` handler
and surfaced as an unhelpful HTTP 500. It must now map to a clean HTTP 400
(VALIDATION_ERROR), mirroring the CR-02 fix for DiagramViewSet
(test_diagram_crud_views.py).

All tests use mock services to avoid a database dependency, consistent with
rest_api/tests/test_diagram_crud_views.py.
"""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest
from rest_framework.test import APIRequestFactory

from rest_api.icd_views import IcdViewSet

FAKE_TENANT_ID = uuid.uuid4()
FAKE_USER_ID = uuid.uuid4()
FAKE_ICD_ID = uuid.uuid4()


def _make_auth_context() -> MagicMock:
    from auth_tenancy.context import AuthContext, AuthMethod

    return AuthContext(
        user_id=FAKE_USER_ID,
        tenant_id=FAKE_TENANT_ID,
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
    )


@pytest.mark.django_db
class TestIcdViewSetCreateValidation:
    """#104: syntax/size ValueError from create_icd() must surface as HTTP 400, not 500."""

    def test_create_with_oversized_semantic_description_returns_400(self) -> None:
        factory = APIRequestFactory()
        req = factory.post(
            "/api/v1/icds/",
            data={
                "name": "My ICD",
                "workspace_id": str(uuid.uuid4()),
                "source_element_id": str(uuid.uuid4()),
                "target_element_id": str(uuid.uuid4()),
                "semantic_description": "A" * 10001,
            },
            format="json",
        )
        req.auth_context = _make_auth_context()

        view = IcdViewSet.as_view({"post": "create"})

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_tenant"), patch("rest_api.icd_views.get_user"):
                with patch(
                    "rest_api.icd_views.create_icd",
                    side_effect=ValueError(
                        "ICD payload failed syntax validation: "
                        "[\"Field 'semantic_description' exceeds maximum length "
                        "of 10000 characters (got 10001)\"]"
                    ),
                ):
                    response = view(req)

        assert response.status_code == 400
        assert response.data["error"]["code"] == "VALIDATION_ERROR"
        assert "semantic_description" in response.data["error"]["message"]

    def test_create_whitespace_only_name_returns_400(self) -> None:
        """#2487: a whitespace-only name is rejected before the service call."""
        factory = APIRequestFactory()
        req = factory.post(
            "/api/v1/icds/",
            data={
                "name": "   ",
                "workspace_id": str(uuid.uuid4()),
                "source_element_id": str(uuid.uuid4()),
                "target_element_id": str(uuid.uuid4()),
            },
            format="json",
        )
        req.auth_context = _make_auth_context()
        view = IcdViewSet.as_view({"post": "create"})

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_tenant"), patch("rest_api.icd_views.get_user"):
                with patch("rest_api.icd_views.create_icd") as create_mock:
                    response = view(req)

        assert response.status_code == 400
        assert response.data["error"]["code"] == "VALIDATION_ERROR"
        create_mock.assert_not_called()

    def test_create_duplicate_icd_returns_409(self) -> None:
        """#1661: a duplicate source/target pair is a 409, not a 500."""
        from icd.services import IcdConflictError

        factory = APIRequestFactory()
        req = factory.post(
            "/api/v1/icds/",
            data={
                "name": "My ICD",
                "workspace_id": str(uuid.uuid4()),
                "source_element_id": str(uuid.uuid4()),
                "target_element_id": str(uuid.uuid4()),
                "semantic_description": "short",
            },
            format="json",
        )
        req.auth_context = _make_auth_context()
        view = IcdViewSet.as_view({"post": "create"})

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_tenant"), patch("rest_api.icd_views.get_user"):
                with patch(
                    "rest_api.icd_views.create_icd",
                    side_effect=IcdConflictError(
                        "An ICD for this source/target element pair already exists"
                    ),
                ):
                    response = view(req)

        assert response.status_code == 409
        assert response.data["error"]["code"] == "CONFLICT"
        assert "already exists" in response.data["error"]["message"]

    def test_create_success_still_returns_201(self) -> None:
        """Sanity check: a valid payload is unaffected by the new error mapping."""
        factory = APIRequestFactory()
        req = factory.post(
            "/api/v1/icds/",
            data={
                "name": "My ICD",
                "workspace_id": str(uuid.uuid4()),
                "source_element_id": str(uuid.uuid4()),
                "target_element_id": str(uuid.uuid4()),
                "semantic_description": "short",
            },
            format="json",
        )
        req.auth_context = _make_auth_context()

        view = IcdViewSet.as_view({"post": "create"})

        fake_icd = MagicMock()
        fake_icd.id = FAKE_ICD_ID
        fake_icd.name = "My ICD"
        fake_icd.workspace_id = uuid.uuid4()
        fake_icd.source_element_id = uuid.uuid4()
        fake_icd.target_element_id = uuid.uuid4()
        fake_icd.created_at = None
        fake_result = MagicMock()
        fake_result.icd = fake_icd
        fake_result.current_version.version_number = 1

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_tenant"), patch("rest_api.icd_views.get_user"):
                with patch(
                    "rest_api.icd_views.create_icd", return_value=fake_result
                ):
                    response = view(req)

        assert response.status_code == 201
        assert response.data["name"] == "My ICD"

    def test_partial_update_oversized_semantic_description_returns_400(self) -> None:
        """PATCH with an oversized payload must also fail cleanly with 400."""
        factory = APIRequestFactory()
        req = factory.patch(
            f"/api/v1/icds/{FAKE_ICD_ID}/",
            data={"semantic_description": "A" * 10001},
            format="json",
        )
        req.auth_context = _make_auth_context()

        view = IcdViewSet.as_view({"patch": "partial_update"})

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_user"):
                with patch(
                    "rest_api.icd_views.update_icd",
                    side_effect=ValueError(
                        "ICD update payload failed syntax validation: "
                        "[\"Field 'semantic_description' exceeds maximum length "
                        "of 10000 characters (got 10001)\"]"
                    ),
                ):
                    response = view(req, pk=str(FAKE_ICD_ID))

        assert response.status_code == 400
        assert response.data["error"]["code"] == "VALIDATION_ERROR"
        assert "semantic_description" in response.data["error"]["message"]


@pytest.mark.django_db
class TestIcdWriteResponsesCarryStatus:
    """Epic #934 WS1: create/update must project the ``status`` system attribute.

    ``list``/``retrieve`` and every MCP ``icd.*`` response already carry
    ``status``; the write responses omitted it, so a REST create/update
    round-trip lost a visible system attribute the transport contract promises.
    """

    def test_create_success_includes_status(self) -> None:
        factory = APIRequestFactory()
        req = factory.post(
            "/api/v1/icds/",
            data={
                "name": "My ICD",
                "workspace_id": str(uuid.uuid4()),
                "source_element_id": str(uuid.uuid4()),
                "target_element_id": str(uuid.uuid4()),
                "semantic_description": "short",
            },
            format="json",
        )
        req.auth_context = _make_auth_context()

        view = IcdViewSet.as_view({"post": "create"})

        fake_icd = MagicMock()
        fake_icd.id = FAKE_ICD_ID
        fake_icd.name = "My ICD"
        fake_icd.workspace_id = uuid.uuid4()
        fake_icd.source_element_id = uuid.uuid4()
        fake_icd.target_element_id = uuid.uuid4()
        fake_icd.created_at = None
        fake_result = MagicMock()
        fake_result.icd = fake_icd
        fake_result.current_version.version_number = 1

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_tenant"), patch("rest_api.icd_views.get_user"):
                with patch(
                    "rest_api.icd_views.create_icd", return_value=fake_result
                ):
                    response = view(req)

        assert response.status_code == 201
        assert isinstance(response.data["status"], str)
        assert response.data["status"]

    def test_partial_update_success_includes_status(self) -> None:
        factory = APIRequestFactory()
        req = factory.patch(
            f"/api/v1/icds/{FAKE_ICD_ID}/",
            data={"semantic_description": "short"},
            format="json",
        )
        req.auth_context = _make_auth_context()

        view = IcdViewSet.as_view({"patch": "partial_update"})

        fake_icd = MagicMock()
        fake_icd.id = FAKE_ICD_ID
        fake_icd.name = "My ICD"
        fake_result = MagicMock()
        fake_result.icd = fake_icd
        fake_result.current_version.version_number = 2
        fake_result.current_version.direction = "unidirectional"

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_user"):
                with patch(
                    "rest_api.icd_views.update_icd", return_value=fake_result
                ):
                    response = view(req, pk=str(FAKE_ICD_ID))

        assert response.status_code == 200
        assert isinstance(response.data["status"], str)
        assert response.data["status"]

    def test_partial_update_forwards_the_name_to_the_service(self) -> None:
        """#2435: ``name`` must reach the DTO instead of being dropped."""
        factory = APIRequestFactory()
        req = factory.patch(
            f"/api/v1/icds/{FAKE_ICD_ID}/",
            data={"name": "Renamed ICD"},
            format="json",
        )
        req.auth_context = _make_auth_context()

        view = IcdViewSet.as_view({"patch": "partial_update"})

        fake_icd = MagicMock()
        fake_icd.id = FAKE_ICD_ID
        fake_icd.name = "Renamed ICD"
        fake_result = MagicMock()
        fake_result.icd = fake_icd
        fake_result.current_version.version_number = 2

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_user"):
                with patch(
                    "rest_api.icd_views.update_icd", return_value=fake_result
                ) as updater:
                    response = view(req, pk=str(FAKE_ICD_ID))

        assert response.status_code == 200
        assert updater.call_args.kwargs["payload"].name == "Renamed ICD"
        assert response.data["name"] == "Renamed ICD"


@pytest.mark.django_db
class TestIcdPartialUpdateForwardsName:
    """#2435: a PATCHed ``name`` reaches the service and comes back renamed."""

    def test_partial_update_forwards_name_and_returns_the_new_name(self) -> None:
        factory = APIRequestFactory()
        req = factory.patch(
            f"/api/v1/icds/{FAKE_ICD_ID}/",
            data={"name": "Renamed ICD"},
            format="json",
        )
        req.auth_context = _make_auth_context()

        view = IcdViewSet.as_view({"patch": "partial_update"})

        fake_icd = MagicMock()
        fake_icd.id = FAKE_ICD_ID
        fake_icd.name = "Renamed ICD"
        fake_result = MagicMock()
        fake_result.icd = fake_icd
        fake_result.current_version.version_number = 2
        fake_result.current_version.direction = "unidirectional"

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_user"):
                with patch(
                    "rest_api.icd_views.update_icd", return_value=fake_result
                ) as service:
                    response = view(req, pk=str(FAKE_ICD_ID))

        assert response.status_code == 200
        assert response.data["name"] == "Renamed ICD"
        assert service.call_args.kwargs["payload"].name == "Renamed ICD"


class TestIcdViewSetErrorMessageMasking:
    """SA-03 / issue #697 (CWE-209): typed handlers must not forward arbitrary
    exception text.

    The P0 sweep (commit 2069e2e1) only covered this module's bare
    ``except Exception`` handlers via ``_internal_error``. The *typed* handlers
    kept doing ``message=str(exc)``, and ``except ValueError`` /
    ``except <Model>.DoesNotExist`` catch far more than the hand-authored
    domain errors they were written for — every ``ValueError`` subclass raised
    anywhere inside the handler body lands there too.

    The rule is now an explicit exact-type allow-list (``_CLIENT_SAFE_EXCEPTIONS``),
    so these tests pin both halves of it: authored domain messages still reach
    the client (the #104 contract above depends on that), foreign ones do not.
    """

    def _similar_request(self):
        factory = APIRequestFactory()
        req = factory.get(f"/api/v1/icds/{FAKE_ICD_ID}/similar/")
        req.auth_context = _make_auth_context()
        return req

    def _call_similar(self, side_effect):
        req = self._similar_request()
        view = IcdViewSet.as_view({"get": "similar"})
        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            # T-A2-8: ``similar`` resolves the workspace scope off the ICD row
            # before delegating, so the row lookup is stubbed alongside the
            # service under test (no database in this module).
            with patch(
                "rest_api.icd_views.get_icd",
                return_value=MagicMock(workspace_id=uuid.uuid4()),
            ):
                with patch(
                    "rest_api.icd_views.find_similar_icds", side_effect=side_effect
                ):
                    return view(req, pk=str(FAKE_ICD_ID))

    def test_authored_value_error_is_still_forwarded(self) -> None:
        """The allow-list must not regress the #104 validation-feedback contract."""
        response = self._call_similar(
            ValueError("ICD has no embedding — similarity search not possible")
        )

        assert response.status_code == 400
        assert response.data["error"]["code"] == "VALIDATION_ERROR"
        assert "no embedding" in response.data["error"]["message"]

    def test_value_error_subclass_is_masked(self) -> None:
        """A ValueError *subclass* is not a domain error — mask it.

        ``json.JSONDecodeError`` is the realistic case: it carries the raw
        document it failed on.
        """
        import json

        response = self._call_similar(
            json.JSONDecodeError("Expecting value", '{"secret": "internal"}', 0)
        )

        assert response.status_code == 400
        assert response.data["error"]["code"] == "VALIDATION_ERROR"
        assert "secret" not in response.data["error"]["message"]
        assert "Expecting value" not in response.data["error"]["message"]

    def test_pgvector_unavailable_message_is_masked(self) -> None:
        """503 must not name the backing technology (CWE-209).

        Status code and error code are unchanged — only the free-text detail is
        withheld, so clients keying off ``error.code`` are unaffected.
        """
        from icd.services import IcdPgVectorUnavailableError

        response = self._call_similar(
            IcdPgVectorUnavailableError(
                "pgvector extension not available — similarity search unavailable"
            )
        )

        assert response.status_code == 503
        assert response.data["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert "pgvector" not in response.data["error"]["message"].lower()


@pytest.mark.django_db
class TestIcdViewSetFreeTextSanitization:
    """SA-20: IcdViewSet now inherits BaseEntityViewSet, so
    FreeTextSanitizationMixin.initial() must reject HTML markup in ICD's
    narrative fields *before* create()/partial_update() run — the same
    guarantee every other entity ViewSet already has (#269 finding 4).
    ``free_text_extra_fields`` is used (rather than a serializer_class)
    because Icd has no dedicated DRF serializer (create()/partial_update()
    hand-build IcdCreateDTO/IcdUpdateDTO).
    """

    _PAYLOAD = "<img src=x onerror=alert(1)>"

    def test_create_rejects_html_markup_in_name(self) -> None:
        factory = APIRequestFactory()
        req = factory.post(
            "/api/v1/icds/",
            data={
                "name": self._PAYLOAD,
                "workspace_id": str(uuid.uuid4()),
                "source_element_id": str(uuid.uuid4()),
                "target_element_id": str(uuid.uuid4()),
                "semantic_description": "harmless",
            },
            format="json",
        )
        req.auth_context = _make_auth_context()

        view = IcdViewSet.as_view({"post": "create"})

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            # create_icd is deliberately NOT given a happy-path return: the
            # guard runs in initial(), before create() is even entered, so a
            # reached create_icd call would prove the bug, not the fix.
            with patch(
                "rest_api.icd_views.create_icd",
                side_effect=AssertionError(
                    "create_icd must not be reached — the free-text guard "
                    "should have rejected the request in initial()"
                ),
            ):
                response = view(req)

        assert response.status_code == 400
        assert response.data["error"]["code"] == "VALIDATION_ERROR"

    def test_create_rejects_html_markup_in_semantic_description(self) -> None:
        factory = APIRequestFactory()
        req = factory.post(
            "/api/v1/icds/",
            data={
                "name": "My ICD",
                "workspace_id": str(uuid.uuid4()),
                "source_element_id": str(uuid.uuid4()),
                "target_element_id": str(uuid.uuid4()),
                "semantic_description": self._PAYLOAD,
            },
            format="json",
        )
        req.auth_context = _make_auth_context()

        view = IcdViewSet.as_view({"post": "create"})

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch(
                "rest_api.icd_views.create_icd",
                side_effect=AssertionError(
                    "create_icd must not be reached — the free-text guard "
                    "should have rejected the request in initial()"
                ),
            ):
                response = view(req)

        assert response.status_code == 400
        assert response.data["error"]["code"] == "VALIDATION_ERROR"

    def test_partial_update_rejects_html_markup_in_semantic_description(self) -> None:
        factory = APIRequestFactory()
        req = factory.patch(
            f"/api/v1/icds/{FAKE_ICD_ID}/",
            data={"semantic_description": self._PAYLOAD},
            format="json",
        )
        req.auth_context = _make_auth_context()

        view = IcdViewSet.as_view({"patch": "partial_update"})

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch(
                "rest_api.icd_views.update_icd",
                side_effect=AssertionError(
                    "update_icd must not be reached — the free-text guard "
                    "should have rejected the request in initial()"
                ),
            ):
                response = view(req, pk=str(FAKE_ICD_ID))

        assert response.status_code == 400
        assert response.data["error"]["code"] == "VALIDATION_ERROR"

    def test_create_with_clean_fields_is_unaffected(self) -> None:
        """No-regression: benign narrative fields still pass the guard."""
        factory = APIRequestFactory()
        req = factory.post(
            "/api/v1/icds/",
            data={
                "name": "My ICD",
                "workspace_id": str(uuid.uuid4()),
                "source_element_id": str(uuid.uuid4()),
                "target_element_id": str(uuid.uuid4()),
                "semantic_description": "short",
            },
            format="json",
        )
        req.auth_context = _make_auth_context()

        view = IcdViewSet.as_view({"post": "create"})

        fake_icd = MagicMock()
        fake_icd.id = FAKE_ICD_ID
        fake_icd.name = "My ICD"
        fake_icd.workspace_id = uuid.uuid4()
        fake_icd.source_element_id = uuid.uuid4()
        fake_icd.target_element_id = uuid.uuid4()
        fake_icd.created_at = None
        fake_result = MagicMock()
        fake_result.icd = fake_icd
        fake_result.current_version.version_number = 1

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_tenant"), patch("rest_api.icd_views.get_user"):
                with patch(
                    "rest_api.icd_views.create_icd", return_value=fake_result
                ):
                    response = view(req)

        assert response.status_code == 201


# ---------------------------------------------------------------------------
# Task 28c-2: the ?version= contract on the parameters endpoints
# ---------------------------------------------------------------------------


class TestParametersVersionParam:
    """Pins the ``?version=`` decision Task 28c-2 had to make.

    ``IcdParameter`` became current-state-only, so ``?version=`` no longer
    selects a live row set. It is honoured from the recorded
    ``parameters_snapshot`` rather than ignored, because ignoring it would
    answer a question about revision N with revision "current"'s data — see
    the module docstring of ``rest_api.icd_views``.
    """

    def _icd(self, current_revision: int = 2):
        from icd.models import Icd

        icd = MagicMock(spec=Icd)
        icd.id = FAKE_ICD_ID
        icd.tenant_id = FAKE_TENANT_ID
        icd.current_revision = current_revision
        return icd

    def _get(self, version: str | None):
        factory = APIRequestFactory()
        path = "/api/v1/icds/%s/parameters/" % FAKE_ICD_ID
        if version is not None:
            path += "?version=%s" % version
        req = factory.get(path)
        req.auth_context = _make_auth_context()
        return req

    def _call_get(self, version, icd, *, history=None, live=()):
        from icd.models import IcdRevision

        view = IcdViewSet.as_view({"get": "parameters"})
        req = self._get(version)
        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_icd", return_value=icd):
                with patch(
                    "rest_api.icd_views.IcdRevision.from_icd",
                    return_value=IcdRevision(
                        icd_id=icd.id, version_number=icd.current_revision
                    ),
                ):
                    with patch(
                        "rest_api.icd_views.get_icd_history",
                        return_value=history or [],
                    ):
                        with patch(
                            "rest_api.icd_views.list_icd_parameters",
                            return_value=list(live),
                        ):
                            return view(req, pk=str(FAKE_ICD_ID))

    def test_current_revision_serves_the_live_rows(self) -> None:
        param = MagicMock()
        param.id = uuid.uuid4()
        param.icd_id = FAKE_ICD_ID
        param.name = "voltage"
        param.description = ""
        param.unit = "V"
        param.data_type = "float"
        param.direction = "input"
        param.min_value = None
        param.max_value = None
        param.nominal_value = ""
        param.tolerance = ""
        param.ordering = 0
        param.created_at = None
        param.modified_at = None

        response = self._call_get(None, self._icd(), live=[param])

        assert response.status_code == 200
        body = response.data["results"] if "results" in response.data else response.data
        assert [p["name"] for p in body] == ["voltage"]
        assert body[0]["id"] == str(param.id)

    def test_historical_revision_serves_the_recorded_snapshot(self) -> None:
        from icd.models import IcdRevision

        historical = IcdRevision(
            icd_id=FAKE_ICD_ID,
            version_number=1,
            parameters_snapshot=[{"name": "voltage", "unit": "V", "ordering": 0}],
            parameters_captured=True,
        )

        response = self._call_get("1", self._icd(), history=[historical])

        assert response.status_code == 200
        body = response.data["results"] if "results" in response.data else response.data
        assert [p["name"] for p in body] == ["voltage"]
        # A snapshot entry is a recorded value, not an addressable row.
        assert body[0]["id"] is None

    def test_revision_without_a_recorded_snapshot_is_404_not_an_empty_list(self) -> None:
        """A revision written before the cut-over never captured its parameter
        set; answering ``[]`` would be a confident wrong answer."""
        from icd.models import IcdRevision

        historical = IcdRevision(
            icd_id=FAKE_ICD_ID, version_number=1, parameters_captured=False
        )

        response = self._call_get("1", self._icd(), history=[historical])

        assert response.status_code == 404

    def test_unknown_revision_is_404(self) -> None:
        response = self._call_get("99", self._icd(), history=[])

        assert response.status_code == 404

    def test_non_integer_version_is_400_not_500(self) -> None:
        response = self._call_get("not-a-number", self._icd())

        assert response.status_code == 400

    def test_post_to_a_historical_revision_is_rejected(self) -> None:
        factory = APIRequestFactory()
        req = factory.post(
            "/api/v1/icds/%s/parameters/" % FAKE_ICD_ID,
            data={"name": "voltage", "version": 1},
            format="json",
        )
        req.auth_context = _make_auth_context()
        view = IcdViewSet.as_view({"post": "parameters"})

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_icd", return_value=self._icd()):
                with patch("rest_api.icd_views.create_icd_parameter") as create:
                    response = view(req, pk=str(FAKE_ICD_ID))

        assert response.status_code == 400
        assert response.data["error"]["code"] == "VALIDATION_ERROR"
        create.assert_not_called()


# ---------------------------------------------------------------------------
# Datenmodell-Konsolidierung Task 29 (Milestone M5): versions/diff unified
# onto the generic ArtifactDiffService, replacing the hand-rolled dispatch
# against icd.services.get_icd_history / a fixed six-field DBC comparison.
# ---------------------------------------------------------------------------


class TestIcdViewSetVersionsAndDiff:
    def _icd(self, artifact_id=None, current_revision: int = 2):
        from icd.models import Icd

        icd = MagicMock(spec=Icd)
        icd.id = FAKE_ICD_ID
        icd.tenant_id = FAKE_TENANT_ID
        icd.artifact_id = artifact_id or uuid.uuid4()
        icd.current_revision = current_revision
        return icd

    def test_versions_delegates_to_the_generic_service(self) -> None:
        factory = APIRequestFactory()
        req = factory.get("/api/v1/icds/%s/versions/" % FAKE_ICD_ID)
        req.auth_context = _make_auth_context()

        icd = self._icd()
        expected = [{"version": 0, "label": "Creation baseline"}]

        view = IcdViewSet.as_view({"get": "versions"})

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_icd", return_value=icd):
                with patch("rest_api.icd_views.ArtifactDiffService") as svc_cls:
                    svc_cls.return_value.list_versions.return_value = expected
                    response = view(req, pk=str(FAKE_ICD_ID))

        assert response.status_code == 200
        assert response.data == expected
        svc_cls.return_value.list_versions.assert_called_once_with(
            icd.artifact_id, req.auth_context
        )

    def test_diff_delegates_to_the_generic_service(self) -> None:
        factory = APIRequestFactory()
        req = factory.get(
            "/api/v1/icds/%s/diff/?from_version=1&to_version=2" % FAKE_ICD_ID
        )
        req.query_params = {"from_version": "1", "to_version": "2"}
        req.auth_context = _make_auth_context()

        icd = self._icd()
        diff_result = {
            "from_version": 1,
            "to_version": 2,
            "entity_type": "Icd",
            "fields": [
                {"name": "name", "status": "unchanged", "from": "x", "to": "x"}
            ],
        }

        view = IcdViewSet.as_view({"get": "diff"})

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_icd", return_value=icd):
                with patch("rest_api.icd_views.ArtifactDiffService") as svc_cls:
                    svc_cls.return_value.diff.return_value = diff_result
                    response = view(req, pk=str(FAKE_ICD_ID))

        assert response.status_code == 200
        assert response.data == diff_result
        svc_cls.return_value.diff.assert_called_once_with(
            artifact_id=icd.artifact_id,
            from_version=1,
            to_version=2,
            ctx=req.auth_context,
        )

    def test_diff_returns_404_when_service_raises_not_found(self) -> None:
        from application.base import NotFoundError

        factory = APIRequestFactory()
        req = factory.get("/api/v1/icds/%s/diff/" % FAKE_ICD_ID)
        req.query_params = {}
        req.auth_context = _make_auth_context()

        icd = self._icd()

        view = IcdViewSet.as_view({"get": "diff"})

        with patch(
            "rest_api.icd_views.get_auth_context", return_value=req.auth_context
        ):
            with patch("rest_api.icd_views.get_icd", return_value=icd):
                with patch("rest_api.icd_views.ArtifactDiffService") as svc_cls:
                    svc_cls.return_value.diff.side_effect = NotFoundError(
                        "Version 99 not available"
                    )
                    response = view(req, pk=str(FAKE_ICD_ID))

        assert response.status_code == 404


# ---------------------------------------------------------------------------
# Epic #934 WS1 / REQ-L2-AS-037 -- Icd attribute binding (spec section 9:
# "Icd ohne Attribut-Anbindung"). Drives the real ViewSet -> IcdManager ->
# Artifact stack, no service mocking.
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestIcdCustomFieldsRoundTrip:
    """custom_fields must persist on the backing Artifact and read back."""

    @staticmethod
    def _env():
        from persistence.models import Tenant, User, Workspace
        from persistence.tenancy import TenantContext

        suffix = uuid.uuid4().hex[:8]
        tenant = Tenant.objects.create(
            name=f"ICD-CF-{suffix}", slug=f"icd-cf-{suffix}"
        )
        TenantContext.set_tenant(tenant.id)
        workspace = Workspace.objects.create(
            tenant=tenant, name="ICD WS", preset={"name": "standard"}
        )
        user = User.objects.create(
            username=f"icd-cf-{suffix}",
            email=f"icd-cf-{suffix}@t.test",
            tenant=tenant,
        )
        return tenant, workspace, user

    @staticmethod
    def _element(tenant, workspace, title):
        from persistence.models import ArchitectureElement, Artifact

        artifact = Artifact.objects.create(
            artifact_type="ArchitectureElement",
            tenant=tenant,
            workspace_id=workspace.id,
        )
        return ArchitectureElement.objects.create(
            tenant=tenant,
            artifact=artifact,
            title=title,
            element_type="block",
        )

    @staticmethod
    def _auth_ctx(tenant, user):
        from auth_tenancy.context import AuthContext, AuthMethod

        return AuthContext(
            user_id=user.id,
            tenant_id=tenant.id,
            active_roles=("admin",),
            auth_method=AuthMethod.BEARER_TOKEN,
        )

    @classmethod
    def _create_icd(cls, factory, workspace, ctx, source, target, custom_fields):
        req = factory.post(
            "/api/v1/icds/",
            data={
                "name": "CF ICD",
                "workspace_id": str(workspace.id),
                "source_element_id": str(source.id),
                "target_element_id": str(target.id),
                "custom_fields": custom_fields,
            },
            format="json",
        )
        req.auth_context = ctx
        return IcdViewSet.as_view({"post": "create"})(req)

    def test_create_persists_custom_fields_and_retrieve_returns_them(self):
        from persistence.tenancy import TenantContext

        tenant, workspace, user = self._env()
        try:
            source = self._element(tenant, workspace, "src")
            target = self._element(tenant, workspace, "tgt")
            ctx = self._auth_ctx(tenant, user)
            factory = APIRequestFactory()

            created = self._create_icd(
                factory, workspace, ctx, source, target, {"owner": "alice", "sprint": 7}
            )
            assert created.status_code == 201, created.data
            assert created.data["custom_fields"] == {"owner": "alice", "sprint": 7}

            get_req = factory.get(f"/api/v1/icds/{created.data['id']}/")
            get_req.auth_context = ctx
            fetched = IcdViewSet.as_view({"get": "retrieve"})(
                get_req, pk=created.data["id"]
            )
            assert fetched.status_code == 200, fetched.data
            assert fetched.data["custom_fields"] == {"owner": "alice", "sprint": 7}
        finally:
            TenantContext.clear_tenant()

    def test_patch_replaces_and_unrelated_patch_preserves_custom_fields(self):
        from persistence.tenancy import TenantContext

        tenant, workspace, user = self._env()
        try:
            source = self._element(tenant, workspace, "src")
            target = self._element(tenant, workspace, "tgt")
            ctx = self._auth_ctx(tenant, user)
            factory = APIRequestFactory()

            created = self._create_icd(
                factory, workspace, ctx, source, target, {"owner": "alice"}
            )
            assert created.status_code == 201, created.data
            icd_id = created.data["id"]

            patch_req = factory.patch(
                f"/api/v1/icds/{icd_id}/",
                data={"custom_fields": {"owner": "bob", "reviewed": True}},
                format="json",
            )
            patch_req.auth_context = ctx
            patched = IcdViewSet.as_view({"patch": "partial_update"})(
                patch_req, pk=icd_id
            )
            assert patched.status_code == 200, patched.data
            assert patched.data["custom_fields"] == {"owner": "bob", "reviewed": True}

            # An unrelated PATCH must not wipe the stored map.
            unrelated_req = factory.patch(
                f"/api/v1/icds/{icd_id}/",
                data={"semantic_description": "unrelated edit"},
                format="json",
            )
            unrelated_req.auth_context = ctx
            unrelated = IcdViewSet.as_view({"patch": "partial_update"})(
                unrelated_req, pk=icd_id
            )
            assert unrelated.status_code == 200, unrelated.data

            get_req = factory.get(f"/api/v1/icds/{icd_id}/")
            get_req.auth_context = ctx
            fetched = IcdViewSet.as_view({"get": "retrieve"})(get_req, pk=icd_id)
            assert fetched.data["custom_fields"] == {"owner": "bob", "reviewed": True}
        finally:
            TenantContext.clear_tenant()

"""REST surface for reaction rules (SPEC-reaction-rules 6.7).

Covers the role matrix per route (workspace admin vs tenant admin vs editor
vs viewer), the validation report, the non-persisting dry run (including the
``RuleBlocked`` outcome and item-level read hiding), capabilities with the
fallback for un-bootstrapped types, job listing/control and the rule protocol.
"""
from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest
from rest_framework.test import APIClient

from auth_tenancy.models import (
    ROLE_ADMIN,
    ROLE_EDITOR,
    ROLE_VIEWER,
    ItemPermission,
    TenantRole,
    UserRole,
)
from auth_tenancy.services.authentication import (
    generate_api_key_plaintext,
    hash_api_key,
)
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import (
    Artifact,
    ReactionJob,
    ReactionRule,
    Requirement,
    Tenant,
    User,
    Workspace,
)

pytestmark = pytest.mark.django_db

COLLECTION = "/api/v1/reaction-rules/"
_PASSWORD = "hunter2pass"


@contextmanager
def _tenant(tenant: Tenant):
    set_request_tenant(tenant.id)
    try:
        yield
    finally:
        clear_request_tenant()


def _user_and_client(
    tenant: Tenant,
    workspace: Workspace | None,
    role: str | None,
    *,
    tenant_admin: bool = False,
) -> tuple[User, APIClient]:
    suffix = uuid.uuid4().hex[:8]
    user = User.objects.create(
        username=f"rr-{suffix}",
        email=f"rr-{suffix}@t.test",
        tenant=tenant,
    )
    user.set_password(_PASSWORD)
    user.save(update_fields=["password"])
    with _tenant(tenant):
        if workspace is not None and role is not None:
            UserRole.objects.create(
                tenant=tenant, user=user, workspace=workspace, role=role
            )
        if tenant_admin:
            TenantRole.objects.create(tenant=tenant, user=user, role="admin")
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": _PASSWORD},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return user, client


def _user_client(
    tenant: Tenant,
    workspace: Workspace | None,
    role: str | None,
    *,
    tenant_admin: bool = False,
) -> APIClient:
    return _user_and_client(
        tenant, workspace, role, tenant_admin=tenant_admin
    )[1]


def _api_key_for(user: User, tenant: Tenant, workspace_ids: list[str]) -> APIClient:
    from auth_tenancy.models import ApiKey

    plaintext = generate_api_key_plaintext()
    with _tenant(tenant):
        ApiKey.unscoped.create(
            tenant=tenant,
            user=user,
            name=f"rr-fenced-{uuid.uuid4().hex[:6]}",
            key_hash=hash_api_key(plaintext),
            workspace_ids=workspace_ids,
        )
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {plaintext}")
    return client


@pytest.fixture
def env(tenant: Tenant, workspace: Workspace, authed_client: APIClient):
    with _tenant(tenant):
        other = Workspace.objects.create(
            tenant=tenant, name="Other RR WS", preset={"name": "standard"}
        )
    return {
        "tenant": tenant,
        "ws": workspace,
        "other": other,
        "admin": authed_client,
    }


def _payload(workspace: Workspace | None, **overrides) -> dict:
    body = {
        "workspace_id": str(workspace.id) if workspace is not None else None,
        "key": f"rule-{uuid.uuid4().hex[:6]}",
        "name": "Rule",
        "item_type": "Requirement",
        "active": True,
        "order": 10,
        "trigger": {"kind": "attributes_changed", "fields": ["description"]},
        "condition": "",
        "actions": [
            {"type": "set_value", "attribute": "title", "expression": '"computed"'}
        ],
        "matrices": {},
    }
    body.update(overrides)
    return body


def _create(client: APIClient, workspace: Workspace | None, **overrides):
    return client.post(COLLECTION, _payload(workspace, **overrides), format="json")


def _requirement(tenant: Tenant, workspace: Workspace, **fields) -> Requirement:
    with _tenant(tenant):
        artifact = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="Requirement",
            custom_fields={"a": 1},
        )
        return Requirement.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact=artifact,
            title=fields.pop("title", "Item"),
            description=fields.pop("description", "old"),
            **fields,
        )


# ---------------------------------------------------------------------------
# CRUD + role gates
# ---------------------------------------------------------------------------


def test_crud_roundtrip_for_workspace_rule(env):
    admin = env["admin"]
    created = _create(admin, env["ws"])
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["workspace_id"] == str(env["ws"].id)
    assert body["key"].startswith("rule-")
    assert body["version"] == 1
    rule_id = body["id"]

    listed = admin.get(COLLECTION, {"workspace_id": str(env["ws"].id)})
    assert listed.status_code == 200, listed.content
    assert [row["id"] for row in listed.json()["results"]] == [rule_id]

    fetched = admin.get(f"{COLLECTION}{rule_id}/")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == rule_id

    patched = admin.patch(
        f"{COLLECTION}{rule_id}/", {"name": "Renamed"}, format="json"
    )
    assert patched.status_code == 200, patched.content
    assert patched.json()["name"] == "Renamed"
    assert patched.json()["version"] == 2

    deleted = admin.delete(f"{COLLECTION}{rule_id}/")
    assert deleted.status_code == 204
    assert admin.get(f"{COLLECTION}{rule_id}/").status_code == 404


def test_workspace_admin_cannot_create_or_update_tenant_wide_rule(env):
    admin = env["admin"]
    denied = _create(admin, None)
    assert denied.status_code == 403, denied.content

    own = _create(admin, env["ws"]).json()
    to_tenant_wide = admin.patch(
        f"{COLLECTION}{own['id']}/", {"workspace_id": None}, format="json"
    )
    assert to_tenant_wide.status_code == 403, to_tenant_wide.content
    with _tenant(env["tenant"]):
        assert ReactionRule.objects.get(id=own["id"]).workspace_id == env["ws"].id

    to_other = admin.patch(
        f"{COLLECTION}{own['id']}/",
        {"workspace_id": str(env["other"].id)},
        format="json",
    )
    assert to_other.status_code == 403, to_other.content


def test_tenant_admin_can_create_tenant_wide_rule(env):
    tenant_admin = _user_client(
        env["tenant"], None, None, tenant_admin=True
    )
    response = _create(tenant_admin, None)
    assert response.status_code == 201, response.content
    assert response.json()["workspace_id"] is None


def test_workspace_admin_cannot_write_foreign_workspace(env):
    admin = env["admin"]
    denied = _create(admin, env["other"])
    assert denied.status_code == 403, denied.content
    with _tenant(env["tenant"]):
        assert not ReactionRule.objects.filter(
            workspace_id=env["other"].id
        ).exists()

    foreign_admin = _user_client(env["tenant"], env["other"], ROLE_ADMIN)
    foreign_rule = _create(foreign_admin, env["other"]).json()
    assert (
        admin.patch(
            f"{COLLECTION}{foreign_rule['id']}/",
            {"name": "hijack"},
            format="json",
        ).status_code
        == 403
    )
    assert admin.delete(f"{COLLECTION}{foreign_rule['id']}/").status_code == 403
    assert admin.get(f"{COLLECTION}{foreign_rule['id']}/").status_code == 403


def test_editor_reads_rules_but_cannot_write(env):
    rule = _create(env["admin"], env["ws"]).json()
    editor = _user_client(env["tenant"], env["ws"], ROLE_EDITOR)

    listed = editor.get(COLLECTION)
    assert listed.status_code == 200, listed.content
    assert listed.json()["count"] == 1
    assert editor.get(f"{COLLECTION}{rule['id']}/").status_code == 200

    assert _create(editor, env["ws"]).status_code == 403
    assert (
        editor.patch(
            f"{COLLECTION}{rule['id']}/", {"name": "x"}, format="json"
        ).status_code
        == 403
    )
    assert editor.delete(f"{COLLECTION}{rule['id']}/").status_code == 403


def test_viewer_cannot_read_rules(env):
    rule = _create(env["admin"], env["ws"]).json()
    viewer = _user_client(env["tenant"], env["ws"], ROLE_VIEWER)
    assert viewer.get(COLLECTION).status_code == 403
    assert viewer.get(f"{COLLECTION}{rule['id']}/").status_code == 403
    assert viewer.get(
        f"{COLLECTION}capabilities/",
        {"workspace_id": str(env["ws"].id), "item_type": "Requirement"},
    ).status_code == 403


def test_fenced_api_key_only_sees_its_workspace(env):
    tenant = env["tenant"]
    with _tenant(tenant):
        admin_user = User.objects.create(
            username=f"rr-fence-{uuid.uuid4().hex[:6]}",
            email=f"rr-fence-{uuid.uuid4().hex[:6]}@t.test",
            tenant=tenant,
        )
        for ws in (env["ws"], env["other"]):
            UserRole.objects.create(
                tenant=tenant, user=admin_user, workspace=ws, role=ROLE_ADMIN
            )
        plaintext = generate_api_key_plaintext()
        from auth_tenancy.models import ApiKey

        ApiKey.unscoped.create(
            tenant=tenant,
            user=admin_user,
            name="rr-fenced",
            key_hash=hash_api_key(plaintext),
            workspace_ids=[str(env["ws"].id)],
        )
        allowed = ReactionRule.objects.create(
            tenant=tenant,
            workspace=env["ws"],
            key="fence-a",
            name="A",
            item_type="Requirement",
            trigger={"kind": "attributes_changed", "fields": ["description"]},
            actions=[{"type": "warn", "text": "w"}],
        )
        hidden = ReactionRule.objects.create(
            tenant=tenant,
            workspace=env["other"],
            key="fence-b",
            name="B",
            item_type="Requirement",
            trigger={"kind": "attributes_changed", "fields": ["description"]},
            actions=[{"type": "warn", "text": "w"}],
        )
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {plaintext}")
    listed = client.get(COLLECTION)
    assert listed.status_code == 200, listed.content
    ids = {row["id"] for row in listed.json()["results"]}
    assert ids == {str(allowed.id)}
    assert str(hidden.id) not in ids
    assert client.get(f"{COLLECTION}{allowed.id}/").status_code == 200
    assert client.get(f"{COLLECTION}{hidden.id}/").status_code == 403
    assert (
        client.get(COLLECTION, {"workspace_id": str(env["other"].id)}).status_code
        == 403
    )


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------


def test_validate_reports_cycle_and_workspace_issues(env):
    tenant_admin = _user_client(env["tenant"], None, None, tenant_admin=True)
    first = _create(
        env["admin"],
        env["ws"],
        key="cycle-1",
        trigger={"kind": "attributes_changed", "fields": ["description"]},
        actions=[
            {
                "type": "set_value",
                "attribute": "title",
                "expression": "description",
            }
        ],
    )
    assert first.status_code == 201, first.content

    cycle_resp = env["admin"].post(
        f"{COLLECTION}validate/",
        _payload(
            env["ws"],
            key="cycle-2",
            trigger={"kind": "attributes_changed", "fields": ["title"]},
            actions=[
                {
                    "type": "set_value",
                    "attribute": "description",
                    "expression": "title",
                }
            ],
        ),
        format="json",
    )
    assert cycle_resp.status_code == 200, cycle_resp.content
    report = cycle_resp.json()
    assert report["errors"][0]["code"] == "RULE_CYCLE"
    assert report["cycle"]

    issue_resp = tenant_admin.post(
        f"{COLLECTION}validate/",
        _payload(
            None,
            key="transition-1",
            trigger={"kind": "transition", "to": ["ghost-state"]},
            actions=[{"type": "warn", "text": "hello"}],
        ),
        format="json",
    )
    assert issue_resp.status_code == 200, issue_resp.content
    issues = issue_resp.json()["workspace_issues"]
    assert any(
        issue["workspace_id"] == str(env["ws"].id)
        and issue["state"] == "ghost-state"
        for issue in issues
    )


# ---------------------------------------------------------------------------
# dry run
# ---------------------------------------------------------------------------


def test_dry_run_returns_changes_without_persisting(env):
    rule = _create(env["admin"], env["ws"]).json()
    item = _requirement(env["tenant"], env["ws"])
    with _tenant(env["tenant"]):
        before = Requirement.objects.get(id=item.id).title

    response = env["admin"].post(
        f"{COLLECTION}{rule['id']}/dry-run/",
        {"item_id": str(item.id)},
        format="json",
    )
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["changes"]["title"] == "computed"
    with _tenant(env["tenant"]):
        assert Requirement.objects.get(id=item.id).title == before
        artifact = Artifact.objects.get(id=item.artifact_id)
        assert artifact.custom_fields == {"a": 1}
        assert not ReactionJob.objects.exists()


def test_dry_run_reports_a_blocked_rule_as_outcome(env):
    rule = _create(
        env["admin"],
        env["ws"],
        key="blocker",
        trigger={"kind": "attributes_changed", "fields": ["description"]},
        actions=[{"type": "block", "text": "no changes allowed"}],
    ).json()
    item = _requirement(env["tenant"], env["ws"])
    response = env["admin"].post(
        f"{COLLECTION}{rule['id']}/dry-run/",
        {"item_id": str(item.artifact_id)},
        format="json",
    )
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["blocked"]["rule_name"] == rule["name"]
    with _tenant(env["tenant"]):
        assert Requirement.objects.get(id=item.id).title == "Item"


def test_dry_run_hides_values_for_viewer_and_item_denied_reader(env):
    rule = _create(env["admin"], env["ws"]).json()
    item = _requirement(env["tenant"], env["ws"])
    viewer = _user_client(env["tenant"], env["ws"], ROLE_VIEWER)
    denied = viewer.post(
        f"{COLLECTION}{rule['id']}/dry-run/",
        {"item_id": str(item.id)},
        format="json",
    )
    assert denied.status_code == 403

    # An editor is a valid rule reader, but an explicit item-level deny hides
    # the item (and therefore every computed value) with a 404.
    editor_user = User.objects.create(
        username=f"rr-editor-{uuid.uuid4().hex[:6]}",
        email=f"rr-editor-{uuid.uuid4().hex[:6]}@t.test",
        tenant=env["tenant"],
    )
    editor_user.set_password(_PASSWORD)
    editor_user.save(update_fields=["password"])
    with _tenant(env["tenant"]):
        UserRole.objects.create(
            tenant=env["tenant"],
            user=editor_user,
            workspace=env["ws"],
            role=ROLE_EDITOR,
        )
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": editor_user.username, "password": _PASSWORD},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    with _tenant(env["tenant"]):
        ItemPermission.objects.create(
            tenant=env["tenant"],
            user=editor_user,
            workspace=env["ws"],
            artifact=None,
            permission_level="none",
        )
    hidden = client.post(
        f"{COLLECTION}{rule['id']}/dry-run/",
        {"item_id": str(item.id)},
        format="json",
    )
    assert hidden.status_code == 404, hidden.content
    assert "changes" not in hidden.json()


# ---------------------------------------------------------------------------
# capabilities
# ---------------------------------------------------------------------------


def test_capabilities_returns_fields_functions_and_link_types(env):
    response = env["admin"].get(
        f"{COLLECTION}capabilities/",
        {"workspace_id": str(env["ws"].id), "item_type": "Requirement"},
    )
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["item_type"] == "Requirement"
    assert "title" in body["fields"]
    assert "sum" in body["functions"]
    assert isinstance(body["link_types"], dict)


def test_capabilities_falls_back_for_unbootstrapped_type(env):
    response = env["admin"].get(
        f"{COLLECTION}capabilities/",
        {"workspace_id": str(env["ws"].id), "item_type": "Diagram"},
    )
    assert response.status_code == 200, response.content
    fields = response.json()["fields"]
    assert fields, "fallback attributes must be exposed for Diagram"
    assert "status" in fields


# ---------------------------------------------------------------------------
# jobs, job actions, recompute, log
# ---------------------------------------------------------------------------


def test_jobs_list_cancel_retry_and_recompute(env):
    rule = _create(env["admin"], env["ws"]).json()
    with _tenant(env["tenant"]):
        job = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=rule["id"],
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["ws"].id,
            item_type="Requirement",
        )
    listed = env["admin"].get(f"{COLLECTION}jobs/")
    assert listed.status_code == 200, listed.content
    assert [row["id"] for row in listed.json()["results"]] == [str(job.id)]

    cancelled = env["admin"].post(f"{COLLECTION}jobs/{job.id}/cancel/")
    assert cancelled.status_code == 200, cancelled.content
    assert cancelled.json()["status"] == "cancelled"

    retried = env["admin"].post(f"{COLLECTION}jobs/{job.id}/retry/")
    assert retried.status_code == 200, retried.content

    recompute = env["admin"].post(
        f"{COLLECTION}recompute/",
        {"workspace_id": str(env["ws"].id), "item_type": "Requirement"},
        format="json",
    )
    assert recompute.status_code == 200, recompute.content
    assert recompute.json()["kind"] == "workspace"


def test_job_actions_deny_viewer_and_foreign_admin(env):
    rule = _create(env["admin"], env["ws"]).json()
    with _tenant(env["tenant"]):
        job = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=rule["id"],
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["ws"].id,
            item_type="Requirement",
        )
    viewer = _user_client(env["tenant"], env["ws"], ROLE_VIEWER)
    assert viewer.get(f"{COLLECTION}jobs/").status_code == 403
    assert viewer.post(f"{COLLECTION}jobs/{job.id}/cancel/").status_code == 403

    foreign_admin = _user_client(env["tenant"], env["other"], ROLE_ADMIN)
    assert foreign_admin.get(f"{COLLECTION}jobs/").json()["count"] == 0
    assert (
        foreign_admin.post(f"{COLLECTION}jobs/{job.id}/cancel/").status_code == 403
    )
    assert (
        foreign_admin.post(
            f"{COLLECTION}recompute/",
            {"workspace_id": str(env["ws"].id), "item_type": "Requirement"},
            format="json",
        ).status_code
        == 403
    )


def test_rule_log_lists_changes_from_audit_log(env, monkeypatch):
    from application.attribute_definition_service import AttributeDefinitionService
    from application.requirement_service import RequirementService
    from attribute_definitions._schema_vocabulary import ATTRIBUTE_DEFAULTS
    from auth_tenancy.context import AuthContext, AuthMethod

    def attr(name, kind="extended", type_="number", **over):
        return {
            **ATTRIBUTE_DEFAULTS,
            "name": name,
            "kind": kind,
            "type": type_,
            "section": "general",
            **over,
        }

    definition = {
        "attributes": [
            attr("a"),
            attr("b"),
            attr("c"),
            attr("title", "core", "text", required=True),
            attr("status", "core", "text", editable="workflow"),
        ],
        "sections": [],
    }
    monkeypatch.setattr(
        AttributeDefinitionService, "resolve", lambda *a, **k: definition
    )
    rule_resp = env["admin"].post(
        COLLECTION,
        _payload(
            env["ws"],
            key="log-rule",
            trigger={"kind": "attributes_changed", "fields": ["a"]},
            actions=[
                {
                    "type": "set_value",
                    "attribute": "b",
                    "expression": "a + 1",
                }
            ],
        ),
        format="json",
    )
    assert rule_resp.status_code == 201, rule_resp.content
    item = _requirement(env["tenant"], env["ws"])
    with _tenant(env["tenant"]):
        user = User.objects.create(
            username=f"rr-writer-{uuid.uuid4().hex[:6]}",
            email=f"rr-writer-{uuid.uuid4().hex[:6]}@t.test",
            tenant=env["tenant"],
        )
        UserRole.objects.create(
            tenant=env["tenant"],
            user=user,
            workspace=env["ws"],
            role=ROLE_ADMIN,
        )
    ctx = AuthContext(
        user_id=user.id,
        tenant_id=env["tenant"].id,
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=env["ws"].id,
    )
    with _tenant(env["tenant"]):
        RequirementService().update_requirement(
            item.id, ctx, custom_fields={"a": 3}, change_reason="test"
        )

    log = env["admin"].get(f"{COLLECTION}log/")
    assert log.status_code == 200, log.content
    rows = log.json()["results"]
    assert any(
        row.get("rule") == "Rule" and row.get("attribute") == "b" for row in rows
    )


# ---------------------------------------------------------------------------
# Fix round 1 — log isolation/ACLs, job policy, dry-run isolation, fence,
# role matrix + schema coverage
# ---------------------------------------------------------------------------


def _orm_rule(
    tenant: Tenant,
    workspace: Workspace | None,
    key: str,
    *,
    name: str | None = None,
    **overrides,
) -> ReactionRule:
    data = {
        "key": key,
        "name": name or key,
        "item_type": "Requirement",
        "active": True,
        "order": 10,
        "trigger": {"kind": "attributes_changed", "fields": ["description"]},
        "condition": "",
        "actions": [
            {"type": "set_value", "attribute": "title", "expression": '"computed"'}
        ],
        "matrices": {},
    }
    data.update(overrides)
    with _tenant(tenant):
        return ReactionRule.objects.create(
            tenant=tenant, workspace=workspace, **data
        )


def _patch_attrs(monkeypatch):
    from application.attribute_definition_service import AttributeDefinitionService
    from attribute_definitions._schema_vocabulary import ATTRIBUTE_DEFAULTS

    def attr(name, kind="extended", type_="number", **over):
        return {
            **ATTRIBUTE_DEFAULTS,
            "name": name,
            "kind": kind,
            "type": type_,
            "section": "general",
            **over,
        }

    definition = {
        "attributes": [
            attr("a"),
            attr("b"),
            attr("c"),
            attr("title", "core", "text", required=True),
            attr("status", "core", "text", editable="workflow"),
        ],
        "sections": [],
    }
    monkeypatch.setattr(
        AttributeDefinitionService, "resolve", lambda *a, **k: definition
    )
    return definition


def _writer_ctx(tenant: Tenant, workspace: Workspace):
    from auth_tenancy.context import AuthContext, AuthMethod

    with _tenant(tenant):
        user = User.objects.create(
            username=f"rr-writer-{uuid.uuid4().hex[:6]}",
            email=f"rr-writer-{uuid.uuid4().hex[:6]}@t.test",
            tenant=tenant,
        )
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_ADMIN
        )
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace.id,
    )


def _emit_protocol(
    env,
    monkeypatch,
    workspace: Workspace,
    *,
    key: str,
    name: str | None = None,
    item: Requirement | None = None,
    field: str = "a",
    value: int = 3,
):
    from application.requirement_service import RequirementService

    _patch_attrs(monkeypatch)
    rule = _orm_rule(
        env["tenant"],
        workspace,
        key,
        name=name or key,
        trigger={"kind": "attributes_changed", "fields": [field]},
        actions=[
            {"type": "set_value", "attribute": "b", "expression": f"{field} + 1"}
        ],
    )
    item = item or _requirement(env["tenant"], workspace)
    ctx = _writer_ctx(env["tenant"], workspace)
    with _tenant(env["tenant"]):
        RequirementService().update_requirement(
            item.id, ctx, custom_fields={field: value}, change_reason="test"
        )
    return rule, item


def _admin_for(env, workspace: Workspace) -> APIClient:
    if workspace.id == env["ws"].id:
        return env["admin"]
    return _user_client(env["tenant"], workspace, ROLE_ADMIN)


# --- I-1 log isolation / item ACLs ----------------------------------------


def test_log_scopes_by_recorded_workspace_including_rule_less_lines(
    env, monkeypatch
):
    from audit.events import AuditableOperationOccurred
    from audit.writer import get_writer

    _rule_a, item_a = _emit_protocol(env, monkeypatch, env["ws"], key="log-a")
    _rule_b, _item_b = _emit_protocol(
        env, monkeypatch, env["other"], key="log-b"
    )
    writer = _writer_ctx(env["tenant"], env["ws"])
    with _tenant(env["tenant"]):
        get_writer().write(
            AuditableOperationOccurred(
                actor=str(writer.user_id),
                actor_type="user",
                op="update",
                entity_type="Requirement",
                entity_id=item_a.id,
                version=None,
                details={
                    "reaction_rules": [
                        {
                            "rule": None,
                            "code": "RULES_DISABLED",
                            "workspace_id": str(env["ws"].id),
                            "artifact_id": str(item_a.artifact_id),
                            "item_id": str(item_a.id),
                        }
                    ],
                    "workspace_id": str(env["ws"].id),
                    "artifact_id": str(item_a.artifact_id),
                },
                ctx={},
            )
        )

    rows_a = _admin_for(env, env["ws"]).get(f"{COLLECTION}log/").json()["results"]
    assert rows_a, rows_a
    assert {row["workspace_id"] for row in rows_a} == {str(env["ws"].id)}
    assert any(row.get("rule") == "log-a" for row in rows_a)
    assert any(row.get("code") == "RULES_DISABLED" for row in rows_a)
    assert not any(row.get("rule") == "log-b" for row in rows_a)

    rows_b = _admin_for(env, env["other"]).get(f"{COLLECTION}log/").json()["results"]
    assert rows_b
    assert {row["workspace_id"] for row in rows_b} == {str(env["other"].id)}
    assert any(row.get("rule") == "log-b" for row in rows_b)
    assert not any(row.get("code") == "RULES_DISABLED" for row in rows_b)


def test_log_keeps_deleted_and_moved_rule_history_on_item_workspace(
    env, monkeypatch
):
    deleted_rule, _deleted_item = _emit_protocol(
        env, monkeypatch, env["ws"], key="deleted-log", name="Deleted Rule"
    )
    moved_rule, _moved_item = _emit_protocol(
        env,
        monkeypatch,
        env["ws"],
        key="moved-log",
        name="Moved Rule",
        field="c",
        value=5,
    )
    # Delete one rule through the API; move the other to workspace B directly.
    deleted = env["admin"].delete(f"{COLLECTION}{deleted_rule.id}/")
    assert deleted.status_code == 204, deleted.content
    with _tenant(env["tenant"]):
        rule_row = ReactionRule.objects.get(id=moved_rule.id)
        rule_row.workspace = env["other"]
        rule_row.save(update_fields=["workspace", "modified_at"])

    rows_a = _admin_for(env, env["ws"]).get(f"{COLLECTION}log/").json()["results"]
    names_a = {(row.get("rule_id"), row.get("rule")) for row in rows_a}
    assert (str(deleted_rule.id), "Deleted Rule") in names_a
    assert (str(moved_rule.id), "Moved Rule") in names_a
    assert {row["workspace_id"] for row in rows_a} == {str(env["ws"].id)}

    rows_b = _admin_for(env, env["other"]).get(f"{COLLECTION}log/").json()["results"]
    assert str(deleted_rule.id) not in {row.get("rule_id") for row in rows_b}
    assert str(moved_rule.id) not in {row.get("rule_id") for row in rows_b}


def test_log_hides_item_denied_artifact_and_unverifiable_entries(
    env, monkeypatch
):
    from audit.events import AuditableOperationOccurred
    from audit.writer import get_writer

    _patch_attrs(monkeypatch)
    rule = _orm_rule(
        env["tenant"],
        env["ws"],
        "acl-log",
        name="ACL Rule",
        trigger={"kind": "attributes_changed", "fields": ["a"]},
        actions=[
            {"type": "set_value", "attribute": "b", "expression": "a + 1"}
        ],
    )
    from application.requirement_service import RequirementService

    item1 = _requirement(env["tenant"], env["ws"])
    item2 = _requirement(env["tenant"], env["ws"])
    ctx = _writer_ctx(env["tenant"], env["ws"])
    with _tenant(env["tenant"]):
        RequirementService().update_requirement(
            item1.id, ctx, custom_fields={"a": 3}, change_reason="test"
        )
        RequirementService().update_requirement(
            item2.id, ctx, custom_fields={"a": 4}, change_reason="test"
        )
        # A legacy-ish entry whose workspace cannot be resolved must be dropped.
        get_writer().write(
            AuditableOperationOccurred(
                actor=str(ctx.user_id),
                actor_type="user",
                op="update",
                entity_type="Requirement",
                entity_id=uuid.uuid4(),
                version=None,
                details={
                    "reaction_rules": [
                        {"rule": "Orphan", "code": "ORPHAN", "detail": "unknown"}
                    ]
                },
                ctx={},
            )
        )

    editor_user, editor = _user_and_client(
        env["tenant"], env["ws"], ROLE_EDITOR
    )
    with _tenant(env["tenant"]):
        ItemPermission.objects.create(
            tenant=env["tenant"],
            user=editor_user,
            workspace=env["ws"],
            artifact_id=item1.artifact_id,
            permission_level="none",
        )

    admin_rows = env["admin"].get(f"{COLLECTION}log/").json()["results"]
    assert {row["item_id"] for row in admin_rows if row.get("rule_id") == str(rule.id)} == {
        str(item1.id),
        str(item2.id),
    }
    assert not any(row.get("code") == "ORPHAN" for row in admin_rows)
    # Rule-less line filter: an unknown item/workspace must fail closed.
    editor_rows = editor.get(f"{COLLECTION}log/").json()["results"]
    item_ids = {row["item_id"] for row in editor_rows}
    assert str(item2.id) in item_ids
    assert str(item1.id) not in item_ids
    assert not any(row.get("code") == "ORPHAN" for row in editor_rows)


# --- I-2 job/recompute role policy ----------------------------------------


def test_job_actions_and_recompute_follow_rule_scope_policy(env):
    ws_rule = _orm_rule(env["tenant"], env["ws"], "job-ws")
    tenant_rule = _orm_rule(env["tenant"], None, "job-tenant")
    with _tenant(env["tenant"]):
        ws_job = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=ws_rule.id,
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["ws"].id,
            item_type="Requirement",
        )
        tenant_job = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=tenant_rule.id,
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["ws"].id,
            item_type="Requirement",
        )
    editor_user, editor = _user_and_client(env["tenant"], env["ws"], ROLE_EDITOR)
    viewer = _user_client(env["tenant"], env["ws"], ROLE_VIEWER)
    tenant_admin = _user_client(
        env["tenant"], None, None, tenant_admin=True
    )
    admin_b = _user_client(env["tenant"], env["other"], ROLE_ADMIN)

    def expect_allowed(client, method, url, **kwargs):
        response = getattr(client, method)(url, **kwargs)
        assert response.status_code == 200, (url, response.content)

    def expect_denied(client, method, url, **kwargs):
        response = getattr(client, method)(url, **kwargs)
        assert response.status_code == 403, (url, response.content)

    # Workspace rule job: only admin of exactly that workspace.
    for action in ("cancel", "retry"):
        url = f"{COLLECTION}jobs/{ws_job.id}/{action}/"
        expect_allowed(env["admin"], "post", url)
        expect_denied(editor, "post", url)
        expect_denied(viewer, "post", url)
        expect_denied(tenant_admin, "post", url)
        expect_denied(admin_b, "post", url)

    # Tenant-wide rule job: strict (unfenced) tenant admin only.
    for action in ("cancel", "retry"):
        url = f"{COLLECTION}jobs/{tenant_job.id}/{action}/"
        expect_allowed(tenant_admin, "post", url)
        expect_denied(env["admin"], "post", url)
        expect_denied(editor, "post", url)
        expect_denied(admin_b, "post", url)

    # Job ownership (triggered_by) grants no authority to an editor.
    with _tenant(env["tenant"]):
        owned = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=ws_rule.id,
            triggered_by_id=editor_user.id,
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["ws"].id,
            item_type="Requirement",
        )
    expect_denied(editor, "post", f"{COLLECTION}jobs/{owned.id}/cancel/")
    expect_denied(editor, "post", f"{COLLECTION}jobs/{owned.id}/retry/")

    # Workspace recompute: workspace admin in exactly that workspace only.
    body = {"workspace_id": str(env["ws"].id), "item_type": "Requirement"}
    expect_allowed(env["admin"], "post", f"{COLLECTION}recompute/", data=body, format="json")
    expect_denied(editor, "post", f"{COLLECTION}recompute/", data=body, format="json")
    expect_denied(viewer, "post", f"{COLLECTION}recompute/", data=body, format="json")
    expect_denied(
        tenant_admin, "post", f"{COLLECTION}recompute/", data=body, format="json"
    )
    expect_denied(admin_b, "post", f"{COLLECTION}recompute/", data=body, format="json")


def test_fenced_key_job_actions_and_recompute_respect_fence(env):
    admin_a_user, _admin_a = _user_and_client(
        env["tenant"], env["ws"], ROLE_ADMIN
    )
    with _tenant(env["tenant"]):
        UserRole.objects.create(
            tenant=env["tenant"],
            user=admin_a_user,
            workspace=env["other"],
            role=ROLE_ADMIN,
        )
    fenced = _api_key_for(
        admin_a_user, env["tenant"], [str(env["ws"].id)]
    )
    rule_a = _orm_rule(env["tenant"], env["ws"], "fence-job-a")
    rule_b = _orm_rule(env["tenant"], env["other"], "fence-job-b")
    with _tenant(env["tenant"]):
        job_a = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=rule_a.id,
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["ws"].id,
            item_type="Requirement",
        )
        job_b = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=rule_b.id,
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["other"].id,
            item_type="Requirement",
        )
    for action in ("cancel", "retry"):
        ok = fenced.post(f"{COLLECTION}jobs/{job_a.id}/{action}/")
        assert ok.status_code == 200, ok.content
        denied = fenced.post(f"{COLLECTION}jobs/{job_b.id}/{action}/")
        assert denied.status_code == 403, denied.content
    ok = fenced.post(
        f"{COLLECTION}recompute/",
        {"workspace_id": str(env["ws"].id), "item_type": "Requirement"},
        format="json",
    )
    assert ok.status_code == 200, ok.content
    denied = fenced.post(
        f"{COLLECTION}recompute/",
        {"workspace_id": str(env["other"].id), "item_type": "Requirement"},
        format="json",
    )
    assert denied.status_code == 403, denied.content


# --- I-3 dry-run selected rule / transitions -------------------------------


def test_dry_run_evaluates_only_requested_rule(env):
    setter = _orm_rule(env["tenant"], env["ws"], "selected-set")
    blocker = _orm_rule(
        env["tenant"],
        env["ws"],
        "selected-block",
        name="Blocker",
        actions=[{"type": "block", "text": "blocked!"}],
    )
    item = _requirement(env["tenant"], env["ws"])

    body = env["admin"].post(
        f"{COLLECTION}{setter.id}/dry-run/",
        {"item_id": str(item.id)},
        format="json",
    ).json()
    assert body["changes"]["title"] == "computed"
    assert "blocked" not in body
    assert body.get("warnings", []) == []

    blocked = env["admin"].post(
        f"{COLLECTION}{blocker.id}/dry-run/",
        {"item_id": str(item.id)},
        format="json",
    ).json()
    assert blocked["blocked"]["rule_name"] == "Blocker"
    assert "title" not in blocked.get("changes", {})


def test_dry_run_inactive_or_overridden_rule_never_runs_another(env):
    _orm_rule(env["tenant"], env["ws"], "other-active")
    inactive = _orm_rule(
        env["tenant"],
        env["ws"],
        "inactive",
        active=False,
        actions=[{"type": "warn", "text": "inactive"}],
    )
    tenant_rule = _orm_rule(
        env["tenant"], None, "shared", name="Tenant Shared"
    )
    own_override = _orm_rule(
        env["tenant"],
        env["ws"],
        "shared",
        name="Workspace Override",
        actions=[
            {"type": "set_value", "attribute": "description", "expression": '"own"'}
        ],
    )
    item = _requirement(env["tenant"], env["ws"])

    inactive_body = env["admin"].post(
        f"{COLLECTION}{inactive.id}/dry-run/",
        {"item_id": str(item.id)},
        format="json",
    ).json()
    assert inactive_body["changes"] == {}

    overridden_body = env["admin"].post(
        f"{COLLECTION}{tenant_rule.id}/dry-run/",
        {"item_id": str(item.id)},
        format="json",
    ).json()
    assert overridden_body["changes"] == {}

    own_body = env["admin"].post(
        f"{COLLECTION}{own_override.id}/dry-run/",
        {"item_id": str(item.id)},
        format="json",
    ).json()
    assert own_body["changes"]["description"] == "own"


def test_dry_run_rejects_mismatched_item_type_and_workspace(env):
    rule = _orm_rule(env["tenant"], env["ws"], "mismatch")
    with _tenant(env["tenant"]):
        artifact = Artifact.objects.create(
            tenant=env["tenant"], workspace=env["ws"], artifact_type="Risk"
        )
        from persistence.models import Risk

        risk = Risk.objects.create(
            tenant=env["tenant"],
            artifact=artifact,
            workspace_id=env["ws"].id,
            title="R",
        )
    mismatch = env["admin"].post(
        f"{COLLECTION}{rule.id}/dry-run/",
        {"item_id": str(risk.id)},
        format="json",
    )
    assert mismatch.status_code == 400, mismatch.content
    assert mismatch.json()["error"]["code"] == "VALIDATION_ERROR"

    other_rule = _orm_rule(env["tenant"], env["ws"], "ws-mismatch")
    other_item = _requirement(env["tenant"], env["other"])
    tenant_admin = _user_client(
        env["tenant"], None, None, tenant_admin=True
    )
    ws_mismatch = tenant_admin.post(
        f"{COLLECTION}{other_rule.id}/dry-run/",
        {"item_id": str(other_item.id)},
        format="json",
    )
    assert ws_mismatch.status_code == 400, ws_mismatch.content


def test_dry_run_transition_covers_all_targets_and_validates_to_state(env):
    rule = _orm_rule(
        env["tenant"],
        env["ws"],
        "transition",
        name="Transition Rule",
        trigger={
            "kind": "transition",
            "to": ["approved", "rejected"],
            "from": ["draft"],
        },
        actions=[{"type": "warn", "text": "state moved"}],
    )
    item = _requirement(env["tenant"], env["ws"])
    all_targets = env["admin"].post(
        f"{COLLECTION}{rule.id}/dry-run/",
        {"item_id": str(item.id)},
        format="json",
    )
    assert all_targets.status_code == 200, all_targets.content
    body = all_targets.json()
    assert body["to_states"] == ["approved", "rejected"]
    assert set(body["outcomes"]) == {"approved", "rejected"}
    for state in ("approved", "rejected"):
        outcome = body["outcomes"][state]
        assert any(
            warning["rule"] == "Transition Rule"
            and warning["detail"] == "state moved"
            for warning in outcome["warnings"]
        )

    explicit = env["admin"].post(
        f"{COLLECTION}{rule.id}/dry-run/",
        {"item_id": str(item.id), "to_state": "rejected"},
        format="json",
    )
    assert explicit.status_code == 200, explicit.content
    assert "outcomes" not in explicit.json()
    assert any(
        warning["detail"] == "state moved"
        for warning in explicit.json()["warnings"]
    )

    invalid = env["admin"].post(
        f"{COLLECTION}{rule.id}/dry-run/",
        {"item_id": str(item.id), "to_state": "ghost"},
        format="json",
    )
    assert invalid.status_code == 400, invalid.content

    attr_rule = _orm_rule(env["tenant"], env["ws"], "attributes-kind")
    wrong_kind = env["admin"].post(
        f"{COLLECTION}{attr_rule.id}/dry-run/",
        {"item_id": str(item.id), "to_state": "approved"},
        format="json",
    )
    assert wrong_kind.status_code == 400, wrong_kind.content


# --- I-4 fence on collection create/list ------------------------------------


def test_fenced_key_create_respects_fence_and_tenant_wide_rule_denied(env):
    user, _client_a = _user_and_client(env["tenant"], env["ws"], ROLE_ADMIN)
    with _tenant(env["tenant"]):
        UserRole.objects.create(
            tenant=env["tenant"], user=user, workspace=env["other"], role=ROLE_ADMIN
        )
    fenced = _api_key_for(user, env["tenant"], [str(env["ws"].id)])
    with _tenant(env["tenant"]):
        count_before = ReactionRule.objects.count()

    in_fence = fenced.post(COLLECTION, _payload(env["ws"]), format="json")
    assert in_fence.status_code == 201, in_fence.content
    assert in_fence.json()["workspace_id"] == str(env["ws"].id)

    out_fence = fenced.post(COLLECTION, _payload(env["other"]), format="json")
    assert out_fence.status_code == 403, out_fence.content

    tenant_wide = fenced.post(COLLECTION, _payload(None), format="json")
    assert tenant_wide.status_code == 403, tenant_wide.content

    qs_tenant = fenced.post(
        f"{COLLECTION}?workspace_id={env['ws'].id}",
        _payload(None),
        format="json",
    )
    assert qs_tenant.status_code == 403, qs_tenant.content
    with _tenant(env["tenant"]):
        assert ReactionRule.objects.count() == count_before + 1
        assert not ReactionRule.objects.filter(
            workspace=env["other"]
        ).exists()
        assert not ReactionRule.objects.filter(workspace__isnull=True).exists()


def test_create_rejects_query_body_workspace_mismatch(env):
    payload = _payload(env["ws"])
    response = env["admin"].post(
        f"{COLLECTION}?workspace_id={env['other'].id}",
        payload,
        format="json",
    )
    assert response.status_code == 403, response.content
    with _tenant(env["tenant"]):
        assert not ReactionRule.objects.filter(key=payload["key"]).exists()


# --- I-5 route × role matrix, capabilities fallback, schema ----------------


def test_viewer_denied_on_every_reaction_rule_route(env):
    rule = _orm_rule(env["tenant"], env["ws"], "viewer-all")
    with _tenant(env["tenant"]):
        job = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=rule.id,
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["ws"].id,
            item_type="Requirement",
        )
    item = _requirement(env["tenant"], env["ws"])
    viewer = _user_client(env["tenant"], env["ws"], ROLE_VIEWER)
    checks = [
        ("get", COLLECTION, None),
        ("post", COLLECTION, _payload(env["ws"])),
        ("get", f"{COLLECTION}{rule.id}/", None),
        ("patch", f"{COLLECTION}{rule.id}/", {"name": "x"}),
        ("delete", f"{COLLECTION}{rule.id}/", None),
        ("post", f"{COLLECTION}validate/", _payload(env["ws"])),
        ("post", f"{COLLECTION}{rule.id}/dry-run/", {"item_id": str(item.id)}),
        ("get", f"{COLLECTION}jobs/", None),
        ("post", f"{COLLECTION}jobs/{job.id}/retry/", None),
        ("post", f"{COLLECTION}jobs/{job.id}/cancel/", None),
        ("get", f"{COLLECTION}log/", None),
        ("post", f"{COLLECTION}recompute/", {"workspace_id": str(env["ws"].id), "item_type": "Requirement"}),
        ("get", f"{COLLECTION}capabilities/", None),
    ]
    for method, url, data in checks:
        kwargs = {"format": "json"} if data is not None else {}
        if method == "get" and url.endswith("capabilities/"):
            response = viewer.get(
                url,
                {"workspace_id": str(env["ws"].id), "item_type": "Requirement"},
            )
        else:
            response = getattr(viewer, method)(url, data, **kwargs) if data is not None else getattr(viewer, method)(url, **kwargs)
        assert response.status_code == 403, (method, url, response.content)


def test_editor_route_matrix_reads_allowed_writes_denied(env):
    rule = _orm_rule(env["tenant"], env["ws"], "editor-matrix")
    with _tenant(env["tenant"]):
        job = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=rule.id,
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["ws"].id,
            item_type="Requirement",
        )
    item = _requirement(env["tenant"], env["ws"])
    editor = _user_client(env["tenant"], env["ws"], ROLE_EDITOR)

    assert editor.get(COLLECTION).status_code == 200
    assert editor.get(f"{COLLECTION}{rule.id}/").status_code == 200
    assert editor.get(f"{COLLECTION}jobs/").status_code == 200
    assert editor.get(f"{COLLECTION}log/").status_code == 200
    assert editor.get(
        f"{COLLECTION}capabilities/",
        {"workspace_id": str(env["ws"].id), "item_type": "Requirement"},
    ).status_code == 200
    dry = editor.post(
        f"{COLLECTION}{rule.id}/dry-run/",
        {"item_id": str(item.id)},
        format="json",
    )
    assert dry.status_code == 200, dry.content

    denied = [
        ("post", COLLECTION, _payload(env["ws"])),
        ("patch", f"{COLLECTION}{rule.id}/", {"name": "x"}),
        ("delete", f"{COLLECTION}{rule.id}/", None),
        ("post", f"{COLLECTION}validate/", _payload(env["ws"])),
        ("post", f"{COLLECTION}jobs/{job.id}/retry/", None),
        ("post", f"{COLLECTION}jobs/{job.id}/cancel/", None),
        ("post", f"{COLLECTION}recompute/", {"workspace_id": str(env["ws"].id), "item_type": "Requirement"}),
    ]
    for method, url, data in denied:
        kwargs = {"format": "json"} if data is not None else {}
        response = getattr(editor, method)(url, data, **kwargs) if data is not None else getattr(editor, method)(url, **kwargs)
        assert response.status_code == 403, (method, url, response.content)


def test_pure_tenant_admin_route_matrix(env):
    rule_ws = _orm_rule(env["tenant"], env["ws"], "tenant-admin-ws")
    rule_tenant = _orm_rule(env["tenant"], None, "tenant-admin-wide")
    with _tenant(env["tenant"]):
        ws_job = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=rule_ws.id,
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["ws"].id,
            item_type="Requirement",
        )
        tenant_job = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=rule_tenant.id,
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["ws"].id,
            item_type="Requirement",
        )
    item = _requirement(env["tenant"], env["ws"])
    tenant_admin = _user_client(
        env["tenant"], None, None, tenant_admin=True
    )

    assert tenant_admin.get(COLLECTION).status_code == 200
    assert tenant_admin.get(f"{COLLECTION}{rule_tenant.id}/").status_code == 200
    assert tenant_admin.get(f"{COLLECTION}jobs/").status_code == 200
    assert tenant_admin.get(f"{COLLECTION}log/").status_code == 200
    assert tenant_admin.get(
        f"{COLLECTION}capabilities/",
        {"workspace_id": str(env["ws"].id), "item_type": "Requirement"},
    ).status_code == 200
    created = tenant_admin.post(
        COLLECTION,
        _payload(None, actions=[{"type": "warn", "text": "created"}]),
        format="json",
    )
    assert created.status_code == 201, created.content
    # Tenant admin may preview/read a workspace rule/item, but not write it.
    dry = tenant_admin.post(
        f"{COLLECTION}{rule_ws.id}/dry-run/",
        {"item_id": str(item.id)},
        format="json",
    )
    assert dry.status_code == 200, dry.content
    assert tenant_admin.post(
        f"{COLLECTION}jobs/{tenant_job.id}/cancel/"
    ).status_code == 200
    assert tenant_admin.post(
        f"{COLLECTION}jobs/{tenant_job.id}/retry/"
    ).status_code == 200

    # Pure tenant admin is NOT a workspace admin.
    for method, url, data in [
        ("post", COLLECTION, _payload(env["ws"])),
        ("patch", f"{COLLECTION}{rule_ws.id}/", {"name": "x"}),
        ("delete", f"{COLLECTION}{rule_ws.id}/", None),
        ("post", f"{COLLECTION}validate/", _payload(env["ws"])),
        ("post", f"{COLLECTION}jobs/{ws_job.id}/cancel/", None),
        ("post", f"{COLLECTION}jobs/{ws_job.id}/retry/", None),
        ("post", f"{COLLECTION}recompute/", {"workspace_id": str(env["ws"].id), "item_type": "Requirement"}),
    ]:
        kwargs = {"format": "json"} if data is not None else {}
        response = getattr(tenant_admin, method)(url, data, **kwargs) if data is not None else getattr(tenant_admin, method)(url, **kwargs)
        assert response.status_code == 403, (method, url, response.content)


def test_ws_a_admin_cannot_use_routes_on_ws_b_or_tenant_wide_rule(env):
    _rule_a = _orm_rule(env["tenant"], env["ws"], "scope-a")
    rule_b = _orm_rule(env["tenant"], env["other"], "scope-b")
    tenant_rule = _orm_rule(env["tenant"], None, "scope-tenant")
    with _tenant(env["tenant"]):
        job_b = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=rule_b.id,
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["other"].id,
            item_type="Requirement",
        )
    item_b = _requirement(env["tenant"], env["other"])
    admin = env["admin"]
    assert admin.get(f"{COLLECTION}{rule_b.id}/").status_code == 403
    assert admin.patch(
        f"{COLLECTION}{rule_b.id}/", {"name": "x"}, format="json"
    ).status_code == 403
    assert admin.delete(f"{COLLECTION}{rule_b.id}/").status_code == 403
    assert admin.post(
        f"{COLLECTION}{rule_b.id}/dry-run/",
        {"item_id": str(item_b.id)},
        format="json",
    ).status_code == 403
    assert admin.post(
        f"{COLLECTION}validate/", _payload(env["other"]), format="json"
    ).status_code == 403
    assert admin.get(
        f"{COLLECTION}capabilities/",
        {"workspace_id": str(env["other"].id), "item_type": "Requirement"},
    ).status_code == 403
    assert admin.post(f"{COLLECTION}jobs/{job_b.id}/cancel/").status_code == 403
    assert admin.post(f"{COLLECTION}jobs/{job_b.id}/retry/").status_code == 403
    assert admin.post(
        f"{COLLECTION}recompute/",
        {"workspace_id": str(env["other"].id), "item_type": "Requirement"},
        format="json",
    ).status_code == 403
    # Tenant-wide rule: readable, not writable by a workspace admin.
    assert admin.get(f"{COLLECTION}{tenant_rule.id}/").status_code == 200
    assert admin.patch(
        f"{COLLECTION}{tenant_rule.id}/", {"name": "x"}, format="json"
    ).status_code == 403
    assert admin.delete(f"{COLLECTION}{tenant_rule.id}/").status_code == 403
    assert admin.post(
        f"{COLLECTION}validate/", _payload(None), format="json"
    ).status_code == 403
    # Tenant-wide rule protocol/read still scoped by workspace.
    assert admin.get(COLLECTION, {"workspace_id": str(env["other"].id)}).status_code == 403


def test_fenced_key_dry_run_validate_capabilities_log_and_jobs(env):
    user, _ = _user_and_client(env["tenant"], env["ws"], ROLE_ADMIN)
    with _tenant(env["tenant"]):
        UserRole.objects.create(
            tenant=env["tenant"], user=user, workspace=env["other"], role=ROLE_ADMIN
        )
    fenced = _api_key_for(user, env["tenant"], [str(env["ws"].id)])
    rule_a = _orm_rule(env["tenant"], env["ws"], "fence-route-a")
    rule_b = _orm_rule(env["tenant"], env["other"], "fence-route-b")
    with _tenant(env["tenant"]):
        job_a = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=rule_a.id,
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["ws"].id,
            item_type="Requirement",
        )
        job_b = ReactionJob.objects.create(
            tenant=env["tenant"],
            rule_id=rule_b.id,
            status=ReactionJob.Status.QUEUED,
            workspace_id=env["other"].id,
            item_type="Requirement",
        )
    item_a = _requirement(env["tenant"], env["ws"])
    item_b = _requirement(env["tenant"], env["other"])

    assert fenced.post(
        f"{COLLECTION}{rule_a.id}/dry-run/",
        {"item_id": str(item_a.id)},
        format="json",
    ).status_code == 200
    assert fenced.post(
        f"{COLLECTION}{rule_a.id}/dry-run/",
        {"item_id": str(item_b.id)},
        format="json",
    ).status_code == 403
    assert fenced.post(
        f"{COLLECTION}validate/", _payload(env["ws"]), format="json"
    ).status_code == 200
    assert fenced.post(
        f"{COLLECTION}validate/", _payload(env["other"]), format="json"
    ).status_code == 403
    assert fenced.post(
        f"{COLLECTION}validate/", _payload(None), format="json"
    ).status_code == 403
    assert fenced.get(
        f"{COLLECTION}capabilities/",
        {"workspace_id": str(env["ws"].id), "item_type": "Requirement"},
    ).status_code == 200
    assert fenced.get(
        f"{COLLECTION}capabilities/",
        {"workspace_id": str(env["other"].id), "item_type": "Requirement"},
    ).status_code == 403
    assert fenced.get(
        f"{COLLECTION}jobs/", {"workspace_id": str(env["ws"].id)}
    ).status_code == 200
    assert fenced.get(
        f"{COLLECTION}jobs/", {"workspace_id": str(env["other"].id)}
    ).status_code == 403
    assert fenced.get(
        f"{COLLECTION}log/", {"workspace_id": str(env["ws"].id)}
    ).status_code == 200
    assert fenced.get(
        f"{COLLECTION}log/", {"workspace_id": str(env["other"].id)}
    ).status_code == 403
    with _tenant(env["tenant"]):
        assert ReactionJob.objects.filter(id=job_a.id).exists()
        assert ReactionJob.objects.filter(id=job_b.id).exists()


@pytest.mark.parametrize("item_type", ["Diagram", "WorkItem", "MainGoal"])
def test_capabilities_fallback_for_unbootstrapped_types(env, item_type):
    response = env["admin"].get(
        f"{COLLECTION}capabilities/",
        {"workspace_id": str(env["ws"].id), "item_type": item_type},
    )
    assert response.status_code == 200, response.content
    fields = response.json()["fields"]
    assert fields
    assert "status" in fields


def test_openapi_contract_for_reaction_rule_routes():
    from drf_spectacular.drainage import reset_generator_stats
    from drf_spectacular.generators import SchemaGenerator

    reset_generator_stats()
    schema = SchemaGenerator().get_schema(request=None, public=True)
    paths = schema["paths"]

    expected = {
        "/api/v1/reaction-rules/": {"get", "post"},
        "/api/v1/reaction-rules/{rule_id}/": {
            "get",
            "put",
            "patch",
            "delete",
        },
        "/api/v1/reaction-rules/validate/": {"post"},
        "/api/v1/reaction-rules/{rule_id}/dry-run/": {"post"},
        "/api/v1/reaction-rules/jobs/": {"get"},
        "/api/v1/reaction-rules/jobs/{job_id}/retry/": {"post"},
        "/api/v1/reaction-rules/jobs/{job_id}/cancel/": {"post"},
        "/api/v1/reaction-rules/log/": {"get"},
        "/api/v1/reaction-rules/recompute/": {"post"},
        "/api/v1/reaction-rules/capabilities/": {"get"},
    }
    for path, methods in expected.items():
        assert path in paths, path
        assert methods <= set(paths[path]), (path, set(paths[path]))

    def resolve(node):
        while isinstance(node, dict) and "$ref" in node:
            name = node["$ref"].rsplit("/", 1)[-1]
            node = schema["components"]["schemas"][name]
        if isinstance(node, dict) and "allOf" in node:
            return resolve(node["allOf"][0])
        return node

    def response_schema(path, method, status="200"):
        operation = paths[path][method]
        assert status in operation["responses"], (path, method, operation["responses"])
        content = operation["responses"][status].get("content") or {}
        media = content.get("application/json") or {}
        assert "schema" in media, (path, method, status)
        return resolve(media["schema"])

    def props(path, method, status="200"):
        return set(response_schema(path, method, status).get("properties", {}))

    assert {"count", "results", "page_size", "max_page_size"} <= props(
        "/api/v1/reaction-rules/", "get"
    )
    assert {"id", "workspace_id", "key", "actions", "trigger", "version"} <= props(
        "/api/v1/reaction-rules/", "post", "201"
    )
    assert {"id", "key", "workspace_id"} <= props(
        "/api/v1/reaction-rules/{rule_id}/", "get"
    )
    assert {"errors", "cycle", "workspace_issues"} <= props(
        "/api/v1/reaction-rules/validate/", "post"
    )
    assert {"changes", "warnings", "comments", "outcomes", "to_states", "blocked"} <= props(
        "/api/v1/reaction-rules/{rule_id}/dry-run/", "post"
    )
    assert {"results", "count"} <= props(
        "/api/v1/reaction-rules/jobs/", "get"
    )
    assert {"id", "status", "loop_detected", "failed_count"} <= props(
        "/api/v1/reaction-rules/jobs/{job_id}/retry/", "post"
    )
    assert {"id", "status", "loop_detected", "failed_count"} <= props(
        "/api/v1/reaction-rules/jobs/{job_id}/cancel/", "post"
    )
    assert {"results", "count"} <= props(
        "/api/v1/reaction-rules/log/", "get"
    )
    assert {"id", "kind", "status"} <= props(
        "/api/v1/reaction-rules/recompute/", "post"
    )
    assert {"item_type", "fields", "functions", "link_types"} <= props(
        "/api/v1/reaction-rules/capabilities/", "get"
    )

    def request_props(path, method):
        request_body = paths[path][method]["requestBody"]["content"]
        media = request_body["application/json"]
        return set(resolve(media["schema"]).get("properties", {}))

    assert {"workspace_id", "key", "actions", "trigger"} <= request_props(
        "/api/v1/reaction-rules/", "post"
    )
    assert {"rule_id", "workspace_id", "actions"} <= request_props(
        "/api/v1/reaction-rules/validate/", "post"
    )
    assert {"item_id", "to_state"} <= request_props(
        "/api/v1/reaction-rules/{rule_id}/dry-run/", "post"
    )
    assert {"workspace_id", "item_type", "resume_job_id"} <= request_props(
        "/api/v1/reaction-rules/recompute/", "post"
    )

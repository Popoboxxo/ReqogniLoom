"""Read-only observability endpoints (Issue #2752).

Thin REST wrappers over existing application services. These endpoints expose
already-available context/memory/trace data in a shape the observability UI can
consume without granting admin-only system endpoints.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from django.db.models import Count
from django.utils import timezone
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.exceptions import NotAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.base import NotFoundError, PermissionDeniedError, ValidationError
from context_graph.models import ContextEdge
from memory.models import MemoryEntry
from persistence.models import TraceLink
from persistence.tenancy import TenantContext
from rest_api.auth_enforcer import get_auth_context
from rest_api.serializers_common import build_error_response, detect_lang


def envelope() -> dict[str, Any]:
    """Minimal success envelope (request correlation id when available)."""
    from reqogniloom.middleware import get_request_id

    return {"request_id": get_request_id()}


def _ctx_or_401(request: Request) -> tuple[Any, Response | None]:
    lang = detect_lang(request)
    try:
        return get_auth_context(request), None
    except NotAuthenticated:
        return None, Response(
            build_error_response("AUTHENTICATION_REQUIRED", lang),
            status=status.HTTP_401_UNAUTHORIZED,
        )


class ArtifactContextView(APIView):
    """GET /api/v1/artifacts/{artifact_id}/context/ — artifact context radar data."""

    @extend_schema(
        tags=["observability"],
        summary="Read artifact context (hard trace + semantic + risks/issues)",
        responses={
            200: OpenApiResponse(description="Context payload."),
            401: OpenApiResponse(description="No valid credential."),
            404: OpenApiResponse(description="Artifact not found."),
        },
    )
    def get(self, request: Request, artifact_id: str, *args: Any, **kwargs: Any) -> Response:
        from application.context_service import get_context

        lang = detect_lang(request)
        ctx, err = _ctx_or_401(request)
        if err:
            return err
        include = request.query_params.get("include")
        include_list = [part.strip() for part in include.split(",") if part.strip()] if include else None
        try:
            depth = int(request.query_params.get("depth", "2") or "2")
        except ValueError:
            depth = 2
        try:
            max_nodes = int(request.query_params.get("max_nodes", "50") or "50")
        except ValueError:
            max_nodes = 50
        try:
            result = get_context(
                UUID(str(artifact_id)),
                ctx,
                depth=depth,
                include=include_list,
                max_nodes=max_nodes,
            )
        except NotFoundError as exc:
            return Response(
                build_error_response("NOT_FOUND", lang, message=str(exc)),
                status=status.HTTP_404_NOT_FOUND,
            )
        except PermissionDeniedError as exc:
            return Response(
                build_error_response("PERMISSION_DENIED", lang, message=str(exc)),
                status=status.HTTP_403_FORBIDDEN,
            )
        except ValidationError as exc:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                **envelope(),
                "artifact": result.artifact,
                "upstream": [n.__dict__ for n in result.upstream],
                "downstream": [n.__dict__ for n in result.downstream],
                "semantic": [s.__dict__ for s in result.semantic],
                "open_risks": [{**r, "id": str(r["id"])} for r in result.open_risks],
                "open_issues": [{**i, "id": str(i["id"])} for i in result.open_issues],
                "stale": result.stale,
                "generated_at": result.generated_at,
                "truncated": result.truncated,
            }
        )


class WorkspaceContextGraphEdgesView(APIView):
    """GET /api/v1/workspaces/{workspace_id}/context-graph/edges/ — soft edges."""

    @extend_schema(
        tags=["observability"],
        summary="List context-graph soft edges for a workspace",
        responses={200: OpenApiResponse(description="Edge list.")},
    )
    def get(self, request: Request, workspace_id: str, *args: Any, **kwargs: Any) -> Response:
        from application.context_service import _enrich_artifact_ids
        from application.workspace_service import WorkspaceService

        lang = detect_lang(request)
        ctx, err = _ctx_or_401(request)
        if err:
            return err
        try:
            limit = max(1, min(int(request.query_params.get("limit", "200") or "200"), 500))
        except ValueError:
            limit = 200
        try:
            TenantContext.set_tenant(ctx.tenant_id)
            WorkspaceService().get_workspace(UUID(str(workspace_id)), ctx)
            qs = (
                ContextEdge.objects.filter(
                    tenant_id=ctx.tenant_id,
                    source__workspace_id=workspace_id,
                    target__workspace_id=workspace_id,
                )
                .order_by("-confidence", "id")[:limit]
            )
            rows = list(
                qs.values(
                    "id",
                    "source_id",
                    "target_id",
                    "edge_kind",
                    "origin",
                    "confidence",
                    "evidence",
                    "generator",
                    "generated_at",
                )
            )
            ids: list[UUID] = []
            for row in rows:
                ids.append(row["source_id"])
                ids.append(row["target_id"])
            meta = _enrich_artifact_ids(list(dict.fromkeys(ids)), ctx.tenant_id)
            edges = []
            for row in rows:
                src = meta.get(str(row["source_id"]), {})
                tgt = meta.get(str(row["target_id"]), {})
                edges.append(
                    {
                        "id": str(row["id"]),
                        "source_id": str(row["source_id"]),
                        "target_id": str(row["target_id"]),
                        "source_title": src.get("title", ""),
                        "source_type": src.get("artifact_type", ""),
                        "target_title": tgt.get("title", ""),
                        "target_type": tgt.get("artifact_type", ""),
                        "edge_kind": row["edge_kind"],
                        "origin": row["origin"],
                        "confidence": row["confidence"],
                        "evidence": row["evidence"] or {},
                        "generator": row["generator"],
                        "generated_at": row["generated_at"].isoformat() if row["generated_at"] else None,
                    }
                )
            total = ContextEdge.objects.filter(
                tenant_id=ctx.tenant_id,
                source__workspace_id=workspace_id,
                target__workspace_id=workspace_id,
            ).count()
        except NotFoundError as exc:
            return Response(
                build_error_response("NOT_FOUND", lang, message=str(exc)),
                status=status.HTTP_404_NOT_FOUND,
            )
        except PermissionDeniedError as exc:
            return Response(
                build_error_response("PERMISSION_DENIED", lang, message=str(exc)),
                status=status.HTTP_403_FORBIDDEN,
            )

        return Response(
            {
                **envelope(),
                "workspace_id": str(workspace_id),
                "edges": edges,
                "count": len(edges),
                "total": total,
                "truncated": total > len(edges),
                "generated_at": timezone.now().isoformat(),
            }
        )


class WorkspaceObservabilitySummaryView(APIView):
    """GET /api/v1/workspaces/{workspace_id}/observability/ — dashboard summary."""

    @extend_schema(
        tags=["observability"],
        summary="Read workspace observability summary",
        responses={200: OpenApiResponse(description="Summary payload.")},
    )
    def get(self, request: Request, workspace_id: str, *args: Any, **kwargs: Any) -> Response:
        from application import context_service
        from application.workspace_service import WorkspaceService

        lang = detect_lang(request)
        ctx, err = _ctx_or_401(request)
        if err:
            return err

        try:
            TenantContext.set_tenant(ctx.tenant_id)
            WorkspaceService().get_workspace(UUID(str(workspace_id)), ctx)
        except NotFoundError as exc:
            return Response(
                build_error_response("NOT_FOUND", lang, message=str(exc)),
                status=status.HTTP_404_NOT_FOUND,
            )
        except PermissionDeniedError as exc:
            return Response(
                build_error_response("PERMISSION_DENIED", lang, message=str(exc)),
                status=status.HTTP_403_FORBIDDEN,
            )

        now = timezone.now().isoformat()
        warnings: list[dict[str, str]] = []

        # Context graph status (admin endpoint normally; degrade gracefully)
        context_graph: dict[str, Any]
        try:
            settings = context_service.get_settings(str(workspace_id), ctx)
            context_graph = {
                "available": True,
                "enabled": settings.enabled,
                "stale": _safe_staleness(UUID(str(workspace_id))),
                "node_count": settings.node_count,
                "edge_count": settings.edge_count,
                "last_projected_at": settings.last_projected_at,
                "last_refresh_at": settings.last_refresh_at,
                "last_error": settings.last_error or "",
                "enabled_generators": settings.enabled_generators,
            }
            if settings.last_error:
                warnings.append({"code": "CONTEXT_GRAPH_ERROR", "message": settings.last_error})
            if not settings.enabled:
                warnings.append({"code": "CONTEXT_GRAPH_DISABLED", "message": "Context graph is disabled."})
        except PermissionDeniedError:
            # non-admin can still see graph edges/counts via separate endpoint; show limited info
            stale = _safe_staleness(UUID(str(workspace_id)))
            edge_count = ContextEdge.objects.filter(
                tenant_id=ctx.tenant_id, source__workspace_id=workspace_id, target__workspace_id=workspace_id
            ).count()
            context_graph = {
                "available": True,
                "enabled": None,
                "stale": stale,
                "node_count": None,
                "edge_count": edge_count,
                "last_projected_at": None,
                "last_refresh_at": None,
                "last_error": "",
                "enabled_generators": [],
                "limited": True,
            }
            warnings.append({"code": "CONTEXT_GRAPH_LIMITED", "message": "Settings visible to admins only."})
        except Exception as exc:  # noqa: BLE001
            context_graph = {"available": False, "error": str(exc), "stale": True}
            warnings.append({"code": "CONTEXT_GRAPH_UNAVAILABLE", "message": str(exc)})

        # Memory counts (workspace scope entries visible to this workspace)
        mem_qs = MemoryEntry.objects.filter(tenant_id=ctx.tenant_id, workspace_id=workspace_id)
        by_scope = {row["scope"]: row["c"] for row in mem_qs.values("scope").annotate(c=Count("id"))}
        latest = mem_qs.order_by("-created_at").values("created_at").first()
        # memory_level is not a persisted column on pgvector MemoryEntry; expose unknown.
        memory = {
            "available": True,
            "total_entries": sum(by_scope.values()),
            "by_scope": by_scope,
            "by_level": {"unknown": sum(by_scope.values())} if by_scope else {},
            "last_entry_at": latest["created_at"].isoformat() if latest and latest.get("created_at") else None,
        }

        # Derivation / index health (best effort, admin-only source)
        derivation: dict[str, Any]
        try:
            from application.memory_admin_service import MemoryAdminService

            health = MemoryAdminService().get_derivation_health(ctx)
            derivation = {"available": True, **health}
        except PermissionDeniedError:
            derivation = {"available": False, "limited": True, "reason": "admin_only"}
            warnings.append({"code": "DERIVATION_ADMIN_ONLY", "message": "Derivation/index health is visible to system admins only."})
        except Exception as exc:  # noqa: BLE001
            derivation = {"available": False, "error": str(exc)}
            warnings.append({"code": "DERIVATION_UNAVAILABLE", "message": str(exc)})

        # Trace links (TraceLink has no workspace column; scope via endpoints)
        tl_qs = TraceLink.objects.filter(
            tenant_id=ctx.tenant_id,
            source__workspace_id=workspace_id,
            target__workspace_id=workspace_id,
        )
        by_link_type = {
            row["link_type"]: row["c"]
            for row in tl_qs.values("link_type").annotate(c=Count("id")).order_by("-c")[:30]
        }
        trace = {
            "available": True,
            "total_links": tl_qs.count(),
            "by_link_type": by_link_type,
        }

        return Response(
            {
                **envelope(),
                "workspace_id": str(workspace_id),
                "generated_at": now,
                "context_graph": context_graph,
                "memory": memory,
                "derivation": derivation,
                "trace": trace,
                "warnings": warnings,
            }
        )


def _safe_staleness(workspace_id: UUID) -> bool:
    try:
        from application.context_service import _staleness

        return _staleness(workspace_id)
    except Exception:
        return True

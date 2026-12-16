"""Provider-owned hooks for the Honcho memory backend.

Extracted verbatim from ``memory.honcho_backend.HonchoMemoryBackend`` so
the backend module stays focused on the canonical-store, digest and query
surface while the provider credential and external reconciliation keep one
implementation. ``_MAX_PAGE_SIZE`` lives here next to the scan it bounds and is
re-exported from :mod:`memory.honcho_backend` for existing importers.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from memory.backends import WebhookRejected, _tenant_context

#: Upper bound for Honcho's paginated/top-k request parameters. The server
#: rejects oversized page sizes rather than clamping them, so an unbounded
#: caller-supplied ``limit``/``top_k`` would turn into an HTTP 422 instead of a
#: short result set. Requests above this are clamped and the response is
#: truncated to what the caller asked for.
_MAX_PAGE_SIZE = 100

#: Value ``_MAX_PAGE_SIZE`` ships with, used to detect a legacy override on
#: ``memory.honcho_backend`` (see :func:`_reconcile_page_size`).
_DEFAULT_MAX_PAGE_SIZE = _MAX_PAGE_SIZE


def _reconcile_page_size() -> int:
    """Return the effective page-size ceiling for reconciliation.

    ``_MAX_PAGE_SIZE`` moved here with the scan and is re-exported from
    :mod:`memory.honcho_backend`. Honour a monkeypatch on either module so the
    historical ``memory.honcho_backend._MAX_PAGE_SIZE`` test seam keeps
    affecting this scan exactly as it did before the extraction.
    """
    from memory import honcho_backend

    if _MAX_PAGE_SIZE != _DEFAULT_MAX_PAGE_SIZE:
        return _MAX_PAGE_SIZE
    return getattr(honcho_backend, "_MAX_PAGE_SIZE", _MAX_PAGE_SIZE)


class HonchoProviderHooksMixin:
    """Provider-owned Honcho hooks: webhook route/signature + reconciliation."""

    def webhook_route(self) -> str | None:
        """Honcho posts to ``/api/v1/memory/webhooks/honcho/``."""
        return "honcho"

    def verify_webhook(self, request: Any) -> list[dict[str, Any]] | None:
        """Verify the Honcho HMAC over the raw body and accept the delivery.

        The shared receiver already enforced the declared body size; this owns
        the provider credential (``HONCHO_WEBHOOK_SECRET``) and the exact
        status/error mapping the dedicated view documented. The body stays
        unparsed: every event type invalidates the same caches.
        """
        from memory.webhooks import (
            DISABLED_MESSAGE,
            SIGNATURE_HEADER,
            log_rejected_delivery,
            resolve_webhook_secret,
            verify_signature,
        )

        secret = resolve_webhook_secret()
        if secret is None:
            raise WebhookRejected(
                503, "SERVICE_UNAVAILABLE", DISABLED_MESSAGE
            )
        if not verify_signature(
            secret=secret,
            raw_body=request.body,
            provided=request.headers.get(SIGNATURE_HEADER),
        ):
            log_rejected_delivery(
                request.META.get("REMOTE_ADDR"), reason="invalid signature"
            )
            raise WebhookRejected(
                401, "AUTHENTICATION_REQUIRED", "invalid webhook signature"
            )
        return [{"provider": "honcho"}]

    def reconcile_external(
        self,
        tenant_ids: list[UUID],
        workspace_id: UUID | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Conclusions present on Honcho with no matching local mirror row.

        Candidate peers come from the local rows' own ``(scope, scope_id)``
        pairs -- the engine has no peer-enumeration API, and inventing one would
        mean listing every peer a deployment has ever seen. Read-only.
        """
        from memory.models import MemoryEntry

        orphans: list[dict[str, Any]] = []
        for tenant_id in tenant_ids:
            with _tenant_context(tenant_id):
                qs = MemoryEntry.objects.all()
                if workspace_id is not None:
                    qs = qs.filter(workspace_id=workspace_id)
                rows = list(
                    qs.values(
                        "scope",
                        "workspace_id",
                        "user_id",
                        "artifact_id",
                        "backend_ref",
                    )
                )

            peers: dict[tuple[str, UUID], set[str]] = {}
            for row in rows:
                scope = row["scope"]
                scope_id = row.get(f"{scope}_id")
                if scope_id is None:
                    continue
                refs = peers.setdefault((scope, scope_id), set())
                if row["backend_ref"]:
                    refs.add(row["backend_ref"])

            for (scope, scope_id), local_refs in peers.items():
                try:
                    page = self._conclusions(tenant_id, scope, scope_id).list(
                        size=_reconcile_page_size()
                    )
                except Exception as exc:  # noqa: BLE001 - report, do not abort
                    orphans.append(
                        {
                            "scope": scope,
                            "scope_id": str(scope_id),
                            "error": str(exc),
                            "severity": "warning",
                        }
                    )
                    continue
                for conclusion in page.items:
                    if str(conclusion.id) in local_refs:
                        continue
                    orphans.append(
                        {
                            "scope": scope,
                            "scope_id": str(scope_id),
                            "backend_ref": str(conclusion.id),
                            "content_preview": (conclusion.content or "")[:120],
                            "severity": "warning",
                            "note": (
                                "honcho conclusion has no matching local "
                                "mem_memory_entry row"
                            ),
                        }
                    )
        return orphans, []

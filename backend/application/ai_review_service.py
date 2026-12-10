"""
COMP-AS-N8 AiReviewService — KI-Copilot N8 (`audit.ai_review`).

UMSETZUNGSPLAN_SYSENG_2.0.md §3.2 + §4 Phase 4b. N8 reads every SE-Auditor
finding for a workspace (via the Phase-3 :class:`~application.audit_service.
AuditService` facade) and asks the LLM adapter to bundle related findings
into strategic refactoring packages — e.g. "all TRACE-P2 findings for
subsystem X" get one package with a combined recommendation, instead of the
user working through the flat findings list one row at a time.

Draft/Accept style (REQ-L2-AI-001): nothing is persisted here. A package is
advisory text plus a set of finding references; applying an individual
finding's fix still goes through the existing ``AuditService.remediate()``
Adopt-Workflow (Phase 3).

Referential-integrity guarantee (acceptance criterion, §4 Phase 4b:
"N8: Refactoring-Pakete referenzieren reale, existierende Findings-IDs aus
Phase-3-Dashboard"): a package's ``finding_refs`` are never taken verbatim
from the LLM response. The provider (mock or real) only ever proposes
*indices* into the finding list this service handed it as prompt context;
every index is resolved back against the *actual*
``AuditReport.findings`` from the current audit run before it is returned
to the caller. An index the provider hallucinates (out of range, wrong
type, duplicate) is silently dropped rather than surfaced as a fake finding
reference — so a generated package can only ever point at findings that
genuinely exist in the Phase-3 dashboard for this run.

Architecture: Layer-2 facade (ADR-01) wrapping ``AuditService`` (Phase 3) +
``llm_adapter.providers`` (mock default, graceful degradation on provider
failure — mirrors ``ArchitectureDecomposeService._complete_tree``, the N1
precedent for LLM-completion-with-mock-fallback in this layer).
"""
from __future__ import annotations

import json
import logging
import socket
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from application.audit_service import AuditFindingView, AuditService
from application.base import ServiceBase
from auth_tenancy.context import AuthContext
from traceability.audit import AuditScope

logger = logging.getLogger(__name__)

# Prompt template for the llm_adapter capability purpose ``audit_ai_review``.
# Kept as a module constant rather than a per-tenant PromptTemplate slot,
# mirroring the N1 precedent (ARCH_DECOMPOSE_PROMPT_TEMPLATE in
# architecture_decompose_service.py): the mock provider ignores the prose and
# groups deterministically from the structured ``context["findings"]`` list.
AI_REVIEW_PROMPT_TEMPLATE = (
    "You are a systems-engineering auditor assistant. Below is a JSON array "
    "of audit findings for this workspace, each with an 'index', 'rule_id', "
    "'severity', 'artifact_ids' and 'scope'. Group related findings into "
    "strategic refactoring packages (e.g. all findings for the same rule "
    "and subsystem belong in one package with a combined recommendation). "
    "Respond with a JSON array of objects, each with a 'title' (short "
    "package name), a 'rationale' (why these findings belong together and "
    "what to do about them), and a 'finding_indices' array (the 'index' "
    "values — and ONLY the 'index' values — of the findings this package "
    "covers, taken from the list below; never invent an index that is not "
    "in the list).\n\n"
    # RFC #1002 PR C: the memory block is injected by AiReviewService.review
    # from build_memory_context (this template is a module constant, not a
    # catalog slot, so it is wired directly rather than via the resolver).
    "Relevant memory from earlier sessions (may be empty):\n{memory_context}"
    "\n\nFindings:\n{findings_json}"
)


# Prompt purpose name — must stay in the workspace-wide set of
# ``llm_adapter.timeouts.WORKSPACE_WIDE_PURPOSES`` (issue #342).
_AI_REVIEW_PURPOSE = "audit_ai_review"


def _is_timeout_failure(error: BaseException) -> bool:
    """Return True when *error* is, or wraps, a provider timeout (issue #951).

    The timeout case gets its own message because the timeout budget is then
    the actionable fact (see :func:`_failure_message`).
    """
    if isinstance(error, (TimeoutError, socket.timeout)):
        return True
    # A real outbound call fails inside ``llm_adapter.resilient_transport``,
    # which wraps the terminal failure in an ``LlmTransportError`` and
    # deliberately preserves the reason text ("Carries the final error text
    # (including any HTTP status token) so the CapabilityRouter's message-based
    # categorisation still applies"). The resilience taxonomy's own
    # ``TimeoutError`` is *not* a ``builtins.TimeoutError`` subclass, so that
    # reason text is the only timeout signal that survives the wrapper.
    return "timeout" in str(error).lower()


def _failure_message(provider_name: str, error: BaseException, timeout: float) -> str:
    """Build the client-facing ``AiReviewResponseError`` message (issue #951).

    The raw provider exception is deliberately NOT interpolated: SDK errors
    routinely carry endpoint details, request/response fragments or credential
    hints, and this message travels to the MCP client and the REST caller
    (CWE-209). The full detail is logged by the caller instead, and the caller
    gets a stable, actionable sentence naming the provider that actually
    answered the call — the pre-#951 message named ``settings.LLM_PROVIDER``
    (the *environment* default), which can differ from the effective provider
    when a tenant's persisted ``LlmSettings`` row overrides it, and described
    every failure as a timeout so a credential/429 error read as "did not
    answer within 180s".
    """
    if _is_timeout_failure(error):
        return (
            f"The LLM provider '{provider_name}' did not answer the ai_review "
            f"request within {timeout:.0f}s. Narrow the request "
            "(scope=document) or raise LLM_LONG_RUNNING_TIMEOUT."
        )
    return (
        f"The LLM provider '{provider_name}' failed to answer the ai_review "
        "request. Check the provider configuration and credentials (LLM "
        "settings), or switch to the credential-free mock provider "
        "(LLM_PROVIDER=mock); the provider error is in the server log."
    )


class AiReviewResponseError(RuntimeError):
    """Raised when the LLM call fails or returns unparseable content.

    Sibling of ``application.ai_derivation_service.LlmResponseError``: the
    request itself was valid, but the provider misbehaved. Maps to HTTP 500
    in the REST layer and to an INTERNAL_ERROR ToolResult in the MCP layer.

    Issue #342: this also covers *transport* failures (timeout, open circuit
    breaker, SDK error). They used to escape ``_complete`` raw as an
    ``LlmTransportError`` and reached the MCP/REST boundary as an unhandled
    exception; now every caller gets the same catchable error type with an
    actionable message.

    ``is_mock_fallback`` (issue #1240): mirrors
    ``LlmResponseError.is_mock_fallback`` — the degraded-provider signal is
    stamped onto the error when the unparseable answer came from an unplanned
    mock fallback, so a caller's error mapping can offer a graceful fallback
    instead of a hard failure.
    """

    def __init__(self, *args: Any, is_mock_fallback: bool = False) -> None:
        super().__init__(*args)
        self.is_mock_fallback = is_mock_fallback


# ---------------------------------------------------------------------------
# Result DTOs (JSON-serialisable — the REST/MCP layer only calls to_dict()).
# ---------------------------------------------------------------------------


@dataclass
class RefactoringPackage:
    """One strategic refactoring package: a title/rationale plus its findings.

    ``finding_refs`` entries are always resolved from the real audit report
    (never copied verbatim from the LLM) — see the module docstring's
    referential-integrity guarantee.
    """

    title: str
    rationale: str
    finding_refs: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "rationale": self.rationale,
            "finding_refs": self.finding_refs,
        }


@dataclass
class AiReviewResult:
    """Full N8 run: tier/provider metadata plus the generated packages.

    ``truncated`` / ``total_findings_available`` (BUG-15 follow-up M2):
    ``review()`` reads ``report.findings`` from ``AuditService.run_audit``,
    which caps at ``AuditService.MAX_REPORT_FINDINGS`` — so ``total_findings``
    here is the *returned* (possibly capped) count, same convention as
    ``AuditReport.page_counts.total`` (#1382; the ground-truth full-run count
    is ``total_findings_available``). Without these two fields an MCP/REST
    caller has no way to tell a genuinely-clean workspace apart from a
    workspace whose findings were silently capped before packaging —
    propagated straight from the underlying ``AuditReport`` so the signal
    survives this layer instead of being dropped.
    """

    tier: str
    provider: str
    degraded: bool
    total_findings: int = 0
    truncated: bool = False
    total_findings_available: int = 0
    packages: list[RefactoringPackage] = field(default_factory=list)

    def to_dict(self) -> dict:
        packaged = sum(len(p.finding_refs) for p in self.packages)
        return {
            "tier": self.tier,
            "provider": self.provider,
            "degraded": self.degraded,
            "packages": [p.to_dict() for p in self.packages],
            "truncated": self.truncated,
            "total_findings_available": self.total_findings_available,
            "counts": {
                "total_findings": self.total_findings,
                "packaged_findings": packaged,
                "packages": len(self.packages),
            },
        }


class AiReviewService(ServiceBase):
    """Single-Entry-Point facade for the N8 ``audit.ai_review`` copilot."""

    def __init__(self, audit_service: AuditService | None = None) -> None:
        self._audit = audit_service or AuditService()

    def review(
        self,
        workspace_id: str | UUID,
        ctx: AuthContext,
        *,
        tier: str | None = None,
        scopes: Sequence[AuditScope] | None = None,
    ) -> AiReviewResult:
        """Run the SE-Auditor and bundle its findings into refactoring packages.

        Args:
            workspace_id: Target workspace UUID.
            ctx: Authenticated, tenant-scoped context.
            tier: Rigor tier override, forwarded to ``AuditService.run_audit``
                (defaults to the workspace's active preset).
            scopes: Baseline scopes, forwarded to ``AuditService.run_audit``.

        Returns:
            :class:`AiReviewResult` — zero packages (not an error) when the
            audit run itself has zero findings.

        Raises:
            NotFoundError: The workspace does not exist for this tenant.
            AiReviewResponseError: The provider returned non-JSON content.
        """
        self._set_tenant_context(ctx)

        report = self._audit.run_audit(workspace_id, ctx, tier=tier, scopes=scopes)
        findings = report.findings

        if not findings:
            return AiReviewResult(
                tier=report.tier,
                provider="mock",
                degraded=False,
                total_findings=0,
                truncated=report.truncated,
                total_findings_available=report.total_findings_available,
            )

        findings_payload = [self._finding_payload(fv) for fv in findings]

        memory_context = self._build_memory_context(ctx, workspace_id, findings_payload)
        raw, provider_name, degraded = self._complete(
            findings_payload, workspace_id=str(workspace_id), memory_context=memory_context
        )
        proposed = self._parse_packages(raw, is_mock_fallback=degraded)

        by_index: dict[int, AuditFindingView] = {fv.index: fv for fv in findings}
        packages = self._build_packages(proposed, by_index)

        return AiReviewResult(
            tier=report.tier,
            provider=provider_name,
            degraded=degraded,
            total_findings=len(findings),
            truncated=report.truncated,
            total_findings_available=report.total_findings_available,
            packages=packages,
        )

    # ------------------------------------------------------------------
    # Internal — package construction (the referential-integrity gate)
    # ------------------------------------------------------------------

    @staticmethod
    def _finding_payload(fv: AuditFindingView) -> dict[str, Any]:
        """Render one finding as the compact dict handed to the LLM as context."""
        return {
            "index": fv.index,
            "rule_id": fv.finding.rule_id,
            "severity": fv.finding.severity.value,
            "artifact_ids": list(fv.finding.artifact_ids),
            "scope": fv.finding.scope,
            "scope_artifact_id": fv.finding.scope_artifact_id,
        }

    def _build_packages(
        self,
        proposed: list,
        by_index: dict[int, AuditFindingView],
    ) -> list[RefactoringPackage]:
        """Resolve the LLM's proposed packages against the real findings.

        Every ``finding_indices`` entry is looked up in *by_index* (built
        from the actual :class:`AuditReport`, not from the LLM output). An
        index that does not resolve — out of range, wrong type, or a repeat
        within the same package — is dropped. A package left with zero valid
        references after filtering is dropped entirely rather than returned
        as an empty, non-actionable shell.
        """
        packages: list[RefactoringPackage] = []
        for item in proposed:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title", "")).strip()
            if not title:
                continue
            raw_indices = item.get("finding_indices")
            if not isinstance(raw_indices, list):
                continue

            refs, seen = [], set()
            for raw_idx in raw_indices:
                idx = self._coerce_index(raw_idx)
                if idx is None or idx in seen or idx not in by_index:
                    continue
                seen.add(idx)
                refs.append(self._finding_payload(by_index[idx]))

            if not refs:
                continue
            packages.append(
                RefactoringPackage(
                    title=title,
                    rationale=str(item.get("rationale", "")),
                    finding_refs=refs,
                )
            )
        return packages

    @staticmethod
    def _coerce_index(raw_idx: Any) -> int | None:
        """Best-effort int coercion for a single proposed index, or None."""
        if isinstance(raw_idx, bool):
            return None
        try:
            return int(raw_idx)
        except (TypeError, ValueError):
            return None

    # ------------------------------------------------------------------
    # Internal — memory retrieval (RFC #1002 PR C)
    # ------------------------------------------------------------------

    @staticmethod
    def _build_memory_context(
        ctx: AuthContext,
        workspace_id: str | UUID,
        findings_payload: list[dict[str, Any]],
    ) -> str:
        """Return the workspace/user memory block for this review, or ``""``.

        Fail-open: memory is an enhancement, never a gate, so any backend
        failure degrades to an empty context (mirrors
        ``memory.context_builder.build_memory_context``'s contract). The
        retrieval query is built from the findings themselves (capped), which
        is the only topical text this flow has -- there is no single source
        artifact.

        Plan A T-A1-6 (PR-A14 review, finding B1): this bypass consumer used to
        splice the RAW block into its prompt, i.e. without the ``<memory>`` data
        boundary and without honouring the ``memory_*`` config variables. It now
        resolves the config (``memory_scopes``/``memory_top_k``/
        ``memory_format``/``memory_max_chars``/...) exactly like the central
        resolver and wraps the result with
        :func:`memory.context_builder.wrap_memory_block` -- the single place the
        boundary is built.
        """
        try:
            from application.prompt_resolver import resolve_config_values
            from memory.context_builder import (
                MemoryRenderConfig,
                build_memory_context,
                wrap_memory_block,
            )

            query_text = json.dumps(findings_payload)[:2000]
            render_config = MemoryRenderConfig.from_values(
                resolve_config_values(ctx, workspace_id)
            )
            return wrap_memory_block(
                build_memory_context(
                    ctx.tenant_id,
                    UUID(str(workspace_id)),
                    ctx.user_id,
                    query_text,
                    # Plan A T-A1-2: the review prompt has no registry slot, so
                    # the policy knows this consumer only by this explicit name.
                    slot_name="audit.ai_review",
                    config=render_config,
                )
            )
        except Exception as exc:  # noqa: BLE001 -- fail-open, see docstring
            logger.warning(
                "audit.ai_review: memory context unavailable, continuing "
                "without it: %s",
                exc,
            )
            return ""

    # ------------------------------------------------------------------
    # Internal — LLM plumbing (mirrors ArchitectureDecomposeService._complete_tree)
    # ------------------------------------------------------------------

    def _complete(
        self,
        findings_payload: list[dict[str, Any]],
        *,
        workspace_id: str,
        memory_context: str = "",
    ) -> tuple[str, str, bool]:
        """Call the LLM provider for a package grouping (graceful degradation).

        Returns ``(raw_completion, provider_name, degraded)``. On any
        provider configuration error it degrades to the credential-free
        deterministic mock so the review flow never crashes (REQ-L2-AI-002;
        default provider is ``mock``).

        Issue #342: the prompt spans every finding in the workspace, so the
        call runs under the workspace-wide timeout resolved by
        :func:`llm_adapter.timeouts.resolve_timeout_seconds` instead of the
        provider's 30s config default. Transport failures (timeout, open
        circuit breaker) are mapped to :class:`AiReviewResponseError` rather
        than escaping as an unhandled ``LlmTransportError``.

        Code review finding: this call bypassed REQ-106 (per-tenant daily LLM
        token budget) and the LlmAuditLog trail entirely -- neither an
        is_over_daily_limit() check beforehand nor a
        LlmAuditLogger.log_llm_call()/record_token_usage() call afterward,
        unlike every other free-form LLM flow in this codebase. Both are now
        applied here, mirroring AiDerivationService._complete /
        BundleCompressionService._call_provider.

        Raises:
            AiReviewResponseError: The provider call failed outright.
            LlmResponseError: The tenant's daily LLM token budget is already
                exceeded (checked before the real-provider call only; the
                mock-fallback path is exempt, ADR-02).
        """
        from django.conf import settings

        from application.ai_derivation_service import LlmResponseError
        from llm_adapter.audit_logger import LlmAuditLogger
        from llm_adapter.providers import (
            LlmNotConfiguredError,
            LlmProviderUnknownError,
            MockLlmProvider,
            get_provider,
        )
        from llm_adapter.timeouts import resolve_timeout_seconds, warn_if_near_timeout
        from llm_adapter.token_tracking import (
            approximate_token_count,
            is_over_daily_limit,
            record_token_usage,
        )

        prompt = AI_REVIEW_PROMPT_TEMPLATE.format(
            findings_json=json.dumps(findings_payload),
            memory_context=memory_context,
        )
        # R5/R7 Sprache (systemaudit 2026-09-02; S7/spec §7.6): the one
        # language source is ``application.ai_language``.
        from application.ai_language import append_language_instruction

        prompt = append_language_instruction(prompt, workspace_id)
        context = {"findings": findings_payload}
        provider_name = getattr(settings, "LLM_PROVIDER", "mock")
        audit_logger = LlmAuditLogger()
        degraded = False
        try:
            provider = get_provider()
        except (LlmNotConfiguredError, LlmProviderUnknownError) as error:
            logger.warning(
                "audit.ai_review: provider %s unavailable, using mock. %s",
                provider_name,
                error,
            )
            provider = MockLlmProvider()
            provider_name = "mock"
            degraded = True
        else:
            # #951: ``settings.LLM_PROVIDER`` is only the *environment*
            # default. A tenant's persisted ``LlmSettings`` row wins over it
            # (``llm_adapter.providers._apply_db_settings``), so the env value
            # can name a provider that was never called — the reported failure
            # said "provider 'mock'" while the call actually went to
            # 'opencode_go'. Report the provider that is really in use.
            provider_name = getattr(provider, "PROVIDER_NAME", provider_name)

        if not degraded and is_over_daily_limit():
            audit_logger.log_llm_call(
                provider=provider_name,
                capability=_AI_REVIEW_PURPOSE,
                artifact_id=workspace_id,
                token_usage=None,
                success=False,
                error="LLM_TOKEN_LIMIT_EXCEEDED",
            )
            raise LlmResponseError(
                "Daily LLM token limit exceeded for this tenant. "
                "Try again later or raise TENANT_TOKEN_LIMIT_PER_DAY."
            )

        timeout = resolve_timeout_seconds(_AI_REVIEW_PURPOSE)
        # Issue #2333: measure the real latency for the audit entry and the
        # near-budget warning.
        started_at = time.monotonic()
        try:
            raw = provider.complete(
                prompt,
                purpose=_AI_REVIEW_PURPOSE,
                context=context,
                timeout=timeout,
            )
        except Exception as error:  # noqa: BLE001 — see class docstring (#342)
            duration_ms = int((time.monotonic() - started_at) * 1000)
            logger.warning(
                "audit.ai_review: provider %s call failed (timeout=%ss): %s",
                provider_name,
                timeout,
                error,
                # #951: the raw provider detail is the diagnostic — keep it in
                # the log (this is what the issue's "nicht diagnostizierbar"
                # complaint was about) and out of the client-facing message.
                exc_info=True,
            )
            warn_if_near_timeout(
                logger,
                purpose=_AI_REVIEW_PURPOSE,
                provider=provider_name,
                model=str(getattr(provider, "model_name", "") or ""),
                duration_ms=duration_ms,
                timeout_s=timeout,
            )
            if not degraded:
                audit_logger.log_llm_call(
                    provider=provider_name,
                    capability=_AI_REVIEW_PURPOSE,
                    artifact_id=workspace_id,
                    token_usage=None,
                    success=False,
                    error=str(error),
                    duration_ms=duration_ms,
                    timeout_s=timeout,
                )
            raise AiReviewResponseError(
                _failure_message(provider_name, error, timeout)
            ) from error

        duration_ms = int((time.monotonic() - started_at) * 1000)
        warn_if_near_timeout(
            logger,
            purpose=_AI_REVIEW_PURPOSE,
            provider=provider_name,
            model=str(getattr(provider, "model_name", "") or ""),
            duration_ms=duration_ms,
            timeout_s=timeout,
        )
        if not degraded:
            audit_logger.log_llm_call(
                provider=provider_name,
                capability=_AI_REVIEW_PURPOSE,
                artifact_id=workspace_id,
                token_usage=None,
                success=True,
                error=None,
                duration_ms=duration_ms,
                timeout_s=timeout,
            )
            # SA-26: this used to hardcode input_tokens=0, leaving the daily
            # budget (is_over_daily_limit above) blind to this call's real
            # spend. Estimate both sides client-side (see
            # ``approximate_token_count``) like every other free-form path.
            record_token_usage(
                provider=provider_name,
                capability=_AI_REVIEW_PURPOSE,
                input_tokens=approximate_token_count(prompt),
                output_tokens=approximate_token_count(raw),
            )
        return raw, provider_name, degraded

    @staticmethod
    def _parse_packages(raw: str, *, is_mock_fallback: bool = False) -> list:
        """Parse *raw* into a JSON list (issue #1240).

        Uses the shared
        :func:`~application.ai_derivation_service.extract_json_payload`
        extractor, which tolerates the mock-fallback marker, Markdown fences
        and leading/trailing prose around the array. *is_mock_fallback* is the
        ``degraded`` flag ``_complete`` resolved; it is stamped onto the raised
        :class:`AiReviewResponseError` so a caller's error mapping can offer a
        graceful fallback when the unusable answer came from an unplanned mock
        fallback.

        Raises:
            AiReviewResponseError: The completion carried no valid JSON array.
        """
        from application.ai_derivation_service import (
            LlmResponseError,
            extract_json_payload,
        )

        try:
            parsed = extract_json_payload(raw)
        except LlmResponseError as exc:
            raise AiReviewResponseError(
                "The LLM ai_review response was not valid JSON.",
                is_mock_fallback=is_mock_fallback,
            ) from exc
        if not isinstance(parsed, list):
            raise AiReviewResponseError(
                "The LLM ai_review response was not a JSON array as expected.",
                is_mock_fallback=is_mock_fallback,
            )
        return parsed


__all__ = [
    "AI_REVIEW_PROMPT_TEMPLATE",
    "AiReviewResponseError",
    "AiReviewResult",
    "AiReviewService",
    "RefactoringPackage",
]

"""
Tests for COMP-AS-010 SearchService.

leaf_id : COMP-AS-010
req_id  : REQ-L1-020, REQ-L3-SEARCH-001..009

Static tests: QueryParser (operators, prefix, phrase), SearchService
validation (empty query, bad type filter, pagination), tenant isolation
by verifying tenant_id in SQL params.
"""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock, call, patch

import pytest

from application.base import ValidationError
from application.search_service import (
    _DEFAULT_MIN_SCORE,
    _RRF_K,
    _SCORE_ID_SUBSTRING,
    _SCORE_MAX,
    _SCORE_TITLE_EXACT,
    _SCORE_TITLE_PREFIX,
    SEARCHABLE_ARTIFACT_TYPES,
    QueryParser,
    SearchHit,
    SearchResult,
    SearchService,
    _cosine_similarity,
    _default_min_score,
    _finalize_hits,
    _normalize_cosine_similarity,
    _normalize_fulltext_score,
    _normalize_lexical_score,
    _rrf_fuse,
)

# ---------- QueryParser ----------


class TestQueryParser:
    def test_simple_token(self):
        assert QueryParser.parse("authentication") == "authentication"

    def test_and_operator(self):
        result = QueryParser.parse("req AND ui")
        assert "&" in result

    def test_or_operator(self):
        result = QueryParser.parse("req OR ui")
        assert "|" in result

    def test_not_operator(self):
        result = QueryParser.parse("NOT deleted")
        assert "!" in result

    def test_prefix_search(self):
        result = QueryParser.parse("req*")
        assert "req:*" in result

    def test_phrase_search(self):
        result = QueryParser.parse('"exact phrase"')
        # Should produce phrase-match syntax
        assert "<->" in result

    def test_adjacent_operands_get_an_explicit_and(self):
        """H-244: ``to_tsquery`` rejects implicit AND, so the parser must
        spell it out (``plainto_tsquery`` used to silently supply it)."""
        assert QueryParser.parse("req ui") == "req & ui"

    def test_operator_expression_is_complete(self):
        assert QueryParser.parse("req AND ui") == "req & ui"
        assert QueryParser.parse("req OR ui") == "req | ui"
        assert QueryParser.parse("NOT deleted") == "! deleted"

    def test_punctuation_is_split_like_the_tsvector_parser(self):
        """Only word runs survive, so no user character can leak tsquery
        syntax (parentheses, colons, quotes) into the expression."""
        assert QueryParser.parse("foo(bar)") == "foo & bar"
        assert QueryParser.parse("foo:bar") == "foo & bar"

    def test_prefix_applies_to_the_last_word_run(self):
        assert QueryParser.parse("foo-bar*") == "foo & bar:*"

    def test_trailing_operator_is_dropped(self):
        assert QueryParser.parse("req AND") == "req"

    def test_special_chars_only_raises(self):
        with pytest.raises(ValidationError, match="empty tsquery"):
            QueryParser.parse("!!!")

    def test_empty_query_raises(self):
        with pytest.raises(ValidationError, match="empty"):
            QueryParser.parse("")

    def test_whitespace_only_raises(self):
        with pytest.raises(ValidationError, match="empty"):
            QueryParser.parse("   ")


# ---------- SearchService validation ----------


class TestSearchServiceValidation:
    def _make_ctx(self):
        ctx = MagicMock()
        ctx.active_roles = ("viewer",)
        ctx.tenant_id = uuid.uuid4()
        ctx.user_id = uuid.uuid4()
        return ctx

    def test_empty_query_raises(self):
        svc = SearchService()
        ctx = self._make_ctx()

        with patch("application.search_service.TenantContext"):
            with pytest.raises(ValidationError, match="empty"):
                svc.search(query="", ctx=ctx)

    def test_invalid_type_filter_raises(self):
        svc = SearchService()
        ctx = self._make_ctx()

        with patch("application.search_service.TenantContext"):
            with pytest.raises(ValidationError, match="Invalid type_filter"):
                svc.search(query="foo", ctx=ctx, type_filter=["UnknownType"])

    def test_page_less_than_1_raises(self):
        svc = SearchService()
        ctx = self._make_ctx()

        with patch("application.search_service.TenantContext"):
            with pytest.raises(ValidationError, match="page must be"):
                svc.search(query="foo", ctx=ctx, page=0)

    def test_limit_exceeds_max_raises(self):
        svc = SearchService()
        ctx = self._make_ctx()

        with patch("application.search_service.TenantContext"):
            with pytest.raises(ValidationError, match="limit must be"):
                svc.search(query="foo", ctx=ctx, limit=101)

    def test_limit_zero_raises(self):
        svc = SearchService()
        ctx = self._make_ctx()

        with patch("application.search_service.TenantContext"):
            with pytest.raises(ValidationError, match="limit must be"):
                svc.search(query="foo", ctx=ctx, limit=0)


# ---------- Relevance normalization (issue #827) ----------


class TestRelevanceNormalization:
    """`relevance_score` is defined on [0, 1]. Each pass's native scale is
    mapped by a monotone transform at score-creation time, so the bounds hold
    everywhere the value is exported (REST view + MCP tool) without any
    clamping in those consumers, and no ranking order changes."""

    def test_fulltext_ts_rank_is_clamped_to_unit_interval(self):
        assert _normalize_fulltext_score(0.27) == pytest.approx(0.27)
        assert _normalize_fulltext_score(2.5) == 1.0
        assert _normalize_fulltext_score(-0.1) == 0.0

    def test_fulltext_clamp_is_monotone(self):
        raws = [-1.0, 0.0, 0.06, 0.27, 0.9, 1.0, 3.0]
        mapped = [_normalize_fulltext_score(r) for r in raws]
        assert mapped == sorted(mapped)
        assert all(0.0 <= m <= 1.0 for m in mapped)

    def test_lexical_tiers_are_normalized_by_scale_maximum(self):
        assert _normalize_lexical_score(_SCORE_TITLE_EXACT) == 1.0
        assert _normalize_lexical_score(_SCORE_ID_SUBSTRING) == pytest.approx(
            _SCORE_ID_SUBSTRING / _SCORE_MAX
        )
        assert all(
            0.0 <= _normalize_lexical_score(raw) <= 1.0
            for raw in (_SCORE_TITLE_EXACT, 2.9, _SCORE_TITLE_PREFIX, 2.0, _SCORE_ID_SUBSTRING)
        )

    def test_lexical_normalization_preserves_tier_order(self):
        raws = [_SCORE_ID_SUBSTRING, 2.0, _SCORE_TITLE_PREFIX, 2.9, _SCORE_TITLE_EXACT]
        mapped = [_normalize_lexical_score(r) for r in raws]
        assert mapped == sorted(mapped)
        assert mapped[0] < mapped[-1]

    def test_cosine_distance_maps_to_bounded_similarity(self):
        # Identical vectors -> distance 0 -> similarity 1.
        assert _normalize_cosine_similarity(0.0) == 1.0
        # Orthogonal -> distance 1 -> similarity 0.
        assert _normalize_cosine_similarity(1.0) == 0.0
        # Opposite direction -> distance 2 -> similarity -1, clamped to 0.
        assert _normalize_cosine_similarity(2.0) == 0.0

    def test_cosine_normalization_is_monotone_decreasing_in_distance(self):
        distances = [0.0, 0.25, 0.5, 1.0, 1.5, 2.0]
        mapped = [_normalize_cosine_similarity(d) for d in distances]
        assert mapped == sorted(mapped, reverse=True)
        assert all(0.0 <= m <= 1.0 for m in mapped)

    def test_rrf_fusion_keeps_the_rank_internal(self):
        """Issue #2260: the fused RRF value is a *rank* quantity and must not
        leak into ``relevance_score``. It stays available as the internal
        ``fusion_score`` (normalized to [0, 1]); the exposed score is the
        hit's own absolute relevance."""

        def _hit(hit_id: str, score: float) -> SearchHit:
            return SearchHit(
                id=hit_id,
                artifact_type="Requirement",
                title=hit_id,
                description="",
                relevance_score=score,
                workspace_id="",
            )

        # "a" ranks first in every list, "b"/"c"/"d" only in one each.
        fused = _rrf_fuse(
            [_hit("a", 0.82), _hit("b", 0.41)],
            [_hit("a", 0.82), _hit("c", 0.13)],
            [_hit("a", 0.82), _hit("d", 0.27)],
        )

        by_id = {hit.id: hit for hit in fused}
        # The rank-derived fusion score is normalized to [0, 1] ...
        assert all(0.0 <= hit.fusion_score <= 1.0 for hit in fused)
        # A rank-0 hit in all three lists hits the theoretical maximum -> 1.0.
        assert by_id["a"].fusion_score == pytest.approx(1.0)
        expected_rank1 = (1.0 / (_RRF_K + 2)) / (3.0 / (_RRF_K + 1))
        assert by_id["b"].fusion_score == pytest.approx(expected_rank1)
        # ... but the published relevance is each hit's own native score, never
        # the shared 1/(1+rank) pattern the issue reported.
        assert {hit.id: hit.relevance_score for hit in fused} == {
            "a": 0.82,
            "b": 0.41,
            "c": 0.13,
            "d": 0.27,
        }
        for hit in fused:
            assert hit.relevance_score != pytest.approx(
                1.0 / (1 + [h.id for h in fused].index(hit.id))
            )


# ---------- Issue #2260: relevance_score is a similarity, not a rank ----------


def _make_semantic_hit(hit_id: str, distance: float) -> SearchHit:
    """A semantic-leg hit exactly as ``_semantic_search_hits`` would build it."""
    raw = _cosine_similarity(distance)
    return SearchHit(
        id=hit_id,
        artifact_type="Requirement",
        title=hit_id,
        description="",
        relevance_score=max(0.0, min(1.0, raw)),
        workspace_id=str(uuid.uuid4()),
        similarity_raw=raw,
    )


class TestDefaultRelevanceFloor:
    """The configurable semantic floor (``SEARCH_DEFAULT_MIN_SCORE``)."""

    def test_built_in_default_is_035(self, monkeypatch):
        monkeypatch.delenv("SEARCH_DEFAULT_MIN_SCORE", raising=False)
        assert _DEFAULT_MIN_SCORE == pytest.approx(0.35)
        assert _default_min_score() == pytest.approx(0.35)

    def test_env_override_is_honoured(self, monkeypatch):
        monkeypatch.setenv("SEARCH_DEFAULT_MIN_SCORE", "0.5")
        assert _default_min_score() == pytest.approx(0.5)

    def test_unparsable_or_out_of_range_env_falls_back(self, monkeypatch):
        for value in ("high", "-0.1", "1.5", "nan"):
            monkeypatch.setenv("SEARCH_DEFAULT_MIN_SCORE", value)
            assert _default_min_score() == pytest.approx(_DEFAULT_MIN_SCORE), value


@pytest.mark.django_db
class TestRelevanceScoreIsSimilarity2260:
    """Issue #2260: ``relevance_score`` is an absolute similarity in [0, 1] and
    ``min_score`` / ``total_count`` operate on that similarity."""

    def _ctx(self):
        ctx = MagicMock()
        ctx.active_roles = ("viewer",)
        ctx.tenant_id = uuid.uuid4()
        ctx.user_id = uuid.uuid4()
        return ctx

    def _search(self, monkeypatch, hits, **kwargs):
        """Run a vector-mode search whose semantic leg returns *hits*."""
        monkeypatch.delenv("SEARCH_DEFAULT_MIN_SCORE", raising=False)
        svc = SearchService()
        ctx = self._ctx()

        def _semantic(entity_type, *_args, **_kwargs):
            return list(hits) if entity_type == "Requirement" else []

        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.generate_embedding",
                return_value=[0.1] * 8,
            ),
            patch(
                "application.search_service._run_semantic_query",
                side_effect=_semantic,
            ),
        ):
            return svc.search(
                "irrelevant to the fixture",
                ctx,
                workspace_id=uuid.uuid4(),
                type_filter=["Requirement"],
                mode="vector",
                **kwargs,
            )

    def test_two_queries_produce_different_score_distributions(self, monkeypatch):
        first = self._search(
            monkeypatch,
            [
                _make_semantic_hit(str(uuid.uuid4()), 0.1),
                _make_semantic_hit(str(uuid.uuid4()), 0.3),
            ],
            min_score=0,
        )
        second = self._search(
            monkeypatch,
            [
                _make_semantic_hit(str(uuid.uuid4()), 0.55),
                _make_semantic_hit(str(uuid.uuid4()), 0.7),
            ],
            min_score=0,
        )

        first_scores = sorted(hit.relevance_score for hit in first.results)
        second_scores = sorted(hit.relevance_score for hit in second.results)
        assert first_scores == pytest.approx([0.7, 0.9])
        assert second_scores == pytest.approx([0.3, 0.45])
        # Neither distribution is the old 1/(1+rank) pattern (0.5, 0.333, ...).
        assert first_scores != pytest.approx(second_scores)
        for hit in first.results + second.results:
            assert 0.0 <= hit.relevance_score <= 1.0
            assert hit.similarity_raw is not None

    def test_default_floor_drops_semantically_weak_hits(self, monkeypatch):
        strong = _make_semantic_hit(str(uuid.uuid4()), 0.4)  # similarity 0.6
        weak = _make_semantic_hit(str(uuid.uuid4()), 0.75)  # similarity 0.25
        result = self._search(monkeypatch, [strong, weak])

        assert result.total_count == 1
        assert [hit.id for hit in result.results] == [strong.id]

    def test_nonsense_query_returns_an_honest_empty_list(self, monkeypatch):
        """Regression pin from the issue: a nonsense query must not return the
        nearest-neighbour tail as if it were relevant."""
        noise = [
            _make_semantic_hit(str(uuid.uuid4()), 0.9),
            _make_semantic_hit(str(uuid.uuid4()), 0.85),
            _make_semantic_hit(str(uuid.uuid4()), 0.95),
        ]
        result = self._search(monkeypatch, noise)

        assert result.results == []
        assert result.total_count == 0

    def test_total_count_is_post_filter(self, monkeypatch):
        hits = [
            _make_semantic_hit(str(uuid.uuid4()), distance)
            for distance in (0.1, 0.4, 0.5, 0.8)  # similarities 0.9, .6, .5, .2
        ]
        result = self._search(monkeypatch, hits)

        # Floor 0.35 keeps the first three; total_count counts only those.
        assert result.total_count == 3
        assert len(result.results) == 3
        assert all(hit.relevance_score >= _DEFAULT_MIN_SCORE for hit in result.results)

    def test_explicit_zero_disables_the_floor(self, monkeypatch):
        hits = [
            _make_semantic_hit(str(uuid.uuid4()), distance) for distance in (0.1, 0.9)
        ]
        result = self._search(monkeypatch, hits, min_score=0)

        assert result.total_count == 2
        assert len(result.results) == 2

    def test_explicit_min_score_filters_on_the_similarity(self, monkeypatch):
        hits = [
            _make_semantic_hit(str(uuid.uuid4()), distance)
            for distance in (0.1, 0.45, 0.7)  # similarities 0.9, 0.55, 0.3
        ]
        result = self._search(monkeypatch, hits, min_score=0.5)

        assert result.total_count == 2
        assert all(hit.relevance_score >= 0.5 for hit in result.results)

    def test_similarity_raw_keeps_the_unclamped_value(self, monkeypatch):
        negative = _make_semantic_hit(str(uuid.uuid4()), 1.2)  # cosine -0.2
        result = self._search(monkeypatch, [negative], min_score=0)

        assert len(result.results) == 1
        assert result.results[0].relevance_score == pytest.approx(0.0)
        assert result.results[0].similarity_raw == pytest.approx(-0.2)

    def test_default_floor_spares_literal_lexical_hits(self, monkeypatch):
        """The DEFAULT floor is a semantic floor: a hit that literally contains
        the query has no cosine to be judged by and must survive — otherwise
        ``mode=keyword`` would lose every description-only full-text match."""
        monkeypatch.delenv("SEARCH_DEFAULT_MIN_SCORE", raising=False)
        svc = SearchService()
        ctx = self._ctx()
        lexical_only = SearchHit(
            id=str(uuid.uuid4()),
            artifact_type="Requirement",
            title="Monitoring",
            description="",
            relevance_score=0.06,  # a weak full-text score, no similarity_raw
            workspace_id=str(uuid.uuid4()),
        )

        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.SearchService._search_entity_type",
                return_value=[lexical_only],
            ),
        ):
            result = svc.search(
                "monitoring",
                ctx,
                workspace_id=uuid.uuid4(),
                type_filter=["Requirement"],
                mode="keyword",
            )

        assert result.total_count == 1
        assert result.results[0].id == lexical_only.id

    def test_explicit_floor_does_apply_to_lexical_hits(self, monkeypatch):
        monkeypatch.delenv("SEARCH_DEFAULT_MIN_SCORE", raising=False)
        svc = SearchService()
        ctx = self._ctx()
        lexical_only = SearchHit(
            id=str(uuid.uuid4()),
            artifact_type="Requirement",
            title="Monitoring",
            description="",
            relevance_score=0.06,
            workspace_id=str(uuid.uuid4()),
        )

        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.SearchService._search_entity_type",
                return_value=[lexical_only],
            ),
        ):
            result = svc.search(
                "monitoring",
                ctx,
                workspace_id=uuid.uuid4(),
                type_filter=["Requirement"],
                mode="keyword",
                min_score=0.35,
            )

        assert result.total_count == 0
        assert result.results == []


# ---------- SearchService — search execution ----------


class TestSearchServiceExecution:
    def _make_ctx(self, tenant_id=None):
        ctx = MagicMock()
        ctx.active_roles = ("viewer",)
        ctx.tenant_id = tenant_id or uuid.uuid4()
        ctx.user_id = uuid.uuid4()
        return ctx

    def test_returns_search_result(self):
        svc = SearchService()
        ctx = self._make_ctx()

        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.SearchService._search_entity_type",
                return_value=[],
            ),
        ):
            result = svc.search(query="auth", ctx=ctx, workspace_id=uuid.uuid4())

        assert isinstance(result, SearchResult)
        assert result.page == 1
        assert result.limit == 20

    def test_type_filter_restricts_entity_types(self):
        """Only the specified entity type is searched."""
        svc = SearchService()
        ctx = self._make_ctx()

        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.SearchService._search_entity_type",
                return_value=[],
            ) as mock_search,
        ):
            svc.search(
                query="auth", ctx=ctx, workspace_id=uuid.uuid4(), type_filter=["Requirement"]
            )

        called_types = [c.kwargs["entity_type"] for c in mock_search.call_args_list]
        assert called_types == ["Requirement"]

    def test_all_types_searched_without_filter(self):
        svc = SearchService()
        ctx = self._make_ctx()

        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.SearchService._search_entity_type",
                return_value=[],
            ) as mock_search,
        ):
            svc.search(query="auth", ctx=ctx, workspace_id=uuid.uuid4())

        called_types = {c.kwargs["entity_type"] for c in mock_search.call_args_list}
        assert called_types == set(SEARCHABLE_ARTIFACT_TYPES)

    @pytest.mark.django_db
    def test_pagination_slices_results(self):
        """REQ-L3-SEARCH-006: page and limit correctly slice hits.

        P6 / D13: non-empty hits go through the lifecycle filter, which needs
        database access to resolve the ``outdated`` flag.
        """
        from application.search_service import SearchHit

        svc = SearchService()
        ctx = self._make_ctx(tenant_id=uuid.uuid4())

        fake_hits = [
            SearchHit(
                id=str(uuid.uuid4()),
                artifact_type="Requirement",
                title=f"Req {i}",
                description="",
                relevance_score=1.0 / (i + 1),
                workspace_id=str(uuid.uuid4()),
            )
            for i in range(10)
        ]

        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.SearchService._search_entity_type",
                return_value=fake_hits,
            ),
        ):
            result = svc.search(
                query="req", ctx=ctx, workspace_id=uuid.uuid4(), page=2, limit=3
            )

        assert result.total_count == 10 * len(SEARCHABLE_ARTIFACT_TYPES)
        assert result.page == 2
        assert result.limit == 3
        assert len(result.results) == 3

    def test_tenant_isolation_passes_tenant_id(self):
        """REQ-L3-SEARCH-005: tenant_id from ctx is forwarded to _search_entity_type."""
        svc = SearchService()
        tenant_uuid = uuid.uuid4()
        ctx = self._make_ctx(tenant_id=tenant_uuid)

        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.SearchService._search_entity_type",
                return_value=[],
            ) as mock_search,
        ):
            svc.search(
                query="auth", ctx=ctx, workspace_id=uuid.uuid4(), type_filter=["Requirement"]
            )

        assert mock_search.call_args.kwargs["tenant_id"] == tenant_uuid

    def test_raw_query_forwarded_for_lexical_pass(self):
        """#345: the unparsed query string must reach the per-type search so
        the lexical pass can substring-match it (the tsquery form cannot)."""
        svc = SearchService()
        ctx = self._make_ctx()

        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.SearchService._search_entity_type",
                return_value=[],
            ) as mock_search,
        ):
            svc.search(
                query="QA-AI", ctx=ctx, workspace_id=uuid.uuid4(), type_filter=["Requirement"]
            )

        assert mock_search.call_args.kwargs["raw_query"] == "QA-AI"

    def test_entity_type_failure_degrades_gracefully(self):
        """REQ-L3-SEARCH-009: error in one type yields empty hits for that type."""
        svc = SearchService()
        ctx = self._make_ctx()

        def _side_effect(entity_type, **kw):
            if entity_type == "Requirement":
                raise RuntimeError("DB timeout")
            return []

        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.SearchService._search_entity_type",
                side_effect=_side_effect,
            ),
        ):
            result = svc.search(query="auth", ctx=ctx, workspace_id=uuid.uuid4())

        assert isinstance(result, SearchResult)
        assert result.total_count == 0


# ---------- type_filter coverage (#345 Finding 2b) ----------


class TestTypeFilterCoverage:
    """`type_filter` used to allow only Requirement/ArchitectureElement/
    TestCase, so Needs, Goals and ADRs were unfilterable (400) even though
    they are artifacts a user would search for."""

    def _make_ctx(self):
        ctx = MagicMock()
        ctx.active_roles = ("viewer",)
        ctx.tenant_id = uuid.uuid4()
        ctx.user_id = uuid.uuid4()
        return ctx

    @pytest.mark.parametrize(
        "entity_type",
        [
            "Requirement",
            "ArchitectureElement",
            "TestCase",
            "StakeholderNeed",
            "Adr",
            "Risk",
            "Issue",
            "ChangeRequest",
            "Goal",
            "GlossaryTerm",
        ],
    )
    def test_type_filter_accepts_every_searchable_type(self, entity_type):
        svc = SearchService()
        ctx = self._make_ctx()

        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.SearchService._search_entity_type",
                return_value=[],
            ) as mock_search,
        ):
            svc.search(
                query="foo", ctx=ctx, workspace_id=uuid.uuid4(), type_filter=[entity_type]
            )

        assert entity_type in SEARCHABLE_ARTIFACT_TYPES
        assert mock_search.call_args.kwargs["entity_type"] == entity_type

    def test_main_goal_is_not_searchable(self):
        """MainGoal is deliberately excluded: it has no title, only a single
        aggregated ``content`` blob per workspace, and is a derived summary
        rather than an addressable artifact. Documented, not an oversight."""
        assert "MainGoal" not in SEARCHABLE_ARTIFACT_TYPES

        svc = SearchService()
        ctx = self._make_ctx()
        with patch("application.search_service.TenantContext"):
            with pytest.raises(ValidationError, match="Invalid type_filter"):
                svc.search(query="foo", ctx=ctx, type_filter=["MainGoal"])


# ---------- Lexical fallback against a real database (#345 Finding 2) ----------


def _seed_workspace(name: str):
    """Create Tenant + User + Workspace and a matching AuthContext."""
    from auth_tenancy.context import AuthContext, AuthMethod
    from persistence.models import Tenant, User, Workspace
    from persistence.tenancy import TenantContext

    tenant = Tenant.objects.create(name=name, slug=name)
    user = User.objects.create(
        username=f"{name}-user", email=f"{name}@example.com", tenant=tenant
    )
    TenantContext.set_tenant(tenant.id)
    workspace = Workspace.objects.create(tenant=tenant, name=f"{name}-ws")
    ctx = AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("editor",),
        auth_method=AuthMethod.API_KEY,
        api_key_id=None,
    )
    return tenant, workspace, ctx


def _seed_requirement(tenant, workspace, *, title: str, description: str, uid: str):
    from persistence.models import Artifact, Requirement

    artifact = Artifact.objects.create(
        tenant=tenant, workspace=workspace, artifact_type="Requirement"
    )
    return Requirement.objects.create(
        tenant=tenant,
        artifact=artifact,
        workspace=workspace,
        title=title,
        description=description,
        uid=uid,
    )


@pytest.mark.django_db(transaction=True)
class TestLexicalFallback:
    """The QA repro: a search for an artifact's own title or ID returned
    total_count 0 because only the tsvector pass existed."""

    def test_exact_title_substring_is_found(self):
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-lex-title")
        req = _seed_requirement(
            tenant,
            workspace,
            title="QA-AI Monitoring der CPU-Last",
            description="Beschreibung ohne den gesuchten Namen.",
            uid="REQ-QA-042",
        )
        try:
            result = SearchService().search(
                query="QA-AI", ctx=ctx, workspace_id=workspace.id
            )
        finally:
            TenantContext.clear_tenant()

        assert result.total_count >= 1
        hit = next(h for h in result.results if h.id == str(req.id))
        assert hit.artifact_type == "Requirement"
        # A title match must outrank any ts_rank score (measured: 0.27 for
        # this row via the full-text pass alone). "QA-AI" is a prefix of the
        # title — the _SCORE_TITLE_PREFIX tier — normalized by _SCORE_MAX
        # (issue #827).
        assert hit.relevance_score == pytest.approx(_SCORE_TITLE_PREFIX / _SCORE_MAX)
        assert 0.0 <= hit.relevance_score <= 1.0

    def test_partial_word_in_title_is_found(self):
        """The tsquery parser matches whole lexemes, so a fragment inside a
        word ("onitoring") is invisible to the full-text pass."""
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-lex-partial")
        req = _seed_requirement(
            tenant,
            workspace,
            title="QA-AI Monitoring der CPU-Last",
            description="Beschreibung.",
            uid="REQ-QA-043",
        )
        try:
            result = SearchService().search(
                query="onitoring", ctx=ctx, workspace_id=workspace.id
            )
        finally:
            TenantContext.clear_tenant()

        assert [h.id for h in result.results] == [str(req.id)]

    def test_uid_substring_is_found(self):
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-lex-uid")
        req = _seed_requirement(
            tenant,
            workspace,
            title="Irgendein Titel",
            description="Beschreibung.",
            uid="REQ-QA-4711",
        )
        try:
            result = SearchService().search(
                query="QA-4711", ctx=ctx, workspace_id=workspace.id
            )
        finally:
            TenantContext.clear_tenant()

        assert [h.id for h in result.results] == [str(req.id)]

    def test_raw_id_fragment_is_found(self):
        """The QA report searched for "00436a35" — an ID prefix."""
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-lex-id")
        req = _seed_requirement(
            tenant,
            workspace,
            title="Titel ohne Bezug",
            description="Beschreibung.",
            uid="REQ-QA-1",
        )
        fragment = str(req.id)[:8]
        try:
            result = SearchService().search(
                query=fragment, ctx=ctx, workspace_id=workspace.id
            )
        finally:
            TenantContext.clear_tenant()

        assert str(req.id) in [h.id for h in result.results]

    def test_lexical_hit_ranks_above_semantic_hit(self):
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-lex-rank")
        titled = _seed_requirement(
            tenant,
            workspace,
            title="QA-AI Dashboard",
            description="Nichts weiter.",
            uid="REQ-RANK-1",
        )
        described = _seed_requirement(
            tenant,
            workspace,
            title="Anderer Titel",
            description="Dieses Requirement erwähnt Dashboard im Text.",
            uid="REQ-RANK-2",
        )
        try:
            result = SearchService().search(
                query="Dashboard", ctx=ctx, workspace_id=workspace.id
            )
        finally:
            TenantContext.clear_tenant()

        ids = [h.id for h in result.results]
        assert str(titled.id) in ids
        assert str(described.id) in ids
        assert ids.index(str(titled.id)) < ids.index(str(described.id))

    def test_hit_is_not_duplicated_when_both_passes_match(self):
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-lex-dedupe")
        req = _seed_requirement(
            tenant,
            workspace,
            title="Monitoring",
            description="Monitoring der Systemlast.",
            uid="REQ-DEDUPE-1",
        )
        try:
            result = SearchService().search(
                query="Monitoring", ctx=ctx, workspace_id=workspace.id
            )
        finally:
            TenantContext.clear_tenant()

        assert [h.id for h in result.results].count(str(req.id)) == 1

    def test_every_relevance_score_is_bounded_to_unit_interval(self):
        """Issue #827 regression pin: the lexical pass used to emit raw CASE
        tiers (up to 3.0) straight into the API/MCP payload. After the fix
        every hit — from any pass — is in [0, 1]."""
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-normalized-bounds")
        exact = _seed_requirement(
            tenant,
            workspace,
            title="Monitoring",
            description="Beschreibung ohne Suchwort.",
            uid="REQ-NORM-1",
        )
        substring = _seed_requirement(
            tenant,
            workspace,
            title="Systemweites Monitoring Dashboard",
            description="Beschreibung ohne Suchwort.",
            uid="REQ-NORM-2",
        )
        try:
            result = SearchService().search(
                query="Monitoring",
                ctx=ctx,
                workspace_id=workspace.id,
                type_filter=["Requirement"],
            )
        finally:
            TenantContext.clear_tenant()

        assert {h.id for h in result.results} == {str(exact.id), str(substring.id)}
        for hit in result.results:
            assert 0.0 <= hit.relevance_score <= 1.0
        # Exact title match is the strongest lexical tier -> normalized 1.0.
        exact_hit = next(h for h in result.results if h.id == str(exact.id))
        assert exact_hit.relevance_score == pytest.approx(1.0)

    def test_normalization_preserves_lexical_tier_ranking(self):
        """Issue #827: normalization must be monotone — exact > prefix >
        substring survives the mapping onto [0, 1], and the returned list
        stays sorted by descending relevance."""
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-normalized-order")
        exact = _seed_requirement(
            tenant, workspace, title="Monitoring", description="x", uid="REQ-ORD-1"
        )
        prefix = _seed_requirement(
            tenant,
            workspace,
            title="Monitoring Dashboard",
            description="x",
            uid="REQ-ORD-2",
        )
        substring = _seed_requirement(
            tenant,
            workspace,
            title="System Monitoring",
            description="x",
            uid="REQ-ORD-3",
        )
        try:
            result = SearchService().search(
                query="Monitoring",
                ctx=ctx,
                workspace_id=workspace.id,
                type_filter=["Requirement"],
            )
        finally:
            TenantContext.clear_tenant()

        scores = {h.id: h.relevance_score for h in result.results}
        assert scores[str(exact.id)] > scores[str(prefix.id)] > scores[str(substring.id)]
        assert all(0.0 <= score <= 1.0 for score in scores.values())
        assert [h.id for h in result.results] == [
            str(exact.id),
            str(prefix.id),
            str(substring.id),
        ]

    def test_other_tenant_rows_stay_invisible(self):
        """Tenant isolation must hold for the new lexical pass too."""
        from persistence.tenancy import TenantContext

        tenant_a, workspace_a, _ = _seed_workspace("search-lex-tenant-a")
        _seed_requirement(
            tenant_a,
            workspace_a,
            title="QA-AI Geheim",
            description="Fremder Mandant.",
            uid="REQ-A-1",
        )
        TenantContext.clear_tenant()
        _, workspace_b, ctx_b = _seed_workspace("search-lex-tenant-b")
        try:
            result = SearchService().search(
                query="QA-AI", ctx=ctx_b, workspace_id=workspace_b.id
            )
        finally:
            TenantContext.clear_tenant()

        assert result.total_count == 0

    def test_single_character_query_skips_lexical_pass(self):
        """A 1-char needle would substring-match nearly every row."""
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-lex-short")
        _seed_requirement(
            tenant,
            workspace,
            title="Abc",
            description="Beschreibung.",
            uid="REQ-SHORT-1",
        )
        try:
            result = SearchService().search(
                query="A", ctx=ctx, workspace_id=workspace.id
            )
        finally:
            TenantContext.clear_tenant()

        assert result.total_count == 0

    def test_glossary_term_is_searchable_by_its_term_column(self):
        """GlossaryTerm stores its name in `term`, not `title` — the type
        mapping has to know that, otherwise the SQL blows up and the type
        silently degrades to zero hits."""
        from persistence.models import GlossaryTerm
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-lex-glossary")
        term = GlossaryTerm.objects.create(
            tenant=tenant,
            workspace=workspace,
            term="QA-AI Pipeline",
            definition="Die Prüfstrecke.",
        )
        try:
            result = SearchService().search(
                query="QA-AI",
                ctx=ctx,
                workspace_id=workspace.id,
                type_filter=["GlossaryTerm"],
            )
        finally:
            TenantContext.clear_tenant()

        assert [h.id for h in result.results] == [str(term.id)]
        assert result.results[0].title == "QA-AI Pipeline"

    def test_like_wildcards_in_query_are_matched_literally(self):
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-lex-wildcard")
        _seed_requirement(
            tenant,
            workspace,
            title="Kein Prozentzeichen hier",
            description="Beschreibung.",
            uid="REQ-WILD-1",
        )
        try:
            result = SearchService().search(
                query="%z%", ctx=ctx, workspace_id=workspace.id
            )
        finally:
            TenantContext.clear_tenant()

        assert result.total_count == 0


# ---------- parsed tsquery operators reach PostgreSQL (#2518 H-244) ----------


@pytest.mark.django_db(transaction=True)
class TestParsedOperatorsReachPostgres:
    """The parsed expression must be *executed as a tsquery*.

    Before H-244 the SQL fed it to ``plainto_tsquery``, which re-parses the
    string as plain text and discards ``&``/``|``/``!``/``<->``/``:*`` -- so the
    documented QueryParser syntax never had any effect on the result.
    """

    def _search(self, workspace, ctx, query):
        return SearchService().search(
            query=query,
            ctx=ctx,
            workspace_id=workspace.id,
            type_filter=["Requirement"],
            mode="keyword",
        )

    def test_and_operator_narrows_fulltext_hits(self):
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-op-and")
        both = _seed_requirement(
            tenant,
            workspace,
            title="Kabelbaum Steuergerät",
            description="",
            uid="REQ-OP-1",
        )
        only_first = _seed_requirement(
            tenant,
            workspace,
            title="Kabelbaum Bremslicht",
            description="",
            uid="REQ-OP-2",
        )
        try:
            result = self._search(workspace, ctx, "kabelbaum AND steuergerät")
        finally:
            TenantContext.clear_tenant()

        ids = {hit.id for hit in result.results}
        assert str(both.id) in ids
        assert str(only_first.id) not in ids

    def test_or_operator_widens_fulltext_hits(self):
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-op-or")
        first = _seed_requirement(
            tenant, workspace, title="Kabelbaum", description="", uid="REQ-OP-3"
        )
        second = _seed_requirement(
            tenant, workspace, title="Bremslicht", description="", uid="REQ-OP-4"
        )
        unrelated = _seed_requirement(
            tenant, workspace, title="Steuergerät", description="", uid="REQ-OP-5"
        )
        try:
            result = self._search(workspace, ctx, "kabelbaum OR bremslicht")
        finally:
            TenantContext.clear_tenant()

        ids = {hit.id for hit in result.results}
        assert {str(first.id), str(second.id)} <= ids
        assert str(unrelated.id) not in ids

    def test_not_operator_excludes_matches(self):
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-op-not")
        wanted = _seed_requirement(
            tenant, workspace, title="Kabelbaum", description="", uid="REQ-OP-6"
        )
        excluded = _seed_requirement(
            tenant, workspace, title="Kabelbaum Steuergerät", description="", uid="REQ-OP-7"
        )
        try:
            result = self._search(workspace, ctx, "kabelbaum NOT steuergerät")
        finally:
            TenantContext.clear_tenant()

        ids = {hit.id for hit in result.results}
        assert str(wanted.id) in ids
        assert str(excluded.id) not in ids

    def test_prefix_operator_matches_word_prefix(self):
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-op-prefix")
        prefixed = _seed_requirement(
            tenant, workspace, title="Hypervisor Konfiguration", description="", uid="REQ-OP-8"
        )
        try:
            result = self._search(workspace, ctx, "hyper*")
        finally:
            TenantContext.clear_tenant()

        assert str(prefixed.id) in {hit.id for hit in result.results}

    def test_fulltext_sql_uses_to_tsquery(self):
        """Pin the SQL function itself: ``plainto_tsquery`` would discard the
        operators again even though QueryParser emits them."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-op-sql")
        _seed_requirement(
            tenant, workspace, title="Kabelbaum", description="", uid="REQ-OP-9"
        )
        try:
            with CaptureQueriesContext(connection) as captured:
                self._search(workspace, ctx, "kabelbaum AND steuergerät")
        finally:
            TenantContext.clear_tenant()

        sql = " ".join(entry["sql"] for entry in captured.captured_queries)
        assert "plainto_tsquery" not in sql
        assert "to_tsquery" in sql


# ---------- custom_fields from the backing Artifact (#934 WS1 follow-up) ----------


@pytest.mark.django_db(transaction=True)
class TestSearchCustomFieldsBackingArtifact:
    """Increment 1 required ``artifact.search`` to carry the backing Artifact's
    ``custom_fields``. Every type joined ``pl_artifact`` except ChangeRequest
    and GlossaryTerm, whose search rows have a nullable Artifact FK and so were
    silently left with ``{}``. These pin the two previously-missing types,
    including the NULL-FK row that a LEFT JOIN (not an inner join) must keep.
    """

    def test_glossary_term_hit_carries_backing_artifact_custom_fields(self):
        from persistence.models import Artifact, GlossaryTerm
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-cf-glossary")
        artifact = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="GlossaryTerm",
            custom_fields={"ws0_probe": "glossary-value"},
        )
        term = GlossaryTerm.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact=artifact,
            term="QA-AI Pipeline",
            definition="Die Prüfstrecke.",
        )
        try:
            result = SearchService().search(
                query="QA-AI",
                ctx=ctx,
                workspace_id=workspace.id,
                type_filter=["GlossaryTerm"],
            )
        finally:
            TenantContext.clear_tenant()

        assert [h.id for h in result.results] == [str(term.id)]
        assert result.results[0].custom_fields == {"ws0_probe": "glossary-value"}

    def test_change_request_hit_carries_backing_artifact_custom_fields(self):
        from persistence.models import Artifact, ChangeRequest
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-cf-change-request")
        artifact = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="ChangeRequest",
            custom_fields={"ws0_probe": "cr-value"},
        )
        cr = ChangeRequest.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            artifact=artifact,
            title="QA-AI Rollout",
        )
        try:
            result = SearchService().search(
                query="QA-AI",
                ctx=ctx,
                workspace_id=workspace.id,
                type_filter=["ChangeRequest"],
            )
        finally:
            TenantContext.clear_tenant()

        assert [h.id for h in result.results] == [str(cr.id)]
        assert result.results[0].custom_fields == {"ws0_probe": "cr-value"}

    def test_row_without_backing_artifact_is_kept_and_empty(self):
        """The FK is nullable, so the join must be a LEFT JOIN: a CR/term with
        no backing Artifact still has to be found, with empty custom_fields."""
        from persistence.models import GlossaryTerm
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-cf-no-artifact")
        term = GlossaryTerm.objects.create(
            tenant=tenant,
            workspace=workspace,
            term="QA-AI Ohne Artefakt",
            definition="Kein backing Artifact.",
        )
        try:
            result = SearchService().search(
                query="QA-AI",
                ctx=ctx,
                workspace_id=workspace.id,
                type_filter=["GlossaryTerm"],
            )
        finally:
            TenantContext.clear_tenant()

        assert [h.id for h in result.results] == [str(term.id)]
        assert result.results[0].custom_fields == {}


# ---------- item-level permission for every type (#2518 H-246) ----------


@pytest.mark.django_db(transaction=True)
class TestItemLevelPermissionForEveryType:
    """``_apply_row_visibility`` used to gate only Icd/TraceLink.

    For every other type the full-text/lexical legs bypassed the item-level
    rule layer, so a user denied an artifact with a ``none`` rule still saw it
    in a hit.
    """

    def test_requirement_with_none_rule_is_not_returned(self):
        from auth_tenancy.models import ItemPermission
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-item-perm")
        hidden = _seed_requirement(
            tenant, workspace, title="QA-AI Hidden", description="", uid="REQ-PERM-1"
        )
        visible = _seed_requirement(
            tenant, workspace, title="QA-AI Visible", description="", uid="REQ-PERM-2"
        )
        ItemPermission.objects.create(
            tenant=tenant,
            user_id=ctx.user_id,
            workspace=workspace,
            artifact_id=hidden.artifact_id,
            permission_level="none",
        )
        try:
            result = SearchService().search(
                query="QA-AI",
                ctx=ctx,
                workspace_id=workspace.id,
                type_filter=["Requirement"],
                mode="keyword",
            )
        finally:
            TenantContext.clear_tenant()

        ids = {hit.id for hit in result.results}
        assert str(hidden.id) not in ids
        assert str(visible.id) in ids

    def test_workspace_wide_none_rule_hides_every_hit(self):
        """A workspace-wide ``none`` rule applies through the artifact-level
        lookup instead of only to Icd/TraceLink."""
        from auth_tenancy.models import ItemPermission
        from persistence.tenancy import TenantContext

        tenant, workspace, ctx = _seed_workspace("search-item-ws-rule")
        _seed_requirement(
            tenant, workspace, title="QA-AI Workspace rule", description="", uid="REQ-PERM-3"
        )
        ItemPermission.objects.create(
            tenant=tenant,
            user_id=ctx.user_id,
            workspace=workspace,
            artifact_id=None,
            permission_level="none",
        )
        try:
            result = SearchService().search(
                query="QA-AI",
                ctx=ctx,
                workspace_id=workspace.id,
                type_filter=["Requirement"],
                mode="keyword",
            )
        finally:
            TenantContext.clear_tenant()

        assert result.total_count == 0


# ---------- Relevance threshold (issue #1170) ----------


class TestMinScoreFilter:
    """`min_score` is an opt-in relevance floor: hits below it are dropped
    after ranking but before `total_count`/pagination, so the reported count
    reflects the filtered set. Default 0 must keep the pre-#1170 behaviour
    (no filtering) — see the tool/description disclosure for why there is no
    positive default (the fused score band has no clean relevance gap).

    P6 / D13: the lifecycle filter resolves the ``outdated`` flag for every
    non-empty hit list, so these unit tests now need database access (the
    synthetic hits simply never match an outdated row).
    """

    pytestmark = pytest.mark.django_db

    def _make_ctx(self):
        ctx = MagicMock()
        ctx.active_roles = ("viewer",)
        ctx.tenant_id = uuid.uuid4()
        ctx.user_id = uuid.uuid4()
        return ctx

    def _hits(self, scores):
        return [
            SearchHit(
                id=str(uuid.uuid4()),
                artifact_type="TestCase",
                title=f"Hit {i}",
                description="",
                relevance_score=score,
                workspace_id=str(uuid.uuid4()),
            )
            for i, score in enumerate(scores)
        ]

    def _run(self, hits, **kwargs):
        svc = SearchService()
        ctx = self._make_ctx()
        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.SearchService._search_entity_type",
                return_value=hits,
            ),
        ):
            return svc.search(
                query="req",
                ctx=ctx,
                workspace_id=uuid.uuid4(),
                type_filter=["TestCase"],
                **kwargs,
            )

    def test_min_score_drops_hits_below_threshold(self):
        result = self._run(self._hits([0.9, 0.5, 0.2, 0.0]), min_score=0.5)
        assert [h.relevance_score for h in result.results] == [0.9, 0.5]
        assert result.total_count == 2

    def test_threshold_is_inclusive(self):
        result = self._run(self._hits([0.5, 0.499]), min_score=0.5)
        assert [h.relevance_score for h in result.results] == [0.5]
        assert result.total_count == 1

    def test_total_count_reflects_filtered_hits_before_pagination(self):
        result = self._run(
            self._hits([0.9, 0.8, 0.7, 0.6, 0.5, 0.1]),
            min_score=0.5,
            limit=2,
        )
        assert result.total_count == 5
        assert len(result.results) == 2
        assert [h.relevance_score for h in result.results] == [0.9, 0.8]

    def test_default_does_not_filter(self):
        result = self._run(self._hits([0.9, 0.1, 0.0]))
        assert result.total_count == 3

    def test_default_keeps_low_scoring_fulltext_matches(self):
        """Rationale for the default 0 (issue #1170): the normalized
        full-text scale is tiny (ts_rank measured at 0.06 in practice), so a
        positive default would silently drop valid full-text-only matches.
        The fused semantic band in the QA report (0.25-0.33) has no clean
        relevance gap either, so filtering stays opt-in."""
        result = self._run(self._hits([0.06, 0.02]))
        assert result.total_count == 2

    def test_explicit_zero_matches_default(self):
        result = self._run(self._hits([0.9, 0.0]), min_score=0.0)
        assert result.total_count == 2

    def test_negative_min_score_raises(self):
        with pytest.raises(ValidationError, match="min_score"):
            self._run(self._hits([0.9]), min_score=-0.1)

    def test_non_numeric_min_score_raises(self):
        with pytest.raises(ValidationError, match="min_score"):
            self._run(self._hits([0.9]), min_score="high")

    def test_min_score_above_one_raises(self):
        """F6b: ``min_score`` is a relevance floor in [0, 1]; ``> 1`` can never
        match and must be rejected rather than silently filtering everything."""
        with pytest.raises(ValidationError, match="min_score"):
            self._run(self._hits([0.9]), min_score=1.5)


# ---------- mode_used reporting (issue #2103) ----------


class TestModeUsed:
    """Issue #2103: the response must say which pass actually served it.

    ``hybrid`` is what the caller asked for; ``keyword`` is what ran when no
    query vector could be produced (no embedding provider / provider failure),
    because without the vector neither the per-type semantic pass nor the
    cross-type entity pass can contribute anything. A *partial* semantic loss
    keeps ``hybrid`` -- ``degraded``/``degraded_reason`` already carry that
    information, and claiming ``keyword`` would understate what ran.
    """

    pytestmark = pytest.mark.django_db

    def _run(self, hits, *, types=None, embedding=None, **kwargs):
        svc = SearchService()
        ctx = MagicMock()
        ctx.active_roles = ("viewer",)
        ctx.tenant_id = uuid.uuid4()
        ctx.user_id = uuid.uuid4()
        with (
            patch("application.search_service.TenantContext"),
            patch(
                "application.search_service.SearchService._search_entity_type",
                return_value=hits,
            ),
            patch(
                "application.search_service._generate_query_embedding",
                return_value=(embedding, None),
            ) as generate,
        ):
            result = svc.search(
                query="req",
                ctx=ctx,
                workspace_id=uuid.uuid4(),
                type_filter=types or ["TestCase"],
                **kwargs,
            )
        return result, generate

    def _hits(self, scores=(0.9,)):
        return [
            SearchHit(
                id=str(uuid.uuid4()),
                artifact_type="TestCase",
                title=f"Hit {i}",
                description="",
                relevance_score=score,
                workspace_id=str(uuid.uuid4()),
            )
            for i, score in enumerate(scores)
        ]

    def test_hybrid_without_query_vector_reports_keyword(self):
        """A non-embeddable type filter never produces a query vector."""
        result, generate = self._run(self._hits(), mode="hybrid")
        generate.assert_not_called()
        assert result.mode_used == "keyword"

    def test_hybrid_with_query_vector_reports_hybrid(self):
        result, generate = self._run(
            self._hits(),
            types=["Requirement"],
            embedding=[0.1] * 8,
            mode="hybrid",
        )
        assert generate.called
        assert result.mode_used == "hybrid"

    def test_explicit_keyword_mode_reports_keyword(self):
        result, generate = self._run(self._hits(), mode="keyword")
        generate.assert_not_called()
        assert result.mode_used == "keyword"

    def test_vector_mode_reports_vector_even_without_a_vector(self):
        """``vector`` is reported as requested: nothing was substituted."""
        result, _generate = self._run(self._hits(), mode="vector")
        assert result.mode_used == "vector"

    def test_mode_used_defaults_to_hybrid_on_the_dataclass(self):
        """Constructing a SearchResult without the new field stays valid
        (MCP/REST tests and third-party callers build it positionally)."""
        assert SearchResult(results=[], total_count=0, page=1, limit=20).mode_used == "hybrid"


# ---------- Global ranking determinism (review finding F2) ----------


@pytest.mark.django_db(transaction=True)
class TestGlobalRankingDeterminism:
    """Review finding F2 (DoD): the global sort must be a *total* order.

    ``hits.sort(key=(-relevance_score, title))`` left two hits that share both
    a score and a title in whatever order :func:`_merge_hits` happened to
    produce — dict insertion order, itself derived from the SQL passes'
    ``ORDER BY``. The emitted ranking of such a tie was therefore not
    reproducible across two identical calls. Entity id is the final
    tiebreaker.
    """

    def test_identical_titles_are_ordered_by_entity_id_across_calls(self):
        from persistence.models import Artifact, Requirement
        from persistence.tenancy import TenantContext

        _LOW_ID = "00000000-0000-0000-0000-00000000000a"
        _HIGH_ID = "00000000-0000-0000-0000-0000000000ff"

        tenant, workspace, ctx = _seed_workspace("search-sort-tie")

        def _seed(requirement_id: str) -> None:
            artifact = Artifact.objects.create(
                tenant=tenant, workspace=workspace, artifact_type="Requirement"
            )
            Requirement.objects.create(
                id=requirement_id,
                tenant=tenant,
                artifact=artifact,
                workspace=workspace,
                title="Tied title row",
                description="",
                uid=f"REQ-SORT-{requirement_id[-2:]}",
            )

        # Created low-id first *on purpose*: every pass orders by
        # ``created_at DESC``, so the merge order is the exact reverse of the
        # expected id order. A title-only key therefore emits the tie
        # backwards instead of landing on the expected order by coincidence.
        _seed(_LOW_ID)
        _seed(_HIGH_ID)

        def _run():
            return SearchService().search(
                "Tied title row",
                ctx,
                workspace_id=workspace.id,
                type_filter=["Requirement"],
            )

        try:
            first = _run()
            second = _run()
        finally:
            TenantContext.clear_tenant()

        expected = [_LOW_ID, _HIGH_ID]
        # Precondition: both rows really do tie on score and title, so the id
        # tiebreaker is the only thing that can order them.
        assert {hit.title for hit in first.results} == {"Tied title row"}
        assert len({hit.relevance_score for hit in first.results}) == 1
        assert [hit.id for hit in first.results] == expected
        assert [hit.id for hit in second.results] == expected, (
            "the ranking of a score+title tie is not reproducible across "
            "identical calls"
        )


# ---------- _finalize_hits characterisation ----------


class TestFinalizeHits:
    """Direct characterisation of the post-merge finalisation helper.

    Ordering, relevance floor, ``total_count`` and pagination are checked
    without a query execution; the lifecycle filter and status annotation are
    patched so this tests the helper's own sequencing.
    """

    def _hit(
        self,
        hit_id,
        title,
        *,
        relevance_score=0.5,
        fusion_score=None,
        pinned=False,
    ):
        return SearchHit(
            id=hit_id,
            artifact_type="TestCase",
            title=title,
            description="",
            relevance_score=relevance_score,
            workspace_id="ws",
            fusion_score=fusion_score,
            pinned=pinned,
        )

    def _finalize(self, hits, **kwargs):
        defaults = {
            "page": 1,
            "limit": 20,
            "min_score": 0.0,
            "explicit_floor": False,
            "include_outdated": False,
            "tenant_id": uuid.uuid4(),
        }
        defaults.update(kwargs)
        with (
            patch(
                "application.search_service._filter_outdated_hits",
                side_effect=lambda hits, **_: hits,
            ),
            patch(
                "application.search_service._annotate_hit_status",
                side_effect=lambda page_hits, **_: page_hits,
            ),
        ):
            page_hits, total_count, _facets = _finalize_hits(hits, **defaults)
            return page_hits, total_count

    def test_ordering_uses_fusion_score_when_present(self):
        """A fused hit is ordered by internal fusion_score, not by its
        public relevance_score; ties fall back to pinned, title, id."""
        hits = [
            self._hit("id-b", "B", relevance_score=0.99, fusion_score=0.4),
            self._hit("id-a", "A", relevance_score=0.10, fusion_score=0.8),
            self._hit("id-c", "C", relevance_score=0.50, fusion_score=0.4),
        ]
        page_hits, total_count = self._finalize(hits)
        assert [h.id for h in page_hits] == ["id-a", "id-b", "id-c"]
        assert total_count == 3

    def test_pinned_wins_tie_before_title_and_id(self):
        hits = [
            self._hit("id-z", "A", relevance_score=0.8),
            self._hit("id-a", "Z", relevance_score=0.8, pinned=True),
        ]
        page_hits, _ = self._finalize(hits)
        assert [h.id for h in page_hits] == ["id-a", "id-z"]

    def test_floor_applies_before_total_count_and_pagination(self):
        hits = [
            self._hit("id-1", "1", relevance_score=0.9),
            self._hit("id-2", "2", relevance_score=0.8),
            self._hit("id-3", "3", relevance_score=0.7),
            self._hit("id-4", "4", relevance_score=0.2),
            self._hit("id-5", "5", relevance_score=0.1),
        ]
        page_hits, total_count = self._finalize(
            hits, min_score=0.5, explicit_floor=True, page=2, limit=2
        )
        assert total_count == 3
        assert [h.id for h in page_hits] == ["id-3"]

    def test_default_floor_skips_unscored_lexical_hits(self):
        low_lexical = SearchHit(
            id="id-lex",
            artifact_type="TestCase",
            title="Lexical",
            description="",
            relevance_score=0.1,
            workspace_id="ws",
            similarity_raw=None,
        )
        scored = self._hit("id-sem", "Semantic", relevance_score=0.2)
        scored.similarity_raw = 0.2
        page_hits, total_count = self._finalize(
            [low_lexical, scored], min_score=0.35, explicit_floor=False
        )
        assert [h.id for h in page_hits] == ["id-lex"]
        assert total_count == 1

    def test_status_annotation_runs_on_page_slice_only(self):
        hits = [
            self._hit("id-1", "1", relevance_score=0.9),
            self._hit("id-2", "2", relevance_score=0.8),
            self._hit("id-3", "3", relevance_score=0.7),
        ]
        with (
            patch(
                "application.search_service._filter_outdated_hits",
                side_effect=lambda hits, **_: hits,
            ),
            patch(
                "application.search_service._annotate_hit_status",
                side_effect=lambda page_hits, **_: page_hits,
            ) as annotate,
        ):
            page_hits, total_count, _facets = _finalize_hits(
                hits,
                page=1,
                limit=2,
                min_score=0.0,
                explicit_floor=False,
                include_outdated=False,
                tenant_id=uuid.uuid4(),
            )
        assert total_count == 3
        assert len(page_hits) == 2
        annotate.assert_called_once()
        # #2741: status is annotated for the filtered candidate set (needed by
        # the status filter and facets), not only the page slice.
        annotated_ids = [h.id for h in annotate.call_args.args[0]]
        assert annotated_ids == ["id-1", "id-2", "id-3"]

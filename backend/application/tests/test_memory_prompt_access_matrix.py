"""Regular guard: memory prompt/access matrix stays in sync with code.

Covers the user request to keep an overview of memory functions/accesses and
ensure new memory capabilities are visible in ReqogniLoom prompt/access surfaces.
"""
from pathlib import Path


_HERE = Path(__file__).resolve()
# host: <repo>/backend/application/tests/... -> parents[3]=<repo>
# container: /app/application/tests/... -> parents[2]=/app
REPO_ROOT = _HERE.parents[3] if (_HERE.parents[3] / "docs").exists() else _HERE.parents[2]
MATRIX = REPO_ROOT / "docs" / "memory-prompt-access-matrix.md"


def _read(rel: str) -> str:
    p = REPO_ROOT / rel
    if not p.exists():
        # container layout: REPO_ROOT=/app and files live under /app/...
        alt = rel.removeprefix("backend/")
        p = REPO_ROOT / alt
    return p.read_text(encoding="utf-8")


def test_memory_prompt_access_matrix_exists_and_covers_code_contract():
    assert MATRIX.exists(), "docs/memory-prompt-access-matrix.md missing"
    text = MATRIX.read_text(encoding="utf-8")

    slots = _read("backend/application/prompt_slots.py")
    variables = _read("backend/application/prompt_variables.py")
    memory_tool = _read("backend/mcp_server/tools/memory.py")
    urls = _read("backend/rest_api/urls.py")
    views_io = _read("backend/rest_api/views_io.py")

    # Prompt variables/constants from code must appear in matrix.
    for token in [
        "memory_context",
        "memory_artifact_context",
        "memory_workspace_context",
        "memory_user_context",
        "memory_facts_json",
        "memory_top_k",
        "memory_scopes",
        "memory_max_chars",
        "memory_format",
        "memory_include_dates",
        "memory_query_fields",
        "memory_section_heading",
    ]:
        assert token in variables
        assert token in text, token

    for token in [
        "bundle_compression",
        "interview.transcript_summary",
        "memory.extract",
        "search_summary",
        "artifact_summary",
        "artifact_type_summary",
        "quality_*",
    ]:
        assert token in slots or token == "quality_*"
        assert token in text, token

    # New/critical access surfaces.
    assert "memory.evidence_ask" in memory_tool
    assert "memory.evidence_ask" in text
    assert "memory.ask" in memory_tool and "memory.ask" in text
    assert "memory.session_summaries" in memory_tool and "memory.session_summaries" in text
    assert "memory-evidence-ask" in urls and "/memory/evidence-ask/" in text
    assert "/search/similar/" in views_io and "/search/similar/" in text
    assert "DuplicateCandidatesPanel" in text
    assert "MemoryAskPanel" in text

"""Contract for visible E2E flake rates and the quarantine list (#2670 F5)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = REPO_ROOT / "e2e" / "playwright.config.ts"
QUARANTINE = REPO_ROOT / "e2e" / "quarantine.json"
REPORT_SCRIPT = REPO_ROOT / "scripts" / "e2e_flake_report.py"


def _report_module():
    spec = importlib.util.spec_from_file_location("e2e_flake_report", REPORT_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ci_retries_are_capped_at_one() -> None:
    text = CONFIG.read_text(encoding="utf-8")
    assert "retries: process.env.CI ? 1 : 0" in text


def test_json_reporter_is_enabled() -> None:
    text = CONFIG.read_text(encoding="utf-8")
    assert "['json', { outputFile: 'playwright-report/results.json' }]" in text


def test_quarantine_list_exists_and_is_valid() -> None:
    data = json.loads(QUARANTINE.read_text(encoding="utf-8"))
    assert data["tests"] == []
    assert _report_module().validate_quarantine(QUARANTINE) == []


def test_quarantine_rejects_entries_without_ticket_or_owner(tmp_path: Path) -> None:
    path = tmp_path / "q.json"
    path.write_text(
        json.dumps({"tests": [{"test": "foo > bar", "issue": "later"}]}),
        encoding="utf-8",
    )
    errors = _report_module().validate_quarantine(path)
    assert any("issue reference" in error for error in errors)
    assert any("owner" in error for error in errors)


def test_flake_report_counts_retry_passes(tmp_path: Path) -> None:
    module = _report_module()
    report = {
        "suites": [
            {
                "title": "sample.spec.ts",
                "suites": [],
                "specs": [
                    {
                        "title": "stable",
                        "tests": [{"status": "expected"}],
                    },
                    {
                        "title": "retry-pass",
                        "tests": [{"status": "flaky"}],
                    },
                ],
            }
        ]
    }
    report_path = tmp_path / "results.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    rows = module.aggregate([report])
    flaky_id = next(key for key in rows if key.endswith("retry-pass"))
    assert rows[flaky_id]["flaky"] == 1
    assert rows[flaky_id]["runs"] == 1
    out = tmp_path / "summary.json"
    assert module.main([str(report_path), "--json-out", str(out)]) == 0
    summary = json.loads(out.read_text(encoding="utf-8"))
    assert summary[flaky_id]["flake_rate"] == 1.0

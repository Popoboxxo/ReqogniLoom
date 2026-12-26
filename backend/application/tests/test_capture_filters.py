"""Pure unit tests for the capture rule pre-filter (M-684, M-685)."""
from __future__ import annotations

from application.capture_filters import evaluate


def test_markdown_heading_and_quote_are_kept_as_requirements() -> None:
    heading = "# Das System muss jede Anforderung dauerhaft speichern"
    quote = "> Das System muss jede Anforderung dauerhaft speichern"
    assert evaluate(heading).keep is True
    assert evaluate(quote).keep is True


def test_markdown_block_with_key_value_prose_is_not_a_log_paste() -> None:
    text = "\n".join(
        [
            "Das System muss Folgendes leisten:",
            "Titel: Das Artefakt speichern",
            "Status: immer nachvollziehbar",
            "Quelle: der aktuelle Benutzer",
            "Frist: innerhalb von zwei Sekunden",
        ]
    )
    verdict = evaluate(text)
    assert verdict.keep is True, verdict


def test_real_log_paste_is_still_filtered() -> None:
    text = "\n".join(
        [
            "2026-11-27T10:00:01 INFO starting worker",
            "INFO retry=3",
            "    return self.run()",
            "2026-11-27T10:00:02 ERROR connection refused",
            "2026-11-27T10:00:03 ERROR gave up",
        ]
    )
    verdict = evaluate(text)
    assert verdict.keep is False
    assert verdict.reason == "code_or_log_paste"


def test_slash_command_is_still_filtered() -> None:
    verdict = evaluate("/status")
    assert verdict.keep is False
    assert verdict.reason == "command"

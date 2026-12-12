"""Unit tests for the shared UUID parsing primitives (AUD-015)."""
from __future__ import annotations

import uuid

import pytest

from persistence.errors import ValidationError
from persistence.identifiers import parse_uuid_or_none, parse_uuid_or_raise

_VALID = uuid.UUID("4f8c2f9e-1a2b-4c3d-8e4f-5a6b7c8d9e0f")


class TestParseUuidOrNone:
    """The lenient contract: malformed input degrades to ``None``."""

    def test_none_stays_none(self) -> None:
        assert parse_uuid_or_none(None) is None

    def test_uuid_passes_through(self) -> None:
        assert parse_uuid_or_none(_VALID) is _VALID

    def test_string_is_parsed(self) -> None:
        assert parse_uuid_or_none(str(_VALID)) == _VALID

    @pytest.mark.parametrize("value", ["not-a-uuid", "", 42, object()])
    def test_malformed_is_none(self, value: object) -> None:
        assert parse_uuid_or_none(value) is None


class TestParseUuidOrRaise:
    """The strict contract: malformed input raises the domain error."""

    def test_none_stays_none(self) -> None:
        assert parse_uuid_or_raise(None) is None

    def test_uuid_passes_through(self) -> None:
        assert parse_uuid_or_raise(_VALID) is _VALID

    def test_string_is_parsed(self) -> None:
        assert parse_uuid_or_raise(str(_VALID)) == _VALID

    def test_default_message_names_the_field(self) -> None:
        with pytest.raises(ValidationError, match="Field 'backup_id'"):
            parse_uuid_or_raise("nope", field="backup_id")

    def test_explicit_message_is_used_verbatim(self) -> None:
        with pytest.raises(ValidationError, match=r"Invalid ws: 'nope'"):
            parse_uuid_or_raise("nope", message="Invalid ws: 'nope'")

    def test_empty_string_is_malformed_by_default(self) -> None:
        with pytest.raises(ValidationError):
            parse_uuid_or_raise("")

    def test_empty_string_can_be_absent(self) -> None:
        assert parse_uuid_or_raise("", empty_is_none=True) is None

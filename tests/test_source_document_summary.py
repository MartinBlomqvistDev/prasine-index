"""Tests for what a source document read hands on: its summary's end and its years."""

from __future__ import annotations

import pytest

from ingest.source_document import _clean_summary, _stated_year


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('The claim is not supported as made."]', "The claim is not supported as made."),
        ('The claim is not supported as made."', "The claim is not supported as made."),
        ('The page says "net zero by 2050"', 'The page says "net zero by 2050"'),
        ("The report says so [PDF page 4]", "The report says so [PDF page 4]"),
        ('The report says ["net zero"]', 'The report says ["net zero"]'),
        ('He wrote \\"net zero\\".', 'He wrote "net zero".'),
    ],
)
def test_clean_summary(text: str, expected: str) -> None:
    assert _clean_summary(text) == expected


@pytest.mark.parametrize(
    ("value", "expected"), [(2024, 2024), (0, None), (None, None), ("2024", None), (1899, None)]
)
def test_stated_year(value: object, expected: int | None) -> None:
    assert _stated_year(value) == expected

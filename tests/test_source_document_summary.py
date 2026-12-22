"""Tests for the end of a source document summary, which goes to the judge as it stands."""

from __future__ import annotations

import pytest

from ingest.source_document import _clean_summary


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

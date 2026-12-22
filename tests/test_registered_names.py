"""Tests for finding a company under the names registers use for it."""

from __future__ import annotations

import pytest

from ingest import eprtr, eu_transparency_register
from ingest.name_matching import registered_names


def test_a_company_without_other_names_keeps_its_own() -> None:
    assert registered_names("ssab") == ("ssab",)


def test_transparency_register_finds_volvo_cars_and_not_ab_volvo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = eu_transparency_register._TRRecord
    monkeypatch.setattr(
        eu_transparency_register,
        "_cache_by_name",
        {
            "volvo": record("1", "Volvo AB", "Activated", "Companies & groups", "SWEDEN"),
            "volvo car corporation": record(
                "2", "Volvo Car Corporation AB", "Activated", "Companies & groups", "SWEDEN"
            ),
        },
    )
    found = eu_transparency_register._lookup("Volvo Cars")
    assert found is not None
    assert found.name == "Volvo Car Corporation AB"


def test_eprtr_collects_volvo_cars_group_companies_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    by_parent = {
        "volvo personvagnar": {2024: ["torslanda"]},
        "volvo car belgium": {2024: ["gent"]},
        "volvo powertrain, skövde": {2024: ["trucks"]},
    }
    monkeypatch.setattr(eprtr, "_get_cache", lambda: (by_parent, {}))
    assert eprtr._lookup("Volvo Cars") == {2024: ["torslanda", "gent"]}

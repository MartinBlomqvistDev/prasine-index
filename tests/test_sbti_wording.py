"""Tests for how a target register entry is put into words."""

from __future__ import annotations

from ingest.sbti import _build_summary, _SBTiRecord, describe_targets


def test_a_removed_commitment_gives_the_registers_reason() -> None:
    record = _SBTiRecord(
        name="Example Air",
        isin="",
        status="Commitment Removed",
        temp_classification="",
        net_zero_status="Commitment Removed",
        net_zero_year="",
        sector="",
        date="2023-01-05",
        details={"status_reason": "Expired commitment"},
    )
    assert 'as removed, with the reason "Expired commitment"' in _build_summary(
        "Example Air", record, is_sbti_claim=False
    )


def test_the_company_record_states_a_removed_commitment_once() -> None:
    text = describe_targets(
        {
            "company": "Example Air",
            "status": "Commitment Removed",
            "net_zero_status": "Commitment Removed",
            "status_reason": "Expired commitment",
        }
    )
    assert 'removed, with the reason "Expired commitment"' in text
    assert "no validated target" in text
    assert "classification none" not in text


def test_a_removed_commitment_beside_a_validated_target_keeps_both() -> None:
    text = describe_targets(
        {
            "company": "Example",
            "status": "Commitment Removed",
            "net_zero_status": "Validated Targets",
        }
    )
    assert "net-zero target validated" in text
    assert "no validated target" not in text


def test_a_net_zero_commitment_is_quoted_from_the_register() -> None:
    text = describe_targets(
        {
            "company": "Example",
            "status": "Validated Targets",
            "net_zero_status": "Commitment to Set Targets",
        }
    )
    assert 'net-zero target listed as "Commitment to Set Targets", not validated' in text

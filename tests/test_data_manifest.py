"""Tests for the data manifest: which local files a run's hashes cover.

The manifest is built over a temporary folder, so no real data file is read.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from core import data_manifest
from core.data_manifest import build_manifest, manifest_to_markdown
from ingest import eea_national, egt, eu_ets, gcpt, goget


def _manifest_over(root: Path, monkeypatch: pytest.MonkeyPatch) -> data_manifest.DataManifest:
    patterns = [
        (key, root if base == data_manifest._PROJECT_ROOT else root / "data", pattern)
        for key, base, pattern in data_manifest._PATTERNS
    ]
    monkeypatch.setattr(data_manifest, "_PATTERNS", patterns)
    monkeypatch.setattr(data_manifest, "_commit", lambda: "")
    return build_manifest()


class TestEutlOperators:
    """The installation and account holder names printed in reports are hashed."""

    def test_operators_file_is_hashed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "EUTL24").mkdir()
        content = b"REGISTRY_CODE,INSTALLATION_IDENTIFIER,INSTALLATION_NAME\nDK,80,Plant\n"
        (tmp_path / "EUTL24" / "operators_daily.csv").write_bytes(content)
        manifest = _manifest_over(tmp_path, monkeypatch)
        assert manifest.sources["eutl_operators"] == hashlib.sha256(content).hexdigest()[:16]
        assert manifest.sources["eutl"] == "not_present"
        assert "| EU ETS installation and account holder names (EU Transaction Log) | `" in (
            manifest_to_markdown(manifest)
        )

    def test_missing_operators_file_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert _manifest_over(tmp_path, monkeypatch).sources["eutl_operators"] == "not_present"

    @pytest.mark.skipif("EUTL_DAILY_CSV" in os.environ, reason="the EU ETS path is overridden")
    def test_the_manifest_hashes_the_file_the_ingest_reads(self) -> None:
        read = eu_ets._EUTL_DAILY_CSV.parent / "operators_daily.csv"
        hashed = [
            base / pattern
            for key, base, pattern in data_manifest._PATTERNS
            if key == "eutl_operators"
        ]
        assert [path.resolve() for path in hashed] == [read.resolve()]


def _hashed(key: str) -> list[Path]:
    """Return the paths the manifest entry for *key* can match, resolved."""
    return [
        (base / pattern).resolve() for name, base, pattern in data_manifest._PATTERNS if name == key
    ]


class TestManifestMatchesIngestPaths:
    """Each tracker and the EEA inventory are hashed from the file their ingest reads."""

    def test_gcpt(self) -> None:
        assert _hashed("gcpt") == [gcpt._XLSX_PATH.resolve()]

    def test_egt(self) -> None:
        assert _hashed("egt") == [egt._XLSX_PATH.resolve()]

    def test_goget(self) -> None:
        assert _hashed("goget_tracker") == [goget._XLSX_PATH.resolve()]

    def test_eea_national(self) -> None:
        assert _hashed("eea_national") == [eea_national._EEA_CSV.resolve()]

    def test_a_newer_download_beside_the_read_file_is_not_hashed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        read = tmp_path / gcpt._XLSX_PATH.name
        read.write_bytes(b"read")
        newer = tmp_path / "Global-Coal-Plant-Tracker-July-2026.xlsx"
        newer.write_bytes(b"newer")
        os.utime(newer, (read.stat().st_mtime + 60, read.stat().st_mtime + 60))
        monkeypatch.setattr(
            data_manifest,
            "_PATTERNS",
            [data_manifest._exact("gcpt", read)],
        )
        monkeypatch.setattr(data_manifest, "_commit", lambda: "")
        sources = build_manifest().sources
        assert sources["gcpt"] == hashlib.sha256(b"read").hexdigest()[:16]


def test_a_source_left_out_of_the_run_is_not_listed_as_read() -> None:
    manifest = build_manifest({"tpi"})
    assert manifest.sources["tpi"] == "not_used"
    assert "| Transition Pathway Initiative | *not used* |" in manifest_to_markdown(manifest)

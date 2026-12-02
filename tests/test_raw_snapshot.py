"""Raw snapshot tests: validate_cross_file against minimal TSV files.

Run: python -m unittest discover -s tests
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import gwas_raw_snapshot as snapshot  # noqa: E402


def source(role: str) -> snapshot.SourceSpec:
    return snapshot.SourceSpec(
        role=role,
        filename=f"{role}.tsv",
        source_url=f"https://example.org/{role}.tsv",
        format_version=None,
        load_policy="load",
        expected_column_count=None,
        expected_header=None,
        minimum_data_rows=1,
        download_filename=f"{role}.tsv",
        archive_type=None,
        archive_member=None,
    )


def validate(studies: list[str], associations: list[str], trait_mappings: list[str] | None = None) -> dict:
    """Each row is 'DATE ADDED TO CATALOG<TAB>STUDY ACCESSION'; every study gets one ancestry row.

    With trait_mappings (one 'Disease trait' per row), study rows add a third DISEASE/TRAIT column.
    """
    files = {
        "published_studies": studies,
        "published_associations": associations,
        "published_ancestries": [row.split("\t")[1] for row in studies],
    }
    headers = {
        "published_studies": "DATE ADDED TO CATALOG\tSTUDY ACCESSION",
        "published_associations": "DATE ADDED TO CATALOG\tSTUDY ACCESSION",
        "published_ancestries": "STUDY ACCESSION",
    }
    if trait_mappings is not None:
        files["trait_mappings"] = trait_mappings
        headers["trait_mappings"] = "Disease trait"
        headers["published_studies"] += "\tDISEASE/TRAIT"
    config = snapshot.PipelineConfig(
        snapshot_id="test",
        dataset="gwas_catalog",
        provider="test",
        output_root=Path("unused"),
        declared_data_date=None,
        distribution_release_date=None,
        pipeline_version="test",
        request_timeout_seconds=1,
        max_download_attempts=1,
        retry_base_seconds=0,
        sources=tuple(source(role) for role in files),
    )
    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp)
        profiles = {}
        for role, rows in files.items():
            path = staging / f"{role}.tsv"
            path.write_text("\n".join([headers[role], *rows]) + "\n", encoding="utf-8")
            profiles[role] = snapshot.profile_tsv(path)
        return snapshot.validate_cross_file(config, staging, profiles)


class StaleStudiesTest(unittest.TestCase):
    def test_r2026_10_03_warns_of_orphans_and_stale_studies(self) -> None:
        # The studies file stops at 2026-09-10; associations already has a study added on 2026-09-27.
        # Warnings, not errors: the loader turns these rows into Orphan Rows (#43, ADR-0007).
        report = validate(
            studies=["2026-09-10\tGCST1"],
            associations=["2026-09-10\tGCST1", "2026-09-27\tGCST2"],
        )
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["errors"], [])
        self.assertEqual(
            report["warnings"],
            [
                "published_associations contains study accessions absent from published_studies; "
                "count=1, examples=['GCST2']",
                "published_studies appears stale: latest DATE ADDED TO CATALOG 2026-09-10 "
                "< published_associations 2026-09-27",
            ],
        )
        self.assertEqual(report["metrics"]["published_studies_latest_date_added"], "2026-09-10")
        self.assertEqual(report["metrics"]["published_associations_latest_date_added"], "2026-09-27")

    def test_same_latest_date_adds_nothing(self) -> None:
        report = validate(
            studies=["2026-09-10\tGCST1", "2026-09-27\tGCST2"],
            associations=["2026-09-10\tGCST1", "2026-09-27\tGCST2"],
        )
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["warnings"], [])

    def test_invalid_dates_are_reported_without_hiding_other_errors(self) -> None:
        # 20260927 is not YYYY-MM-DD, so it is invalid and does not count as the latest date.
        report = validate(
            studies=["2026-09-10\tGCST1"],
            associations=["\tGCST1", "20260927\tGCST2"],
        )
        self.assertEqual(report["status"], "failed")
        self.assertEqual(
            report["errors"],
            [
                "published_associations contains invalid DATE ADDED TO CATALOG values; "
                "count=2, examples=[(2, ''), (3, '20260927')]",
            ],
        )
        self.assertEqual(
            report["warnings"],
            [
                "published_associations contains study accessions absent from published_studies; "
                "count=1, examples=['GCST2']",
            ],
        )
        self.assertIsNone(report["metrics"]["published_associations_latest_date_added"])


class FrozenTraitMappingsTest(unittest.TestCase):
    """#56: upstream trait_mappings stopped updating on 2025-08-13, so new studies' traits go unmapped."""

    def check(self, studies: list[str]) -> dict:
        return validate(
            studies=studies,
            associations=[row.rsplit("\t", 1)[0] for row in studies],
            trait_mappings=["asthma", "height"],
        )

    def test_frozen_mappings_warn(self) -> None:
        # Only studies added within 90 days of the latest date count: GCST1 is older and its trait is unmapped too.
        report = self.check(
            [
                "2026-01-01\tGCST1\tobsolete trait",
                "2026-08-20\tGCST2\tasthma",
                "2026-09-01\tGCST3\tnew trait a",
                "2026-09-10\tGCST4\tnew trait b",
            ]
        )
        self.assertEqual(report["status"], "passed")
        self.assertEqual(
            report["warnings"],
            [
                "trait_mappings appears frozen: 2 of 3 studies added since 2026-06-12 have a DISEASE/TRAIT "
                "absent from trait_mappings (67%); examples=['GCST3', 'GCST4']",
            ],
        )
        self.assertEqual(report["metrics"]["recent_studies"], 3)
        self.assertEqual(report["metrics"]["recent_studies_with_unmapped_trait"], 2)

    def test_updated_mappings_add_nothing(self) -> None:
        # 1 of 11 is under the 10% threshold for a few genuinely new traits; surrounding whitespace still matches.
        report = self.check(
            [f"2026-09-{day:02d}\tGCST{day}\t asthma " for day in range(1, 11)] + ["2026-09-11\tGCST11\tnew trait"]
        )
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["metrics"]["recent_studies_with_unmapped_trait"], 1)


if __name__ == "__main__":
    unittest.main()

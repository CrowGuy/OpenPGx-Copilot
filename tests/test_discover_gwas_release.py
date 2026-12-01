"""Discovery tests: FTP release directory, /v2/metadata pairing and Ensembl checks.

No network: fetch_text is patched. Run: python -m unittest discover -s tests
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import discover_gwas_release as discovery  # noqa: E402

CONTRACT = discovery.load_contract(ROOT / "raw/gwas_catalog/contracts/gwas_dataset_contract.json")
BASE = "https://ftp.ebi.ac.uk/pub/databases/gwas/releases/"


def index(*names: str) -> str:
    rows = "".join(f'<tr><td><a href="{name}">{name}</a></td></tr>' for name in names)
    return f'<html><body><table><tr><td><a href="/pub/databases/gwas/">Parent Directory</a></td></tr>{rows}</table></body></html>'


def release(data_date: str = "2026-11-17", dir_date: str = "2026-11-19", ensembl: str = "116") -> discovery.ReleaseInfo:
    y, m, d = dir_date.split("-")
    return discovery.ReleaseInfo(
        data_release_date=data_date,
        ensembl_version=ensembl,
        distribution_release_date=dir_date,
        release_dir_url=f"{BASE}{y}/{m}/{d}/",
    )


def discovered(info: discovery.ReleaseInfo) -> dict[str, discovery.HeadMetadata]:
    return {
        e.role: discovery.HeadMetadata(
            requested_url=info.release_dir_url + e.filename,
            effective_url=info.release_dir_url + e.filename,
            http_method="HEAD",
            http_status=200,
            headers={},
            filename=e.filename,
            content_length=100,
        )
        for e in CONTRACT.endpoints
    }


def evaluate(info: discovery.ReleaseInfo, accepted: str | None = None) -> tuple[str, list[str], list[str], str | None]:
    return discovery.evaluate(CONTRACT, info, discovered(info), None, accepted)


class ContractTest(unittest.TestCase):
    def test_contract_points_at_ftp_release_directories(self) -> None:
        self.assertIn("ftp.ebi.ac.uk", CONTRACT.allowed_hosts)
        self.assertIn("www.ebi.ac.uk", CONTRACT.allowed_hosts)
        self.assertEqual(CONTRACT.releases_base_url, BASE)
        filenames = {e.role: e.filename for e in CONTRACT.endpoints}
        self.assertEqual(filenames["published_studies"], "gwas-catalog-download-studies-v1.0.3.1.tsv")
        self.assertEqual(filenames["published_associations"], "gwas-catalog-associations_ontology-annotated-full.zip")


class ReleaseDirectoryTest(unittest.TestCase):
    def test_parse_index_dirs_keeps_only_dated_subdirectories(self) -> None:
        html = index("2025/", "2026/", "latest/", "experimental/", "README.txt")
        self.assertEqual(discovery.parse_index_dirs(html, 4), ["2025", "2026"])

    def test_discover_release_takes_latest_directory_and_metadata(self) -> None:
        pages = {
            CONTRACT.release_metadata_url: '{"data_release_date": "2026-11-17", "ensembl_version": "-"}',
            BASE: index("2025/", "2026/", "latest/"),
            BASE + "2026/": index("10/", "11/"),
            BASE + "2026/11/": index("02/", "19/"),
        }
        with mock.patch.object(discovery, "fetch_text", lambda contract, label, url: pages[url]):
            info = discovery.discover_release(CONTRACT)
        self.assertEqual(info, release(ensembl="-"))

    def test_discover_release_rejects_empty_directory(self) -> None:
        pages = {
            CONTRACT.release_metadata_url: '{"data_release_date": "2026-11-17", "ensembl_version": "116"}',
            BASE: index("2026/"),
            BASE + "2026/": index(),
        }
        with mock.patch.object(discovery, "fetch_text", lambda contract, label, url: pages[url]):
            with self.assertRaises(discovery.DiscoveryError):
                discovery.discover_release(CONTRACT)


class EvaluateTest(unittest.TestCase):
    def test_paired_release_with_expected_ensembl_is_candidate(self) -> None:
        status, reasons, _, date = evaluate(release())
        self.assertEqual((status, reasons, date), ("candidate_ready", [], "2026-11-17"))

    def test_directory_too_far_after_metadata_date_needs_review(self) -> None:
        status, reasons, _, _ = evaluate(release(dir_date="2026-11-25"))
        self.assertEqual(status, "review_required")
        self.assertIn("8 days", reasons[0])

    def test_metadata_newer_than_latest_directory_waits(self) -> None:
        status, _, warnings, _ = evaluate(release(data_date="2026-11-20"))
        self.assertEqual(status, "no_new_release")
        self.assertTrue(any("not on FTP yet" in w for w in warnings))

    def test_changed_ensembl_needs_review(self) -> None:
        status, reasons, _, _ = evaluate(release(ensembl="117"))
        self.assertEqual(status, "review_required")
        self.assertIn("e116 to e117", reasons[0])

    def test_unlabeled_ensembl_needs_review(self) -> None:
        status, reasons, _, _ = evaluate(release(ensembl="-"))
        self.assertEqual(status, "review_required")
        self.assertIn("--accept-unlabeled-ensembl 2026-11-17", reasons[0])

    def test_unlabeled_ensembl_accepted_for_that_release_only(self) -> None:
        status, reasons, warnings, _ = evaluate(release(ensembl="-"), accepted="2026-11-17")
        self.assertEqual((status, reasons), ("candidate_ready", []))
        self.assertTrue(any("accepted" in w for w in warnings))

        status, reasons, _, _ = evaluate(release(ensembl="-"), accepted="2026-11-03")
        self.assertEqual(status, "review_required")
        self.assertTrue(any("does not match" in r for r in reasons))


class CandidateConfigTest(unittest.TestCase):
    def test_candidate_downloads_from_pinned_directory(self) -> None:
        info = release()
        candidate = discovery.build_candidate_config(CONTRACT, info, discovered(info))
        self.assertEqual(candidate["snapshot_id"], "r2026-11-17")
        self.assertEqual(candidate["declared_data_date"], "2026-11-17")
        self.assertEqual(candidate["distribution_release_date"], "2026-11-19")
        files = {f["role"]: f for f in candidate["files"]}
        studies = files["published_studies"]
        self.assertEqual(studies["source_url"], f"{BASE}2026/11/19/gwas-catalog-download-studies-v1.0.3.1.tsv")
        self.assertEqual(studies["filename"], "gwas-catalog-download-studies-v1.0.3.1.tsv")
        associations = files["published_associations"]
        self.assertEqual(associations["filename"], "gwas-catalog-download-associations-alt-full.tsv")
        self.assertEqual(associations["archive"]["download_filename"], "gwas-catalog-associations_ontology-annotated-full.zip")
        self.assertEqual(associations["format_version"], "v1.0.2")


if __name__ == "__main__":
    unittest.main()

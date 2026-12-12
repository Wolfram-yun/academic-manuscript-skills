# -*- coding: utf-8 -*-
"""Offline synthetic unit tests for oa-fulltext-verify (zero network calls)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pymupdf  # type: ignore
import fetch_pmc_fulltext as FPF
import verify_pdfs as VP


SAMPLE_JATS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<article article-type="research-article">
  <front>
    <journal-meta>
      <journal-title-group><journal-title>Journal of Example Biology</journal-title></journal-title-group>
    </journal-meta>
    <article-meta>
      <article-id pub-id-type="pmid">12345678</article-id>
      <article-id pub-id-type="pmc">PMC9999999</article-id>
      <article-id pub-id-type="doi">10.1000/j.example.2025.001</article-id>
      <title-group><article-title>Synthetic Macrophage Signaling Dynamics in Tissue Models</article-title></title-group>
      <contrib-group>
        <contrib contrib-type="author">
          <name><surname>Doe</surname><given-names>Jane</given-names></name>
        </contrib>
      </contrib-group>
      <pub-date pub-type="ppub"><year>2025</year></pub-date>
      <volume>12</volume><issue>3</issue><fpage>101</fpage><lpage>115</lpage>
    </article-meta>
  </front>
  <body><sec><title>Results</title><p>Synthetic body text.</p></sec></body>
  <back>
    <ref-list>
      <ref><mixed-citation>OtherAuthor 2010 Author Manuscript 10.1000/wrong.doi</mixed-citation></ref>
    </ref-list>
  </back>
</article>
"""


def _make_pdf(path: Path, pages_text: list[str]) -> None:
    doc = pymupdf.open()
    for text in pages_text:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()


class TestOaFulltextVerify(unittest.TestCase):
    def test_01_parse_meta_ignores_back_ref_list(self) -> None:
        meta = FPF.parse_meta(SAMPLE_JATS_XML)
        self.assertEqual(meta["doi"], "10.1000/j.example.2025.001")
        self.assertEqual(meta["pmid"], "12345678")
        self.assertEqual(meta["pmcid"], "PMC9999999")
        self.assertEqual(meta["first_author"], "Doe, Jane")
        self.assertEqual(meta["year"], "2025")
        self.assertEqual(meta["pages"], "101-115")
        # Must NOT be fooled by "Author Manuscript" inside <back><ref-list>
        self.assertEqual(meta["version_flag"], "")

    def test_02_safe_stem_preserves_pmid_within_budget(self) -> None:
        stem = FPF.safe_stem(
            "VeryLongSurnameExample",
            "2025",
            "A Very Long Scientific Manuscript Title That Must Be Cleanly Truncated Before Exceeding Limit",
            "12345678",
            max_len=72,
        )
        self.assertLessEqual(len(stem), 72)
        self.assertTrue(stem.endswith("_PMID12345678"))

    def test_03_verify_pdf_integrity_doi_and_am(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            good_pdf = Path(td) / "valid.pdf"
            _make_pdf(
                good_pdf,
                [
                    "Synthetic Paper Title DOI: 10.1000/j.example.2025.001 Introduction text for extraction check.",
                    "Page two results and discussion body text.",
                ],
            )
            info = VP.probe(str(good_pdf))
            ok, _ = VP.verdict(info, expected_doi="10.1000/j.example.2025.001")
            self.assertTrue(ok)
            bad_doi_ok, reason = VP.verdict(info, expected_doi="10.1000/other.2025.999")
            self.assertFalse(bad_doi_ok)
            self.assertIn("DOI", reason)

            am_pdf = Path(td) / "am.pdf"
            _make_pdf(
                am_pdf,
                [
                    "NIH Public Access Author Manuscript. Synthetic study text with enough characters to pass.",
                    "Second page of accepted manuscript.",
                ],
            )
            am_info = VP.probe(str(am_pdf))
            am_ok, am_reason = VP.verdict(am_info)
            self.assertTrue(am_ok)
            self.assertEqual(am_info["version_flag"], "AM/Postprint")
            self.assertIn("AM/Postprint", am_reason)

            html_fake = Path(td) / "challenge.pdf"
            html_fake.write_text("<html><body>Access Denied</body></html>", encoding="utf-8")
            fake_info = VP.probe(str(html_fake))
            fake_ok, _ = VP.verdict(fake_info)
            self.assertFalse(fake_ok)


if __name__ == "__main__":
    unittest.main()

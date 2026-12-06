# -*- coding: utf-8 -*-
"""Standalone synthetic regression tests for para-docx-edit (zero local private files needed)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import docx
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn

import cite_docx as C
import manuscript_sync as MS

APPLY_PLAN = os.path.join(SCRIPT_DIR, "apply_plan.py")


def _add_endnote_field(paragraph, rec_num: int, author: str, year: str, title: str, display: str) -> None:
    """Insert a genuine Word w:fldChar complex field mimicking an EndNote citation."""
    xml_payload = (
        f"<EndNote><Cite><Author>{author}</Author><Year>{year}</Year>"
        f"<RecNum>{rec_num}</RecNum><record><rec-number>{rec_num}</rec-number>"
        f"<titles><title>{title}</title></titles></record></Cite></EndNote>"
    )
    instr_text = f" ADDIN EN.CITE {xml_payload} "

    r_begin = paragraph.add_run()
    r_begin._r.append(parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="begin"/>'))

    r_instr = paragraph.add_run()
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = instr_text
    r_instr._r.append(instr)

    r_sep = paragraph.add_run()
    r_sep._r.append(parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="separate"/>'))

    r_disp = paragraph.add_run(display)
    r_disp.font.superscript = True

    r_end = paragraph.add_run()
    r_end._r.append(parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="end"/>'))


def _build_synthetic_docx(path: str) -> None:
    doc = docx.Document()
    p0 = doc.add_paragraph("〈1〉")
    p0.add_run("Tumor-associated myeloid cells regulate immune suppression")
    _add_endnote_field(p0, rec_num=17, author="Smith", year="2023", title="Myeloid checkpoint blockade in tumors", display="17")
    p0.add_run(" and tissue remodeling.")
    doc.save(path)


class TestSyntheticSmoke(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.work_docx = os.path.join(self.tmp.name, "manuscript_work.docx")
        self.backup_dir = os.path.join(self.tmp.name, "_backup")
        _build_synthetic_docx(self.work_docx)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_01_tokenize_and_write_preserves_endnote_field(self) -> None:
        doc = docx.Document(self.work_docx)
        _, p = C.locate(doc, {"marker": "〈1〉"})
        _, _, _, body_toks = C._extract_serial(C.tokenize(p))
        marked = C.to_marked(body_toks)
        self.assertIn("[[17]]", marked)

        plan = {
            "docx": self.work_docx,
            "backup_dir": self.backup_dir,
            "anchor": {"marker": "〈1〉"},
            "pairs": [
                {
                    "old": "Tumor-associated myeloid cells regulate immune suppression[[17]] and tissue remodeling.",
                    "new": "Tumor-associated macrophages modulate immune suppression[[17]] and tissue remodeling.",
                }
            ],
        }
        plan_path = os.path.join(self.tmp.name, "plan.json")
        with open(plan_path, "w", encoding="utf-8") as fh:
            json.dump(plan, fh, ensure_ascii=False)

        res = subprocess.run(
            [sys.executable, "-X", "utf8", APPLY_PLAN, plan_path, "--write", "--no-sync"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

        updated = docx.Document(self.work_docx)
        self.assertIn("Tumor-associated macrophages modulate", updated.paragraphs[0].text)
        _, p_after = C.locate(updated, {"marker": "〈1〉"})
        _, _, _, toks_after = C._extract_serial(C.tokenize(p_after))
        self.assertIn("[[17]]", C.to_marked(toks_after))
        self.assertTrue(os.path.isdir(self.backup_dir) and len(os.listdir(self.backup_dir)) == 1)

    def test_02_reject_desktop_backup_for_desktop_target(self) -> None:
        fake_desktop = os.path.join(self.tmp.name, "Desktop")
        os.makedirs(fake_desktop, exist_ok=True)
        desk_docx = os.path.join(fake_desktop, "draft.docx")
        _build_synthetic_docx(desk_docx)
        plan = {
            "docx": desk_docx,
            "backup_dir": os.path.join(fake_desktop, "_backup"),
            "anchor": {"marker": "〈1〉"},
            "pairs": [
                {
                    "old": "Tumor-associated myeloid cells regulate immune suppression[[17]] and tissue remodeling.",
                    "new": "Tumor-associated macrophages modulate immune suppression[[17]] and tissue remodeling.",
                }
            ],
        }
        plan_path = os.path.join(self.tmp.name, "bad_plan.json")
        with open(plan_path, "w", encoding="utf-8") as fh:
            json.dump(plan, fh, ensure_ascii=False)

        res = subprocess.run(
            [sys.executable, "-X", "utf8", APPLY_PLAN, plan_path, "--write", "--no-sync"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(res.returncode, 6, res.stdout + res.stderr)

    def test_03_personal_vault_and_desktop_guards(self) -> None:
        with self.assertRaises(ValueError):
            MS.assert_safe_target(r"<obsidian_root>\personal-vault\test.md")
        with self.assertRaises(ValueError):
            MS.assert_safe_target(r"C:\Users\demo\Desktop\sync_test")


if __name__ == "__main__":
    unittest.main()

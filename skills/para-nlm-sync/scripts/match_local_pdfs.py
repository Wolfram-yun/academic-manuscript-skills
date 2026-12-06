#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
0-Token Read-Only Docx Consistency Checker & Local/Zotero/Supplied-PDF Matcher
for para-nlm-sync & para-ref-audit.

Features:
  - Strictly READ-ONLY on desktop .docx, Zotero storage, and user-supplied PDF folders.
  - Verifies whether desktop benchmark .docx paragraphs match cached paragraph_input.json.
  - Indexes Zotero local PDFs via a temporary read-only copy of zotero.sqlite (DOI + title anchor).
  - Matches user-supplied PDFs in any folder (e.g. Desktop\tmp-wenxian) by reading actual
    Pages 1-3 text via PyMuPDF (title/DOI anchor — never trusts filenames alone).
  - Optionally copies newly matched PDFs into workspace _library/pdfs/, patches manifest.json,
    and outputs newly upgraded ref IDs (previously abstract-only -> now fulltext) for immediate
    MD conversion, NotebookLM upload, and mandatory fulltext patch re-audit (§3.6).
"""
from __future__ import annotations

import argparse
import os
import json
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pymupdf

DEFAULT_ZOTERO_DIR = Path(os.environ.get("ZOTERO_DATA_DIR", str(Path.home() / "Zotero")))


def norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def check_docx_vs_para_json(docx_path: Path, para_json_path: Path) -> Tuple[int, int]:
    from docx import Document

    doc = Document(str(docx_path))
    pj = json.loads(para_json_path.read_text(encoding="utf-8"))

    def norm_p(s: str) -> str:
        s = re.sub(r"^\s*〈\d+〉\s*", "", s or "")
        return re.sub(r"\s+", " ", s).strip()

    docx_norms = [(i, norm_p(p.text)) for i, p in enumerate(doc.paragraphs)]
    exact = 0
    total = len(pj.get("paragraphs") or [])
    for bp in pj.get("paragraphs") or []:
        btxt = norm_p(bp.get("text", ""))
        matched = False
        for i, dtxt in docx_norms:
            if dtxt[:55] == btxt[:55]:
                is_exact = dtxt == btxt
                print(f"  [DOCX] para={bp.get('id')} -> idx={i} | EXACT_MATCH={is_exact}")
                if is_exact:
                    exact += 1
                matched = True
                break
        if not matched:
            print(f"  [DOCX] para={bp.get('id')} -> NOT_FOUND_IN_DOCX")
    return exact, total


def index_zotero_pdfs(zotero_dir: Path) -> Tuple[Dict[str, Path], Dict[str, Path], Dict[str, Path]]:
    storage = zotero_dir / "storage"
    db = zotero_dir / "zotero.sqlite"
    by_key: Dict[str, Path] = {}
    by_title: Dict[str, Path] = {}
    by_doi: Dict[str, Path] = {}

    if storage.exists():
        for folder in storage.iterdir():
            if folder.is_dir():
                pdfs = list(folder.glob("*.pdf"))
                if pdfs:
                    by_key[folder.name] = pdfs[0]

    if db.exists():
        tmp_db = Path(tempfile.gettempdir()) / "zotero_ro_match_skill.sqlite"
        shutil.copy2(db, tmp_db)
        try:
            con = sqlite3.connect(str(tmp_db))
            cur = con.cursor()
            cur.execute(
                """
                SELECT ia.parentItemID, i_att.key
                FROM itemAttachments ia
                JOIN items i_att ON ia.itemID = i_att.itemID
                WHERE ia.contentType = 'application/pdf' OR lower(ia.path) LIKE '%.pdf'
                """
            )
            parent_to_pdf = {pid: by_key[key] for pid, key in cur.fetchall() if key in by_key}
            cur.execute(
                """
                SELECT idv.itemID, f.fieldName, iv.value
                FROM itemData idv
                JOIN fields f ON idv.fieldID = f.fieldID
                JOIN itemDataValues iv ON idv.valueID = iv.valueID
                WHERE f.fieldName IN ('title', 'DOI')
                """
            )
            meta: Dict[int, Dict[str, str]] = {}
            for iid, fn, val in cur.fetchall():
                meta.setdefault(iid, {})[fn] = val
            for pid, pdf_p in parent_to_pdf.items():
                m = meta.get(pid, {})
                if m.get("title"):
                    by_title[norm_title(m["title"])] = pdf_p
                if m.get("DOI"):
                    by_doi[m["DOI"].strip().lower()] = pdf_p
            con.close()
        finally:
            tmp_db.unlink(missing_ok=True)
    return by_key, by_title, by_doi


def scan_supplied_pdf_dir(pdf_dir: Path) -> List[Tuple[Path, str]]:
    """Read Pages 1-3 text of each PDF in supplied dir (strictly read-only)."""
    entries: List[Tuple[Path, str]] = []
    if not pdf_dir.exists():
        return entries
    for fp in sorted(pdf_dir.glob("*.pdf")):
        try:
            doc = pymupdf.open(str(fp))
            head = " ".join((doc[i].get_text("text") or "") for i in range(min(3, len(doc))))
            doc.close()
            entries.append((fp, norm_title(head)))
        except Exception:
            continue
    return entries


def title_matches_head(title: str, doi: str, head_norm: str) -> bool:
    if doi and norm_title(doi) in head_norm:
        return True
    nt = norm_title(title)
    if len(nt) < 20:
        return False
    # Check 6-word anchor from title (handles subtitle formatting differences)
    words = [w for w in nt.split() if len(w) >= 3]
    if len(words) >= 5:
        anchor = " ".join(words[:5])
        if anchor in head_norm:
            return True
    if len(words) >= 8:
        mid_anchor = " ".join(words[2:7])
        if mid_anchor in head_norm:
            return True
    return nt[:40] in head_norm


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="0-token read-only docx verifier and local/Zotero/supplied PDF matcher.")
    ap.add_argument("--docx", type=Path, default=None, help="Read-only benchmark .docx to verify against --para-json")
    ap.add_argument("--para-json", type=Path, default=None, help="Cached paragraph_input.json")
    ap.add_argument("--manifest", type=Path, default=None, help="Manifest JSON to match/update with local PDFs")
    ap.add_argument("--zotero-dir", type=Path, default=DEFAULT_ZOTERO_DIR, help="Zotero data directory (read-only)")
    ap.add_argument("--pdf-dir", type=Path, default=None, help="User-supplied PDF directory (read-only, e.g. Desktop\\tmp-wenxian)")
    ap.add_argument("--copy-to", type=Path, default=None, help="Optional workspace _library/pdfs dir to copy newly matched supplied PDFs")
    ap.add_argument("--write-manifest", action="store_true", help="Write matched pdf_path updates back into --manifest")
    args = ap.parse_args()

    if args.docx and args.para_json:
        ex, tot = check_docx_vs_para_json(args.docx, args.para_json)
        print(f"DOCX_CHECK: exact={ex}/{tot}")

    if not args.manifest:
        return 0

    raw = json.loads(args.manifest.read_text(encoding="utf-8"))
    is_list = isinstance(raw, list)
    items = raw if is_list else list((raw.get("records") or {}).values())

    z_key, z_title, z_doi = index_zotero_pdfs(args.zotero_dir) if args.zotero_dir and args.zotero_dir.exists() else ({}, {}, {})
    supplied = scan_supplied_pdf_dir(args.pdf_dir) if args.pdf_dir else []

    matched_zot = 0
    matched_sup = 0
    upgraded_refs: List[str] = []

    for it in items:
        rid = str(it.get("ref") or "")
        cur_pdf = it.get("pdf_path") or ""
        if cur_pdf and Path(cur_pdf).exists():
            continue
        title = it.get("title") or it.get("true_title") or it.get("real_title") or ""
        doi = (it.get("doi") or "").strip().lower()
        was_abstract = "ABSTRACT" in str(it.get("source_tier") or it.get("source_level") or "").upper() and not (
            it.get("xml_path") and Path(str(it["xml_path"])).exists()
        )

        found_pdf: Optional[Path] = None
        src_kind = ""

        # 1. Check user-supplied PDF folder by Pages 1-3 title/DOI anchor
        for sp, head_norm in supplied:
            if title_matches_head(title, doi, head_norm):
                found_pdf = sp
                src_kind = "LOCAL_SUPPLIED_PDF"
                matched_sup += 1
                break

        # 2. Check Zotero read-only index
        if not found_pdf and z_key:
            mk = re.search(r"Zotero_PDF\(([A-Z0-9]+)\)", str(it.get("source_tier") or ""))
            if mk and mk.group(1) in z_key:
                found_pdf = z_key[mk.group(1)]
            elif doi and doi in z_doi:
                found_pdf = z_doi[doi]
            elif title:
                nt = norm_title(title)
                if nt in z_title:
                    found_pdf = z_title[nt]
                else:
                    for zt, zp in z_title.items():
                        if len(nt) >= 35 and (nt[:40] == zt[:40] or nt in zt or zt in nt):
                            found_pdf = zp
                            break
            if found_pdf:
                src_kind = "ZOTERO_LOCAL_PDF"
                matched_zot += 1

        if found_pdf:
            final_path = found_pdf
            if src_kind == "LOCAL_SUPPLIED_PDF" and args.copy_to:
                args.copy_to.mkdir(parents=True, exist_ok=True)
                stem_tag = f"ref{int(rid):03d}" if rid.isdigit() else rid
                dst = args.copy_to / f"{stem_tag}_{found_pdf.stem[:36]}.pdf"
                shutil.copy2(found_pdf, dst)
                final_path = dst
            it["pdf_path"] = str(final_path)
            if src_kind == "LOCAL_SUPPLIED_PDF":
                it["source_tier"] = src_kind
            if was_abstract:
                upgraded_refs.append(rid)
            print(f"  + [{rid:>3}] {src_kind:<18} -> {final_path.name}")

    if args.write_manifest:
        args.manifest.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"MATCH_PDFS_DONE: total={len(items)} | new_supplied={matched_sup} | new_zotero={matched_zot} | upgraded_from_abstract={upgraded_refs}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

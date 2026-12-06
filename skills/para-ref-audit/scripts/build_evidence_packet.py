#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build compact evidence_packet.txt (<=150 lines/paper) using 4-tier full-text retrieval
for single-paragraph reference attribution audit (§4 & §12).

Priority:
  1. Local Zotero PDF (localhost:23119 API with trust_env=False, or read-only sqlite copy)
  2. Europe PMC fullTextXML (https://www.ebi.ac.uk/europepmc/webservices/rest/{PMCID}/fullTextXML)
  3. Open-access PDF/HTML from Europe PMC fullTextUrlList (stops immediately on 403/PoW/CAPTCHA)
  4. Abstract fallback (Europe PMC resultType=core or PubMed efetch XML via GET)

Safety:
  - Uses title as primary anchor; flags DOI/PMID misalignment instead of trusting polluted DOIs.
  - Local Zotero (localhost:23119) uses trust_env=False; external HTTP tries direct first and falls
    back once to system proxy (trust_env=True) on ConnectionError/Timeout. PubMed uses HTTP GET.
  - Emits <=30-line status table to stdout; full hit windows + 0-hit outlines go to evidence_packet.txt.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests  # noqa: E402


DEFAULT_ZOTERO = Path(os.environ.get("ZOTERO_DATA_DIR", str(Path.home() / "Zotero")))


def make_session(trust_env: bool) -> requests.Session:
    s = requests.Session()
    s.trust_env = trust_env
    s.headers.update({"User-Agent": "para-ref-audit/1.1 (mailto:research-audit@local)"})
    return s


class ExternalClient:
    """Try direct connection first; auto-fallback once to system proxy on network error."""

    def __init__(self) -> None:
        self.direct = make_session(trust_env=False)
        self.proxied = make_session(trust_env=True)
        self.prefer_proxy = False

    def get(self, url: str, **kwargs: Any) -> requests.Response:
        first, second = (self.proxied, self.direct) if self.prefer_proxy else (self.direct, self.proxied)
        try:
            return first.get(url, **kwargs)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            resp = second.get(url, **kwargs)
            self.prefer_proxy = second is self.proxied
            return resp


def norm_title_tokens(s: str) -> set:
    s = re.sub(r"[^a-z0-9\s]", " ", s.lower())
    return {w for w in s.split() if len(w) > 2}


def title_similarity(a: str, b: str) -> float:
    ta, tb = norm_title_tokens(a), norm_title_tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    return inter / max(1, min(len(ta), len(tb)))


def title_jaccard(a: str, b: str) -> float:
    ta, tb = norm_title_tokens(a), norm_title_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(1, len(ta | tb))


def is_erratum_record(title: str, pub_type: str = "") -> bool:
    tl = re.sub(r"<[^>]+>", "", title or "").strip().lower()
    ptl = (pub_type or "").lower()
    prefixes = (
        "author correction:",
        "publisher correction:",
        "correction:",
        "correction to:",
        "erratum:",
        "erratum to:",
        "erratum for:",
        "corrigendum:",
        "corrigendum to:",
        "corrigendum for:",
        "expression of concern:",
        "editorial expression of concern:",
        "retraction:",
        "retraction note:",
        "retraction of:",
        "retracted:",
    )
    if tl.startswith(prefixes):
        return True
    return any(
        k in ptl
        for k in ("erratum", "correction", "corrigendum", "retraction", "expression of concern")
    )


def strip_non_ascii(s: str) -> str:
    return re.sub(r"[^\x20-\x7E]", " ", s).strip()


def normalize_pdf_text(txt: str) -> str:
    txt = re.sub(r"\u00ad\s*", "", txt)
    txt = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", txt)
    txt = re.sub(r"(\w)-\s+(\w)", r"\1-\2", txt)
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n{2,}", "\n", txt)
    return txt.strip()


REF_HEADING_RE = re.compile(
    r"(?:^|\n)\s*(?:\d+\.?\s*)?(?:REFERENCES|References|BIBLIOGRAPHY|Bibliography|LITERATURE CITED|Literature Cited)\s*:?\s*(?:\n|$)"
)


def parse_pubmed_articles(xml_text: str) -> ET.Element:
    """Parse PubMed XML safely, handling concatenated <PubmedArticleSet> streams."""
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError:
        articles = re.findall(r"<PubmedArticle\b[^>]*>.*?</PubmedArticle>", xml_text, flags=re.DOTALL)
        if not articles:
            raise
        return ET.fromstring(f"<Root>{''.join(articles)}</Root>")


def trim_references_from_pages(pages: List[Tuple[str, str]]) -> Tuple[List[Tuple[str, str]], Optional[str]]:
    """Stop PDF keyword scanning at standalone References/Bibliography heading (Page 2+)."""
    trimmed: List[Tuple[str, str]] = []
    for idx, (loc, txt) in enumerate(pages):
        if idx >= 1:
            m = REF_HEADING_RE.search(txt)
            if m:
                head = txt[:m.start()].strip()
                if len(head) >= 40:
                    trimmed.append((loc, head))
                return trimmed, loc
        trimmed.append((loc, txt))
    return trimmed, None


def resolve_metadata(sess: Any, ref: Dict[str, Any], timeout: int) -> Dict[str, Any]:
    """Resolve authoritative metadata via title anchor first, then cross-check DOI/PMID."""
    title_guess = (ref.get("title_guess") or "").strip()
    raw_doi = (ref.get("doi") or "").strip().lower()
    raw_pmid = (ref.get("pmid") or "").strip()
    warnings: List[str] = []
    rec: Optional[Dict[str, Any]] = None

    epmc_ok = True

    def epmc_query(q: str) -> List[Dict[str, Any]]:
        nonlocal epmc_ok
        if not epmc_ok:
            return []
        try:
            r = sess.get(
                "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                params={"query": q, "resultType": "core", "format": "json", "pageSize": 5},
                timeout=timeout,
            )
            if r.status_code != 200:
                return []
            return r.json().get("resultList", {}).get("result", []) or []
        except Exception as e:
            epmc_ok = False
            warnings.append(f"EPMC_ERR:{type(e).__name__}")
            return []

    def pubmed_esearch_title_or_doi(term: str) -> str:
        try:
            r = sess.get(
                "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
                params={"db": "pubmed", "term": term, "retmode": "json", "retmax": 3},
                timeout=timeout,
            )
            if r.status_code == 200:
                ids = r.json().get("esearchresult", {}).get("idlist", []) or []
                return ids[0] if ids else ""
        except Exception as e:
            warnings.append(f"PM_ESEARCH_ERR:{type(e).__name__}")
        return ""

    want_erratum = is_erratum_record(title_guess)
    ref_year = str(ref.get("year") or "").strip()

    def _hit_pub_type(h: Dict[str, Any]) -> str:
        return ", ".join((h.get("pubTypeList", {}) or {}).get("pubType", []) or [])

    def _rank_hit(h: Dict[str, Any]) -> Tuple[int, int, int, float, float]:
        h_title = h.get("title", "") or ""
        h_pt = _hit_pub_type(h)
        h_doi = (h.get("doi") or "").strip().lower()
        h_year = str(h.get("pubYear") or "").strip()
        ov = title_similarity(title_guess, h_title) if title_guess else 0.0
        jac = title_jaccard(title_guess, h_title) if title_guess else 0.0
        err_ok = 1 if (want_erratum or not is_erratum_record(h_title, h_pt)) else 0
        doi_ok = 1 if (raw_doi and h_doi == raw_doi) else 0
        yr_ok = 1 if (ref_year and h_year == ref_year) else 0
        return (err_ok, doi_ok, yr_ok, round(jac, 4), round(ov, 4))

    def _merge_hits(cands: List[Dict[str, Any]], incoming: List[Dict[str, Any]]) -> None:
        seen_keys = {
            (str(x.get("pmid") or ""), str(x.get("doi") or "").lower(), str(x.get("title") or "").lower())
            for x in cands
        }
        for h in incoming:
            key = (str(h.get("pmid") or ""), str(h.get("doi") or "").lower(), str(h.get("title") or "").lower())
            if key not in seen_keys:
                seen_keys.add(key)
                cands.append(h)

    # 1. Title-anchored lookup + exact DOI check when needed to avoid erratum shadowing
    cands: List[Dict[str, Any]] = []
    if len(title_guess) >= 12:
        clean_t = strip_non_ascii(title_guess).replace('"', " ")
        hits = epmc_query(f'TITLE:"{clean_t}"')
        if not hits:
            hits = epmc_query(clean_t)
        _merge_hits(cands, hits)

    has_clean_doi_hit = any(
        raw_doi
        and (h.get("doi") or "").strip().lower() == raw_doi
        and (want_erratum or not is_erratum_record(h.get("title", ""), _hit_pub_type(h)))
        for h in cands
    )
    if raw_doi and not has_clean_doi_hit:
        _merge_hits(cands, epmc_query(f'DOI:"{raw_doi}"'))

    eligible: List[Dict[str, Any]] = []
    for h in cands:
        h_title = h.get("title", "") or ""
        h_doi = (h.get("doi") or "").strip().lower()
        ov = title_similarity(title_guess, h_title) if title_guess else 0.0
        if (not title_guess) or (ov >= 0.65) or (raw_doi and h_doi == raw_doi and ov >= 0.55):
            eligible.append(h)

    if eligible:
        best = max(eligible, key=_rank_hit)
        best_err_ok = _rank_hit(best)[0]
        if best_err_ok == 0:
            warnings.append("ERRATUM_ONLY_IN_EPMC")
            rec = None
        else:
            rec = best

    # 2. Fallback to PMID or DOI if title missed (still check title similarity if available)
    if rec is None and raw_pmid:
        hits = epmc_query(f"EXT_ID:{raw_pmid} AND SRC:MED")
        if hits:
            cand = hits[0]
            cand_pt = _hit_pub_type(cand)
            if want_erratum or not is_erratum_record(cand.get("title", ""), cand_pt):
                rec = cand
                if title_guess and title_similarity(title_guess, rec.get("title", "")) < 0.55:
                    warnings.append("PMID_TITLE_MISMATCH")

    if rec is None and raw_doi:
        hits = epmc_query(f'DOI:"{raw_doi}"')
        if hits:
            cand = max(hits, key=_rank_hit)
            cand_pt = _hit_pub_type(cand)
            if want_erratum or not is_erratum_record(cand.get("title", ""), cand_pt):
                rec = cand
                if title_guess and title_similarity(title_guess, rec.get("title", "")) < 0.55:
                    warnings.append("DOI_TITLE_MISMATCH")
            else:
                warnings.append("ERRATUM_ONLY_IN_EPMC")

    # Cross-check if title-resolved DOI disagrees with bibliography DOI
    resolved_doi = (rec.get("doi") or "").lower() if rec else ""
    if rec and raw_doi and resolved_doi and raw_doi != resolved_doi:
        warnings.append(f"DOI_MISALIGNED(bib={raw_doi},true={resolved_doi})")

    pmid = (rec.get("pmid") if rec else "") or raw_pmid
    pmcid = (rec.get("pmcid") if rec else "") or (ref.get("pmcid") or "")
    title = (rec.get("title") if rec else "") or title_guess
    pub_type = ", ".join((rec.get("pubTypeList", {}) or {}).get("pubType", []) or []) if rec else ""
    journal = (rec.get("journalInfo", {}).get("journal", {}).get("medlineAbbreviation") if rec else "") or ""
    year = str((rec.get("pubYear") if rec else "") or ref.get("year") or "")
    abstract = (rec.get("abstractText") if rec else "") or ""
    oa_urls = (rec.get("fullTextUrlList", {}) or {}).get("fullTextUrl", []) or [] if rec else []

    # PubMed esummary/efetch GET cross-check if abstract missing or PMID missing
    if not pmid and len(title_guess) >= 12:
        clean_t = strip_non_ascii(title_guess).replace('"', " ")
        pmid = pubmed_esearch_title_or_doi(f'"{clean_t}"[Title]') or (pubmed_esearch_title_or_doi(f'{raw_doi}[DOI]') if raw_doi else "")

    pm_title = ""
    pm_year = ""
    pm_journal = ""
    pm_pubtype = ""
    if pmid and (not abstract or not rec):
        try:
            r = sess.get(
                "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
                params={"db": "pubmed", "id": pmid, "retmode": "xml"},
                timeout=timeout,
            )
            if r.status_code == 200 and "<PubmedArticle" in r.text:
                root = parse_pubmed_articles(r.text)
                if not abstract:
                    abs_nodes = root.findall(".//Abstract/AbstractText")
                    abstract = " ".join("".join(n.itertext()).strip() for n in abs_nodes if "".join(n.itertext()).strip())
                if not pmcid:
                    for aid in root.findall(".//ArticleIdList/ArticleId"):
                        if aid.attrib.get("IdType") == "pmc":
                            pmcid = "".join(aid.itertext()).strip()
                t_el = root.find(".//ArticleTitle")
                if t_el is not None:
                    pm_title = "".join(t_el.itertext()).strip()
                j_el = root.find(".//Journal/ISOAbbreviation") or root.find(".//MedlineJournalInfo/MedlineTA")
                if j_el is not None:
                    pm_journal = "".join(j_el.itertext()).strip()
                y_el = root.find(".//JournalIssue/PubDate/Year")
                if y_el is not None:
                    pm_year = "".join(y_el.itertext()).strip()
                pt_els = root.findall(".//PublicationTypeList/PublicationType")
                if pt_els:
                    pm_pubtype = ", ".join("".join(x.itertext()).strip() for x in pt_els)
        except Exception as e:
            warnings.append(f"PM_EFETCH_ERR:{type(e).__name__}")

    return {
        "pmid": pmid,
        "pmcid": pmcid,
        "doi": resolved_doi or raw_doi,
        "title": re.sub(r"<[^>]+>", "", title or pm_title).strip(),
        "journal": journal or pm_journal,
        "year": year or pm_year,
        "pub_type": pub_type or pm_pubtype,
        "abstract": re.sub(r"<[^>]+>", " ", abstract).strip(),
        "oa_urls": oa_urls,
        "warnings": sorted(set(warnings)),
    }


def resolve_library_dir(out_dir: Path, explicit: Optional[Path]) -> Path:
    """Resolve shared project library dir (e.g. ref_checks/_library)."""
    if explicit is not None:
        return explicit
    if out_dir.name.lower() == "ref_checks":
        return out_dir / "_library"
    if out_dir.parent.name.lower() == "ref_checks" or (out_dir.parent / "_library").exists():
        return out_dir.parent / "_library"
    return out_dir / "_library"


def _slug_token(s: str, max_len: int = 32) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (s or "").strip()).strip("._-")
    return cleaned[:max_len] or "item"


def compute_paper_key(meta: Dict[str, Any], ref_entry: Dict[str, Any]) -> str:
    """Compute a stable canonical key across paragraphs."""
    pmid = (meta.get("pmid") or ref_entry.get("pmid") or "").strip()
    if pmid:
        return f"pmid_{_slug_token(pmid, 24)}"
    doi = (meta.get("doi") or ref_entry.get("doi") or "").strip().lower()
    if doi:
        return f"doi_{hashlib.sha1(doi.encode('utf-8')).hexdigest()[:12]}"
    pmcid = (meta.get("pmcid") or ref_entry.get("pmcid") or "").strip().upper()
    if pmcid:
        return f"pmcid_{_slug_token(pmcid, 24)}"
    title = (meta.get("title") or ref_entry.get("title_guess") or ref_entry.get("raw") or "").strip().lower()
    norm = re.sub(r"[^a-z0-9]+", " ", title).strip()
    return f"title_{hashlib.sha1(norm.encode('utf-8')).hexdigest()[:12]}"


def make_readable_stem(meta: Dict[str, Any], ref_entry: Dict[str, Any], paper_key: str) -> str:
    """Create a human-readable ASCII filename stem for PDF/MD/NotebookLM display."""
    raw = (ref_entry.get("raw") or "").strip()
    body = re.sub(r"^\s*(?:\[\d+\]|\d+[.)\t]+)\s*", "", raw)
    author_m = re.match(r"^([A-Za-z][A-Za-z'\-]+)", body)
    author = _slug_token(author_m.group(1), 18) if author_m else ""
    year = str(meta.get("year") or ref_entry.get("year") or "").strip()
    title_words = [
        w for w in re.findall(r"[A-Za-z0-9]+", meta.get("title") or ref_entry.get("title_guess") or "")
        if len(w) >= 3 and w.lower() not in {"the", "and", "for", "with", "from", "that", "into"}
    ][:4]
    title_part = "_".join(title_words)[:32]
    id_part = paper_key.replace("pmid_", "PMID").replace("pmcid_", "")
    if id_part.startswith(("doi_", "title_")):
        id_part = id_part[-8:]
    parts = [p for p in (author, year, title_part, id_part) if p]
    stem = "_".join(parts)
    return _slug_token(stem, 72)


def find_cached_record(lib_index: Dict[str, Any], ref_entry: Dict[str, Any]) -> Optional[Tuple[str, Dict[str, Any]]]:
    """Match an incoming ref_entry against _library/index.json without network calls."""
    papers: Dict[str, Any] = lib_index.get("papers") or {}
    if not papers:
        return None
    raw_pmid = (ref_entry.get("pmid") or "").strip()
    raw_doi = (ref_entry.get("doi") or "").strip().lower()
    raw_pmcid = (ref_entry.get("pmcid") or "").strip().upper()
    title_guess = (ref_entry.get("title_guess") or "").strip()

    if raw_pmid and f"pmid_{_slug_token(raw_pmid, 24)}" in papers:
        pk = f"pmid_{_slug_token(raw_pmid, 24)}"
        return pk, papers[pk]

    for pk, rec in papers.items():
        m = rec.get("meta") or {}
        if raw_pmid and (m.get("pmid") or "").strip() == raw_pmid:
            return pk, rec
        if raw_doi and (m.get("doi") or "").strip().lower() == raw_doi:
            return pk, rec
        if raw_pmcid and (m.get("pmcid") or "").strip().upper() == raw_pmcid:
            return pk, rec

    if len(title_guess) >= 16:
        want_erratum = is_erratum_record(title_guess)
        best_pk, best_rec, best_score = None, None, (0.0, 0.0)
        for pk, rec in papers.items():
            m = rec.get("meta") or {}
            cand_title = m.get("title") or rec.get("title_guess") or ""
            cand_pt = str(m.get("pub_type") or "")
            if not want_erratum and is_erratum_record(cand_title, cand_pt):
                continue
            cand_doi = (m.get("doi") or "").strip().lower()
            if raw_doi and cand_doi and raw_doi != cand_doi:
                continue
            if cand_title:
                jac = title_jaccard(title_guess, cand_title)
                ov = title_similarity(title_guess, cand_title)
                if jac >= 0.80 and ov >= 0.85 and (jac, ov) > best_score:
                    best_pk, best_rec, best_score = pk, rec, (jac, ov)
        if best_pk:
            return best_pk, best_rec
    return None


def try_zotero_pdf(
    sess: requests.Session,
    zotero_dir: Optional[Path],
    meta: Dict[str, Any],
    ref_entry: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[str, List[Tuple[str, str]], Path]]:
    """Tier 1: Fetch local Zotero PDF text as [(page_label, text), ...]."""
    if not zotero_dir or not (zotero_dir / "storage").exists():
        return None
    storage_dir = zotero_dir / "storage"
    pdf_path: Optional[Path] = None

    title_cands: List[str] = []
    for t in ((meta.get("title") or "").strip(), ((ref_entry or {}).get("title_guess") or "").strip()):
        if t and t not in title_cands:
            title_cands.append(t)
    doi_cands: List[str] = []
    for d in ((meta.get("doi") or "").strip().lower(), ((ref_entry or {}).get("doi") or "").strip().lower()):
        if d and d not in doi_cands:
            doi_cands.append(d)

    def _title_matches(it_title: str) -> bool:
        for tc in title_cands:
            if not is_erratum_record(tc) and is_erratum_record(it_title):
                continue
            if title_similarity(tc, it_title) >= 0.75 and title_jaccard(tc, it_title) >= 0.65:
                return True
        return False

    # 1a. Try running Zotero local API (trust_env=False)
    try:
        queries_z: List[str] = list(doi_cands)
        if title_cands:
            queries_z.append(" ".join(title_cands[0].split()[:6]))
        for q in queries_z:
            if not q:
                continue
            r = sess.get("http://localhost:23119/api/users/0/items", params={"q": q, "limit": 10}, timeout=2.5)
            if r.status_code == 200:
                for it in r.json():
                    data = it.get("data", {})
                    it_doi = (data.get("DOI") or "").lower()
                    it_title = data.get("title") or ""
                    if (it_doi and it_doi in doi_cands) or _title_matches(it_title):
                        ch = sess.get(f"http://localhost:23119/api/users/0/items/{it['key']}/children", timeout=2.5)
                        if ch.status_code == 200:
                            for c in ch.json():
                                cd = c.get("data", {})
                                if cd.get("contentType") == "application/pdf":
                                    ck = c["key"]
                                    cand_dir = storage_dir / ck
                                    if cand_dir.exists():
                                        pdfs = list(cand_dir.glob("*.pdf"))
                                        if pdfs:
                                            pdf_path = pdfs[0]
                                            break
                    if pdf_path:
                        break
            if pdf_path:
                break
    except Exception:
        pass

    # 1b. Read-only snapshot fallback on zotero.sqlite
    db_path = zotero_dir / "zotero.sqlite"
    if pdf_path is None and db_path.exists():
        try:
            with tempfile.TemporaryDirectory() as tmpd:
                tmp_db = Path(tmpd) / "zotero_ro.sqlite"
                shutil.copy2(db_path, tmp_db)
                conn = sqlite3.connect(f"file:{tmp_db.as_posix()}?mode=ro", uri=True)
                cur = conn.cursor()
                parent_ids: List[int] = []
                for dc in doi_cands:
                    cur.execute(
                        "SELECT id.itemID FROM itemData id JOIN itemDataValues v ON id.valueID=v.valueID "
                        "JOIN fields f ON id.fieldID=f.fieldID WHERE f.fieldName='DOI' AND lower(v.value)=?",
                        (dc,),
                    )
                    parent_ids.extend(row[0] for row in cur.fetchall())
                if not parent_ids:
                    for tc in title_cands:
                        words = [w for w in re.sub(r"[^A-Za-z0-9\s]", " ", tc).split() if len(w) >= 5][:3]
                        if not words:
                            continue
                        like_pat = f"%{'%'.join(words)}%"
                        cur.execute(
                            "SELECT id.itemID, v.value FROM itemData id JOIN itemDataValues v ON id.valueID=v.valueID "
                            "JOIN fields f ON id.fieldID=f.fieldID WHERE f.fieldName='title' AND v.value LIKE ?",
                            (like_pat,),
                        )
                        for iid, val in cur.fetchall():
                            if _title_matches(val):
                                parent_ids.append(iid)
                        if parent_ids:
                            break
                for pid in parent_ids:
                    cur.execute(
                        "SELECT i.key, ia.path FROM itemAttachments ia JOIN items i ON ia.itemID=i.itemID "
                        "WHERE ia.parentItemID=? AND ia.contentType='application/pdf'",
                        (pid,),
                    )
                    for att_key, att_path in cur.fetchall():
                        cand_dir = storage_dir / att_key
                        if cand_dir.exists():
                            pdfs = list(cand_dir.glob("*.pdf"))
                            if pdfs:
                                pdf_path = pdfs[0]
                                break
                    if pdf_path:
                        break
                conn.close()
        except Exception:
            pdf_path = None

    if not pdf_path or not pdf_path.exists():
        return None

    try:
        import pymupdf
        doc = pymupdf.open(str(pdf_path))
        pages: List[Tuple[str, str]] = []
        for idx, page in enumerate(doc, 1):
            pages.append((f"Page {idx}", normalize_pdf_text(page.get_text())))
        doc.close()
        if sum(len(t) for _, t in pages) > 300:
            return f"ZOTERO_PDF:{pdf_path.name}", pages, pdf_path
    except Exception:
        return None
    return None


def _extract_xml_para_text(el: ET.Element) -> str:
    """Extract paragraph/caption text without fusing inline float wrappers."""
    parts: List[str] = []

    def walk(node: ET.Element, is_root: bool = False) -> None:
        tag = node.tag.split("}")[-1] if "}" in str(node.tag) else str(node.tag)
        if tag in {"table-wrap", "fig", "supplementary-material", "disp-formula", "tex-math"} and not is_root:
            if node.tail:
                parts.append(node.tail)
            return
        if node.text:
            parts.append(node.text)
        for ch in node:
            walk(ch)
        if not is_root and node.tail:
            parts.append(node.tail)

    walk(el, is_root=True)
    return normalize_pdf_text("".join(parts))


def parse_pmc_xml_blocks(xml_text: str) -> Tuple[List[Tuple[str, str]], int]:
    """Parse PMC/EPMC XML into labeled blocks, covering direct body/p and floats-group captions."""
    root = ET.fromstring(xml_text)
    blocks: List[Tuple[str, str]] = []
    for ab in root.findall(".//front//abstract"):
        p_nodes = ab.findall(".//p")
        txt = " ".join(_extract_xml_para_text(p) for p in p_nodes) if p_nodes else normalize_pdf_text("".join(ab.itertext()))
        if txt:
            blocks.append(("Abstract", txt))

    body_chars = 0
    body = root.find(".//body")

    def walk_body(node: ET.Element, sec_name: str) -> None:
        nonlocal body_chars
        for ch in node:
            tag = ch.tag.split("}")[-1] if "}" in str(ch.tag) else str(ch.tag)
            if tag == "sec":
                t_el = ch.find("title")
                sub = normalize_pdf_text("".join(t_el.itertext())) if t_el is not None else sec_name
                walk_body(ch, sub or sec_name)
            elif tag == "p":
                ptxt = _extract_xml_para_text(ch)
                if ptxt:
                    blocks.append((f"Sec:{sec_name[:40]}", ptxt))
                    body_chars += len(ptxt)
            elif tag == "fig":
                lbl_el = ch.find("label")
                lbl = normalize_pdf_text("".join(lbl_el.itertext())) if lbl_el is not None else "Fig"
                cap_el = ch.find("caption")
                cap_txt = _extract_xml_para_text(cap_el) if cap_el is not None else _extract_xml_para_text(ch)
                if cap_txt:
                    blocks.append((f"FigCaption:{lbl[:24]}", cap_txt))
                    body_chars += len(cap_txt)

    if body is not None:
        walk_body(body, "Body")

    # Capture <fig> captions placed in <floats-group> (common in Cell / Immunity XMLs)
    for fg in root.findall(".//floats-group"):
        for fig in fg.findall(".//fig"):
            lbl_el = fig.find("label")
            lbl = normalize_pdf_text("".join(lbl_el.itertext())) if lbl_el is not None else "Fig"
            cap_el = fig.find("caption")
            cap_txt = _extract_xml_para_text(cap_el) if cap_el is not None else _extract_xml_para_text(fig)
            if cap_txt:
                blocks.append((f"FigCaption:{lbl[:24]}", cap_txt))
                body_chars += len(cap_txt)

    return blocks, body_chars


def try_epmc_xml(sess: Any, pmcid: str, timeout: int) -> Optional[Tuple[str, List[Tuple[str, str]], str]]:
    """Tier 2: Fetch Europe PMC fullTextXML, falling back to NCBI PMC efetch XML."""
    if not pmcid:
        return None
    norm_pmc = pmcid if pmcid.upper().startswith("PMC") else f"PMC{pmcid}"
    sources = [
        ("EPMC_XML", f"https://www.ebi.ac.uk/europepmc/webservices/rest/{norm_pmc}/fullTextXML"),
        ("NCBI_PMC_XML", f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id={norm_pmc}&retmode=xml"),
    ]
    for src_tag, url in sources:
        try:
            r = sess.get(url, timeout=timeout)
            if r.status_code != 200 or "<body" not in r.text:
                continue
            if "does not allow downloading of the full text" in r.text:
                continue
            blocks, body_chars = parse_pmc_xml_blocks(r.text)
            if body_chars > 300:
                return f"{src_tag}:{norm_pmc}", blocks, r.text
        except Exception:
            continue
    return None


def try_oa_url(sess: Any, oa_urls: List[Dict[str, Any]], timeout: int) -> Tuple[Optional[Tuple[str, List[Tuple[str, str]], bytes]], str]:
    """Tier 3: Check free OA PDF/HTML links without bypassing 403/PoW/CAPTCHA."""
    block_notes: List[str] = []
    for entry in oa_urls:
        if entry.get("availabilityCode") not in ("OA", "F"):
            continue
        url = entry.get("url") or ""
        style = (entry.get("documentStyle") or "").lower()
        if not url or style not in ("pdf", "html"):
            continue
        try:
            r = sess.get(url, timeout=timeout, allow_redirects=True)
            if r.status_code in (401, 403, 429):
                block_notes.append(f"HTTP_{r.status_code}")
                continue
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "pdf" in ctype or r.content[:4] == b"%PDF":
                import pymupdf
                doc = pymupdf.open(stream=r.content, filetype="pdf")
                pages = [(f"Page {i}", normalize_pdf_text(pg.get_text())) for i, pg in enumerate(doc, 1)]
                doc.close()
                if sum(len(t) for _, t in pages) > 300:
                    return ("OA_PDF", pages, r.content), ""
            else:
                txt_head = r.text[:4000]
                if "ncbi.pmc.pow" in txt_head or "captcha" in txt_head.lower() or "turnstile" in txt_head.lower():
                    block_notes.append("POW_OR_CAPTCHA")
                    continue
        except Exception as e:
            block_notes.append(type(e).__name__)
    return None, ",".join(sorted(set(block_notes)))


def parse_markdown_blocks(md_text: str) -> List[Tuple[str, str]]:
    """Parse academic Markdown (PDF/XML-converted or NLM source) into labeled blocks."""
    txt = (md_text or "").replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    if txt.startswith("---\n"):
        end_idx = txt.find("\n---\n", 4)
        if end_idx != -1:
            txt = txt[end_idx + 5 :]

    blocks: List[Tuple[str, str]] = []
    cur_loc = "Body"
    cur_buf: List[str] = []
    in_header_quotes = True

    def _flush() -> None:
        raw = "\n".join(cur_buf).strip()
        if raw:
            norm = normalize_pdf_text(raw)
            if len(norm) >= 20:
                blocks.append((cur_loc, norm))
        cur_buf.clear()

    for line in txt.splitlines():
        s = line.strip()
        if in_header_quotes:
            if (
                not s
                or s.startswith(">")
                or s.startswith("# ")
                or s == "---"
                or re.match(r"^[-*]\s+\*\*(?:Ref|First Author|Journal|Type|PMID|PMCID|DOI|Source Tier)\*\*", s, re.I)
            ):
                continue
            in_header_quotes = False
        m_page = re.match(r"^===\s*\[?(Page\s*\d+)\]?\s*===\s*$", s, re.I)
        if m_page:
            _flush()
            cur_loc = f"Page {re.sub(r'[^0-9]', '', m_page.group(1))}"
            continue
        m_h = re.match(r"^#{1,5}\s+(.+?)\s*$", s)
        if m_h:
            _flush()
            htitle = m_h.group(1).strip()
            low_h = htitle.lower()
            if "abstract" in low_h:
                cur_loc = "Abstract"
            elif re.fullmatch(r"page\s*\d+", low_h):
                cur_loc = f"Page {re.sub(r'[^0-9]', '', low_h)}"
            else:
                cur_loc = f"Sec:{htitle[:40]}"
            continue
        if s.startswith("<!--") and s.endswith("-->"):
            continue
        cur_buf.append(line)

    _flush()
    return blocks


def _extract_scansci_papers_dir() -> Path:
    """Resolve scansci-pdf local download folder without hardcoding client runtime paths."""
    cfg_path = Path.home() / ".scansci-pdf" / "config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
            out_dir = (cfg.get("output_dir") or "").strip()
            if out_dir:
                return Path(out_dir)
        except Exception:
            pass
    return Path.home() / ".scansci-pdf" / "papers"


def try_local_and_cloud_cache(
    lib_dir: Path,
    extra_dirs: List[Path],
    meta: Dict[str, Any],
    ref_entry: Dict[str, Any],
    readable_stem: str,
) -> Optional[Tuple[str, List[Tuple[str, str]], str, str]]:
    """Tier 1B: Reuse existing local _library/md, Cloud refs_md/pdfs, or scansci-pdf local PDFs."""
    pmid = re.sub(r"[^0-9]", "", str(meta.get("pmid") or ref_entry.get("pmid") or ""))
    doi = str(meta.get("doi") or ref_entry.get("doi") or "").strip().lower()
    doi_slug = re.sub(r"[^a-z0-9]+", "_", doi).strip("_") if doi else ""
    title_targets = [
        t for t in ((meta.get("title") or "").strip(), (ref_entry.get("title_guess") or "").strip()) if len(t) >= 12
    ]
    want_erratum = any(is_erratum_record(t) for t in title_targets)

    lib_md_dir = lib_dir / "md"
    lib_pdfs_dir = lib_dir / "pdfs"
    scansci_papers = _extract_scansci_papers_dir()

    cand_dirs: List[Tuple[str, Path]] = []
    seen_resolved: set = set()
    for lbl, dpath in [
        ("LOCAL_MD", lib_md_dir),
        *[("CLOUD", Path(p)) for p in extra_dirs],
        ("SCANSCI_LOCAL", scansci_papers),
    ]:
        try:
            if not dpath.is_dir():
                continue
            rp = str(dpath.resolve()).lower()
        except Exception:
            continue
        if rp in seen_resolved:
            continue
        seen_resolved.add(rp)
        cand_dirs.append((lbl, dpath))

    def _title_ok(cand_title: str) -> bool:
        if not cand_title or not title_targets:
            return False
        if not want_erratum and is_erratum_record(cand_title):
            return False
        return any(
            title_similarity(t, cand_title) >= 0.85 and title_jaccard(t, cand_title) >= 0.65
            for t in title_targets
        )

    # 1. Check .md files across local _library/md and cloud directories
    for lbl, dpath in cand_dirs:
        if lbl == "SCANSCI_LOCAL":
            continue
        tier_prefix = "LOCAL_MD" if lbl == "LOCAL_MD" else "CLOUD_MD"
        for md_file in sorted(dpath.glob("*.md")):
            fname = md_file.name
            if fname.lower().startswith("audit_") or md_file.stat().st_size < 500:
                continue
            head_txt = md_file.read_text(encoding="utf-8", errors="replace")[:4000]
            if "[仅摘要占位卡]" in head_txt:
                continue
            matched = False
            if pmid and (
                re.search(rf"(?:^|[_\W])(?:PMID)?{re.escape(pmid)}(?:[_\W.]|$)", fname, re.I)
                or re.search(rf"\bPMID\b[*`\s:：]{{1,6}}{re.escape(pmid)}\b", head_txt, re.I)
            ):
                matched = True
            elif doi and (
                (doi_slug and doi_slug in fname.lower()) or doi in head_txt.lower()
            ):
                matched = True
            else:
                m_h = re.search(r"^#\s+(.+)$", head_txt, flags=re.M)
                if m_h and _title_ok(m_h.group(1).strip()):
                    matched = True
            if not matched:
                continue

            full_txt = md_file.read_text(encoding="utf-8", errors="replace")
            blocks = parse_markdown_blocks(full_txt)
            if sum(len(t) for _, t in blocks) <= 500:
                continue
            local_md = lib_md_dir / fname
            if lbl != "LOCAL_MD" and not local_md.exists():
                lib_md_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(md_file, local_md)
            return f"{tier_prefix}:{fname}", blocks, "", str(local_md if local_md.exists() else md_file)

    # 2. Check .pdf files across cloud dirs and scansci local papers dir
    for lbl, dpath in cand_dirs:
        if lbl == "LOCAL_MD":
            continue
        tier_prefix = "SCANSCI_LOCAL_PDF" if lbl == "SCANSCI_LOCAL" else "CLOUD_PDF"
        for pdf_file in sorted(dpath.rglob("*.pdf")):
            if pdf_file.stat().st_size < 10_000:
                continue
            stem_low = pdf_file.stem.lower()
            stem_slug = re.sub(r"[^a-z0-9]+", "_", stem_low)
            matched = False
            if pmid and re.search(rf"(?:^|[_\W])(?:PMID)?{re.escape(pmid)}(?:[_\W]|$)", pdf_file.stem, re.I):
                matched = True
            elif doi_slug and doi_slug in stem_slug:
                matched = True
            elif len(re.findall(r"[a-z]{3,}", stem_low)) >= 4 and _title_ok(pdf_file.stem.replace("_", " ")):
                matched = True
            if not matched:
                continue
            try:
                import pymupdf
                doc = pymupdf.open(str(pdf_file))
                pages = [(f"Page {i}", normalize_pdf_text(pg.get_text())) for i, pg in enumerate(doc, 1)]
                doc.close()
                if sum(len(t) for _, t in pages) <= 300:
                    continue
            except Exception:
                continue
            dst_pdf = lib_pdfs_dir / f"{readable_stem}.pdf"
            if not dst_pdf.exists():
                lib_pdfs_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(pdf_file, dst_pdf)
            return f"{tier_prefix}:{pdf_file.name}", pages, str(dst_pdf), ""

    return None


class NlmReuseClient:
    """Lazy, non-fatal client to reuse existing fulltext sources uploaded to NotebookLM."""

    def __init__(self, notebook_id: str = "", expected_email: str = "") -> None:
        self.notebook_id = (notebook_id or "").strip()
        self.expected_email = (expected_email or "").strip()
        self.disabled = not bool(self.notebook_id)
        self.loaded = False
        self.nlm_exe = ""
        self.sources: List[Dict[str, str]] = []

    def _ensure_loaded(self) -> None:
        if self.loaded or self.disabled:
            return
        self.loaded = True
        found = shutil.which("nlm")
        if not found:
            cand = Path.home() / ".local" / "bin" / "nlm.exe"
            if cand.is_file():
                found = str(cand)
        if not found:
            self.disabled = True
            return
        self.nlm_exe = found

        if self.expected_email:
            try:
                rp = subprocess.run(
                    [self.nlm_exe, "login", "profile", "list"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
                )
                if rp.returncode != 0 or self.expected_email.lower() not in (rp.stdout or "").lower():
                    self.disabled = True
                    return
            except Exception:
                self.disabled = True
                return

        try:
            rl = subprocess.run(
                [self.nlm_exe, "source", "list", self.notebook_id, "--json"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25,
            )
            if rl.returncode != 0 or not (rl.stdout or "").strip():
                self.disabled = True
                return
            raw = json.loads(rl.stdout)
            if isinstance(raw, list):
                for it in raw:
                    if not isinstance(it, dict):
                        continue
                    sid = str(it.get("id") or "").strip()
                    stitle = str(it.get("title") or "").strip()
                    if sid and stitle and not stitle.lower().startswith("audit_"):
                        self.sources.append({"id": sid, "title": stitle})
        except Exception:
            self.disabled = True

    def try_fetch(
        self,
        meta: Dict[str, Any],
        ref_entry: Dict[str, Any],
        lib_md_dir: Path,
        readable_stem: str,
    ) -> Optional[Tuple[str, List[Tuple[str, str]], str]]:
        self._ensure_loaded()
        if self.disabled or not self.sources:
            return None

        pmid = re.sub(r"[^0-9]", "", str(meta.get("pmid") or ref_entry.get("pmid") or ""))
        doi = str(meta.get("doi") or ref_entry.get("doi") or "").strip().lower()
        doi_slug = re.sub(r"[^a-z0-9]+", "_", doi).strip("_") if doi else ""
        year = str(meta.get("year") or ref_entry.get("year") or "").strip()
        raw = str(ref_entry.get("raw") or "")
        body = re.sub(r"^\s*(?:\[\d+\]|\d+[.)\t]+)\s*", "", raw)
        m_au = re.match(r"^([A-Za-z][A-Za-z'\-]+)", body)
        surname = m_au.group(1).lower() if m_au else ""
        title_guess = str(meta.get("title") or ref_entry.get("title_guess") or "").strip()

        matched: Optional[Dict[str, str]] = None
        for src in self.sources:
            st = src["title"]
            st_low = st.lower()
            if pmid and re.search(rf"(?:^|[_\W])(?:PMID)?{re.escape(pmid)}(?:[_\W.]|$)", st, re.I):
                matched = src
                break
            if doi_slug and doi_slug in re.sub(r"[^a-z0-9]+", "_", st_low):
                matched = src
                break
            if surname and year and surname in st_low and year in st_low and title_guess:
                t_clean = st_low.replace("_", " ").replace("-", " ")
                if len(norm_title_tokens(title_guess)) >= 4 and title_similarity(title_guess, t_clean) >= 0.65:
                    matched = src
                    break

        if not matched:
            return None

        try:
            rc = subprocess.run(
                [self.nlm_exe, "source", "content", matched["id"]],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25,
            )
            if rc.returncode != 0:
                return None
            content = (rc.stdout or "").strip()
            if len(content) <= 500 or "[仅摘要占位卡]" in content[:1200]:
                return None
            blocks = parse_markdown_blocks(content)
            if sum(len(t) for _, t in blocks) <= 500:
                return None
            lib_md_dir.mkdir(parents=True, exist_ok=True)
            md_out = lib_md_dir / f"{readable_stem}.md"
            if not md_out.exists():
                if not content.lstrip().startswith("# "):
                    hdr = f"# {title_guess or matched['title']}\n\n> PMID: {pmid or '-'} | DOI: {doi or '-'} | Source: NLM ({matched['title']})\n\n"
                    md_out.write_text(hdr + content, encoding="utf-8")
                else:
                    md_out.write_text(content, encoding="utf-8")
            return f"NLM_MD:{matched['title']}", blocks, str(md_out)
        except Exception:
            return None


def discover_web_oa_urls(
    ext_client: ExternalClient,
    meta: Dict[str, Any],
    email: str,
    timeout: int,
) -> List[Dict[str, Any]]:
    """Tier 3B: Query OpenAlex, Unpaywall, and Semantic Scholar for lawful free OA PDF links."""
    doi = str(meta.get("doi") or "").strip()
    if not doi:
        return []
    t_lim = min(max(5, int(timeout)), 10)
    urls: List[str] = []
    seen_u: set = set()

    def _add(u: Any) -> None:
        if isinstance(u, str):
            cu = u.strip()
            if cu.startswith(("http://", "https://")) and cu not in seen_u:
                seen_u.add(cu)
                urls.append(cu)

    # 1. OpenAlex
    try:
        r = ext_client.get(
            f"https://api.openalex.org/works/https://doi.org/{doi}",
            params={"mailto": email} if email else None,
            timeout=t_lim,
        )
        if r.status_code == 200:
            data = r.json()
            _add((data.get("best_oa_location") or {}).get("pdf_url"))
            for loc in data.get("locations") or []:
                if isinstance(loc, dict):
                    _add(loc.get("pdf_url"))
    except Exception:
        pass

    # 2. Unpaywall (green OA repositories + publisher OA)
    if email:
        try:
            r = ext_client.get(
                f"https://api.unpaywall.org/v2/{doi}",
                params={"email": email},
                timeout=t_lim,
            )
            if r.status_code == 200:
                data = r.json()
                _add((data.get("best_oa_location") or {}).get("url_for_pdf"))
                for loc in data.get("oa_locations") or []:
                    if isinstance(loc, dict):
                        _add(loc.get("url_for_pdf"))
        except Exception:
            pass

    # 3. Semantic Scholar OpenAccessPdf
    try:
        r = ext_client.get(
            f"https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}",
            params={"fields": "openAccessPdf"},
            timeout=t_lim,
        )
        if r.status_code == 200:
            data = r.json()
            _add((data.get("openAccessPdf") or {}).get("url"))
    except Exception:
        pass

    return [{"availabilityCode": "OA", "documentStyle": "pdf", "url": u} for u in urls]


def try_scansci_legal_download(
    doi: str,
    lib_pdfs: Path,
    readable_stem: str,
    scansci_cmd: str = "",
    timeout: int = 45,
) -> Optional[Tuple[str, List[Tuple[str, str]], str]]:
    """Tier 3C: Lawful institutional/publisher API hook via scansci-pdf (--strategy legal_only)."""
    clean_doi = (doi or "").strip()
    if not clean_doi:
        return None
    cfg_path = Path.home() / ".scansci-pdf" / "config.json"
    if not cfg_path.is_file():
        return None
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None

    lawful_enabled = any(
        bool(cfg.get(k))
        for k in (
            "elsevier_api_key",
            "springer_api_key",
            "core_api_key",
            "vpnsci_enabled",
            "carsi_enabled",
            "ezproxy_enabled",
        )
    )
    if not lawful_enabled:
        return None

    cmd_base: Optional[List[str]] = None
    explicit = (scansci_cmd or os.environ.get("SCANSCI_PDF_PYTHON") or "").strip()
    if explicit and Path(explicit).exists():
        if Path(explicit).name.lower().startswith("python"):
            cmd_base = [explicit, "-m", "scansci_pdf"]
        else:
            cmd_base = [explicit]
    elif shutil.which("scansci-pdf"):
        cmd_base = [shutil.which("scansci-pdf") or "scansci-pdf"]
    elif importlib.util.find_spec("scansci_pdf") is not None:
        cmd_base = [sys.executable, "-m", "scansci_pdf"]

    if not cmd_base:
        return None

    try:
        with tempfile.TemporaryDirectory() as tmpd:
            cmd = [
                *cmd_base,
                "get",
                "--strategy",
                "legal_only",
                "--no-bibtex",
                "--output",
                tmpd,
                clean_doi,
            ]
            res = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
            )
            if res.returncode != 0:
                return None
            pdfs = [p for p in Path(tmpd).rglob("*.pdf") if p.stat().st_size > 10_000]
            if not pdfs:
                return None
            pdf_src = pdfs[0]
            if pdf_src.read_bytes()[:4] != b"%PDF":
                return None
            import pymupdf
            doc = pymupdf.open(str(pdf_src))
            pages = [(f"Page {i}", normalize_pdf_text(pg.get_text())) for i, pg in enumerate(doc, 1)]
            doc.close()
            if sum(len(t) for _, t in pages) <= 300:
                return None
            lib_pdfs.mkdir(parents=True, exist_ok=True)
            pdf_out = lib_pdfs / f"{readable_stem}.pdf"
            shutil.copy2(pdf_src, pdf_out)
            return "SCANSCI_LEGAL_PDF", pages, str(pdf_out)
    except Exception:
        return None


def split_sentences(blocks: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
    """Split labeled blocks into (location, sentence) pairs."""
    sents: List[Tuple[str, str]] = []
    for loc, txt in blocks:
        for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(\[\"'])", txt):
            s = s.strip()
            if len(s) >= 20:
                sents.append((loc, s))
    return sents


def build_keyword_patterns(qcfg: Dict[str, Any]) -> List[re.Pattern]:
    terms: List[str] = []
    for key in ("keywords", "synonyms", "doses"):
        val = qcfg.get(key) or []
        if isinstance(val, str):
            terms.append(val)
        else:
            terms.extend(str(x) for x in val if x)
    if not terms and qcfg.get("claim"):
        terms.extend(w for w in re.findall(r"[A-Za-z0-9\-+/]{4,}", str(qcfg["claim"])) if w.lower() not in {"with", "that", "this", "from", "have", "were"})
    patterns: List[re.Pattern] = []
    for t in sorted(set(terms), key=len, reverse=True):
        t_clean = t.strip()
        if not t_clean:
            continue
        # Flexible Gy/decimal/hyphen matching (handles 2Gy, 6,77%, RIPK1- dependent)
        if re.fullmatch(r"\d+(?:\.\d+)?\s*(?:Gy|gray|%)", t_clean, re.I):
            num = re.findall(r"\d+(?:\.\d+)?", t_clean)[0].replace(".", r"[.,]")
            unit = "(?:Gy|gray)" if "g" in t_clean.lower() else "%"
            patterns.append(re.compile(rf"\b{num}\s*{unit}\b", re.I))
        else:
            esc = re.escape(t_clean).replace(r"\-", r"[-\s]*").replace(r"\ ", r"\s+")
            patterns.append(re.compile(esc, re.I))
    return patterns


def format_paper_packet(
    ref_num: str,
    meta: Dict[str, Any],
    source_tier: str,
    blocks: List[Tuple[str, str]],
    qcfg: Dict[str, Any],
    window: int,
    max_lines: int,
    include_outline: bool,
    trimmed_at: Optional[str] = None,
) -> Tuple[List[str], int]:
    sents = split_sentences(blocks)
    pats = build_keyword_patterns(qcfg)
    hit_indices: List[int] = []
    for idx, (_, s) in enumerate(sents):
        if pats and any(p.search(s) for p in pats):
            hit_indices.append(idx)

    # Merge hit windows
    keep = set()
    for hi in hit_indices:
        for j in range(max(0, hi - window), min(len(sents), hi + window + 1)):
            keep.add(j)

    lines: List[str] = []
    lines.append(f"=== REF [{ref_num}] | SOURCE={source_tier} | PMID={meta.get('pmid') or '-'} | PMCID={meta.get('pmcid') or '-'} | DOI={meta.get('doi') or '-'} ===")
    lines.append(f"TITLE: {meta.get('title','')}")
    lines.append(f"META: {meta.get('journal','')} ({meta.get('year','')}) | PubType: {meta.get('pub_type','')}")
    if meta.get("warnings"):
        lines.append(f"ANCHOR_WARNING: {'; '.join(meta['warnings'])}")
    if trimmed_at:
        lines.append(f"REFERENCES_TRIMMED_AT: {trimmed_at}")
    if qcfg.get("claim"):
        lines.append(f"TARGET_CLAIM: {qcfg['claim']}")

    if keep:
        lines.append(f"--- KEYWORD HITS (matched={len(hit_indices)}, sentences_shown={len(keep)}) ---")
        prev = None
        for idx in sorted(keep):
            if len(lines) >= max_lines - 2:
                lines.append("[TRUNCATED AT MAX_LINES_PER_PAPER BUDGET]")
                break
            if prev is not None and idx > prev + 1:
                lines.append("  ---")
            loc, sent = sents[idx]
            lines.append(f"[{loc}] {sent}")
            prev = idx

    # 0-hit fallback (§12.2): extract section headings & paragraph opening sentences
    if not hit_indices or include_outline:
        lines.append("--- [OUTLINE_FALLBACK: Headings & Paragraph Opening Sentences] ---")
        seen_locs = set()
        for loc, txt in blocks:
            if len(lines) >= max_lines - 1:
                break
            first_sent = re.split(r"(?<=[.!?])\s+", txt.strip())[0][:260]
            if loc not in seen_locs or any(k in loc.lower() for k in ("result", "discuss", "abstract")):
                seen_locs.add(loc)
                lines.append(f"[{loc}] {first_sent}")

    return lines[:max_lines], len(hit_indices)


def _save_lib_index_merged(lib_index_path: Path, dirty_papers: Dict[str, Any]) -> Dict[str, Any]:
    """Re-read on-disk index.json and merge dirty_papers atomically so concurrent runs never clobber updates."""
    disk_index: Dict[str, Any] = {"schema_version": 1, "papers": {}}
    if lib_index_path.exists():
        try:
            raw = json.loads(lib_index_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                disk_index = raw
        except Exception:
            pass
    disk_papers = disk_index.get("papers")
    if not isinstance(disk_papers, dict):
        disk_papers = {}
        disk_index["papers"] = disk_papers

    for pk, new_rec in dirty_papers.items():
        if not isinstance(new_rec, dict):
            continue
        disk_rec = disk_papers.get(pk) if isinstance(disk_papers.get(pk), dict) else {}
        disk_tier = str(disk_rec.get("source_tier") or "").upper()
        new_tier = str(new_rec.get("source_tier") or "").upper()
        if (
            disk_rec
            and disk_tier
            and not disk_tier.startswith(("ABSTRACT_ONLY", "MISSING"))
            and new_tier.startswith(("ABSTRACT_ONLY", "MISSING"))
        ):
            continue
        merged = dict(new_rec)
        for fld in ("pdf_path", "xml_path", "md_path", "compressed_pdf_path"):
            if not merged.get(fld) and disk_rec.get(fld):
                merged[fld] = disk_rec[fld]
        disk_papers[pk] = merged

    disk_index["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    tmp_idx = lib_index_path.with_name(f".{lib_index_path.name}.{os.getpid()}.tmp")
    tmp_idx.write_text(json.dumps(disk_index, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_idx.replace(lib_index_path)
    return disk_index


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Build <=150-line/paper evidence_packet.txt via 4-tier full-text retrieval.")
    parser.add_argument("--input", type=Path, help="paragraph_input.json from extract_paragraph_refs.py")
    parser.add_argument("--queries", type=Path, help="Optional JSON mapping ref_num -> {claim, keywords, synonyms, doses}")
    parser.add_argument("--only", type=str, default=None, help="Comma-separated ref numbers to process (e.g. 2,4)")
    parser.add_argument("--out", type=Path, required=True, help="Output directory")
    parser.add_argument("--zotero-dir", type=Path, default=None, help="Zotero data directory")
    parser.add_argument("--max-lines-per-paper", type=int, default=150, help="Max lines per paper in evidence_packet.txt")
    parser.add_argument("--window", type=int, default=2, help="Context sentences before/after keyword hit")
    parser.add_argument("--timeout", type=int, default=15, help="Per-request HTTP timeout (seconds)")
    parser.add_argument("--include-outline", action="store_true", help="Always include section/topic-sentence outline")
    parser.add_argument("--include-refs", action="store_true", help="Do not trim PDF pages at References/Bibliography heading")
    parser.add_argument("--library-dir", type=Path, default=None, help="Shared persistent cache directory (default: <ref_checks>/_library)")
    parser.add_argument("--refresh-cache", action="store_true", help="Bypass cached metadata/fulltexts and re-fetch from network")
    parser.add_argument("--cloud-md-dir", type=Path, nargs="*", default=[], help="Extra local/cloud folders holding .md or .pdf fulltexts to reuse before web fetch")
    parser.add_argument("--nlm-notebook", type=str, default="", help="NotebookLM notebook ID for live source reuse")
    parser.add_argument("--nlm-expected-email", type=str, default="", help="Expected Google account email when querying NotebookLM")
    parser.add_argument("--scansci-cmd", type=str, default="", help="Python or scansci-pdf executable for lawful legal_only hook")
    parser.add_argument("--unpaywall-email", type=str, default=os.environ.get("UNPAYWALL_EMAIL", ""), help="Polite contact email for Unpaywall/OpenAlex OA discovery")
    args = parser.parse_args()

    if not args.input or not args.input.exists():
        print("ERROR: --input paragraph_input.json is required", file=sys.stderr)
        return 1

    pin = json.loads(args.input.read_text(encoding="utf-8"))
    refs: Dict[str, Any] = pin.get("references", {})
    queries: Dict[str, Any] = {}
    if args.queries and args.queries.exists():
        queries = json.loads(args.queries.read_text(encoding="utf-8"))

    only_set = {x.strip() for x in args.only.split(",") if x.strip()} if args.only else None

    zot_dir = args.zotero_dir
    if zot_dir is None:
        env_z = os.environ.get("ZOTERO_DATA_DIR")
        if env_z:
            zot_dir = Path(env_z)
        elif DEFAULT_ZOTERO.exists():
            zot_dir = DEFAULT_ZOTERO

    args.out.mkdir(parents=True, exist_ok=True)
    raw_dir = args.out / "raw_texts"
    raw_dir.mkdir(exist_ok=True)

    lib_dir = resolve_library_dir(args.out, args.library_dir)
    lib_pdfs = lib_dir / "pdfs"
    lib_xmls = lib_dir / "xml"
    lib_blocks = lib_dir / "blocks"
    lib_md_dir = lib_dir / "md"
    for d in (lib_dir, lib_pdfs, lib_xmls, lib_blocks, lib_md_dir):
        d.mkdir(parents=True, exist_ok=True)
    nlm_client = NlmReuseClient(args.nlm_notebook, args.nlm_expected_email)
    extra_cache_dirs = [Path(p) for p in args.cloud_md_dir]
    lib_index_path = lib_dir / "index.json"
    if lib_index_path.exists():
        try:
            lib_index = json.loads(lib_index_path.read_text(encoding="utf-8"))
        except Exception:
            lib_index = {"schema_version": 1, "papers": {}}
    else:
        lib_index = {"schema_version": 1, "papers": {}}
    if "papers" not in lib_index or not isinstance(lib_index["papers"], dict):
        lib_index["papers"] = {}
    dirty_papers: Dict[str, Any] = {}

    local_sess = make_session(trust_env=False)
    ext_client = ExternalClient()
    packet_lines: List[str] = [
        f"# EVIDENCE PACKET | {pin.get('label', 'paragraph')}",
        f"# PARAGRAPH: {pin.get('annotated_text', pin.get('plain_text', ''))}",
        "",
    ]
    manifest: List[Dict[str, Any]] = []

    for ref_num in sorted(refs.keys(), key=lambda x: int(x) if x.isdigit() else 9999):
        if only_set and ref_num not in only_set:
            continue
        ref_entry = refs[ref_num]
        qcfg = queries.get(ref_num, {})

        tier = ""
        blocks: List[Tuple[str, str]] = []
        block_note = ""
        meta: Dict[str, Any] = {}
        paper_key = ""
        readable_stem = ""
        pdf_path_str = ""
        xml_path_str = ""
        md_path_str = ""
        cache_hit = False

        if not args.refresh_cache:
            cached = find_cached_record(lib_index, ref_entry)
            if cached:
                c_key, c_rec = cached
                c_blocks_file = Path(c_rec.get("blocks_file", "")) if c_rec.get("blocks_file") else None
                c_tier = c_rec.get("source_tier", "")
                if c_blocks_file and c_blocks_file.exists() and not c_tier.startswith("ABSTRACT_ONLY"):
                    try:
                        loaded_blocks = json.loads(c_blocks_file.read_text(encoding="utf-8"))
                        blocks = [(str(loc), str(txt)) for loc, txt in loaded_blocks]
                        meta = dict(c_rec.get("meta") or {})
                        paper_key = c_key
                        readable_stem = c_rec.get("readable_stem") or make_readable_stem(meta, ref_entry, paper_key)
                        pdf_path_str = c_rec.get("pdf_path") or ""
                        xml_path_str = c_rec.get("xml_path") or ""
                        md_path_str = c_rec.get("md_path") or ""
                        tier = c_tier if c_tier.startswith("CACHED_") else f"CACHED_{c_tier}"
                        cache_hit = True
                    except Exception:
                        blocks = []

        if not cache_hit:
            meta = resolve_metadata(ext_client, ref_entry, args.timeout)
            paper_key = compute_paper_key(meta, ref_entry)
            readable_stem = make_readable_stem(meta, ref_entry, paper_key)

            # Tier 1A: Local Zotero PDF
            z_res = try_zotero_pdf(local_sess, zot_dir, meta, ref_entry=ref_entry)
            if z_res:
                tier, blocks, z_pdf_path = z_res
                pdf_path_str = str(z_pdf_path)

            # Tier 1B: Local _library/md, Cloud Drive refs_md/pdfs, scansci-pdf local papers
            if not blocks:
                lc_res = try_local_and_cloud_cache(lib_dir, extra_cache_dirs, meta, ref_entry, readable_stem)
                if lc_res:
                    tier, blocks, lc_pdf, lc_md = lc_res
                    if lc_pdf:
                        pdf_path_str = lc_pdf
                    if lc_md:
                        md_path_str = lc_md

            # Tier 1C: Live NotebookLM source reuse
            if not blocks:
                nlm_res = nlm_client.try_fetch(meta, ref_entry, lib_md_dir, readable_stem)
                if nlm_res:
                    tier, blocks, nlm_md = nlm_res
                    md_path_str = nlm_md

            # Tier 2: Europe PMC / NCBI PMC fullTextXML
            if not blocks and meta.get("pmcid"):
                e_res = try_epmc_xml(ext_client, meta["pmcid"], args.timeout)
                if e_res:
                    tier, blocks, raw_xml_text = e_res
                    xml_out = lib_xmls / f"{readable_stem}.xml"
                    xml_out.write_text(raw_xml_text, encoding="utf-8")
                    xml_path_str = str(xml_out)

            # Tier 3A: Open-access URL from EPMC (no 403/PoW/CAPTCHA bypass)
            if not blocks and meta.get("oa_urls"):
                oa_res, block_note = try_oa_url(ext_client, meta["oa_urls"], args.timeout)
                if oa_res:
                    tier, blocks, pdf_bytes = oa_res
                    pdf_out = lib_pdfs / f"{readable_stem}.pdf"
                    pdf_out.write_bytes(pdf_bytes)
                    pdf_path_str = str(pdf_out)

            # Tier 3B: Expanded lawful web OA (OpenAlex + Unpaywall green OA + Semantic Scholar OA)
            if not blocks and (meta.get("doi") or ref_entry.get("doi")):
                meta_for_oa = dict(meta)
                if not meta_for_oa.get("doi"):
                    meta_for_oa["doi"] = ref_entry.get("doi") or ""
                web_oa = discover_web_oa_urls(ext_client, meta_for_oa, args.unpaywall_email, args.timeout)
                if web_oa:
                    oa_web_res, web_note = try_oa_url(ext_client, web_oa, args.timeout)
                    if oa_web_res:
                        _, blocks, pdf_bytes = oa_web_res
                        tier = "OA_PDF_WEB"
                        pdf_out = lib_pdfs / f"{readable_stem}.pdf"
                        pdf_out.write_bytes(pdf_bytes)
                        pdf_path_str = str(pdf_out)
                    elif web_note:
                        block_note = ",".join(sorted(set(filter(None, [block_note, web_note]))))

            # Tier 3C: Lawful scansci-pdf institutional/publisher API hook (legal_only)
            if not blocks and (meta.get("doi") or ref_entry.get("doi")):
                sc_res = try_scansci_legal_download(
                    str(meta.get("doi") or ref_entry.get("doi") or ""),
                    lib_pdfs,
                    readable_stem,
                    scansci_cmd=args.scansci_cmd,
                )
                if sc_res:
                    tier, blocks, sc_pdf_path = sc_res
                    pdf_path_str = sc_pdf_path

            # Tier 4: Abstract fallback
            if not blocks:
                tier = "ABSTRACT_ONLY"
                abs_txt = meta.get("abstract") or "[NO ABSTRACT AVAILABLE]"
                blocks = [("Abstract", abs_txt)]
                if block_note:
                    tier += f"({block_note})"

            blocks_out = lib_blocks / f"{paper_key}.json"
            blocks_out.write_text(json.dumps(blocks, ensure_ascii=False), encoding="utf-8")
            prev_rec = lib_index["papers"].get(paper_key) or {}
            dirty_papers[paper_key] = {
                "paper_key": paper_key,
                "readable_stem": readable_stem,
                "title_guess": ref_entry.get("title_guess") or "",
                "meta": {k: v for k, v in meta.items() if k != "oa_urls"},
                "source_tier": tier,
                "pdf_path": pdf_path_str or prev_rec.get("pdf_path") or "",
                "xml_path": xml_path_str or prev_rec.get("xml_path") or "",
                "md_path": md_path_str or prev_rec.get("md_path") or "",
                "compressed_pdf_path": prev_rec.get("compressed_pdf_path") or "",
                "blocks_file": str(blocks_out),
                "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            lib_index = _save_lib_index_merged(lib_index_path, dirty_papers)

        raw_file = raw_dir / f"ref_{ref_num}.txt"
        raw_file.write_text("\n\n".join(f"[{loc}]\n{t}" for loc, t in blocks), encoding="utf-8")

        base_tier = tier[7:] if tier.startswith("CACHED_") else tier
        if base_tier.startswith(("ZOTERO_PDF:", "OA_PDF", "SCANSCI_", "CLOUD_PDF:")) and not args.include_refs:
            scan_blocks, trimmed_at = trim_references_from_pages(blocks)
        else:
            scan_blocks, trimmed_at = blocks, None

        p_lines, n_hits = format_paper_packet(
            ref_num, meta, tier, scan_blocks, qcfg, args.window, args.max_lines_per_paper, args.include_outline, trimmed_at=trimmed_at
        )
        packet_lines.extend(p_lines)
        packet_lines.append("")

        manifest.append({
            "ref": ref_num,
            "paper_key": paper_key,
            "readable_stem": readable_stem,
            "title": meta.get("title", ""),
            "pmid": meta.get("pmid"),
            "pmcid": meta.get("pmcid"),
            "doi": meta.get("doi"),
            "year": meta.get("year"),
            "journal": meta.get("journal"),
            "pub_type": meta.get("pub_type"),
            "source_tier": tier,
            "cache_hit": cache_hit,
            "pdf_path": pdf_path_str,
            "xml_path": xml_path_str,
            "md_path": md_path_str,
            "library_dir": str(lib_dir),
            "references_trimmed_at": trimmed_at,
            "hits": n_hits,
            "packet_lines": len(p_lines),
            "warnings": meta.get("warnings", []),
            "raw_file": str(raw_file),
        })

    if dirty_papers:
        lib_index = _save_lib_index_merged(lib_index_path, dirty_papers)

    pkt_path = args.out / "evidence_packet.txt"
    man_path = args.out / "packet_manifest.json"
    pkt_path.write_text("\n".join(packet_lines), encoding="utf-8")
    man_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # Compact <=30-line stdout summary (§12.3)
    print(f"PACKET_BUILT: refs={len(manifest)} | packet={pkt_path}")
    print("Ref | PMID | Tier | Hits | Lines | Warnings")
    for m in manifest[:20]:
        w = ",".join(m["warnings"]) or "-"
        print(f"[{m['ref']}] | {m['pmid'] or '-'} | {m['source_tier']} | {m['hits']} | {m['packet_lines']} | {w}")
    print(f"MANIFEST={man_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Convert local or fetched fulltext PDFs / PMC XMLs / TXTs to clean academic Markdown
(pymupdf4llm with PyMuPDF / JATS XML parser) and upload ONLY Markdown (+ audit/analysis
reports) to a locked per-project Google NotebookLM notebook via nlm CLI with strict
Google account locking (researcher@example.com) and SHA-256 deduplication.

Default policy:
  - Upload converted Markdown ONLY (no PDFs uploaded unless --include-pdf is explicitly set).
  - Skip papers without full text (abstract-only / paywalled / embargoed) from upload and
    print their COMPLETE BIBLIOGRAPHIC CITATIONS so the user can supply the PDFs later.

Supports two input modes:
  1. Standalone files/directories:
     pdf_nlm_sync.py --inputs <pdf_or_dir> [...] [--recursive] [--upload]
  2. Audit-linked manifests + reports (from para-ref-audit / literature retrieval):
     pdf_nlm_sync.py --manifest <manifest.json> [...] [--report <report.md> ...] [--upload]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pymupdf

try:
    import pymupdf4llm
except ImportError:
    pymupdf4llm = None

DEFAULT_EXPECTED_EMAIL = os.environ.get("NLM_EXPECTED_EMAIL", "")
DEFAULT_NLM_FALLBACK = Path.home() / ".local" / "bin" / "nlm.exe"
EXCLUDED_DIR_NAMES = {"_nlm_sync", "_library", "compressed_pdfs", "raw_texts", ".git", "__pycache__"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _slug_token(s: str, max_len: int = 48) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", (s or "").strip()).strip("._-")
    return cleaned[:max_len] or "item"


def clean_markdown(text: str) -> str:
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    text = "\n".join(line.rstrip() for line in text.splitlines())
    return text.strip() + "\n"


def _suppress_c_stderr_to_markdown(pdf_path: Path) -> str:
    kwargs = {
        "show_progress": False,
        "write_images": False,
        "ignore_images": True,
        "table_strategy": "lines_strict",
    }
    devnull = os.open(os.devnull, os.O_WRONLY)
    old_out = os.dup(1)
    old_err = os.dup(2)
    os.dup2(devnull, 1)
    os.dup2(devnull, 2)
    try:
        return pymupdf4llm.to_markdown(str(pdf_path), **kwargs)
    finally:
        os.dup2(old_out, 1)
        os.dup2(old_err, 2)
        os.close(devnull)
        os.close(old_out)
        os.close(old_err)


def pdf_to_markdown_text(pdf_path: Path) -> Tuple[str, str]:
    """Convert PDF to clean Markdown; uses pymupdf4llm when available, else PyMuPDF blocks."""
    if pymupdf4llm is not None:
        md = _suppress_c_stderr_to_markdown(pdf_path)
        return clean_markdown(md), "pymupdf4llm"

    doc = pymupdf.open(str(pdf_path))
    parts: List[str] = []
    for idx, page in enumerate(doc, 1):
        txt = page.get_text("text").strip()
        if txt:
            parts.append(f"## Page {idx}\n\n{txt}")
    doc.close()
    return clean_markdown("\n\n".join(parts)), "pymupdf_fallback"


def _xml_text(elem: Optional[ET.Element]) -> str:
    if elem is None:
        return ""
    txt = "".join(elem.itertext())
    return re.sub(r"\s+", " ", txt).strip()


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def xml_to_markdown_text(xml_path: Path, meta_header: str) -> Tuple[str, str, bool]:
    """Parse PMC JATS / PubMed XML into clean structured Markdown. Returns (md_text, engine, has_fulltext)."""
    raw = xml_path.read_text(encoding="utf-8", errors="replace")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        stripped = re.sub(r"<[^>]+>", " ", raw)
        stripped = re.sub(r"[ \t]+", " ", stripped)
        has_ft = len(stripped.strip()) > 3000
        return clean_markdown(meta_header + stripped), "xml_regex_fallback", has_ft

    out: List[str] = [meta_header]
    has_body_text = False

    abstracts = [el for el in root.iter() if _local_tag(el.tag) == "abstract"]
    if abstracts:
        abs_parts: List[str] = []
        for ab in abstracts:
            ab_type = (ab.attrib.get("abstract-type") or "").strip().lower()
            if ab_type in {"graphical", "toc"}:
                continue
            for p in ab.iter():
                if _local_tag(p.tag) == "p":
                    t = _xml_text(p)
                    if t:
                        abs_parts.append(t)
        if abs_parts:
            out.append("## Abstract\n\n" + "\n\n".join(abs_parts))

    def walk_sec(node: ET.Element, depth: int = 2) -> None:
        nonlocal has_body_text
        for child in node:
            ctag = _local_tag(child.tag)
            if ctag == "title":
                t = _xml_text(child)
                if t:
                    out.append(f"{'#' * min(depth, 5)} {t}")
            elif ctag == "p":
                t = _xml_text(child)
                if t:
                    out.append(t)
                    has_body_text = True
            elif ctag == "sec":
                walk_sec(child, depth + 1)
            elif ctag == "fig":
                lbl = _xml_text(child.find("label"))
                cap = _xml_text(child.find("caption"))
                if lbl or cap:
                    out.append(f"### Figure: {lbl}\n\n{cap}".strip())
                    has_body_text = True
            elif ctag == "table-wrap":
                lbl = _xml_text(child.find("label"))
                cap = _xml_text(child.find("caption"))
                if lbl or cap:
                    out.append(f"### Table: {lbl}\n\n{cap}".strip())
                    has_body_text = True

    bodies = [el for el in root.iter() if _local_tag(el.tag) == "body"]
    for body in bodies:
        walk_sec(body, depth=2)

    floats = [el for el in root.iter() if _local_tag(el.tag) == "floats-group"]
    if floats:
        fig_blocks: List[str] = []
        for fg in floats:
            for child in fg.iter():
                ctag = _local_tag(child.tag)
                if ctag in {"fig", "table-wrap"}:
                    lbl = _xml_text(child.find("label"))
                    cap = _xml_text(child.find("caption"))
                    if lbl or cap:
                        kind = "Figure" if ctag == "fig" else "Table"
                        fig_blocks.append(f"### {kind}: {lbl}\n\n{cap}".strip())
                        has_body_text = True
        if fig_blocks:
            out.append("## Figures and Tables\n\n" + "\n\n".join(fig_blocks))

    if not has_body_text and len(out) == 1:
        pm_abs = [_xml_text(el) for el in root.iter() if _local_tag(el.tag) == "AbstractText"]
        pm_abs = [x for x in pm_abs if x]
        if pm_abs:
            out.append("## Abstract\n\n" + "\n\n".join(pm_abs))

    if not has_body_text:
        return clean_markdown("\n\n".join(out)), "xml_abstract_only", False
    return clean_markdown("\n\n".join(out)), "pmc_xml_structured", True


def blocks_to_markdown_text(blocks_file: Path, meta_header: str) -> str:
    """Convert cached XML/abstract blocks JSON into structured Markdown."""
    blocks = json.loads(blocks_file.read_text(encoding="utf-8"))
    out: List[str] = [meta_header]
    last_sec = None
    for loc, txt in blocks:
        loc_s = str(loc)
        txt_s = str(txt).strip()
        if not txt_s:
            continue
        if loc_s != last_sec:
            if loc_s.startswith("Sec:"):
                out.append(f"\n## {loc_s[4:]}\n")
            elif loc_s.startswith("FigCaption:"):
                out.append(f"\n### {loc_s}\n")
            else:
                out.append(f"\n## {loc_s}\n")
            last_sec = loc_s
        out.append(txt_s)
    return clean_markdown("\n\n".join(out))


def format_full_citation(entry: Dict[str, Any]) -> str:
    """Return full bibliographic citation string for missing-fulltext reporting."""
    for key in ("citation", "full_citation", "raw_reference", "reference"):
        val = (entry.get(key) or "").strip()
        if val:
            return val
    authors = (entry.get("authors") or entry.get("first_author") or "Unknown author").strip()
    if authors and "et al" not in authors.lower() and "," in authors and "&" not in authors:
        authors = f"{authors} et al."
    title = (entry.get("title") or entry.get("true_title") or entry.get("real_title") or "Untitled").strip().rstrip(".")
    journal = (entry.get("journal") or "").strip()
    year = str(entry.get("year") or "").strip()
    vol = str(entry.get("volume") or "").strip()
    pages = str(entry.get("pages") or "").strip()
    doi = (entry.get("doi") or "").strip()
    pmid = str(entry.get("pmid") or "").strip()
    pmcid = (entry.get("pmcid") or "").strip()
    parts = [f"{authors} {title}."]
    j_chunk = " ".join(x for x in [journal, vol + (f", {pages}" if pages else "") if vol else pages] if x)
    if j_chunk:
        parts.append(j_chunk + (f" ({year})." if year else "."))
    elif year:
        parts.append(f"({year}).")
    ids = []
    if doi:
        ids.append(f"DOI: {doi}")
    if pmid:
        ids.append(f"PMID: {pmid}")
    if pmcid:
        ids.append(f"PMCID: {pmcid}")
    if ids:
        parts.append(" | ".join(ids))
    return " ".join(parts)


_REVIEW_JOURNAL_RE = re.compile(
    r"\b(?:nat(?:ure)?\s+rev|annu(?:al)?\s+rev|trends\s+in|curr(?:ent)?\s+opin|"
    r"semin(?:ars)?\s+in|crit(?:ical)?\s+rev|adv(?:ances)?\s+in|pharmacol\s+rev|"
    r"physiol\s+rev|immunol\s+rev|cancer\s+treat\s+rev)\b",
    re.I,
)
_REVIEW_TITLE_RE = re.compile(
    r"\b(?:systematic\s+review|narrative\s+review|scoping\s+review|mini[- ]?review|"
    r"literature\s+review|meta[- ]?analysis|review\s+article|state\s+of\s+the\s+art|"
    r"perspective|commentary|editorial)\b|(?:^|[:—–-]\s*)a\s+review\b|\boverview\b|综述|研究进展",
    re.I,
)
_REVIEW_BODY_RE = re.compile(
    r"(?:^|\n)\s*(?:#{1,3}\s*)?(?:REVIEW\s+ARTICLE|MINI[- ]?REVIEW|SYSTEMATIC\s+REVIEW|NARRATIVE\s+REVIEW|PERSPECTIVE)\b",
    re.I,
)
_CID_ARTIFACT_RE = re.compile(r"\(cid:\d+\)")
_COLLAPSED_RANGE_RE = re.compile(r"(?<![A-Za-z0-9.])\d+\.\d{2,}\.\d+(?![A-Za-z0-9.])")


def classify_article_type(
    entry: Dict[str, Any],
    text_sample: str = "",
    xml_article_type: str = "",
) -> str:
    """Classify a paper as 'Review' vs 'Primary' to prevent review-contamination in NotebookLM."""
    xt = (xml_article_type or "").strip().lower()
    if any(k in xt for k in ("review", "perspective", "commentary", "editorial")):
        return "Review"
    pub = " ".join(
        str(entry.get(k) or "") for k in ("pub_type", "study_type", "article_type", "type")
    ).strip()
    if re.search(r"\b(?:review|meta[- ]?analysis|perspective|commentary|editorial)\b|综述", pub, re.I):
        return "Review"
    journal = str(entry.get("journal") or "")
    if _REVIEW_JOURNAL_RE.search(journal):
        return "Review"
    title = str(entry.get("title") or entry.get("true_title") or entry.get("real_title") or "")
    if _REVIEW_TITLE_RE.search(title):
        return "Review"
    if text_sample and _REVIEW_BODY_RE.search(text_sample[:2500]):
        return "Review"
    return "Primary"


def audit_converted_markdown(
    md_text: str,
    pdf_src: Optional[Path] = None,
) -> Tuple[bool, List[str], str]:
    """Audit converted Markdown for broken PDF text layers, garble, or collapsed numeric ranges.

    Returns (is_severe_bad, warnings, severe_reason).
    """
    body = md_text
    if "\n---\n" in md_text[:2500]:
        body = md_text.split("\n---\n", 1)[1]
    stripped = re.sub(r"\s+", "", body)
    total_ns = len(stripped)
    warnings: List[str] = []

    if total_ns < 600:
        return True, ["正文可提取字符过少（<600 字符），疑似扫描版或提取失败"], f"提取正文仅 {total_ns} 字符（疑似扫描版/无文字层 PDF）"

    fffd_cnt = body.count("\ufffd")
    cid_cnt = len(_CID_ARTIFACT_RE.findall(body))
    word_chars = len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", stripped))
    word_ratio = word_chars / max(total_ns, 1)

    if fffd_cnt >= 20 or (fffd_cnt / max(total_ns, 1)) > 0.015:
        return True, [f"含大量乱码替换符 U+FFFD ({fffd_cnt} 处)"], f"PDF 底层编码损坏（U+FFFD 乱码 {fffd_cnt} 处）"
    if cid_cnt >= 15:
        return True, [f"含大量未解码字形 (cid:N) ({cid_cnt} 处)"], f"PDF 字体映射缺失（(cid:N) 乱码 {cid_cnt} 处）"
    if word_ratio < 0.45:
        return True, [f"有效文字占比过低 ({word_ratio:.1%})，疑似编码乱码"], f"PDF 有效文字占比仅 {word_ratio:.1%}（疑似乱码）"

    if pdf_src is not None and pdf_src.exists():
        try:
            doc = pymupdf.open(str(pdf_src))
            n_pages = len(doc)
            doc.close()
            if n_pages >= 3 and (total_ns / n_pages) < 180:
                return (
                    True,
                    [f"多页 PDF 平均每页仅提取 {total_ns // n_pages} 字符（{n_pages} 页），疑似扫描件"],
                    f"疑似扫描版 PDF（{n_pages} 页仅提取 {total_ns} 字符，建议 OCR 重排为 .docx 后补传）",
                )
        except Exception:
            pass

    if fffd_cnt > 0:
        warnings.append(f"含少量替换符 U+FFFD ({fffd_cnt} 处)")
    if cid_cnt > 0:
        warnings.append(f"含少量 (cid:N) 字形 ({cid_cnt} 处)")

    collapsed = _COLLAPSED_RANGE_RE.findall(body)
    if collapsed:
        sample = ", ".join(dict.fromkeys(collapsed[:4]))
        warnings.append(f"疑似数值区间号被吞粘连（例: {sample}，请核对原文 ~ 或 –）")

    return False, warnings, ""


def build_meta_header(entry: Dict[str, Any], article_type: str = "") -> str:
    title = (entry.get("title") or entry.get("true_title") or entry.get("real_title") or entry.get("readable_stem") or "Untitled Reference").strip()
    atype = article_type or classify_article_type(entry)
    lines = [
        f"# {title}",
        "",
        f"- **Ref**: {entry.get('ref') or '-'} | **First Author**: {entry.get('first_author') or '-'} | **Year**: {entry.get('year') or '-'}",
        f"- **Journal**: {entry.get('journal') or '-'} | **Evidence Class**: [Type: {atype}] | **Pub Type**: {entry.get('pub_type') or entry.get('study_type') or '-'}",
        f"- **PMID**: {entry.get('pmid') or '-'} | **PMCID**: {entry.get('pmcid') or '-'} | **DOI**: {entry.get('doi') or '-'}",
        f"- **Source Tier**: {entry.get('source_tier') or entry.get('source_level') or '-'}",
        "",
        "---",
        "",
    ]
    return "\n".join(lines)


def compress_pdf_if_needed(
    src_pdf: Path,
    out_pdf: Path,
    max_mb: float,
    force: bool = False,
) -> Tuple[Path, Dict[str, Any]]:
    """Optional opt-in (--include-pdf) two-stage PDF compression without modifying src_pdf."""
    orig_bytes = src_pdf.stat().st_size
    limit_bytes = int(max_mb * 1024 * 1024)
    if orig_bytes <= limit_bytes:
        return src_pdf, {
            "compressed": False,
            "strategy": "under_threshold",
            "orig_mb": round(orig_bytes / (1024 * 1024), 2),
            "final_mb": round(orig_bytes / (1024 * 1024), 2),
        }

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    if out_pdf.exists() and not force and out_pdf.stat().st_size <= limit_bytes:
        final_b = out_pdf.stat().st_size
        return out_pdf, {
            "compressed": True,
            "strategy": "cached_compressed",
            "orig_mb": round(orig_bytes / (1024 * 1024), 2),
            "final_mb": round(final_b / (1024 * 1024), 2),
        }

    doc = pymupdf.open(str(src_pdf))
    total_text_chars = sum(len((pg.get_text("text") or "").strip()) for pg in doc)
    is_scan = total_text_chars < 200
    try:
        doc.rewrite_images(
            dpi_threshold=110 if not is_scan else 90,
            dpi_target=96 if not is_scan else 72,
            quality=55 if not is_scan else 40,
            lossy=True,
            lossless=True,
            bitonal=True,
            color=True,
            gray=True,
            set_to_gray=is_scan,
        )
    except Exception:
        pass

    tmp_stage1 = out_pdf.with_suffix(".s1.tmp.pdf")
    doc.ez_save(str(tmp_stage1), garbage=4, deflate=True, clean=True)
    doc.close()

    s1_bytes = tmp_stage1.stat().st_size
    if s1_bytes <= limit_bytes or is_scan:
        tmp_stage1.replace(out_pdf)
        return out_pdf, {
            "compressed": True,
            "strategy": "stage1_scan_gray" if is_scan else "stage1_downsample_q55",
            "orig_mb": round(orig_bytes / (1024 * 1024), 2),
            "final_mb": round(s1_bytes / (1024 * 1024), 2),
            "over_limit_after_compress": s1_bytes > limit_bytes,
        }

    doc2 = pymupdf.open(str(tmp_stage1))
    stripped_xrefs = set()
    for page in doc2:
        for img in page.get_images(full=True):
            xref = img[0]
            try:
                page.delete_image(xref)
                stripped_xrefs.add(xref)
            except Exception:
                continue
    tmp_stage2 = out_pdf.with_suffix(".s2.tmp.pdf")
    doc2.ez_save(str(tmp_stage2), garbage=4, deflate=True, clean=True)
    doc2.close()
    tmp_stage1.unlink(missing_ok=True)

    s2_bytes = tmp_stage2.stat().st_size
    tmp_stage2.replace(out_pdf)
    return out_pdf, {
        "compressed": True,
        "strategy": f"stage2_strip_images({len(stripped_xrefs)})",
        "orig_mb": round(orig_bytes / (1024 * 1024), 2),
        "final_mb": round(s2_bytes / (1024 * 1024), 2),
        "over_limit_after_compress": s2_bytes > limit_bytes,
    }


def resolve_library_dir(
    manifests: List[Path],
    reports: List[Path],
    inputs: List[Path],
    explicit: Optional[Path],
) -> Path:
    if explicit is not None:
        return explicit
    if manifests:
        m0 = manifests[0]
        try:
            items = json.loads(m0.read_text(encoding="utf-8"))
            if items and isinstance(items, list) and items[0].get("library_dir"):
                return Path(items[0]["library_dir"])
        except Exception:
            pass
        p = m0.parent
        if p.name.lower() == "_library":
            return p
        if p.name.lower() == "ref_checks":
            return p / "_library"
        if p.parent.name.lower() == "ref_checks" or (p.parent / "_library").exists():
            return p.parent / "_library"
        return p / "_library"
    if reports:
        p = reports[0].parent
        return p / "_library"
    if inputs:
        first = inputs[0].resolve()
        base = first if first.is_dir() else first.parent
        return base / "_nlm_sync"
    return Path.cwd() / "_nlm_sync"


def load_json(path: Path, default: Any) -> Any:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default
    return default


def find_nlm_exe() -> Optional[str]:
    found = shutil.which("nlm")
    if found:
        return found
    if DEFAULT_NLM_FALLBACK.exists():
        return str(DEFAULT_NLM_FALLBACK)
    return None


def run_nlm_cmd(nlm_exe: str, args: List[str], timeout: int = 30) -> Tuple[int, str, str]:
    proc = subprocess.run(
        [nlm_exe, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def resolve_locked_profile(nlm_exe: str, expected_email: str, requested_profile: Optional[str]) -> Tuple[str, str]:
    """Verify and lock nlm profile to expected_email to prevent cross-account data mixing."""
    rc, out, err = run_nlm_cmd(nlm_exe, ["login", "profile", "list"], timeout=45)
    if rc != 0:
        raise RuntimeError(f"nlm login profile list failed (rc={rc}): {err or out}")

    profiles: Dict[str, str] = {}
    for line in out.splitlines():
        m = re.match(r"^\s*([A-Za-z0-9_.-]+)\s*:\s*([^\s@]+@[^\s@]+)\s*$", line)
        if m:
            profiles[m.group(1)] = m.group(2).strip()

    if not profiles:
        raise RuntimeError(f"No authenticated profiles found in nlm output: {out}")

    target_lower = expected_email.strip().lower()
    if requested_profile:
        if requested_profile not in profiles:
            raise RuntimeError(f"E_ACCOUNT_LOCK: Requested profile '{requested_profile}' not found. Available={profiles}")
        actual_email = profiles[requested_profile]
        if actual_email.lower() != target_lower:
            raise RuntimeError(
                f"E_ACCOUNT_LOCK: Profile '{requested_profile}' belongs to '{actual_email}', expected '{expected_email}'"
            )
        return requested_profile, actual_email

    for pname, email in profiles.items():
        if email.lower() == target_lower:
            return pname, email

    raise RuntimeError(
        f"E_ACCOUNT_LOCK: Expected account '{expected_email}' not logged in. Available profiles={profiles}"
    )


def ensure_single_notebook(
    nlm_exe: str,
    profile: str,
    account_email: str,
    notebooks: List[Dict[str, Any]],
    state: Dict[str, Any],
    state_path: Path,
    id_key: str,
    title_key: str,
    requested_nb_id: Optional[str],
    desired_title: str,
    rename_if_empty: bool = True,
) -> Tuple[str, str]:
    """Verify existing notebook_id, or match by exact title, or create a new notebook without duplicating."""
    state_email = (state.get("account_email") or "").strip()
    if state_email and state_email.lower() != account_email.lower():
        raise RuntimeError(
            f"E_ACCOUNT_LOCK: nlm_state.json is bound to '{state_email}', refusing to mix with '{account_email}'"
        )

    by_id = {nb.get("id"): nb for nb in notebooks if isinstance(nb, dict) and nb.get("id")}
    cand_id = (requested_nb_id or state.get(id_key) or "").strip()
    if cand_id:
        if cand_id not in by_id:
            raise RuntimeError(
                f"E_NOTEBOOK_NOT_FOUND: Notebook '{cand_id}' ({id_key}) not found under account '{account_email}'"
            )
        actual_title = (by_id[cand_id].get("title") or "").strip()
        action = "reused_id"
        if rename_if_empty and not actual_title and desired_title.strip():
            rc_r, _, _ = run_nlm_cmd(
                nlm_exe, ["notebook", "rename", cand_id, desired_title.strip(), "--profile", profile], timeout=60
            )
            if rc_r == 0:
                actual_title = desired_title.strip()
                action = "reused_and_renamed"
        state[id_key] = cand_id
        state[title_key] = actual_title or desired_title
        state["account_email"] = account_email
        state["profile"] = profile
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        return cand_id, action

    for nb in notebooks:
        if isinstance(nb, dict) and (nb.get("title") or "").strip() == desired_title.strip() and nb.get("id"):
            nb_id = nb["id"]
            state[id_key] = nb_id
            state[title_key] = desired_title.strip()
            state["account_email"] = account_email
            state["profile"] = profile
            state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            return nb_id, "matched_existing_title"

    rc_c, out_c, err_c = run_nlm_cmd(
        nlm_exe, ["notebook", "create", desired_title.strip(), "--json", "--profile", profile], timeout=60
    )
    if rc_c != 0:
        raise RuntimeError(f"nlm notebook create failed (rc={rc_c}): {err_c or out_c}")
    created = json.loads(out_c)
    nb_id = (
        created.get("id")
        or created.get("notebook_id")
        or (created.get("notebook") or {}).get("id")
        or (created.get("notebook") or {}).get("notebook_id")
        or ""
    )
    if not nb_id:
        raise RuntimeError(f"nlm notebook create returned no id: {out_c}")
    notebooks.append({"id": nb_id, "title": desired_title.strip(), "source_count": 0})
    state[id_key] = nb_id
    state[title_key] = desired_title.strip()
    state["account_email"] = account_email
    state["profile"] = profile
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return nb_id, "created_new"


def upload_items_via_cli(
    nlm_exe: str,
    profile: str,
    account_email: str,
    items: List[Dict[str, Any]],
    state: Dict[str, Any],
    state_path: Path,
    timeout: int = 90,
) -> Tuple[int, int, List[str]]:
    """Upload pending files sequentially to each item's target_notebook_id, persisting each success immediately."""
    uploaded_ok = 0
    failed = 0
    errors: List[str] = []

    for item in items:
        sha = item.get("sha256")
        fpath = item.get("file_path")
        nb_id = item.get("target_notebook_id")
        if not sha or not fpath or not nb_id or nb_id.startswith("NEED_CREATE"):
            continue
        nb_map = state.setdefault("uploaded", {}).setdefault(nb_id, {})
        if sha in nb_map:
            continue
        cmd_args = ["source", "add", nb_id, "--file", fpath, "--json", "--profile", profile]
        try:
            rc, out, err = run_nlm_cmd(nlm_exe, cmd_args, timeout=timeout)
        except subprocess.TimeoutExpired:
            failed += 1
            errors.append(f"[{item.get('bucket')}] {Path(fpath).name}: TIMEOUT({timeout}s)")
            continue
        if rc != 0:
            failed += 1
            errors.append(f"[{item.get('bucket')}] {Path(fpath).name}: rc={rc} {(err or out)[:140]}")
            continue

        src_id = ""
        try:
            parsed = json.loads(out) if out else {}
            src_id = (
                parsed.get("id")
                or parsed.get("source_id")
                or (parsed.get("source") or {}).get("id")
                or (parsed.get("source") or {}).get("source_id")
                or ""
            )
        except Exception:
            pass

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        nb_map[sha] = {
            "bucket": item.get("bucket"),
            "kind": item.get("kind"),
            "paper_key": item.get("paper_key"),
            "title": item.get("title"),
            "file_path": fpath,
            "source_id": src_id,
            "account_email": account_email,
            "uploaded_at": now,
        }
        state["updated_at"] = now
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        uploaded_ok += 1

    return uploaded_ok, failed, errors


def mark_uploaded(
    state_path: Path,
    plan_path: Path,
    md_nb_id: Optional[str],
    pdf_nb_id: Optional[str],
    md_title: Optional[str],
    pdf_title: Optional[str],
) -> int:
    state = load_json(state_path, {"uploaded": {}})
    plan = load_json(plan_path, {})
    eff_md = md_nb_id or plan.get("md_notebook_id") or state.get("md_notebook_id") or ""
    eff_pdf = pdf_nb_id or plan.get("pdf_notebook_id") or state.get("pdf_notebook_id") or ""
    if eff_md and not eff_md.startswith("NEED_CREATE"):
        state["md_notebook_id"] = eff_md
    if eff_pdf and not eff_pdf.startswith("NEED_CREATE"):
        state["pdf_notebook_id"] = eff_pdf
    if md_title or plan.get("md_notebook_title"):
        state["md_notebook_title"] = md_title or plan.get("md_notebook_title")
    if pdf_title or plan.get("pdf_notebook_title"):
        state["pdf_notebook_title"] = pdf_title or plan.get("pdf_notebook_title")
    if plan.get("account_email"):
        state["account_email"] = plan["account_email"]

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    marked = 0
    for item in plan.get("to_upload") or []:
        sha = item.get("sha256")
        bucket = item.get("bucket", "md")
        target_id = eff_pdf if bucket == "pdf" else eff_md
        if not sha or not target_id or target_id.startswith("NEED_CREATE"):
            continue
        nb_map = state.setdefault("uploaded", {}).setdefault(target_id, {})
        nb_map[sha] = {
            "bucket": bucket,
            "kind": item.get("kind"),
            "paper_key": item.get("paper_key"),
            "title": item.get("title"),
            "file_path": item.get("file_path"),
            "account_email": state.get("account_email") or DEFAULT_EXPECTED_EMAIL,
            "uploaded_at": now,
        }
        marked += 1
    state["updated_at"] = now
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"NLM_STATE_UPDATED: md_nb={eff_md} | pdf_nb={eff_pdf or '-'} | newly_marked={marked}")
    return 0


def collect_standalone_files(inputs: List[Path], recursive: bool) -> Tuple[List[Path], List[Path], List[Path]]:
    """Collect PDFs, XMLs, and standalone Markdown/text files from --inputs without scanning cache dirs."""
    pdfs: List[Path] = []
    xmls: List[Path] = []
    docs: List[Path] = []
    seen = set()

    def add_file(fp: Path) -> None:
        r = fp.resolve()
        if r in seen or not r.is_file():
            return
        if any(part in EXCLUDED_DIR_NAMES for part in r.parts):
            return
        ext = r.suffix.lower()
        if ext == ".pdf":
            seen.add(r)
            pdfs.append(r)
        elif ext == ".xml":
            seen.add(r)
            xmls.append(r)
        elif ext in {".md", ".txt"}:
            seen.add(r)
            docs.append(r)

    for inp in inputs:
        if not inp.exists():
            raise FileNotFoundError(f"Input path not found: {inp}")
        if inp.is_file():
            add_file(inp)
        elif inp.is_dir():
            it = inp.rglob("*") if recursive else inp.iterdir()
            for child in sorted(it):
                if child.is_file():
                    add_file(child)
    return sorted(pdfs), sorted(xmls), sorted(docs)


def infer_default_base_title(manifests: List[Path], reports: List[Path], inputs: List[Path]) -> str:
    if not manifests and not reports and inputs:
        first = inputs[0].resolve()
        base = first if first.is_dir() else first.parent
        name = base.name or "Documents"
        return f"{name} 文献库"
    proj_name = Path.cwd().name or "Research"
    return f"{proj_name} 文献库"


def load_manifest_items(manifests: List[Path]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for mp in manifests:
        raw = load_json(mp, [])
        if isinstance(raw, list):
            items.extend(raw)
        elif isinstance(raw, dict) and isinstance(raw.get("records"), dict):
            for k, v in raw["records"].items():
                if isinstance(v, dict):
                    vv = dict(v)
                    vv.setdefault("ref", k)
                    items.append(vv)
    return items


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description="Convert fulltext PDFs/XMLs/TXTs to Markdown and upload ONLY Markdown (+ reports) to a locked Google NotebookLM project notebook. Reports full citations for missing-fulltext papers."
    )
    parser.add_argument("--inputs", nargs="+", type=Path, default=[], help="Standalone PDF/XML/MD/TXT files or directories")
    parser.add_argument("--recursive", action="store_true", help="Recurse subdirectories for --inputs")
    parser.add_argument("--manifest", nargs="+", type=Path, default=[], help="One or more packet_manifest.json files")
    parser.add_argument("--report", nargs="+", type=Path, default=[], help="One or more audit/analysis report .md files")
    parser.add_argument("--library-dir", type=Path, default=None, help="Shared cache/output dir (default: _nlm_sync or ref_checks/_library)")
    parser.add_argument("--notebook-title", type=str, default=None, help="Base project title; derives '<title>（MD）' (and '<title>（PDF）' only if --include-pdf)")
    parser.add_argument("--md-notebook-id", type=str, default=None, help="Fixed UUID for the Markdown + Reports notebook")
    parser.add_argument("--md-notebook-title", type=str, default=None, help="Exact title for the Markdown + Reports notebook")
    parser.add_argument("--pdf-notebook-id", type=str, default=None, help="Optional UUID for PDF notebook (only used when --include-pdf is set)")
    parser.add_argument("--pdf-notebook-title", type=str, default=None, help="Optional title for PDF notebook (only used when --include-pdf is set)")
    parser.add_argument("--notebook-id", type=str, default=None, help="Alias for --md-notebook-id")
    parser.add_argument("--include-pdf", action="store_true", help="Opt-in: also compress (>5MB) and upload PDFs to a separate PDF notebook (default: MD only)")
    parser.add_argument("--include-abstract-placeholders", action="store_true", help="Opt-in: also upload abstract-only placeholder .md files (default: skip and list full citations for user)")
    parser.add_argument("--allow-bad-text", action="store_true", help="Opt-in: allow uploading Markdown flagged with severe garble/scan-empty quality errors (default: block and list in missing_fulltext)")
    parser.add_argument("--max-pdf-mb", type=float, default=5.0, help="Compress PDFs larger than this MB threshold when --include-pdf is set (default: 5.0)")
    parser.add_argument("--force-md", action="store_true", help="Regenerate existing Markdown files")
    parser.add_argument("--force-compress", action="store_true", help="Recompress existing compressed PDFs (when --include-pdf is set)")
    parser.add_argument("--upload", action="store_true", help="Upload deduplicated Markdown bundle directly via nlm CLI using locked account")
    parser.add_argument("--expected-email", type=str, default=DEFAULT_EXPECTED_EMAIL, help=f"Lock uploads to Google account email (default: {DEFAULT_EXPECTED_EMAIL})")
    parser.add_argument("--nlm-profile", type=str, default=None, help="Optional nlm profile name (still verified against --expected-email)")
    parser.add_argument("--upload-timeout", type=int, default=90, help="Per-file nlm upload timeout in seconds (default: 90)")
    parser.add_argument("--mark-uploaded", type=Path, default=None, help="Record items from nlm_upload_plan.json as uploaded into nlm_state.json")
    args = parser.parse_args()

    lib_dir = resolve_library_dir(args.manifest, args.report, args.inputs, args.library_dir)
    lib_dir.mkdir(parents=True, exist_ok=True)
    state_path = lib_dir / "nlm_state.json"

    if args.mark_uploaded is not None:
        return mark_uploaded(
            state_path,
            args.mark_uploaded,
            args.md_notebook_id or args.notebook_id,
            args.pdf_notebook_id,
            args.md_notebook_title,
            args.pdf_notebook_title,
        )

    if not args.manifest and not args.report and not args.inputs:
        print("ERROR: Provide --inputs, --manifest, and/or --report", file=sys.stderr)
        return 1

    md_dir = lib_dir / "md"
    comp_dir = lib_dir / "compressed_pdfs"
    md_dir.mkdir(exist_ok=True)
    if args.include_pdf:
        comp_dir.mkdir(exist_ok=True)

    lib_index_path = lib_dir / "index.json"
    lib_index = load_json(lib_index_path, {"schema_version": 1, "papers": {}})
    state = load_json(
        state_path,
        {
            "mode": "dual_pdf_opt_in" if args.include_pdf else "md_only",
            "md_notebook_id": "",
            "md_notebook_title": "",
            "pdf_notebook_id": "",
            "pdf_notebook_title": "",
            "account_email": args.expected_email,
            "uploaded": {},
        },
    )

    base_title = (args.notebook_title or "").strip() or infer_default_base_title(args.manifest, args.report, args.inputs)
    md_title = (
        args.md_notebook_title
        or (f"{base_title}（MD）" if args.notebook_title else state.get("md_notebook_title") or f"{base_title}（MD）")
    ).strip()
    pdf_title = (
        args.pdf_notebook_title
        or (f"{base_title}（PDF）" if args.notebook_title else state.get("pdf_notebook_title") or f"{base_title}（PDF）")
    ).strip()

    req_md_id = args.md_notebook_id or args.notebook_id or state.get("md_notebook_id") or state.get("notebook_id") or ""
    req_pdf_id = (args.pdf_notebook_id or state.get("pdf_notebook_id") or "") if args.include_pdf else ""

    manifest_items = load_manifest_items(args.manifest)
    standalone_pdfs, standalone_xmls, standalone_docs = (
        collect_standalone_files(args.inputs, args.recursive) if args.inputs else ([], [], [])
    )

    seen_pdf_paths = {Path(it["pdf_path"]).resolve() for it in manifest_items if it.get("pdf_path") and Path(it["pdf_path"]).exists()}
    for pdf_p in standalone_pdfs:
        if pdf_p.resolve() in seen_pdf_paths:
            continue
        f_hash = sha256_file(pdf_p)[:8]
        stem = f"{_slug_token(pdf_p.stem, 54)}_{f_hash}"
        manifest_items.append({
            "ref": pdf_p.stem,
            "paper_key": f"file_{f_hash}",
            "readable_stem": stem,
            "title": pdf_p.stem,
            "pdf_path": str(pdf_p),
            "source_tier": "LOCAL_PDF",
        })

    for xml_p in standalone_xmls:
        f_hash = sha256_file(xml_p)[:8]
        stem = f"{_slug_token(xml_p.stem, 54)}_{f_hash}"
        manifest_items.append({
            "ref": xml_p.stem,
            "paper_key": f"xml_{f_hash}",
            "readable_stem": stem,
            "title": xml_p.stem,
            "xml_path": str(xml_p),
            "source_tier": "LOCAL_XML",
        })

    # Step 1: Convert fulltext papers to Markdown; record missing-fulltext papers with full citations
    prepared_md_items: List[Tuple[str, Any, str, str, Path, bool]] = []
    prepared_pdf_items: List[Tuple[str, Any, str, str, Path, bool]] = []
    missing_fulltext: List[Dict[str, Any]] = []
    text_quality_warnings: List[Dict[str, Any]] = []
    blocked_bad_text: List[Dict[str, Any]] = []
    bundle_entries: List[Dict[str, Any]] = []

    for item in manifest_items:
        paper_key = item.get("paper_key") or f"ref_{item.get('ref')}"
        stem = _slug_token(item.get("readable_stem") or paper_key, 72)
        lib_rec = (lib_index.get("papers") or {}).get(paper_key, {})

        pdf_raw = item.get("pdf_path") or item.get("zotero_path") or lib_rec.get("pdf_path") or ""
        pdf_src = Path(pdf_raw) if pdf_raw and Path(pdf_raw).exists() else None

        xml_raw = item.get("xml_path") or (item.get("local_path") if str(item.get("local_path", "")).lower().endswith(".xml") else "") or ""
        xml_src = Path(xml_raw) if xml_raw and Path(xml_raw).exists() else None

        txt_raw = item.get("txt_path") or item.get("raw_file") or (item.get("local_path") if str(item.get("local_path", "")).lower().endswith(".txt") else "") or ""
        txt_src = Path(txt_raw) if txt_raw and Path(txt_raw).exists() else None

        md_raw = item.get("md_path") or lib_rec.get("md_path") or ""
        md_src = Path(md_raw) if md_raw and Path(md_raw).exists() else None

        blocks_raw = lib_rec.get("blocks_file") or ""
        blocks_src = Path(blocks_raw) if blocks_raw and Path(blocks_raw).exists() else None

        abs_text = (item.get("abstract_text") or "").strip()
        src_tier_str = str(item.get("source_tier") or item.get("source_level") or "")

        md_path = md_dir / f"{stem}.md"
        md_engine = "cached"
        has_fulltext = True
        missing_reason = ""

        # Skip re-uploading sources that were fetched directly from NotebookLM itself
        if src_tier_str.upper().startswith(("NLM_MD:", "CACHED_NLM_MD:")):
            if md_src is not None and md_src.resolve() != md_path.resolve() and not md_path.exists():
                shutil.copy2(md_src, md_path)
            if paper_key in (lib_index.get("papers") or {}) and (md_path.exists() or md_src is not None):
                lib_index["papers"][paper_key]["md_path"] = str(md_path if md_path.exists() else md_src)
            bundle_entries.append({
                "ref": item.get("ref"),
                "paper_key": paper_key,
                "has_fulltext": True,
                "md_path": str(md_path if md_path.exists() else (md_src or "")),
                "md_engine": "nlm_source_reused",
                "pdf_upload_path": "",
                "compression": {"compressed": False, "strategy": "already_in_nlm"},
            })
            continue

        # Check whether source is actually full text
        article_type = classify_article_type(item)
        if pdf_src is not None:
            if args.force_md or not md_path.exists() or md_path.stat().st_size == 0 or "[仅摘要占位卡]" in md_path.read_text(encoding="utf-8", errors="replace"):
                body_md, md_engine = pdf_to_markdown_text(pdf_src)
                article_type = classify_article_type(item, text_sample=body_md)
                header = build_meta_header(item, article_type=article_type)
                md_path.write_text(header + body_md, encoding="utf-8")
            else:
                article_type = classify_article_type(item, text_sample=md_path.read_text(encoding="utf-8", errors="replace")[:3000])
        elif xml_src is not None:
            xml_atype = ""
            try:
                _xr = ET.fromstring(xml_src.read_text(encoding="utf-8", errors="replace"))
                xml_atype = _xr.attrib.get("article-type", "")
            except Exception:
                pass
            article_type = classify_article_type(item, xml_article_type=xml_atype)
            header = build_meta_header(item, article_type=article_type)
            md_text, md_engine, has_fulltext = xml_to_markdown_text(xml_src, header)
            if has_fulltext:
                if args.force_md or not md_path.exists() or md_path.stat().st_size == 0 or "[仅摘要占位卡]" in md_path.read_text(encoding="utf-8", errors="replace"):
                    md_path.write_text(md_text, encoding="utf-8")
            else:
                missing_reason = "XML 仅含摘要（可能处于 PMC 禁运期或无开放全文）"
                if args.include_abstract_placeholders:
                    banner = "> **[仅摘要占位卡]** 本文当前 XML 仅含摘要；补充全文后将自动增量追传。\n\n"
                    md_path.write_text(clean_markdown(banner + md_text), encoding="utf-8")
        elif md_src is not None and "ABSTRACT" not in src_tier_str.upper():
            md_head = md_src.read_text(encoding="utf-8", errors="replace")[:3000]
            if md_src.stat().st_size > 500 and "[仅摘要占位卡]" not in md_head:
                article_type = classify_article_type(item, text_sample=md_head)
                if args.force_md or not md_path.exists() or md_path.stat().st_size == 0:
                    if md_src.resolve() != md_path.resolve():
                        shutil.copy2(md_src, md_path)
                md_engine = "reused_md"
            else:
                has_fulltext = False
                md_engine = "abstract_only"
                missing_reason = f"复用 MD 过短或仅占位（{src_tier_str or '需补全文'}）"
        elif blocks_src is not None and "ABSTRACT" not in src_tier_str.upper():
            if args.force_md or not md_path.exists() or md_path.stat().st_size == 0:
                header = build_meta_header(item, article_type=article_type)
                md_text = blocks_to_markdown_text(blocks_src, header)
                md_engine = "xml_or_blocks"
                md_path.write_text(md_text, encoding="utf-8")
        elif txt_src is not None:
            txt_content = txt_src.read_text(encoding="utf-8", errors="replace").strip()
            is_abs = "ABSTRACT" in src_tier_str.upper() or len(txt_content) < 3500
            if is_abs:
                has_fulltext = False
                md_engine = "abstract_only"
                missing_reason = f"仅取得摘要（{src_tier_str or '无开放全文'}）"
                if args.include_abstract_placeholders:
                    header = build_meta_header(item, article_type=article_type)
                    banner = "> **[仅摘要占位卡]** 本文当前仅取得摘要；补充全文后将自动增量追传。\n\n"
                    md_path.write_text(clean_markdown(header + banner + txt_content), encoding="utf-8")
            else:
                article_type = classify_article_type(item, text_sample=txt_content)
                if args.force_md or not md_path.exists() or md_path.stat().st_size == 0:
                    header = build_meta_header(item, article_type=article_type)
                    md_path.write_text(clean_markdown(header + txt_content), encoding="utf-8")
                    md_engine = "raw_text"
        else:
            has_fulltext = False
            md_engine = "abstract_only" if abs_text else "no_fulltext"
            missing_reason = f"仅取得摘要/无本地全文（{src_tier_str or '需用户补充 PDF'}）"
            if args.include_abstract_placeholders and abs_text:
                header = build_meta_header(item, article_type=article_type)
                banner = "> **[仅摘要占位卡]** 本文当前仅取得摘要；补充全文后将自动增量追传。\n\n"
                md_path.write_text(clean_markdown(header + banner + abs_text), encoding="utf-8")

        # Audit converted Markdown text quality (block severe garble / scan-empty PDFs by default)
        quality_warns: List[str] = []
        if has_fulltext and md_path.exists():
            is_bad, quality_warns, bad_reason = audit_converted_markdown(
                md_path.read_text(encoding="utf-8", errors="replace"),
                pdf_src=pdf_src,
            )
            if quality_warns:
                text_quality_warnings.append({
                    "ref": item.get("ref"),
                    "paper_key": paper_key,
                    "article_type": article_type,
                    "md_path": str(md_path),
                    "severe": is_bad,
                    "warnings": quality_warns,
                })
            if is_bad and not args.allow_bad_text:
                has_fulltext = False
                md_engine = f"{md_engine}_blocked_bad_text"
                missing_reason = f"文本质检拦截: {bad_reason}"
                blocked_bad_text.append({
                    "ref": item.get("ref"),
                    "paper_key": paper_key,
                    "md_path": str(md_path),
                    "reason": bad_reason,
                })

        if not has_fulltext:
            missing_fulltext.append({
                "ref": item.get("ref"),
                "paper_key": paper_key,
                "first_author": item.get("first_author") or "",
                "year": item.get("year") or "",
                "title": item.get("title") or item.get("true_title") or item.get("real_title") or "",
                "pmid": item.get("pmid") or "",
                "pmcid": item.get("pmcid") or "",
                "doi": item.get("doi") or "",
                "reason": missing_reason,
                "full_citation": format_full_citation(item),
            })
            if not args.include_abstract_placeholders:
                bundle_entries.append({
                    "ref": item.get("ref"),
                    "paper_key": paper_key,
                    "has_fulltext": False,
                    "md_path": "",
                    "md_engine": md_engine,
                    "pdf_upload_path": "",
                    "compression": {"compressed": False, "strategy": "missing_fulltext"},
                })
                continue

        upload_pdf_path: Optional[Path] = None
        comp_info: Dict[str, Any] = {"compressed": False, "strategy": "skipped_md_only"}
        if args.include_pdf and pdf_src is not None:
            comp_target = comp_dir / f"{stem}.pdf"
            upload_pdf_path, comp_info = compress_pdf_if_needed(
                pdf_src, comp_target, args.max_pdf_mb, force=args.force_compress
            )

        if paper_key in (lib_index.get("papers") or {}):
            lib_index["papers"][paper_key]["md_path"] = str(md_path)
            if comp_info.get("compressed") and upload_pdf_path:
                lib_index["papers"][paper_key]["compressed_pdf_path"] = str(upload_pdf_path)

        display_title = item.get("title") or item.get("true_title") or item.get("real_title") or stem
        if md_path.exists():
            prepared_md_items.append(("md", item.get("ref"), paper_key, display_title, md_path, False))
        if args.include_pdf and upload_pdf_path is not None and upload_pdf_path.exists():
            prepared_pdf_items.append(("pdf", item.get("ref"), paper_key, display_title, upload_pdf_path, comp_info.get("compressed", False)))

        bundle_entries.append({
            "ref": item.get("ref"),
            "paper_key": paper_key,
            "article_type": article_type,
            "has_fulltext": has_fulltext,
            "md_path": str(md_path),
            "md_engine": md_engine,
            "text_quality_warnings": quality_warns,
            "pdf_upload_path": str(upload_pdf_path) if upload_pdf_path else "",
            "compression": comp_info,
        })

    for doc_p in standalone_docs:
        prepared_md_items.append(("doc", doc_p.stem, f"doc_{sha256_file(doc_p)[:8]}", doc_p.name, doc_p.resolve(), False))

    for rep_p in args.report:
        if rep_p.exists():
            prepared_md_items.append(("report", "report", f"report_{rep_p.stem}", rep_p.name, rep_p.resolve(), False))

    # Step 2: Lock account & resolve/create MD notebook (and optional PDF notebook only if --include-pdf)
    nlm_exe: Optional[str] = None
    locked_profile = ""
    locked_email = args.expected_email
    md_nb_action = "plan_only"
    pdf_nb_action = "disabled_md_only"
    eff_md_id = req_md_id or "NEED_CREATE_MD_NOTEBOOK"
    eff_pdf_id = (req_pdf_id or ("NEED_CREATE_PDF_NOTEBOOK" if prepared_pdf_items else "")) if args.include_pdf else ""

    if args.upload:
        nlm_exe = find_nlm_exe()
        if not nlm_exe:
            print("ERROR: nlm CLI not found on PATH; cannot run --upload (use notebooklm-mcp fallback).", file=sys.stderr)
            return 2
        try:
            locked_profile, locked_email = resolve_locked_profile(nlm_exe, args.expected_email, args.nlm_profile)
            rc_l, out_l, err_l = run_nlm_cmd(nlm_exe, ["notebook", "list", "--json", "--profile", locked_profile], timeout=90)
            if rc_l != 0:
                raise RuntimeError(f"nlm notebook list failed (rc={rc_l}): {err_l or out_l}")
            notebooks = json.loads(out_l) if out_l else []

            if prepared_md_items or req_md_id:
                eff_md_id, md_nb_action = ensure_single_notebook(
                    nlm_exe, locked_profile, locked_email, notebooks, state, state_path,
                    "md_notebook_id", "md_notebook_title", req_md_id, md_title, rename_if_empty=True
                )
            if args.include_pdf and (prepared_pdf_items or req_pdf_id):
                eff_pdf_id, pdf_nb_action = ensure_single_notebook(
                    nlm_exe, locked_profile, locked_email, notebooks, state, state_path,
                    "pdf_notebook_id", "pdf_notebook_title", req_pdf_id, pdf_title, rename_if_empty=True
                )
        except Exception as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

    # Step 3: Build deduplicated upload queue
    to_upload: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    queued_pairs = set()

    def enqueue(bucket: str, target_nb_id: str, kind: str, ref: Any, paper_key: str, title: str, fpath: Path, compressed: bool) -> None:
        fsha = sha256_file(fpath)
        uploaded_hashes = (state.get("uploaded") or {}).get(target_nb_id, {})
        rec = {
            "bucket": bucket,
            "target_notebook_id": target_nb_id,
            "kind": kind,
            "ref": ref,
            "paper_key": paper_key,
            "title": title,
            "file_path": str(fpath),
            "size_mb": round(fpath.stat().st_size / (1024 * 1024), 3),
            "sha256": fsha,
            "compressed": compressed,
        }
        pair = (target_nb_id, fsha)
        if fsha in uploaded_hashes or pair in queued_pairs:
            skipped.append(rec)
        else:
            queued_pairs.add(pair)
            to_upload.append(rec)

    for kind, ref, pkey, title, fpath, comp in prepared_md_items:
        enqueue("md", eff_md_id, kind, ref, pkey, title, fpath, comp)
    if args.include_pdf:
        for kind, ref, pkey, title, fpath, comp in prepared_pdf_items:
            enqueue("pdf", eff_pdf_id, kind, ref, pkey, title, fpath, comp)

    if lib_index_path.exists() or manifest_items:
        lib_index_path.write_text(json.dumps(lib_index, ensure_ascii=False, indent=2), encoding="utf-8")
    state["mode"] = "dual_pdf_opt_in" if args.include_pdf else "md_only"
    state["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    plan = {
        "mode": state["mode"],
        "md_notebook_id": eff_md_id,
        "md_notebook_title": state.get("md_notebook_title") or md_title,
        "pdf_notebook_id": eff_pdf_id,
        "pdf_notebook_title": (state.get("pdf_notebook_title") or pdf_title) if args.include_pdf else "",
        "account_email": locked_email,
        "profile": locked_profile or state.get("profile") or "",
        "library_dir": str(lib_dir),
        "bundle_entries": bundle_entries,
        "to_upload": to_upload,
        "skipped_already_uploaded": skipped,
        "missing_fulltext": missing_fulltext,
        "blocked_bad_text": blocked_bad_text,
        "text_quality_warnings": text_quality_warnings,
    }
    plan_path = lib_dir / "nlm_upload_plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    md_queued = sum(1 for u in to_upload if u["bucket"] == "md")
    pdf_queued = sum(1 for u in to_upload if u["bucket"] == "pdf")

    if args.upload and nlm_exe is not None:
        up_ok, up_fail, up_errs = upload_items_via_cli(
            nlm_exe, locked_profile, locked_email, to_upload, state, state_path, timeout=args.upload_timeout
        )
        md_total = len((state.get("uploaded") or {}).get(eff_md_id, {}))
        print(f"NLM_UPLOAD_DONE: account={locked_email}({locked_profile}) | mode={state['mode']}")
        print(f"MD_NOTEBOOK: id={eff_md_id} ({md_nb_action}) | title={plan['md_notebook_title']} | total_sources={md_total}")
        if args.include_pdf:
            pdf_total = len((state.get("uploaded") or {}).get(eff_pdf_id, {})) if eff_pdf_id else 0
            print(f"PDF_NOTEBOOK: id={eff_pdf_id or '-'} ({pdf_nb_action}) | title={plan['pdf_notebook_title']} | total_sources={pdf_total}")
        print(f"PAPERS={len(bundle_entries)} | FULLTEXT_MD={len(prepared_md_items) - len(args.report) - len(standalone_docs)} | REPORTS={len(args.report)} | MISSING_FULLTEXT={len(missing_fulltext)} | UPLOADED={up_ok} | FAILED={up_fail} | SKIPPED_DUP={len(skipped)}")
        for err_msg in up_errs[:8]:
            print(f"  ! ERR: {err_msg}")
    else:
        print(f"NLM_BUNDLE_READY: account={locked_email} | mode={state['mode']}")
        print(f"MD_NOTEBOOK: id={eff_md_id} | title={plan['md_notebook_title']}")
        print(f"PAPERS={len(bundle_entries)} | REPORTS={len(args.report)} | MISSING_FULLTEXT={len(missing_fulltext)} | TO_UPLOAD(md={md_queued},pdf={pdf_queued}) | SKIPPED_DUP={len(skipped)}")

    if blocked_bad_text:
        print(f"[NLM_TEXT_BLOCKED] 拦截严重乱码/扫描空壳文件 ({len(blocked_bad_text)} 篇，已自动跳过上传并归入缺全文清单):")
        for bt in blocked_bad_text:
            print(f"  ! [{bt['ref']}] {bt['reason']}")
    soft_warns = [w for w in text_quality_warnings if not w.get("severe")]
    if soft_warns:
        print(f"[NLM_TEXT_WARN] 文本转换轻度预警 ({len(soft_warns)} 篇):")
        for sw in soft_warns[:10]:
            print(f"  - [{sw['ref']}] ({sw['article_type']}) {'; '.join(sw['warnings'])}")
    review_cnt = sum(1 for e in bundle_entries if e.get("has_fulltext") and e.get("article_type") == "Review")
    primary_cnt = sum(1 for e in bundle_entries if e.get("has_fulltext") and e.get("article_type") == "Primary")
    if review_cnt or primary_cnt:
        print(f"EVIDENCE_CLASS: Primary={primary_cnt} | Review={review_cnt} (NotebookLM 对比提炼一手数据时请取消勾选 [Type: Review] 来源防串味)")
    if missing_fulltext:
        print(f"MISSING_FULLTEXT_CITATIONS ({len(missing_fulltext)}) - 请补充原文 PDF 后再次导入:")
        for mf in missing_fulltext:
            print(f"  - [{mf['ref']}] {mf['full_citation']}  [原因: {mf['reason']}]")
    print(f"PLAN_JSON={plan_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

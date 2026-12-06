#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Read-only extractor for single-paragraph reference attribution audit.

Extracts one target paragraph (preserving inline superscript citation markers),
expands citation ranges (e.g. 2-4, 6,7), parses matching bibliography entries
from the end of a .docx (or an external references file), and writes
paragraph_input.json without modifying any source document.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_SYNC_SCRIPT_DIR = Path(__file__).resolve().parents[2] / "para-docx-edit" / "scripts"
if _SYNC_SCRIPT_DIR.is_dir() and str(_SYNC_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SYNC_SCRIPT_DIR))

try:
    import manuscript_sync as MS
except Exception:
    MS = None


def expand_citation_token(token: str) -> List[int]:
    """Expand a superscript citation token like '2-4, 7' into sorted unique ints."""
    cleaned = token.replace("–", "-").replace("—", "-").replace("−", "-")
    cleaned = re.sub(r"[\[\]()（）\s]", "", cleaned)
    nums: List[int] = []
    for part in re.split(r"[,;、]", cleaned):
        if not part:
            continue
        m_range = re.fullmatch(r"(\d+)-(\d+)", part)
        if m_range:
            a, b = int(m_range.group(1)), int(m_range.group(2))
            if 0 < a <= b and (b - a) <= 50:
                nums.extend(range(a, b + 1))
            continue
        if re.fullmatch(r"\d+", part):
            val = int(part)
            if val > 0:
                nums.append(val)
    return nums


def looks_like_citation_run(text: str) -> bool:
    """Return True if a superscript run text looks like reference numbering."""
    t = text.strip()
    if not t:
        return False
    # Exclude chemical/ion charges or ordinals like '+', '-', 'th', 'st', 'G12D'
    if re.search(r"[A-Za-z+]", t):
        return False
    return bool(re.fullmatch(r"[\[\]()0-9,\-–—−;\s]+", t)) and bool(re.search(r"\d", t))


def parse_ref_metadata(raw_entry: str) -> Dict[str, str]:
    """Extract conservative title guess, year, DOI, PMID, PMCID from a bibliography string."""
    doi_m = re.search(
        r"(?:doi\s*:\s*|https?://(?:dx\.)?doi\.org/)(10\.\d{4,9}/(?:[^\s,;()]+|\([^\s,;()]+\))+)",
        raw_entry,
        re.I,
    )
    doi = doi_m.group(1).rstrip(".)") if doi_m else ""
    pmid_m = re.search(r"PMID\s*[:：]?\s*(\d{6,9})", raw_entry, re.I)
    pmid = pmid_m.group(1) if pmid_m else ""
    pmcid_m = re.search(r"(PMC\d{5,9})", raw_entry, re.I)
    pmcid = pmcid_m.group(1) if pmcid_m else ""

    years = re.findall(r"\b(19\d{2}|20[0-3]\d)\b", raw_entry)
    year = years[-1] if years else ""

    # Strip leading number and trailing doi/year block to guess title cleanly
    body = re.sub(r"^\s*(?:\[\d+\]|\d+[.)\t]+)\s*", "", raw_entry).strip()
    title_guess = ""

    # Pattern 1: Author (Year). Title. Journal ...
    m_paren_yr = re.match(r"^.+?\((?:19\d{2}|20[0-3]\d)\)\.\s*(.+)$", body)
    if m_paren_yr:
        rest = m_paren_yr.group(1)
        m_sent = re.match(r"^([^.?]+[.?])\s+", rest)
        title_guess = m_sent.group(1).rstrip(". ") if m_sent else rest.split(".")[0].strip()
    else:
        # Pattern 2a: Nature/Vancouver style with 'et al.' -> everything after 'et al.' up to next sentence period is Title
        m_etal = re.match(r"^.+?\bet\s+al\.\s+(.+)$", body)
        if m_etal:
            rest = m_etal.group(1).strip()
            m_t = re.match(r"^(.+?[.?!])\s+(?=[A-Z0-9])", rest)
            title_guess = (m_t.group(1) if m_t else rest.split(".")[0]).rstrip(".?! ")
        else:
            # Pattern 2b: Full author list with '& LastAuthor, I.' (or 'and LastAuthor, I.')
            m_amp = re.search(r"(?:&|and)\s+[A-Z][A-Za-z'\-\s]+,\s*(?:[A-Z]\.\s*)+(.+)$", body)
            if m_amp:
                rest = m_amp.group(1).strip()
                m_t = re.match(r"^(.+?[.?!])\s+(?=[A-Z0-9])", rest)
                title_guess = (m_t.group(1) if m_t else rest.split(".")[0]).rstrip(".?! ")
            else:
                # Pattern 2c: Generic fallback splitting on sentence boundary
                parts = re.split(r"(?<![A-Z])\.\s+", body)
                if len(parts) >= 2:
                    title_guess = parts[1].rstrip(".?! ")
                elif parts:
                    title_guess = parts[0].strip()

    return {
        "raw": raw_entry.strip(),
        "title_guess": title_guess.strip(),
        "year": year,
        "doi": doi,
        "pmid": pmid,
        "pmcid": pmcid,
    }


def _normalize_para_spec(para_id: Optional[str]) -> Tuple[Optional[int], Optional[str]]:
    """Parse '--para' into (paragraph_index, normalized_marker) stripping optional 〈〉/<>/para_."""
    if not para_id:
        return None, None
    raw = str(para_id).strip()
    if not raw:
        return None, None
    m_idx = re.match(r"^idx_(\d+)$", raw, re.I)
    if m_idx:
        return int(m_idx.group(1)), None
    m_num = re.match(r"^(?:para_)?[〈<]?\s*(\d+)\s*[〉>]?$", raw, re.I)
    if m_num:
        return None, m_num.group(1)
    return None, raw


def extract_from_docx(docx_path: Path, para_id: Optional[str], contains: Optional[str]) -> Tuple[str, str, str, List[int], Dict[int, Dict[str, str]]]:
    from docx import Document

    doc = Document(io.BytesIO(docx_path.read_bytes()))
    target_para = None
    matched_label = ""
    target_idx, norm_marker = _normalize_para_spec(para_id)

    if target_idx is not None:
        if 0 <= target_idx < len(doc.paragraphs) and doc.paragraphs[target_idx].text.strip():
            target_para = doc.paragraphs[target_idx]
            matched_label = f"idx_{target_idx}"
    else:
        for idx, p in enumerate(doc.paragraphs):
            txt = p.text.strip()
            if not txt:
                continue
            if norm_marker:
                if re.match(rf"^\s*[〈<]\s*{re.escape(norm_marker)}\s*[〉>]", txt):
                    target_para = p
                    matched_label = f"para_{norm_marker}"
                    break
            elif contains:
                if contains in txt:
                    target_para = p
                    matched_label = f"idx_{idx}"
                    break

    if target_para is None:
        raise ValueError(f"Target paragraph not found (para={para_id}, contains={contains})")

    # Build plain text + superscript-annotated text
    plain_parts: List[str] = []
    annotated_parts: List[str] = []
    all_nums: List[int] = []

    for run in target_para.runs:
        rt = run.text or ""
        if not rt:
            continue
        plain_parts.append(rt)
        if run.font.superscript and looks_like_citation_run(rt):
            nums = expand_citation_token(rt)
            all_nums.extend(nums)
            annotated_parts.append(f"^[{rt.strip()}]")
        else:
            annotated_parts.append(rt)

    plain_text = "".join(plain_parts).strip()
    annotated_text = "".join(annotated_parts).strip()

    # Fallback if inline citations are written as [1-3] rather than superscript runs
    if not all_nums:
        for m in re.finditer(r"\[([0-9,\-–—−;\s]+)\]", plain_text):
            all_nums.extend(expand_citation_token(m.group(1)))

    unique_nums = sorted(set(all_nums))

    # Locate bibliography section at end of document
    ref_start_idx = 0
    for idx, p in enumerate(doc.paragraphs):
        t = p.text.strip()
        if re.fullmatch(r"(?:References|Bibliography|参考文献)\s*:?", t, re.I):
            ref_start_idx = idx + 1

    refs_map: Dict[int, Dict[str, str]] = {}
    search_slice = doc.paragraphs[ref_start_idx:] if ref_start_idx > 0 else doc.paragraphs
    for p in search_slice:
        t = p.text.strip()
        if not t:
            continue
        m_ref = re.match(r"^\s*(?:\[(\d+)\]|(\d+)[\t.]\s*)\s*(.+)$", t)
        if m_ref:
            num = int(m_ref.group(1) or m_ref.group(2))
            rest = m_ref.group(3).strip()
            # Heuristic: bibliography entries normally contain a year or author/journal punctuation
            if len(rest) >= 20 and (re.search(r"\b(19\d{2}|20[0-3]\d)\b", rest) or "doi" in rest.lower() or "," in rest):
                refs_map[num] = parse_ref_metadata(t)

    return matched_label, plain_text, annotated_text, unique_nums, refs_map


def extract_from_text(text_path: Path, para_id: Optional[str], contains: Optional[str], refs_path: Optional[Path]) -> Tuple[str, str, str, List[int], Dict[int, Dict[str, str]]]:
    raw = text_path.read_text(encoding="utf-8", errors="replace")
    blocks = [b.strip() for b in re.split(r"\n\s*\n", raw) if b.strip()]
    chosen = ""
    label = "text_0"

    target_idx, norm_marker = _normalize_para_spec(para_id)
    if target_idx is not None:
        if 0 <= target_idx < len(blocks):
            chosen = blocks[target_idx]
            label = f"idx_{target_idx}"
    else:
        for i, b in enumerate(blocks):
            if norm_marker and re.match(rf"^\s*[〈<]\s*{re.escape(norm_marker)}\s*[〉>]", b):
                chosen = b
                label = f"para_{norm_marker}"
                break
            if contains and contains in b:
                chosen = b
                label = f"block_{i}"
                break

    if not chosen:
        if not para_id and not contains and blocks:
            chosen = blocks[0]
        else:
            raise ValueError(f"Target paragraph not found in text file (para={para_id}, contains={contains})")

    nums: List[int] = []
    for m in re.finditer(r"(?:\^\[([0-9,\-–—−;\s]+)\]|\[([0-9,\-–—−;\s]+)\])", chosen):
        tok = m.group(1) or m.group(2)
        nums.extend(expand_citation_token(tok))
    unique_nums = sorted(set(nums))

    refs_map: Dict[int, Dict[str, str]] = {}
    ref_src = refs_path.read_text(encoding="utf-8", errors="replace") if refs_path else raw
    for ln in ref_src.splitlines():
        m_ref = re.match(r"^\s*(?:\[(\d+)\]|(\d+)[\t.]\s*)\s*(.+)$", ln.strip())
        if m_ref:
            num = int(m_ref.group(1) or m_ref.group(2))
            rest = m_ref.group(3).strip()
            if len(rest) >= 20:
                refs_map[num] = parse_ref_metadata(ln.strip())

    return label, chosen, chosen, unique_nums, refs_map


def _nums_in_changed_sentences(changed_sentences: List[str], annotated_text: str) -> List[int]:
    """Match citation numbers occurring inside modified/new sentences."""
    nums: List[int] = []
    # Map cleaned plain-like sentence fragments against annotated_text chunks
    ann_sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", annotated_text) if s.strip()]
    for cs in changed_sentences:
        for m in re.finditer(r"\[\[([0-9,\-–—−;\s]+)\]\]", cs):
            nums.extend(expand_citation_token(m.group(1)))
        for m in re.finditer(r"(?:\^\[([0-9,\-–—−;\s]+)\]|\[([0-9,\-–—−;\s]+)\])", cs):
            nums.extend(expand_citation_token(m.group(1) or m.group(2)))
        cs_clean = re.sub(r"\[\[[^\]]+\]\]|\^?\[[0-9,\-–—−;\s]+\]|</?(?:i|b|sup|sub)>", "", cs)
        probe = re.sub(r"\s+", " ", cs_clean).strip()[:45]
        if len(probe) >= 15:
            for ann_s in ann_sentences:
                ann_clean = re.sub(r"\^\[[^\]]+\]", "", ann_s)
                ann_clean = re.sub(r"\s+", " ", ann_clean).strip()
                if probe in ann_clean:
                    for m in re.finditer(r"\^\[([0-9,\-–—−;\s]+)\]", ann_s):
                        nums.extend(expand_citation_token(m.group(1)))
    return sorted(set(nums))


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Extract one paragraph and its cited references (read-only).")
    parser.add_argument("--docx", type=Path, help="Path to read-only .docx manuscript")
    parser.add_argument("--text-file", type=Path, help="Path to plain text or Markdown file")
    parser.add_argument("--refs-file", type=Path, help="Optional external references list when using --text-file")
    parser.add_argument("--para", type=str, default=None, help="Paragraph marker number N matching 〈N〉")
    parser.add_argument("--contains", type=str, default=None, help="Unique substring to locate paragraph")
    parser.add_argument("--out", type=Path, required=True, help="Output directory for paragraph_input.json")
    parser.add_argument("--sync-dir", type=str, default=None, help="Optional _manuscript_sync/<doc_slug> directory")
    parser.add_argument("--incremental", action="store_true", help="Narrow target citations to edited sentences and added refs when sync ledger marks stale")
    args = parser.parse_args()

    if bool(args.docx) == bool(args.text_file):
        print("ERROR: Provide exactly one of --docx or --text-file", file=sys.stderr)
        return 1

    if args.docx:
        label, plain, annotated, cited_nums, refs_map = extract_from_docx(args.docx, args.para, args.contains)
        source_path = str(args.docx)
    else:
        label, plain, annotated, cited_nums, refs_map = extract_from_text(args.text_file, args.para, args.contains, args.refs_file)
        source_path = str(args.text_file)

    args.out.mkdir(parents=True, exist_ok=True)
    out_json = args.out / "paragraph_input.json"

    sync_ctx = {"has_ledger": False, "stale": False, "recommended_mode": "full"}
    if MS is not None and args.docx:
        try:
            eff_sync_dir = MS.resolve_sync_dir(str(args.docx), args.sync_dir)
            if eff_sync_dir:
                para_key_arg = args.para or label
                sync_ctx = MS.get_para_sync_context(eff_sync_dir, para_key_arg, MS.text_sha256(plain))
        except Exception as exc:
            sync_ctx = {"has_ledger": False, "stale": False, "recommended_mode": "full", "error": str(exc)}

    all_cited_nums = list(cited_nums)
    audit_scope = "full"
    target_nums = list(cited_nums)
    if args.incremental and sync_ctx.get("has_ledger"):
        inc_nums = set(_nums_in_changed_sentences(sync_ctx.get("changed_sentences") or [], annotated))
        for r in sync_ctx.get("refs_added") or []:
            if isinstance(r, dict) and r.get("num") is not None:
                inc_nums.add(int(r["num"]))
        narrowed = [n for n in cited_nums if n in inc_nums]
        if narrowed:
            target_nums = narrowed
            audit_scope = "incremental"

    cited_refs = {}
    missing = []
    for n in target_nums:
        if n in refs_map:
            cited_refs[str(n)] = refs_map[n]
        else:
            missing.append(n)

    payload = {
        "source": source_path,
        "label": label,
        "plain_text": plain,
        "annotated_text": annotated,
        "audit_scope": audit_scope,
        "cited_numbers": target_nums,
        "all_citations_in_paragraph": all_cited_nums,
        "missing_numbers": missing,
        "references": cited_refs,
        "sync_context": sync_ctx,
    }
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    if sync_ctx.get("stale"):
        le = sync_ctx.get("last_edit") or {}
        la = sync_ctx.get("last_audit") or {}
        cs = sync_ctx.get("changed_sentences") or []
        added = [r.get("num") for r in (sync_ctx.get("refs_added") or []) if isinstance(r, dict)]
        removed = [r.get("num") for r in (sync_ctx.get("refs_removed") or []) if isinstance(r, dict)]
        print(f"[联动提醒] 本段已由 docx-cite-edit 更新 ({le.get('timestamp', '-')})，旧核验已过期！")
        print(f"  改动句数={len(cs)} | 新增引文={added or '无'} | 移出引文={removed or '无'}")
        if cs:
            print(f"  改句预览: {cs[0][:110]}")
        if la.get("report_path"):
            print(f"  旧核验报告: {la.get('report_path')}")
        print(f"  建议模式: {sync_ctx.get('recommended_mode')}（当前输出 scope={audit_scope}，加 --incremental 可只抽改句及新增引文）")

    print(f"PARAGRAPH_EXTRACTED: label={label} | scope={audit_scope} | words={len(plain.split())}")
    print(f"PREVIEW: {annotated[:200]}")
    print(f"CITED_NUMS({len(target_nums)}/{len(all_cited_nums)}): {target_nums}")
    print(f"REFS_MATCHED={len(cited_refs)} | MISSING={missing}")
    for k, v in cited_refs.items():
        print(f"  [{k}] year={v['year']} | title={v['title_guess'][:90]}")
    print(f"OUTPUT_JSON={out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

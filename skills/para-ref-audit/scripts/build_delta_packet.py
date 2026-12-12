#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
0-Token Sentence-Level Section-Tagged Delta Evidence Packet Builder for para-ref-audit.

Features:
  - Supports local PMC JATS XML, converted Markdown (.md), raw TXT, and PDF (via PyMuPDF).
  - Tags every extracted sentence with [ABSTRACT] / [METHODS] / [RESULTS] / [FIG_LEGEND] / [DISCUSSION].
  - Truncates cleanly before References/Bibliography to prevent citation-title noise.
  - Enforces BOTH line cap (--max-lines, default 140) AND byte cap (--max-kb, default 14 KB)
    per paper using sentence-level windows (hit +/- 1 sentence) instead of bloated multi-KB paragraphs.
  - Includes a compact 0-token Trap 1-3 pre-scan header per paper (statistical p/ns/vs/ANOVA hits,
    Figure legends found, Discussion secondary-citation hits, and PDF glyph distortion alerts).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pymupdf

REF_HEADING_RE = re.compile(
    r"^\s*(?:#{1,4}\s*)?(?:references|bibliography|literature\s+cited|works\s+cited)\s*$",
    re.I,
)
STAT_RE = re.compile(
    r"(?:\bp\s*[<=>≤≥]\s*0?\.\d+|\bP\s*[<=>≤≥]\s*0?\.\d+|\bn\.?s\.?\b|not\s+statistically\s+significant|"
    r"no\s+significant\s+(?:difference|change|effect|alteration|reduction|increase)|"
    r"\bANOVA\b|\bTukey\b|\bBonferroni\b|\bMann-?Whitney\b|\bStudent'?s?\s+t-?test\b|"
    r"\bversus\b|\bvs\.?\b|\bcompared\s+(?:with|to)\b)",
    re.I,
)
FIG_RE = re.compile(r"\b(?:Fig(?:ure)?s?\.?\s*\d+[A-Za-z0-9,\-–]*|Extended\s+Data\s+Fig\.?\s*\d+|Suppl(?:ementary)?\.?\s*Fig(?:ure)?\.?\s*\w+)", re.I)
DISC_CITE_RE = re.compile(r"(?:\[\d+(?:\s*[-–,]\s*\d+)*\]|\bprevious(?:ly)?\s+stud(?:y|ies)\b|\bother\s+stud(?:y|ies)\b|\bet\s+al\.)", re.I)
GLYPH_DISTORT_RE = re.compile(r"(?:\b\d+\.\d+e\d+\.\d+\s*Gy\b|\bp\s+5\s+0\.\d+\b|\b5\d\s*Gy\b|\u00ad)")
BLOCK_INTERVENTION_RE = re.compile(
    r"\b(?:clodronate|deplet\w*|knockout|knockdown|siRNA|shRNA|neutraliz\w*|antagonist|inhibitor|blockade|abrogat\w*|adoptive\s+transfer|KU-?55933|KU-?60019|LY294002|PD98059|1400W|L-NIL)\b",
    re.I,
)


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _clean_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def classify_section(title: str, default: str = "MAIN") -> str:
    t = (title or "").lower()
    if any(k in t for k in ("abstract", "summary")):
        return "ABSTRACT"
    if any(k in t for k in ("method", "material", "experimental", "patients and", "statistical", "study design")):
        return "METHODS"
    if any(k in t for k in ("result", "finding")):
        return "RESULTS"
    if any(k in t for k in ("fig", "table", "legend", "caption")):
        return "FIG_LEGEND"
    if any(k in t for k in ("discussion", "conclusion", "limitation", "perspective")):
        return "DISCUSSION"
    if any(k in t for k in ("intro", "background")):
        return "INTRO"
    return default


def split_sentences(text: str) -> List[str]:
    text = _clean_ws(text)
    if not text:
        return []
    # Split on sentence boundary while avoiding common abbreviations (Fig., vs., et al., p., No., Dr.)
    protected = re.sub(r"\b(Fig|Figs|Suppl|vs|al|Ref|Refs|No|Dr|Prof|approx|resp)\.", r"\1<DOT>", text)
    protected = re.sub(r"(\d)\.(\d)", r"\1<DEC>\2", protected)
    raw_sents = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(\"\[])", protected)
    out = []
    for s in raw_sents:
        s = s.replace("<DOT>", ".").replace("<DEC>", ".").strip()
        if len(s) >= 12:
            out.append(s)
    return out


def parse_xml_blocks(xml_path: Path) -> List[Tuple[str, str, str]]:
    """Return list of (sec_tag, loc_label, sentence)."""
    raw = xml_path.read_text(encoding="utf-8", errors="replace")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return parse_text_blocks(re.sub(r"<[^>]+>", " ", raw), "XML_FALLBACK")

    rows: List[Tuple[str, str, str]] = []
    for ab in root.iter():
        if _local_tag(ab.tag) == "abstract":
            for p in ab.iter():
                if _local_tag(p.tag) == "p":
                    for sent in split_sentences(_clean_ws("".join(p.itertext()))):
                        rows.append(("ABSTRACT", "Abstract", sent))

    def walk(node: ET.Element, cur_title: str) -> None:
        sec_title = cur_title
        for child in node:
            ct = _local_tag(child.tag)
            if ct == "title":
                t = _clean_ws("".join(child.itertext()))
                if t:
                    sec_title = t
            elif ct == "p":
                tag = classify_section(sec_title, "RESULTS")
                for sent in split_sentences(_clean_ws("".join(child.itertext()))):
                    rows.append((tag, sec_title or "Body", sent))
            elif ct == "sec":
                walk(child, sec_title)
            elif ct in {"fig", "table-wrap"}:
                lbl = _clean_ws("".join((child.find("label") or ET.Element("x")).itertext()))
                cap = _clean_ws("".join((child.find("caption") or ET.Element("x")).itertext()))
                if cap:
                    for sent in split_sentences(cap):
                        rows.append(("FIG_LEGEND", lbl or ct, sent))

    for body in root.iter():
        if _local_tag(body.tag) == "body":
            walk(body, "Body")
    for fg in root.iter():
        if _local_tag(fg.tag) == "floats-group":
            for child in fg.iter():
                ct = _local_tag(child.tag)
                if ct in {"fig", "table-wrap"}:
                    lbl = _clean_ws("".join((child.find("label") or ET.Element("x")).itertext()))
                    cap = _clean_ws("".join((child.find("caption") or ET.Element("x")).itertext()))
                    if cap:
                        for sent in split_sentences(cap):
                            rows.append(("FIG_LEGEND", lbl or ct, sent))
    return rows


def parse_text_blocks(text: str, source_kind: str = "TEXT") -> List[Tuple[str, str, str]]:
    """Parse Markdown or TXT into (sec_tag, loc_label, sentence), stopping at References."""
    rows: List[Tuple[str, str, str]] = []
    cur_sec = "Main"
    cur_tag = "MAIN"
    buf: List[str] = []

    def flush() -> None:
        if not buf:
            return
        para = _clean_ws(" ".join(buf))
        buf.clear()
        if not para:
            return
        tag = cur_tag
        if re.match(r"^(?:Fig(?:ure)?\.?\s*\d+|Table\s+\d+)\b", para, re.I):
            tag = "FIG_LEGEND"
        for sent in split_sentences(para):
            rows.append((tag, cur_sec, sent))

    for line in text.splitlines():
        s = line.strip()
        if REF_HEADING_RE.match(s):
            flush()
            break
        if s.startswith("#"):
            flush()
            cur_sec = re.sub(r"^#+\s*", "", s).strip()[:64]
            cur_tag = classify_section(cur_sec, cur_tag if cur_tag != "ABSTRACT" else "MAIN")
            continue
        if re.match(r"^(?:Abstract|Introduction|Materials?\s+and\s+Methods?|Methods?|Results?|Discussion|Conclusions?|Figure\s+Legends?)\s*$", s, re.I):
            flush()
            cur_sec = s
            cur_tag = classify_section(s, "MAIN")
            continue
        if not s:
            flush()
            continue
        buf.append(s)
    flush()
    return rows


def parse_pdf_blocks(pdf_path: Path) -> List[Tuple[str, str, str]]:
    """Parse PDF page-by-page with exact Page N labels, stopping at References."""
    doc = pymupdf.open(str(pdf_path))
    rows: List[Tuple[str, str, str]] = []
    cur_tag = "MAIN"
    hit_refs = False
    for pno, page in enumerate(doc, 1):
        if hit_refs:
            break
        txt = page.get_text("text") or ""
        # De-hyphenate line-end soft breaks
        txt = re.sub(r"-\s*\n\s*", "", txt)
        buf: List[str] = []

        def flush(page_num: int) -> None:
            if not buf:
                return
            para = _clean_ws(" ".join(buf))
            buf.clear()
            if not para:
                return
            tag = cur_tag
            if re.match(r"^(?:Fig(?:ure)?\.?\s*\d+|Table\s+\d+)\b", para, re.I):
                tag = "FIG_LEGEND"
            for sent in split_sentences(para):
                rows.append((tag, f"Page {page_num}", sent))

        for line in txt.splitlines():
            s = line.strip()
            if REF_HEADING_RE.match(s) and pno > 1:
                flush(pno)
                hit_refs = True
                break
            if re.match(r"^(?:Abstract|Introduction|Materials?\s+and\s+Methods?|Methods?|Results?|Discussion|Conclusions?|Figure\s+Legends?)\b", s, re.I) and len(s) < 60:
                flush(pno)
                cur_tag = classify_section(s, cur_tag)
                continue
            if not s:
                flush(pno)
                continue
            buf.append(s)
        flush(pno)
    doc.close()
    return rows


def load_paper_sentences(item: Dict[str, Any], md_dir: Optional[Path]) -> Tuple[List[Tuple[str, str, str]], str]:
    """Load sentences prioritizing fulltext PMC XML (>=30 sents) -> PDF -> MD -> TXT, falling back if XML is embargoed/abstract-only."""
    fallback: Tuple[List[Tuple[str, str, str]], str] = ([], "MISSING")
    for key in ("xml_path", "local_path"):
        v = str(item.get(key) or "")
        if v.lower().endswith(".xml") and Path(v).exists():
            sents = parse_xml_blocks(Path(v))
            if len(sents) >= 30:
                return sents, f"XML:{Path(v).name}"
            fallback = (sents, f"XML_SHORT:{Path(v).name}")
    for key in ("pdf_path", "zotero_path"):
        v = str(item.get(key) or "")
        if v.lower().endswith(".pdf") and Path(v).exists():
            sents = parse_pdf_blocks(Path(v))
            if len(sents) >= len(fallback[0]):
                return sents, f"PDF:{Path(v).name}"
    if md_dir:
        stem = item.get("readable_stem") or f"ref_{item.get('ref')}"
        cand = md_dir / f"{stem}.md"
        if cand.exists():
            sents = parse_text_blocks(cand.read_text(encoding="utf-8", errors="replace"), "MD")
            if len(sents) >= len(fallback[0]):
                return sents, f"MD:{cand.name}"
    for key in ("txt_path", "raw_file", "local_path"):
        v = str(item.get(key) or "")
        if v.lower().endswith((".txt", ".md")) and Path(v).exists():
            sents = parse_text_blocks(Path(v).read_text(encoding="utf-8", errors="replace"), "TXT")
            if len(sents) >= len(fallback[0]):
                return sents, f"TXT:{Path(v).name}"
    return fallback


def _compute_kw_weights(sentences: List[Tuple[str, str, str]], kw_res: List[re.Pattern]) -> List[Tuple[re.Pattern, float]]:
    """Assign per-paper IDF-like weights so document-ubiquitous terms do not crowd out rare anchors."""
    n_sents = len(sentences)
    if n_sents < 20:
        return [(rx, 3.0) for rx in kw_res]
    weighted: List[Tuple[re.Pattern, float]] = []
    for rx in kw_res:
        df = sum(1 for _, _, s in sentences if rx.search(s))
        if df == 0:
            w = 0.0
        else:
            ratio = df / n_sents
            if ratio < 0.05:
                w = 4.5
            elif ratio <= 0.25:
                w = 3.0
            else:
                w = 1.0
        weighted.append((rx, w))
    return weighted


def score_sentence(tag: str, sent: str, kw_res: Any) -> float:
    score = 0.0
    for item in kw_res:
        if isinstance(item, tuple):
            rx, w = item
        else:
            rx, w = item, 3.0
        if w > 0.0 and rx.search(sent):
            score += w
    if STAT_RE.search(sent):
        score += 2.5
    if BLOCK_INTERVENTION_RE.search(sent):
        score += 2.0
    if FIG_RE.search(sent):
        score += 1.5
    if tag in {"RESULTS", "FIG_LEGEND"}:
        score += 1.5
    elif tag == "METHODS":
        score += 1.0
    elif tag == "DISCUSSION" and DISC_CITE_RE.search(sent):
        score += 1.2
    return score


def _compile_kw_pattern(term: str) -> Optional[re.Pattern]:
    t_clean = (term or "").strip()
    if not t_clean:
        return None
    # Fractionated RT dose like '8 × 2 Gy', '8x2 Gy', '5 × 2'
    m_fx = re.fullmatch(r"(\d+)\s*[×xX]\s*(\d+(?:\.\d+)?)\s*(Gy|gray)?", t_clean, re.I)
    if m_fx:
        n1, n2, unit = m_fx.group(1), m_fx.group(2).replace(".", r"[.,]"), m_fx.group(3)
        u_pat = r"\s*(?:Gy|gray)" if unit else r"(?:\s*(?:Gy|gray))?"
        return re.compile(rf"\b{n1}\s*[×xX]\s*{n2}{u_pat}\b", re.I)
    # Single dose / percentage / time window
    m_unit = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(Gy|gray|%|h|hr|hrs|hours?|d|days?|wk|wks|weeks?)", t_clean, re.I)
    if m_unit:
        num = m_unit.group(1).replace(".", r"[.,]")
        raw_u = m_unit.group(2).lower()
        if raw_u in ("gy", "gray"):
            u_pat = r"\s*(?:Gy|gray)\b"
        elif raw_u == "%":
            u_pat = r"\s*%"
        elif raw_u.startswith("h"):
            u_pat = r"\s*(?:h|hr|hrs|hours?)\b"
        elif raw_u.startswith("d"):
            u_pat = r"\s*(?:d|days?)\b"
        else:
            u_pat = r"\s*(?:wk|wks|weeks?)\b"
        return re.compile(rf"\b{num}{u_pat}", re.I)
    # Short pure alphanumeric acronyms (M1, M2, DC, NK, EV, RT) need word boundaries
    if len(t_clean) <= 3 and re.fullmatch(r"[A-Za-z0-9]+", t_clean):
        return re.compile(rf"\b{re.escape(t_clean)}\b", re.I)
    return re.compile(re.escape(t_clean), re.I)


def build_paper_packet(
    item: Dict[str, Any],
    sentences: List[Tuple[str, str, str]],
    src_label: str,
    keywords: List[str],
    max_lines: int,
    max_kb: float,
) -> Tuple[str, Dict[str, Any]]:
    ref_id = item.get("ref", "?")
    title = item.get("title") or item.get("true_title") or item.get("real_title") or ""
    author = item.get("first_author") or ""
    year = item.get("year") or ""

    kw_res = [p for p in (_compile_kw_pattern(k) for k in keywords) if p is not None]
    kw_weighted = _compute_kw_weights(sentences, kw_res)
    downweighted_cnt = sum(1 for _, w in kw_weighted if w == 1.0)
    boosted_cnt = sum(1 for _, w in kw_weighted if w == 4.5)
    kw_hit_cnt = sum(1 for _, _, s in sentences if kw_res and any(rx.search(s) for rx in kw_res))
    stat_cnt = sum(1 for _, _, s in sentences if STAT_RE.search(s))
    fig_cnt = sum(1 for t, _, _ in sentences if t == "FIG_LEGEND")
    disc_cite_cnt = sum(1 for t, _, s in sentences if t == "DISCUSSION" and DISC_CITE_RE.search(s))
    glyph_alerts = [s[:90] for _, _, s in sentences if GLYPH_DISTORT_RE.search(s)][:3]

    header_lines = [
        "=" * 78,
        f"[REF {ref_id}] {author} ({year}) | {src_label}",
        f"TITLE: {title}",
        f"PRE_SCAN: total_sents={len(sentences)} | kw_hits={kw_hit_cnt} | stat_sents={stat_cnt} | fig_legend_sents={fig_cnt} | disc_secondary_cite_sents={disc_cite_cnt} | glyph_distortion_alerts={len(glyph_alerts)}",
    ]
    if glyph_alerts:
        header_lines.append(f"GLYPH_ALERT_SAMPLE: {glyph_alerts[0]}")
    header_lines.append("-" * 78)

    if not sentences:
        header_lines.append("[NO_FULLTEXT_FOUND]")
        return "\n".join(header_lines) + "\n", {"ref": ref_id, "lines": len(header_lines), "bytes": 0, "hits": 0, "kw_hits": 0}

    scored = [(score_sentence(t, s, kw_weighted), idx) for idx, (t, _, s) in enumerate(sentences)]
    # Pick top scoring indices, always reserving coverage for RESULTS, FIG_LEGEND, METHODS, DISCUSSION
    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen = set()
    budget_bytes = int(max_kb * 1024)
    cur_bytes = sum(len(l.encode("utf-8")) + 1 for l in header_lines)

    # First include top sentences with +/- 1 neighbor within hard line & byte limits
    for sc, idx in scored:
        if sc <= 0.5 and len(chosen) >= 15:
            break
        for nb in (idx - 1, idx, idx + 1):
            if nb < 0 or nb >= len(sentences) or nb in chosen:
                continue
            t, loc, sent = sentences[nb]
            if len(sent) > 520:
                sent_disp = sent[:520]
            else:
                sent_disp = sent
            line = f"[{t} | {loc}] {sent_disp}"
            lbytes = len(line.encode("utf-8")) + 1
            if len(header_lines) + len(chosen) + 1 > max_lines:
                break
            if cur_bytes + lbytes > budget_bytes:
                break
            chosen.add(nb)
            cur_bytes += lbytes

    body_lines = []
    for idx in sorted(chosen):
        t, loc, sent = sentences[idx]
        body_lines.append(f"[{t} | {loc}] {sent}")

    full_text = "\n".join(header_lines + body_lines) + "\n"
    return full_text, {
        "ref": ref_id,
        "source": src_label,
        "lines": len(header_lines) + len(body_lines),
        "kb": round(len(full_text.encode("utf-8")) / 1024, 1),
        "hits": len(chosen),
        "kw_hits": kw_hit_cnt,
        "downweighted_kws": downweighted_cnt,
        "boosted_kws": boosted_cnt,
        "stat_sents": stat_cnt,
        "fig_sents": fig_cnt,
        "disc_cites": disc_cite_cnt,
    }


def load_manifest(path: Path) -> List[Dict[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict) and isinstance(raw.get("records"), dict):
        out = []
        for k, v in raw["records"].items():
            vv = dict(v)
            vv.setdefault("ref", k)
            out.append(vv)
        return out
    return []


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="0-token sentence-level section-tagged delta evidence packet builder.")
    ap.add_argument("--manifest", type=Path, required=True, help="Manifest JSON containing paper metadata & local paths")
    ap.add_argument("--refs", nargs="+", default=[], help="Optional subset of ref IDs to process (default: all)")
    ap.add_argument("--keywords", nargs="+", default=[], help="Target claim keywords for scoring")
    ap.add_argument("--queries", type=Path, default=None, help="Optional queries.json (maps ref -> keywords)")
    ap.add_argument("--md-dir", type=Path, default=None, help="Optional _library/md fallback directory")
    ap.add_argument("--out", type=Path, required=True, help="Output merged packet .txt path")
    ap.add_argument("--max-lines", type=int, default=140, help="Hard max lines per paper (default: 140)")
    ap.add_argument("--max-kb", type=float, default=14.0, help="Hard max KB per paper (default: 14.0)")
    args = ap.parse_args()

    items = load_manifest(args.manifest)
    if args.refs:
        wanted = {
            tok
            for r in args.refs
            for tok in re.split(r"[,;\s]+", str(r).strip())
            if tok
        }
        items = [it for it in items if str(it.get("ref")) in wanted]

    qmap: Dict[str, List[str]] = {}
    if args.queries and args.queries.exists():
        qraw = json.loads(args.queries.read_text(encoding="utf-8"))
        if isinstance(qraw, dict):
            for k, v in qraw.items():
                if isinstance(v, list):
                    qmap[str(k)] = [str(x) for x in v]
                elif isinstance(v, dict):
                    qmap[str(k)] = [
                        str(x)
                        for x in (v.get("keywords") or []) + (v.get("synonyms") or []) + (v.get("doses") or [])
                    ]

    args.out.parent.mkdir(parents=True, exist_ok=True)
    packets: List[str] = []
    stats: List[Dict[str, Any]] = []
    for it in items:
        rid = str(it.get("ref"))
        kws = list(args.keywords) + qmap.get(rid, [])
        sents, src_lbl = load_paper_sentences(it, args.md_dir)
        pkt, st = build_paper_packet(it, sents, src_lbl, kws, args.max_lines, args.max_kb)
        packets.append(pkt)
        stats.append(st)

    merged = "\n".join(packets)
    args.out.write_text(merged, encoding="utf-8")
    total_kb = round(len(merged.encode("utf-8")) / 1024, 1)
    print(f"DELTA_PACKET_DONE: papers={len(stats)} | total_kb={total_kb} | out={args.out}")
    for st in stats:
        print(
            f"  ref={st['ref']:<4} | {st.get('source','-'):<26} | lines={st['lines']:>3} | "
            f"{st.get('kb',0):>4}KB | kw_hits={st.get('kw_hits',0):>3} | kept={st['hits']:>3} | "
            f"stat={st.get('stat_sents',0):>3} | fig={st.get('fig_sents',0):>3} | disc_cite={st.get('disc_cites',0):>2}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

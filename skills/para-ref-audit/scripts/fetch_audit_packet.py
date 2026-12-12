#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
One-shot 0-token fetcher & delta evidence-packet pipeline for para-ref-audit.

Combines:
  1. extract_paragraph_refs.py -> paragraph_input.json (+ sync_context / incremental)
  2. Deterministic baseline auto_queries.json (when --queries is omitted)
  3. build_evidence_packet.py -> 4-tier full-text retrieval & persistent _library/ cache
  4. build_delta_packet.py -> <=140-line / <=14 KB sentence-level packet with Trap 1-3 pre-scan

Supports `--from-cache` so after the model supplies a refined queries.json (for Chinese
paragraphs or 0-hit synonyms), re-slicing runs locally in <1s without re-fetching.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import os
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import build_delta_packet as BDP  # noqa: E402
import build_evidence_packet as BEP  # noqa: E402
import extract_paragraph_refs as EPR  # noqa: E402

STOPWORDS = {
    "about", "above", "across", "after", "against", "although", "among", "another",
    "around", "associated", "because", "before", "below", "between", "beyond",
    "both", "could", "during", "either", "every", "first", "following", "found",
    "from", "further", "have", "having", "however", "including", "into", "large",
    "later", "less", "many", "more", "most", "much", "neither", "other", "others",
    "over", "rather", "remain", "remains", "results", "same", "several", "should",
    "shown", "shows", "showed", "since", "some", "study", "studies", "such",
    "than", "that", "their", "them", "then", "there", "these", "they", "this",
    "those", "though", "through", "thus", "toward", "towards", "under", "until",
    "using", "very", "well", "were", "what", "when", "where", "whereas", "which",
    "while", "with", "within", "without", "would",
}

SHORT_BIO_TERMS = {"M1", "M2", "DC", "NK", "EV", "RT", "IL", "PD", "TH", "CT"}

UK_US_PAIRS = (
    ("tumour", "tumor"),
    ("tumours", "tumors"),
    ("polarisation", "polarization"),
    ("polarised", "polarized"),
    ("signalling", "signaling"),
    ("antitumour", "antitumor"),
    ("protumour", "protumor"),
    ("leucocyte", "leukocyte"),
    ("leucocytes", "leukocytes"),
    ("haematopoietic", "hematopoietic"),
    ("oedema", "edema"),
    ("infiltrating", "infiltrated"),
)


def _run_module_main(fn: Any, argv: List[str]) -> Tuple[int, str, str]:
    old_argv = sys.argv
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    try:
        sys.argv = argv
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = int(fn())
    except SystemExit as exc:
        code = exc.code
        if isinstance(code, int):
            rc = code
        elif code is None:
            rc = 0
        else:
            print(str(code), file=err_buf)
            rc = 1
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=err_buf)
        rc = 1
    finally:
        sys.argv = old_argv
    return rc, out_buf.getvalue(), err_buf.getvalue()


def _is_predominantly_chinese(text: str) -> bool:
    if not text:
        return False
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    ascii_letters = len(re.findall(r"[A-Za-z]", text))
    return cjk >= 15 and cjk > ascii_letters * 0.4


def _expand_spelling_variants(terms: List[str]) -> List[str]:
    out = list(terms)
    low_map = {}
    for uk, us in UK_US_PAIRS:
        low_map[uk] = us
        low_map[us] = uk
    for t in terms:
        tl = t.lower()
        if tl in low_map:
            out.append(low_map[tl])
    # Deduplicate preserving order
    seen = set()
    deduped = []
    for x in out:
        k = x.lower()
        if k not in seen:
            seen.add(k)
            deduped.append(x)
    return deduped


def _split_claim_sentences(text: str) -> List[str]:
    clean = re.sub(r"</?(?:i|b|sup|sub)>", "", text or "")
    protected = re.sub(r"\b(Fig|Figs|Suppl|vs|al|Ref|Refs|No|Dr|Prof|approx|resp|e\.g|i\.e)\.", r"\1<DOT>", clean)
    protected = re.sub(r"(\d)\.(\d)", r"\1<DEC>\2", protected)
    raw = re.split(r"(?<=[.!?。！？])\s*(?=[A-Z0-9\u4e00-\u9fff(\[\^]|$)", protected)
    sents = [s.replace("<DOT>", ".").replace("<DEC>", ".").strip() for s in raw if s.strip()]
    return sents or ([clean.strip()] if clean.strip() else [])


def _resolve_citation_keys(token: str, known_refs: Dict[str, Any]) -> List[str]:
    keys: List[str] = []
    cleaned = token.replace("–", "-").replace("—", "-").replace("−", "-").strip()
    if not cleaned:
        return keys
    if re.fullmatch(r"[0-9,\-\s;]+", cleaned):
        for n in EPR.expand_citation_token(cleaned):
            keys.append(str(n))
        return keys
    for part in re.split(r"[,;、]", cleaned):
        p = part.strip()
        if not p:
            continue
        if re.fullmatch(r"[0-9\-]+", p):
            for n in EPR.expand_citation_token(p):
                keys.append(str(n))
        elif p in known_refs:
            keys.append(p)
        elif p.startswith("CAND-") and p[5:] in known_refs:
            keys.append(p[5:])
    return keys


def _kw_priority(word: str) -> Tuple[int, int, str]:
    """Higher-specificity biomedical terms (targets, acronyms, hyphenated) rank first."""
    has_digit_or_sym = any(c.isdigit() or c in "-/+⁺⁻" for c in word)
    has_upper_inner = any(c.isupper() for c in word[1:]) or word.upper() in SHORT_BIO_TERMS
    if has_digit_or_sym or has_upper_inner:
        tier = 0
    elif word[0].isupper() and len(word) <= 8:
        tier = 1
    else:
        tier = 2
    return (tier, -len(word), word.lower())


def build_auto_queries(pin: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    """Build deterministic baseline queries.json from English terms & doses in paragraph_input.json."""
    annotated = pin.get("annotated_text") or pin.get("full_text") or pin.get("plain_text") or ""
    plain = pin.get("plain_text") or pin.get("full_text") or annotated
    is_cjk = _is_predominantly_chinese(plain)
    refs_dict: Dict[str, Any] = pin.get("references") or {}

    ref_claims: Dict[str, List[str]] = {}
    raw_sents = pin.get("sentences")
    if isinstance(raw_sents, list) and raw_sents and isinstance(raw_sents[0], dict):
        for sobj in raw_sents:
            stxt = re.sub(r"\^?\[[^\]]+\]|\^[0-9,\-–—;\s]+\^", "", str(sobj.get("text") or "")).strip()
            for r in sobj.get("refs") or []:
                rk = str(r).strip()
                if rk in refs_dict:
                    ref_claims.setdefault(rk, []).append(stxt)
                elif rk.startswith("CAND-") and rk[5:] in refs_dict:
                    ref_claims.setdefault(rk[5:], []).append(stxt)
    else:
        sents = _split_claim_sentences(annotated)
        for sent in sents:
            keys: List[str] = []
            for m in re.finditer(r"\^\[([^\]]+)\]|\[([^\]]+)\]", sent):
                keys.extend(_resolve_citation_keys(m.group(1) or m.group(2), refs_dict))
            sent_plain = re.sub(r"\^\[[^\]]+\]|\[[^\]]+\]", "", sent).strip()
            for rk in keys:
                ref_claims.setdefault(rk, []).append(sent_plain)

    queries: Dict[str, Any] = {}
    dose_pat = re.compile(
        r"\b(?:\d+\s*[×xX]\s*\d+(?:\.\d+)?\s*(?:Gy|gray)|"
        r"\d+(?:\.\d+)?\s*(?:Gy|gray|mg/kg|ug/ml|µg/ml|mM|µM|nM|%)|"
        r"\d+(?:\.\d+)?\s*(?:h|hr|hrs|hours?|d|days?|wk|wks|weeks?))\b",
        re.I,
    )
    for ref_num in refs_dict.keys():
        claims = [c for c in (ref_claims.get(str(ref_num)) or []) if c.strip()]
        if not claims:
            ref_meta = refs_dict.get(str(ref_num)) or {}
            t_guess = str(ref_meta.get("title_guess") or ref_meta.get("title") or "").strip()
            claims = [t_guess] if t_guess else [plain]
        joined = " ".join(claims)
        doses = dose_pat.findall(joined)
        raw_words = re.findall(r"\b[A-Za-z][A-Za-z0-9\-/+⁺]{1,}\b", joined)
        keywords = []
        for w in raw_words:
            wc = w.strip("-")
            wl = wc.lower()
            if wl in STOPWORDS:
                continue
            if len(wc) == 2 and wc.upper() not in SHORT_BIO_TERMS and not any(c.isdigit() for c in wc):
                continue
            if len(wc) < 2:
                continue
            keywords.append(wc)
            # Also extract hyphen-split sub-terms (e.g. M2-polarised -> M2, cGAS-STING -> cGAS, STING)
            if "-" in wc:
                for sub in wc.split("-"):
                    sl = sub.lower()
                    if sl in STOPWORDS or sl in {"like", "polarised", "polarized", "dependent", "induced", "derived", "positive", "negative"}:
                        continue
                    if (len(sub) >= 3) or (len(sub) == 2 and (sub.upper() in SHORT_BIO_TERMS or any(c.isdigit() for c in sub))):
                        keywords.append(sub)
        keywords = _expand_spelling_variants(keywords)
        keywords = sorted(keywords, key=_kw_priority)[:20]
        doses_dedup = list(dict.fromkeys(re.sub(r"\s+", " ", d.strip()) for d in doses))[:10]
        queries[str(ref_num)] = {
            "claim": " | ".join(claims)[:400],
            "keywords": keywords,
            "synonyms": [],
            "doses": doses_dedup,
        }
    return queries, is_cjk


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        description="One-shot fetcher + <=14KB delta packet builder for para-ref-audit."
    )
    ap.add_argument("--docx", type=Path, help="Read-only .docx manuscript")
    ap.add_argument("--text-file", type=Path, help="Plain text or Markdown file")
    ap.add_argument("--refs-file", type=Path, help="External references file for --text-file")
    ap.add_argument("--para", type=str, default=None, help="Paragraph marker N matching 〈N〉")
    ap.add_argument("--contains", type=str, default=None, help="Unique substring locating paragraph")
    ap.add_argument("--out", type=Path, required=True, help="Output directory (e.g., ref_checks/para_12)")
    ap.add_argument("--queries", type=Path, default=None, help="Optional queries.json (overrides auto-queries)")
    ap.add_argument("--refs", nargs="+", default=[], help="Optional subset of ref IDs to fetch/slice")
    ap.add_argument("--keywords", nargs="+", default=[], help="Extra global keywords for delta scoring")
    ap.add_argument("--sync-dir", type=str, default=None, help="Optional _manuscript_sync/<doc_slug> dir")
    ap.add_argument("--incremental", action="store_true", help="Narrow to edited sentences/added refs when stale")
    ap.add_argument("--zotero-dir", type=Path, default=None, help="Zotero data directory")
    ap.add_argument("--library-dir", type=Path, default=None, help="Shared persistent cache directory")
    ap.add_argument("--md-dir", type=Path, default=None, help="Optional _library/md fallback directory")
    ap.add_argument("--cloud-md-dir", type=Path, nargs="*", default=[], help="Extra local/cloud directories with .md or .pdf fulltexts to reuse")
    ap.add_argument("--nlm-notebook", type=str, default="", help="Optional NotebookLM notebook ID to reuse existing uploaded sources")
    ap.add_argument("--nlm-expected-email", type=str, default="", help="Expected Google account email when querying NotebookLM")
    ap.add_argument("--scansci-cmd", type=str, default="", help="Optional python or scansci-pdf executable for lawful legal_only hook")
    ap.add_argument("--unpaywall-email", type=str, default=os.environ.get("UNPAYWALL_EMAIL", ""), help="Polite email for Unpaywall/OpenAlex OA discovery")
    ap.add_argument("--refresh-cache", action="store_true", help="Bypass cached metadata/fulltexts")
    ap.add_argument("--timeout", type=int, default=15, help="Per-request HTTP timeout (seconds)")
    ap.add_argument("--max-lines", type=int, default=140, help="Hard max lines per paper in delta packet")
    ap.add_argument("--max-kb", type=float, default=14.0, help="Hard max KB per paper in delta packet")
    ap.add_argument("--from-cache", action="store_true", help="Skip extract & network fetch; re-slice existing packet_manifest.json")
    args = ap.parse_args()
    if args.refs:
        args.refs = [
            tok
            for r in args.refs
            for tok in re.split(r"[,;\s]+", str(r).strip())
            if tok
        ]

    args.out.mkdir(parents=True, exist_ok=True)
    pin_path = args.out / "paragraph_input.json"
    man_path = args.out / "packet_manifest.json"
    delta_path = args.out / "delta_evidence_packet.txt"

    sync_lines: List[str] = []
    if not args.from_cache:
        if bool(args.docx) == bool(args.text_file):
            print("ERROR: Provide exactly one of --docx or --text-file (or use --from-cache).", file=sys.stderr)
            return 1
        epr_argv = ["extract_paragraph_refs.py", "--out", str(args.out)]
        if args.docx:
            epr_argv.extend(["--docx", str(args.docx)])
        else:
            epr_argv.extend(["--text-file", str(args.text_file)])
            if args.refs_file:
                epr_argv.extend(["--refs-file", str(args.refs_file)])
        if args.para:
            epr_argv.extend(["--para", args.para])
        if args.contains:
            epr_argv.extend(["--contains", args.contains])
        if args.sync_dir:
            epr_argv.extend(["--sync-dir", args.sync_dir])
        if args.incremental:
            epr_argv.append("--incremental")

        rc, e_out, e_err = _run_module_main(EPR.main, epr_argv)
        if rc != 0:
            if e_err:
                print(e_err.strip(), file=sys.stderr)
            return rc
        for ln in e_out.splitlines():
            if ln.startswith("[联动提醒]") or ln.startswith("  改动句数") or ln.startswith("  建议模式"):
                sync_lines.append(ln)

    if not pin_path.exists():
        print(f"ERROR: missing {pin_path}", file=sys.stderr)
        return 1

    pin = json.loads(pin_path.read_text(encoding="utf-8"))
    plain_src = pin.get("plain_text") or pin.get("full_text") or ""
    is_cjk = _is_predominantly_chinese(plain_src)

    eff_queries = args.queries
    used_auto_q = False
    if eff_queries is None:
        auto_q, is_cjk = build_auto_queries(pin)
        eff_queries = args.out / "auto_queries.json"
        eff_queries.write_text(json.dumps(auto_q, ensure_ascii=False, indent=2), encoding="utf-8")
        used_auto_q = True
    elif not eff_queries.exists():
        print(f"ERROR: --queries file not found: {eff_queries}", file=sys.stderr)
        return 1

    if not args.from_cache:
        bep_argv = [
            "build_evidence_packet.py",
            "--input", str(pin_path),
            "--queries", str(eff_queries),
            "--out", str(args.out),
            "--timeout", str(args.timeout),
        ]
        if args.refs:
            bep_argv.extend(["--only", ",".join(str(r) for r in args.refs)])
        if args.zotero_dir:
            bep_argv.extend(["--zotero-dir", str(args.zotero_dir)])
        if args.library_dir:
            bep_argv.extend(["--library-dir", str(args.library_dir)])
        if args.cloud_md_dir:
            bep_argv.extend(["--cloud-md-dir", *(str(p) for p in args.cloud_md_dir)])
        if args.nlm_notebook:
            bep_argv.extend(["--nlm-notebook", args.nlm_notebook])
        if args.nlm_expected_email:
            bep_argv.extend(["--nlm-expected-email", args.nlm_expected_email])
        if args.scansci_cmd:
            bep_argv.extend(["--scansci-cmd", args.scansci_cmd])
        if args.unpaywall_email:
            bep_argv.extend(["--unpaywall-email", args.unpaywall_email])
        if args.refresh_cache:
            bep_argv.append("--refresh-cache")

        rc, b_out, b_err = _run_module_main(BEP.main, bep_argv)
        if rc != 0:
            if b_err:
                print(b_err.strip(), file=sys.stderr)
            return rc

    if not man_path.exists():
        print(f"ERROR: missing {man_path}", file=sys.stderr)
        return 1

    manifest = BDP.load_manifest(man_path)
    eff_md_dir = args.md_dir
    if eff_md_dir is None:
        cand_dirs: List[Path] = []
        if args.library_dir:
            cand_dirs.append(args.library_dir / "md")
        for m in manifest:
            if m.get("library_dir"):
                cand_dirs.append(Path(str(m["library_dir"])) / "md")
                break
        for cd in cand_dirs:
            if cd.is_dir():
                eff_md_dir = cd
                break

    bdp_argv = [
        "build_delta_packet.py",
        "--manifest", str(man_path),
        "--queries", str(eff_queries),
        "--out", str(delta_path),
        "--max-lines", str(args.max_lines),
        "--max-kb", str(args.max_kb),
    ]
    if args.refs:
        bdp_argv.extend(["--refs", *(str(r) for r in args.refs)])
    if eff_md_dir:
        bdp_argv.extend(["--md-dir", str(eff_md_dir)])
    if args.keywords:
        bdp_argv.extend(["--keywords", *args.keywords])

    rc, d_out, d_err = _run_module_main(BDP.main, bdp_argv)
    if rc != 0:
        if d_err:
            print(d_err.strip(), file=sys.stderr)
        return rc

    # Emit compact <=30-line unified status summary
    delta_stats = {ln.split("|")[0].strip().split("=")[-1]: ln for ln in d_out.splitlines() if ln.strip().startswith("ref=")}

    for sl in sync_lines[:3]:
        print(sl)
    mode_tag = "FROM_CACHE" if args.from_cache else "ONE_SHOT_FETCH"
    q_tag = "auto_queries" if used_auto_q else eff_queries.name
    print(f"{mode_tag}_DONE: label={pin.get('label') or pin.get('para_key')} | scope={pin.get('audit_scope', 'full')} | refs={len(manifest)} | queries={q_tag}")
    if is_cjk and used_auto_q:
        print("[CHINESE_PARA_WARN] 段落以中文为主，建议 Hydrogen M 读 paragraph_input.json 写 queries.json 英文同义词后跑 --from-cache 秒切（无需重抓全文）")

    wanted_refs = {str(r) for r in args.refs} if args.refs else None
    shown_items = [m for m in manifest if not wanted_refs or str(m.get("ref")) in wanted_refs]

    zero_hits: List[str] = []
    low_hits: List[str] = []
    abs_only: List[str] = []
    warn_refs: List[str] = []
    for idx, m in enumerate(shown_items):
        r = str(m.get("ref"))
        tier = m.get("source_tier", "-")
        is_abs = "ABSTRACT_ONLY" in tier
        if is_abs:
            abs_only.append(r)
        if m.get("warnings"):
            warn_refs.append(f"[{r}]:{','.join(m['warnings'])}")
        dline = delta_stats.get(r)
        if dline:
            if idx < 16:
                print(dline)
            m_kw = re.search(r"kw_hits=\s*(\d+)", dline)
            if m_kw:
                kw_n = int(m_kw.group(1))
                if kw_n == 0:
                    zero_hits.append(r)
                elif used_auto_q and not is_abs and kw_n <= 2:
                    low_hits.append(r)
            else:
                m_hit = re.search(r"hits=\s*(\d+)", dline)
                if m_hit and int(m_hit.group(1)) == 0 and m.get("hits", 0) == 0:
                    zero_hits.append(r)
        elif idx < 16:
            print(f"  ref={r:<4} | {tier:<26} | lines={m.get('packet_lines',0):>3} | hits={m.get('hits',0):>3}")

    if len(shown_items) > 16:
        print(f"  ... (+{len(shown_items) - 16} more in packet_manifest.json)")
    if abs_only:
        print(f"[ABSTRACT_ONLY_REFS] {','.join(abs_only)} (缺全文，需输出完整题注待补交)")
    if zero_hits:
        print(f"[ZERO_HIT_REFS] {','.join(zero_hits)} (建议补同义词跑 --queries queries.json --from-cache)")
    if low_hits:
        print(f"[LOW_KW_HIT_REFS] {','.join(low_hits)} (auto_queries 仅命中1-2句，建议 Hydrogen M 补同义词/抑制剂/细胞系后跑 --from-cache)")
    if warn_refs:
        print(f"[ANCHOR_WARNINGS] {'; '.join(warn_refs[:4])}")
    print(f"PARAGRAPH_INPUT={pin_path}")
    print(f"MANIFEST={man_path}")
    print(f"DELTA_PACKET={delta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

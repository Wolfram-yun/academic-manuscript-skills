---
name: oa-fulltext-verify
description: >-
  100% legal open-access full-text retrieval and PDF integrity verification toolkit:
  fetches official PubMed/PMC JATS XML full texts via NCBI E-utilities (efetch) with
  Europe PMC REST fallback (generating manifests directly compatible with para-nlm-sync),
  and runs 4-point PDF verification (magic bytes, page count, text extractability,
  AM/Postprint/Preprint version detection, DOI mismatch guard, and SHA-256 deduplication).
  Triggers: "fetch PMC fulltext", "download OA XML", "verify PDFs", "check PDF DOI",
  "oa-fulltext-verify", "获取PMC官方全文", "PDF验真", "核对PDF的DOI".
---

# oa-fulltext-verify — Official PMC Full-Text Retrieval & PDF Integrity Guard

A strictly legal, zero-scraping toolkit for acquiring official open-access full-text XML from PubMed Central (NCBI / Europe PMC) and verifying downloaded PDF files before they enter your citation audit or NotebookLM pipeline.

## Included Scripts

| Script | Purpose | Key Capabilities |
|---|---|---|
| `scripts/fetch_pmc_fulltext.py` | Official PMC JATS XML retriever | Accepts DOIs, DOI lists, JSON manifests, or PMCIDs; resolves PMCIDs via Europe PMC search; fetches official JATS XML via NCBI `efetch` (`db=pmc`) with Europe PMC `fullTextXML` fallback; parses `<front>` metadata only (preventing `<ref-list>` contamination); emits `packet_manifest.json` directly usable by `para-nlm-sync` |
| `scripts/verify_pdfs.py` | 4-point PDF integrity & DOI guard | Verifies `%PDF-` header, `pages > 1`, extractable front-page text (`>= 30` chars, catching challenge/HTML/blank pages), flags non-VOR manuscripts (`AM/Postprint`, `Preprint`, `HAL-Repo`), checks front-two-page DOIs (`--check-doi` / `--expect`), and safely deduplicates identical SHA-256 copies (`--dedupe` / `--dedupe-apply`) |

## Quick Usage

```bash
# 1. Fetch official PMC JATS XML full texts from a DOI list or PMCIDs
python scripts/fetch_pmc_fulltext.py dois.txt -o ./pmc_xml --manifest ./packet_manifest_pmc.json
python scripts/fetch_pmc_fulltext.py PMC11218001 PMC11831474 -o ./pmc_xml

# 2. Audit a folder of downloaded PDFs (integrity + AM/Preprint flagging)
python scripts/verify_pdfs.py ./pdfs --manifest ./pdf_audit.csv

# 3. Verify a single PDF against an expected DOI (returns exit code 1 on mismatch)
python scripts/verify_pdfs.py ./paper.pdf --check-doi 10.1038/s41590-024-00000-0

# 4. Dry-run and remove exact SHA-256 duplicate copies
python scripts/verify_pdfs.py ./pdfs --dedupe
python scripts/verify_pdfs.py ./pdfs --dedupe-apply
```

## Optional Environment Variables

- `NCBI_EMAIL` or `UNPAYWALL_EMAIL`: Contact email sent to NCBI E-utilities / Europe PMC polite pools (can also pass `--email`).
- `HTTPS_PROXY` / `HTTP_PROXY`: Optional proxy (can also pass `--proxy`; falls back to direct connection on proxy failure).

## Compliance Boundaries

- Uses **official public APIs only** (NCBI E-utilities `efetch` and Europe PMC REST).
- Never bypasses paywalls, CAPTCHAs, proof-of-work gates, or institutional access controls; papers without official OA full text are cleanly reported for manual institutional download or author request.

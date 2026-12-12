# Changelog

## v2.0.0 — 2026-12-13

### Added
- **`oa-fulltext-verify` (New Skill)**: Strictly legal open-access full-text and PDF verification toolkit.
  - `fetch_pmc_fulltext.py`: Fetches official PubMed Central JATS XML via NCBI E-utilities (`efetch`, `db=pmc`) with Europe PMC `fullTextXML` fallback; parses `<front>` metadata only to avoid `<ref-list>` contamination; generates `packet_manifest.json` directly compatible with `para-nlm-sync`.
  - `verify_pdfs.py`: 4-point PDF integrity gate (`%PDF-` header, `pages > 1`, front-page text extractability, non-VOR `AM/Postprint`/`Preprint` flagging), `--check-doi` / `--expect` mismatch protection, and SHA-256 exact-duplicate cleanup (`--dedupe` / `--dedupe-apply`).
  - `test_oa_fulltext_verify.py`: Zero-network synthetic unit tests covering JATS `<front>` metadata isolation, PMID-preserving filenames, PDF integrity, DOI conflict detection, and AM flagging.

### Upgraded
- **`para-nlm-sync`**:
  - Added automated bad-text quality gate (`[NLM_TEXT_BLOCKED]` / `[NLM_TEXT_WARN]`) to block scanned empty shells, `U+FFFD` replacement-character storms, and `(cid:N)` font-map corruption from polluting NotebookLM notebooks.
  - Added automatic `[Type: Primary]` vs `[Type: Review]` evidence-class tagging in converted Markdown headers so downstream cross-paper comparisons can isolate primary research.
- **`para-ref-audit`**:
  - Synced latest one-step retrieval & sentence-frequency adaptive slicing (`fetch_audit_packet.py`, `build_delta_packet.py`) and zero-token QA merge gates (`audit_qa_merge.py`).
- **`para-docx-edit` / `para-language-polish`**:
  - Synced latest citation-ledger, non-Desktop backup guard, and attribution-boundary rules.

## v1.0.0 — 2026-12-06

- Initial open-source release with 6 skills (`paper-structure`, `para-ref-audit`, `para-language-polish`, `para-docx-edit`, `para-nlm-sync`, `workflow-architect`).

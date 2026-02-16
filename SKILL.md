---
name: bib-reference-audit
description: Validate and repair BibTeX entries using online metadata from arXiv, DBLP, and Crossref. Use when asked to check references.bib correctness, find wrong citation metadata (title/year/venue/authors), produce discrepancy reports, or patch BibTeX entries while preserving cite keys.
---

# Bib Reference Audit

Audit BibTeX with the bundled script and then patch only entries that are confirmed incorrect.

## Workflow

1. Run the audit script.
2. Review `CHECK` and `ERROR` results.
3. Confirm each flagged entry against authoritative source:
   - arXiv entries: `https://arxiv.org/bibtex/<id>`
   - CS venues: DBLP record/BibTeX
   - DOI-backed papers: Crossref
4. Patch the `.bib` file while preserving existing cite keys unless explicitly asked to rename.
5. Re-run the audit to confirm fixes.
6. If this `.bib` is used by LaTeX, compile once to ensure citations still resolve.

## Commands

Run standard audit:

```bash
python3 scripts/check_bib.py /path/to/references.bib
```

Run detailed audit and save machine-readable report:

```bash
python3 scripts/check_bib.py /path/to/references.bib --verbose --json-out /tmp/bib_audit_report.json
```

Fail CI/automation when mismatches exist:

```bash
python3 scripts/check_bib.py /path/to/references.bib --fail-on-check
```

Reduce API throttling risk:

```bash
python3 scripts/check_bib.py /path/to/references.bib --sleep 0.5
```

## Operating Rules

- Preserve cite keys by default.
- Prefer minimal edits to incorrect fields only.
- Treat arXiv BibTeX as source of truth for arXiv preprints.
- Treat DBLP as primary source for CS venue metadata when available.
- Use Crossref as fallback when DBLP does not provide a reliable match.
- Report unresolved items explicitly when APIs rate-limit or return ambiguous results.

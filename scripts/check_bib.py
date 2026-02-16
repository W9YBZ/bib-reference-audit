#!/usr/bin/env python3
from __future__ import annotations

import argparse
import difflib
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple


USER_AGENT = "bib-audit/1.0 (+local script)"


@dataclass
class BibEntry:
    entry_type: str
    key: str
    fields: Dict[str, str]


@dataclass
class CheckResult:
    key: str
    status: str
    source: str
    issues: List[str]
    details: Dict[str, str]


def normalize_text(text: str) -> str:
    t = html.unescape(text or "").lower()
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, normalize_text(a), normalize_text(b)).ratio()


def fetch_text(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def fetch_json(url: str, timeout: int = 20) -> dict:
    return json.loads(fetch_text(url, timeout=timeout))


def parse_bibtex(content: str) -> List[BibEntry]:
    entries: List[BibEntry] = []
    for match in re.finditer(r"@([A-Za-z]+)\s*\{\s*([^,]+),", content):
        start = match.start()
        entry_type = match.group(1).strip().lower()
        key = match.group(2).strip()
        open_brace = content.find("{", start)
        depth = 0
        end = None
        for idx in range(open_brace, len(content)):
            ch = content[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = idx
                    break
        if end is None:
            continue
        body = content[content.find(",", open_brace) + 1 : end]
        fields = parse_fields(body)
        entries.append(BibEntry(entry_type=entry_type, key=key, fields=fields))

    dedup: List[BibEntry] = []
    seen = set()
    for e in entries:
        if e.key not in seen:
            seen.add(e.key)
            dedup.append(e)
    return dedup


def parse_fields(body: str) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    i = 0
    while i < len(body):
        fm = re.search(r"([A-Za-z][A-Za-z0-9_]*)\s*=\s*", body[i:])
        if not fm:
            break
        field_name = fm.group(1).lower()
        p = i + fm.end()
        while p < len(body) and body[p].isspace():
            p += 1
        if p >= len(body):
            break

        if body[p] == "{":
            p += 1
            depth = 1
            q = p
            while q < len(body):
                if body[q] == "{":
                    depth += 1
                elif body[q] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                q += 1
            val = body[p:q]
            i = q + 1
        elif body[p] == '"':
            p += 1
            q = body.find('"', p)
            if q == -1:
                q = len(body)
            val = body[p:q]
            i = q + 1
        else:
            q = p
            while q < len(body) and body[q] not in ",\n":
                q += 1
            val = body[p:q]
            i = q

        comma = body.find(",", i)
        i = len(body) if comma == -1 else comma + 1
        fields[field_name] = re.sub(r"\s+", " ", val.strip())
    return fields


def extract_arxiv_id(entry: BibEntry) -> Optional[str]:
    eprint = entry.fields.get("eprint", "").strip()
    if eprint:
        m = re.search(r"(\d{4}\.\d{4,5})(v\d+)?", eprint)
        if m:
            return m.group(1)

    for field in ("journal", "url"):
        val = entry.fields.get(field, "")
        m = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})(v\d+)?", val)
        if m:
            return m.group(1)
        m2 = re.search(r"arXiv:(\d{4}\.\d{4,5})", val, flags=re.IGNORECASE)
        if m2:
            return m2.group(1)

    return None


def canonical_venue_name(venue: str) -> str:
    v = normalize_text(venue)
    if not v:
        return ""
    table = [
        ("neurips", ["advances in neural information processing systems", "neurips", "nips"]),
        ("iclr", ["international conference on learning representations", "iclr"]),
        ("icml", ["international conference on machine learning", "icml"]),
        ("miccai", ["medical image computing and computer assisted intervention", "miccai"]),
        ("arxiv", ["corr", "arxiv preprint", "arxiv"]),
        (
            "ieee_tbme",
            [
                "ieee transactions on biomedical engineering",
                "ieee trans biomed eng",
            ],
        ),
        (
            "ieee_tmi",
            [
                "ieee transactions on medical imaging",
                "ieee trans medical imaging",
            ],
        ),
        ("med_image_anal", ["medical image analysis", "medical image anal"]),
        ("science_robotics", ["science robotics", "sci robotics"]),
    ]
    for canon, variants in table:
        for item in variants:
            if item in v:
                return canon
    return v


def venues_compatible(a: str, b: str) -> bool:
    if not a or not b:
        return True
    ca = canonical_venue_name(a)
    cb = canonical_venue_name(b)
    if ca == cb:
        return True
    na = normalize_text(a)
    nb = normalize_text(b)
    if na and nb and (na in nb or nb in na):
        return True
    return similarity(a, b) >= 0.65


def first_author_last_name(author_field: str) -> str:
    if not author_field:
        return ""
    first = author_field.split(" and ")[0].strip()
    if "," in first:
        return normalize_text(first.split(",")[0]).strip()
    parts = first.split()
    return normalize_text(parts[-1] if parts else "")


def parse_arxiv_bibtex(arxiv_id: str) -> Dict[str, str]:
    bib_text = fetch_text(f"https://arxiv.org/bibtex/{arxiv_id}")
    parsed = parse_bibtex(bib_text)
    if not parsed:
        return {}
    p = parsed[0]
    out = dict(p.fields)
    out["entry_type"] = p.entry_type
    return out


def best_dblp_hit(title: str) -> Tuple[Optional[dict], float, str]:
    query_url = (
        "https://dblp.org/search/publ/api?q="
        + urllib.parse.quote(title)
        + "&h=10&format=json"
    )
    data = fetch_json(query_url)
    hits = data.get("result", {}).get("hits", {}).get("hit", [])
    if isinstance(hits, dict):
        hits = [hits]
    best = None
    best_score = -1.0
    for h in hits:
        info = h.get("info", {})
        st = similarity(title, info.get("title", ""))
        if st > best_score:
            best_score = st
            best = info
    return best, max(best_score, 0.0), query_url


def best_crossref_hit(title: str) -> Tuple[Optional[dict], float, str]:
    query_url = (
        "https://api.crossref.org/works?query.title="
        + urllib.parse.quote(title)
        + "&rows=5"
    )
    data = fetch_json(query_url)
    items = data.get("message", {}).get("items", [])
    best = None
    best_score = -1.0
    for item in items:
        t = (item.get("title") or [""])[0]
        st = similarity(title, t)
        if st > best_score:
            best_score = st
            best = item
    return best, max(best_score, 0.0), query_url


def check_with_arxiv(entry: BibEntry, title_threshold: float) -> CheckResult:
    arxiv_id = extract_arxiv_id(entry)
    issues: List[str] = []
    details: Dict[str, str] = {}
    if not arxiv_id:
        return CheckResult(
            key=entry.key,
            status="ERROR",
            source="arXiv",
            issues=["Could not extract arXiv ID from entry fields."],
            details=details,
        )

    details["arxiv_id"] = arxiv_id
    try:
        remote = parse_arxiv_bibtex(arxiv_id)
    except urllib.error.HTTPError as ex:
        return CheckResult(
            key=entry.key,
            status="ERROR",
            source="arXiv",
            issues=[f"arXiv request failed: HTTP {ex.code}"],
            details=details,
        )
    except Exception as ex:  # noqa: BLE001
        return CheckResult(
            key=entry.key,
            status="ERROR",
            source="arXiv",
            issues=[f"arXiv request failed: {ex}"],
            details=details,
        )

    local_title = entry.fields.get("title", "")
    remote_title = remote.get("title", "")
    score = similarity(local_title, remote_title)
    details["title_similarity"] = f"{score:.3f}"
    details["remote_title"] = remote_title

    if score < title_threshold:
        issues.append(
            f"Title mismatch (similarity {score:.3f}): "
            f"local='{local_title}' vs arXiv='{remote_title}'"
        )

    local_year = entry.fields.get("year", "")
    remote_year = remote.get("year", "")
    if local_year and remote_year and local_year != remote_year:
        issues.append(f"Year mismatch: local={local_year}, arXiv={remote_year}")

    local_author = first_author_last_name(entry.fields.get("author", ""))
    remote_author = first_author_last_name(remote.get("author", ""))
    if local_author and remote_author and local_author != remote_author:
        issues.append(
            f"First-author mismatch: local='{local_author}', arXiv='{remote_author}'"
        )

    status = "OK" if not issues else "CHECK"
    return CheckResult(
        key=entry.key,
        status=status,
        source="arXiv",
        issues=issues,
        details=details,
    )


def check_with_dblp_or_crossref(entry: BibEntry, title_threshold: float) -> CheckResult:
    local_title = entry.fields.get("title", "")
    local_year = entry.fields.get("year", "")
    local_venue = entry.fields.get("journal", "") or entry.fields.get("booktitle", "")

    issues: List[str] = []
    details: Dict[str, str] = {}

    try:
        best, score, query_url = best_dblp_hit(local_title)
        details["query_url"] = query_url
    except Exception as ex:  # noqa: BLE001
        best = None
        score = 0.0
        details["dblp_error"] = str(ex)

    source = "DBLP"
    if best and score >= 0.80:
        remote_title = best.get("title", "")
        remote_year = str(best.get("year", "") or "")
        remote_venue = best.get("venue", "")
        details["remote_title"] = remote_title
        details["title_similarity"] = f"{score:.3f}"
        details["remote_url"] = best.get("url", "")
    else:
        source = "Crossref"
        try:
            cref, cscore, curl = best_crossref_hit(local_title)
            details["query_url"] = curl
        except Exception as ex:  # noqa: BLE001
            return CheckResult(
                key=entry.key,
                status="ERROR",
                source="DBLP/Crossref",
                issues=[f"Both DBLP and Crossref lookups failed: {ex}"],
                details=details,
            )
        if not cref:
            return CheckResult(
                key=entry.key,
                status="ERROR",
                source="DBLP/Crossref",
                issues=["No match found in DBLP or Crossref."],
                details=details,
            )
        remote_title = (cref.get("title") or [""])[0]
        remote_year = str(
            (cref.get("issued", {}).get("date-parts", [[None]])[0][0] or "")
        )
        remote_venue = (
            (cref.get("container-title") or [""])[0] if cref.get("container-title") else ""
        )
        score = cscore
        details["remote_title"] = remote_title
        details["title_similarity"] = f"{score:.3f}"
        details["remote_doi"] = cref.get("DOI", "")

    if score < title_threshold:
        issues.append(
            f"Title mismatch (similarity {score:.3f}): "
            f"local='{local_title}' vs source='{remote_title}'"
        )
    if local_year and remote_year and local_year != remote_year:
        issues.append(f"Year mismatch: local={local_year}, source={remote_year}")
    if local_venue and remote_venue and not venues_compatible(local_venue, remote_venue):
        issues.append(
            f"Venue mismatch: local='{local_venue}' vs source='{remote_venue}'"
        )

    status = "OK" if not issues else "CHECK"
    return CheckResult(
        key=entry.key,
        status=status,
        source=source,
        issues=issues,
        details=details,
    )


def should_use_arxiv(entry: BibEntry) -> bool:
    if extract_arxiv_id(entry):
        return True
    archive_prefix = entry.fields.get("archiveprefix", "").lower()
    return archive_prefix == "arxiv"


def audit_bib(
    bib_path: Path,
    title_threshold: float,
    sleep_sec: float,
) -> Tuple[List[CheckResult], int]:
    entries = parse_bibtex(bib_path.read_text(encoding="utf-8"))
    results: List[CheckResult] = []
    for idx, entry in enumerate(entries, start=1):
        if should_use_arxiv(entry):
            result = check_with_arxiv(entry, title_threshold=title_threshold)
        else:
            result = check_with_dblp_or_crossref(entry, title_threshold=title_threshold)
        results.append(result)
        if idx < len(entries):
            time.sleep(max(0.0, sleep_sec))
    return results, len(entries)


def print_report(results: List[CheckResult], total: int, verbose: bool) -> None:
    ok = sum(1 for r in results if r.status == "OK")
    check = sum(1 for r in results if r.status == "CHECK")
    err = sum(1 for r in results if r.status == "ERROR")

    print(f"Total entries: {total}")
    print(f"OK: {ok} | CHECK: {check} | ERROR: {err}")

    show = results if verbose else [r for r in results if r.status != "OK"]
    if not show:
        print("All entries look consistent with online sources.")
        return

    print("")
    for r in show:
        print(f"[{r.status}] {r.key} ({r.source})")
        if r.issues:
            for issue in r.issues:
                print(f"  - {issue}")
        if verbose and r.details:
            for k, v in r.details.items():
                if v:
                    print(f"    {k}: {v}")
        print("")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Audit BibTeX entries against DBLP/arXiv/Crossref."
    )
    parser.add_argument("bib_path", type=Path, help="Path to .bib file.")
    parser.add_argument(
        "--title-threshold",
        type=float,
        default=0.92,
        help="Minimum title similarity threshold (default: 0.92).",
    )
    parser.add_argument(
        "--sleep",
        type=float,
        default=0.2,
        help="Delay between entry checks to reduce API throttling (default: 0.2s).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print all entries (including OK) and extra details.",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to save full JSON report.",
    )
    parser.add_argument(
        "--fail-on-check",
        action="store_true",
        help="Return non-zero exit code if CHECK/ERROR exists.",
    )
    args = parser.parse_args()

    if not args.bib_path.exists():
        print(f"Bib file not found: {args.bib_path}", file=sys.stderr)
        return 1

    results, total = audit_bib(
        bib_path=args.bib_path,
        title_threshold=args.title_threshold,
        sleep_sec=args.sleep,
    )
    print_report(results, total, verbose=args.verbose)

    if args.json_out:
        payload = [
            {
                "key": r.key,
                "status": r.status,
                "source": r.source,
                "issues": r.issues,
                "details": r.details,
            }
            for r in results
        ]
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"JSON report written to: {args.json_out}")

    if args.fail_on_check and any(r.status != "OK" for r in results):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

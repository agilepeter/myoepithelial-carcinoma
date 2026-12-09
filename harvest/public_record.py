"""What the public record must not hold in its catalog, and how a copy of it keeps that true.

The catalog files carry text that belongs to others: the abstracts of papers and of grants, and email
addresses that the sources print inside authors' affiliations and in trial and dataset descriptions.
The private repository keeps them, because its reading passes and its rules read them. The public record
holds none of them. This file is the one definition of what is taken out: tools/export_public.py applies
it when it writes the public record, and harvest/refresh.py applies it at the end of a refresh in a copy
of the public record, so a copy never commits what the export left out.

A copy still needs the abstracts for its own next steps (the reading pass, the case registry), so the
text taken out of papers.jsonl is kept beside the catalog in data/catalog_text/, which the copy's
.gitignore keeps out of git, and read_papers() puts it back for the scripts that read it.

Standard library only.
"""

import json
import re
from pathlib import Path

# Fields removed whole: text that belongs to its authors and publishers.
DROP_FIELDS = {"papers.jsonl": ["abstract"], "grants.jsonl": ["abstract"]}
# Fields where the sources print someone's email address. Named field by field, so an identifier or a DOI
# can never be altered by the pattern.
SCRUB_EMAIL_FIELDS = {"papers.jsonl": ["affiliation"], "trials.jsonl": ["summary"], "datasets.jsonl": ["summary"]}
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
REMOVED = "[address removed]"
# The text taken out of papers.jsonl in a copy, beside the catalog folder. Never in the public record.
TEXT_FOLDER = "catalog_text"
# The private repository's own publishing script. The export never copies it (it is one of its forbidden
# names), so a folder without it is a copy of the public record.
PRIVATE_ONLY = Path("site") / "publish.py"


def is_public_copy(root: Path) -> bool:
    """True for a copy of the public record: the folder lacks the private repository's site/publish.py."""
    return not (Path(root) / PRIVATE_ONLY).is_file()


def scrub_emails(value):
    """Replace email addresses in a string, or in each string of a list. Returns (value, how many)."""
    if isinstance(value, str):
        return EMAIL.subn(REMOVED, value)
    if isinstance(value, list):
        pairs = [scrub_emails(v) for v in value]
        return [v for v, _ in pairs], sum(n for _, n in pairs)
    return value, 0


def strip_rows(name: str, rows: list[dict]) -> tuple[list[dict], int, int]:
    """rows of the catalog file name with its fields dropped and its addresses scrubbed. Returns the new rows,
    how many rows had a dropped field with a value, and how many addresses were replaced."""
    drop = DROP_FIELDS.get(name, [])
    dropped = sum(1 for r in rows if any(r.get(k) for k in drop))
    out, emails = [], 0
    for row in rows:
        row = {k: v for k, v in row.items() if k not in drop}
        for field in SCRUB_EMAIL_FIELDS.get(name, []):
            row[field], n = scrub_emails(row.get(field))
            emails += n
        out.append(row)
    return out, dropped, emails


def _read(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    with open(partial, "w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    partial.replace(path)


def _held_text(catalog: Path, rows: list[dict]) -> list[dict]:
    """The text of papers.jsonl to keep beside the catalog: for each work, its abstract and affiliation as they
    were before the strip. Text kept earlier stays for a work whose row no longer has it (a strip run twice),
    and a work no longer in the catalog is dropped."""
    fields = DROP_FIELDS["papers.jsonl"] + SCRUB_EMAIL_FIELDS["papers.jsonl"]
    path = catalog.parent / TEXT_FOLDER / "papers.jsonl"
    held = {h["id"]: h for h in _read(path)} if path.exists() else {}
    out = []
    for row in rows:
        kept = dict(held.get(row["id"]) or {"id": row["id"]})
        for field in fields:
            value = row.get(field)
            if value and REMOVED not in json.dumps(value):
                kept[field] = value
        if len(kept) > 1:
            out.append(kept)
    return out


def strip_catalog(catalog: Path) -> dict:
    """Take out of the catalog folder what the public record must not hold. The text of papers.jsonl is kept
    first in catalog/../catalog_text/papers.jsonl, so read_papers() can give it back. Returns the counts."""
    catalog = Path(catalog)
    counts = {"dropped": 0, "emails": 0}
    for name in sorted(set(DROP_FIELDS) | set(SCRUB_EMAIL_FIELDS)):
        path = catalog / name
        if not path.exists():
            continue
        rows = _read(path)
        if name == "papers.jsonl":
            _write(catalog.parent / TEXT_FOLDER / name, _held_text(catalog, rows))
        rows, dropped, emails = strip_rows(name, rows)
        counts["dropped"] += dropped
        counts["emails"] += emails
        _write(path, rows)
    return counts


def check_catalog(catalog: Path) -> list[str]:
    """What the public record must not hold that is still in the catalog folder, whatever field it is in: a
    row of a .jsonl file with an abstract, or an email address in any file. The strip removes only the fields
    named above; this finds what a source starts to print elsewhere. Empty when the folder is clean. Stricter than
    the export, which lets the site's contact address through: no source prints that address, so in the catalog
    any address at all is one a source brought back, and stopping on it is the safe side."""
    problems = []
    for path in sorted(Path(catalog).rglob("*")):
        if not path.is_file() or path.suffix not in (".jsonl", ".json"):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if EMAIL.search(text):
            problems.append("an email address in %s" % path.name)
        if path.suffix == ".jsonl":
            for n, line in enumerate(text.splitlines(), 1):
                if line.strip() and "abstract" in json.loads(line):
                    problems.append("an abstract in %s line %d" % (path.name, n))
                    break
    return problems


def read_papers(catalog: Path) -> list[dict]:
    """The rows of catalog/papers.jsonl, with the text a copy keeps out of git put back where it was taken
    out: a field that is missing or empty, or whose addresses were replaced. In the private repository there
    is no such text, and the rows are returned as they are."""
    catalog = Path(catalog)
    rows = _read(catalog / "papers.jsonl")
    path = catalog.parent / TEXT_FOLDER / "papers.jsonl"
    if not path.exists():
        return rows
    held = {h["id"]: h for h in _read(path)}
    for row in rows:
        for field, value in (held.get(row["id"]) or {}).items():
            if field != "id" and (not row.get(field) or REMOVED in json.dumps(row[field])):
                row[field] = value
    return rows

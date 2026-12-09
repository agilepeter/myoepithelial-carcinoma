"""Prepare the batches that a model reads and extracts from.

    python harvest/prep_reading.py <output folder>          every batch below, for a full reading
    python harvest/prep_reading.py --new <output folder>    only what no reader has been given yet

With --new the folder gets the case reports, open trials, drug records and skin full texts that
reading.backlog() names, and nothing at all is written when there is none. Either way the folder gets
manifest.json, the ids handed out by kind, which merge_reading.py checks the readings against.

The rule-based passes in derive.py only match words. These batches are for a
careful reader (a model, checked by a person) to extract what the texts say:

    cases_batch_N.jsonl     single-patient case reports, title and abstract
    skin_fulltext/          full text of skin case reports held on disk
    drugs_input.jsonl       papers and trials that mention drug treatment
    trials_input.jsonl      open trials, with eligibility text
    stains_input.jsonl      series that report immunostain rates
    lookalikes_input.jsonl  papers on differential diagnosis
    verify_input.json       each cited source with the sentences that cite it
    essentials_en.json      the core patient text, for translation
    manifest.json           the ids in the batches, by kind of reading
"""

import argparse
import gzip
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "site"))

import identity  # noqa: E402
import public_record  # noqa: E402
import reading  # noqa: E402
from common import CATALOG, DATA, FULLTEXT, ROOT, read_jsonl, write_json, write_jsonl  # noqa: E402

# Who is given the cases, the skin full texts, the drug records and the open trials is decided in
# reading.py, which the refresh also uses to say what is waiting to be read.
STAIN = re.compile(r"S-?100|calponin|\bp63\b|SOX-?10|cytokeratin|keratin|\bEMA\b|GFAP|smooth muscle actin|\bSMA\b|INI1|SMARCB1|vimentin", re.I)
RATE = re.compile(r"\d+\s*%|\d+\s+of\s+\d+|\d+/\d+")
MIMIC = re.compile(r"differential diagnos|mimic|pitfall|misdiagnos|distinguish|masquerad|confused with|resembl", re.I)
READ = DATA / "read"
# A full reading splits the case reports into four batches, as the first reading did; a quarterly one
# gives each reader at most this many.
CASES_PER_BATCH = 100


def plain_text(pmcid, limit=45000):
    raw = gzip.open(FULLTEXT / ("%s.xml.gz" % pmcid), "rb").read().decode("utf-8", "replace")
    body = raw[raw.find("<body"):raw.find("</body>")] if "<body" in raw else raw
    body = re.sub(r"<(xref|sup)[^>]*>.*?</\1>", "", body, flags=re.S)
    body = re.sub(r"</(p|title|sec|td|tr|li)>", "\n", body)
    text = html.unescape(re.sub(r"<[^>]+>", " ", body))
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()[:limit]


def unverifiable(by_id: dict[str, dict], have: set[str]) -> list[dict]:
    """The cited works with no text here (reading.no_text), each once. They are left out of the verification
    batch: given there with an empty abstract, a work would read as a paper that has none, and its claims could
    be recorded as unverifiable, which is false."""
    import content as C
    works = [by_id.get(ref) for ref in C.REFS.values() if not isinstance(ref, dict)]
    return list({p["id"]: p for p in works if reading.no_text(p, have)}.values())


def say_not_handed(missing: list[dict], unchecked: list[dict]) -> None:
    """One line on what is not handed out: the core works reading.unreadable names, which none of the readers whose
    backlog is counted can be given (a cited one among them may still go to the checker, in full text), and the
    cited works left out of the verification batch (reading.no_text). Each part says what it counts."""
    parts = []
    if missing:
        parts.append("%d core %s (naming the disease, on human patients) whose abstract is on record but not held "
                     "here, and that the skin reader does not take in full text (%d of them case reports): the case, drug, "
                     "stain and look-alike readers read the abstract, so none of them can be given these" % (len(missing), "work" if len(missing) == 1 else "works",
                                            sum(p["is_case_report"] for p in missing)))
    if unchecked:
        parts.append("%d cited %s with neither its abstract nor its full text here, left out of the verification "
                     "batch" % (len(unchecked), "source" if len(unchecked) == 1 else "sources"))
    if parts:
        print("not handed to a reader: %s; they do not wait to be read" % "; ".join(parts))


def main(out: Path, new_only: bool = False) -> dict[str, list[str]]:
    """Write the batches into out, and out/manifest.json, the ids handed out by kind; return the manifest.
    With new_only, only what reading.backlog() names, and nothing at all when it names nothing."""
    papers = public_record.read_papers(CATALOG)
    if not any(p.get("abstract") for p in papers):
        sys.exit("prep_reading.py stopped: no work in the catalog has an abstract, and the readers read abstracts. "
                 "A copy of the public record gets them with its first refresh (python harvest/refresh.py), which "
                 "keeps them in data/%s/. Run the refresh first. Nothing was written." % public_record.TEXT_FOLDER)
    # A source in REFS may name a work by an id it had before a later harvest gave it a new one.
    by_id = identity.lookup(papers)
    have = reading.held(FULLTEXT)
    unchecked = [] if new_only else unverifiable(by_id, have)
    say_not_handed(reading.unreadable(papers, have), unchecked)
    wanted = None
    if new_only:
        wanted = reading.backlog(CATALOG, READ, FULLTEXT)
        if not any(wanted.values()):
            print("Nothing new to read: every case report, open trial, drug record and skin full text the rules "
                  "pick has been given to a reader. Nothing was written.")
            return wanted

    def keep(kind, ident):
        return wanted is None or ident in wanted[kind]

    out.mkdir(parents=True, exist_ok=True)
    core = reading.core_works(papers)

    cases = [c for c in reading.case_reports(read_jsonl(CATALOG / "cases.jsonl"), by_id) if keep("cases", c["id"])]
    rows = [{"id": c["id"], "year": c["year"], "title": c["title"], "abstract": by_id[c["id"]]["abstract"]} for c in cases]
    batches = 4 if wanted is None else -(-len(rows) // CASES_PER_BATCH)
    size = -(-len(rows) // batches) if batches else 0
    for n in range(batches):
        write_jsonl(out / ("cases_batch_%d.jsonl" % (n + 1)), rows[n * size:(n + 1) * size])

    skin = []
    if wanted is None or wanted["skin_fulltext"]:
        (out / "skin_fulltext").mkdir(exist_ok=True)
    for p in reading.skin_fulltext(core, have):
        if not keep("skin_fulltext", p["id"]):
            continue
        (out / "skin_fulltext" / ("%s.txt" % p["pmcid"])).write_text(plain_text(p["pmcid"]), encoding="utf-8")
        skin.append({"id": p["id"], "pmcid": p["pmcid"], "year": p["year"], "title": p["title"],
                     "file": "skin_fulltext/%s.txt" % p["pmcid"]})
    if wanted is None or skin:
        write_jsonl(out / "skin_input.jsonl", skin)

    drugs = [{"id": p["id"], "year": p["year"], "kind": "case report" if p["is_case_report"] else "study",
              "title": p["title"], "abstract": p["abstract"]}
             for p in reading.drug_works(core) if keep("drugs", p["id"])]
    trials = read_jsonl(CATALOG / "trials.jsonl")
    for t in reading.drug_trials(trials):
        if keep("drugs", t["nct_id"]):
            drugs.append({"id": t["nct_id"], "year": (t["start"] or "")[:4], "kind": "trial", "title": t["title"],
                          "abstract": "Status: %s. Interventions: %s. %s" % (t["status"], "; ".join(t["interventions"]), t["summary"][:900])})
    if wanted is None or drugs:
        write_jsonl(out / "drugs_input.jsonl", drugs)

    live = [t for t in reading.open_trials(trials) if keep("trials", t["nct_id"])]
    if wanted is None or live:
        write_jsonl(out / "trials_input.jsonl", [
            {"nct_id": t["nct_id"], "title": t["title"], "status": t["status"], "phases": t["phases"], "conditions": t["conditions"][:12],
             "interventions": t["interventions"][:8], "countries": t["countries"][:12], "names_myoepithelial": t["names_myoepithelial"],
             "eligibility": t["eligibility"][:2600]} for t in live])
    manifest = {"cases": [r["id"] for r in rows], "trials": [t["nct_id"] for t in live],
                "drugs": [d["id"] for d in drugs], "skin_fulltext": [s["id"] for s in skin]}

    if wanted is not None:
        write_json(out / "manifest.json", manifest)
        print("new to read: cases with abstract: %d in %d batches | skin full texts: %d | drug records: %d | open trials: %d"
              % (len(rows), batches, len(skin), len(drugs), len(live)))
        return manifest

    series = [p for p in core if reading.readable(p) and not p["is_case_report"]]
    stains = [p for p in series if len(STAIN.findall(p["abstract"])) >= 2 and RATE.search(p["abstract"])]
    stains = sorted(stains, key=lambda p: -(p["cited_by"] or 0))[:90]
    write_jsonl(out / "stains_input.jsonl", [{"id": p["id"], "year": p["year"], "title": p["title"], "abstract": p["abstract"]}
                                             for p in stains])
    mimics = [p for p in core if reading.readable(p) and MIMIC.search(p["abstract"])]
    mimics = sorted(mimics, key=lambda p: -(p["cited_by"] or 0))[:110]
    write_jsonl(out / "lookalikes_input.jsonl", [{"id": p["id"], "year": p["year"], "title": p["title"], "abstract": p["abstract"]}
                                                 for p in mimics])

    import content as C
    import content_pages as P
    source = (ROOT / "site" / "content.py").read_text(encoding="utf-8") + (ROOT / "site" / "content_pages.py").read_text(encoding="utf-8")
    source = re.sub(r"\s*\n\s*", " ", source)
    (out / "verify_fulltext").mkdir(exist_ok=True)
    checks = []
    for key, ref in C.REFS.items():
        if isinstance(ref, dict):
            continue
        p = by_id.get(ref)
        if reading.no_text(p, have):
            continue
        claims = sorted({re.sub(r"<[^>]+>", "", s).strip(" \"',()") for s in
                         re.findall(r"[^.>\"]*?[^.>\"]{12,}?\[\[%s\]\][^.<\"]{0,80}" % re.escape(key), source)})
        full = ""
        if p["pmcid"] in have:
            full = "verify_fulltext/%s.txt" % p["pmcid"]
            (out / full).write_text(plain_text(p["pmcid"], 60000), encoding="utf-8")
        check = {"key": key, "id": p["id"], "title": p["title"], "year": p["year"], "doi": p["doi"], "pmcid": p["pmcid"],
                 "is_oa": p["is_oa"], "oa_url": p["oa_url"], "full_text_file": full, "abstract": p.get("abstract"), "claims": claims}
        if p["has_abstract"] and not reading.readable(p):
            # The paper has an abstract that this copy does not hold; its checker reads the full text instead.
            check["abstract_not_held"] = True
        checks.append(check)
    write_json(out / "verify_input.json", checks)

    def strip(text):
        return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"\[\[\w+\]\]", "", text))).strip()
    essentials = {"title": "Myoepithelial carcinoma: the essentials",
                  "intro": "A short version of the main reference, for patients and families. The full reference, with its "
                           "sources, is in English.",
                  "not_advice": "This is a summary of published research, compiled by a patient. It is not medical advice.",
                  "h_facts": "Key facts", "h_first": "If you were just diagnosed", "h_plan": "A plan for the first 30 days",
                  "h_questions": "Questions to take to your next appointment", "h_numbers": "Survival figures",
                  "numbers": "In the U.S. National Cancer Database (336 patients, all body sites), 79.4% were alive at 2 years, "
                             "66.5% at 5 years and 52.0% at 10 years. In 691 patients pooled from the published literature, median "
                             "overall survival was 167 months, about 14 years. These are group figures and do not predict one "
                             "person's course.",
                  "own": "Your doctors treat the disease, but you have to run the project. With a disease this rare, many of the "
                         "people treating you may be seeing it for the first time. Arrive prepared, ask until you understand, and "
                         "keep your own records.",
                  "full_link": "Read the full reference in English"}
    for n, (label, text) in enumerate(C.QUICK, 1):
        essentials["fact_%d_label" % n] = label
        essentials["fact_%d" % n] = strip(text)
    for n, (label, text) in enumerate(C.FIRST_THREE, 1):
        essentials["first_%d_title" % n] = label
        essentials["first_%d" % n] = strip(text)
    for n, (label, text) in enumerate(C.PLAN, 1):
        essentials["plan_%d_title" % n] = label
        essentials["plan_%d" % n] = strip(text)
    for n, text in enumerate(C.QUESTIONS, 1):
        essentials["question_%d" % n] = text
    write_json(out / "essentials_en.json", essentials)
    manifest.update({"stains": [p["id"] for p in stains], "lookalikes": [p["id"] for p in mimics],
                     "verification": [c["key"] for c in checks]})
    write_json(out / "manifest.json", manifest)

    print("cases with abstract: %d in 4 batches of %d | skin full texts: %d | drug records: %d | open trials: %d"
          % (len(rows), size, len(skin), len(drugs), len(live)))
    print("stain series: %d | look-alike papers: %d | sources to verify: %d (%d with full text on disk) | essentials strings: %d"
          % (len(stains), len(mimics), len(checks), sum(bool(c["full_text_file"]) for c in checks), len(essentials)))
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Write the batches a model reads, and their manifest.")
    parser.add_argument("--new", action="store_true", help="only what no reader has been given yet")
    parser.add_argument("out", type=Path, help="a folder outside the repository")
    args = parser.parse_args()
    main(args.out, new_only=args.new)

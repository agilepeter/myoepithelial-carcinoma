# Myoepithelial carcinoma: a reference to the published research

This is the public record of the reference at
<https://staas.fund/myoepithelial-carcinoma/>: the scripts that gather the
literature on a rare cancer, the catalog they produce, and the generator that
builds the site from it.

> **This is a scrubbed copy.** It is not the repository the work is done in.
> It is a copy made for the public record, with sensitive and restricted
> material taken out: the compiler's private notes and correspondence, his
> medical records, the abstracts and full text of other people's papers, and
> the raw downloads that contain them. What was left out, and why, is listed
> below. A script builds this copy from a list of files that are allowed in.
> Nothing else is copied. Each update replaces the copy as a whole, so the
> history here shows published versions and not the day-to-day work.

It is kept by Peter Saddington, who was diagnosed with myoepithelial carcinoma
in 2021. Why he built it is told at the end of the site's main page. Nothing
here is medical advice.

## What is here

| Path | What it holds |
| --- | --- |
| `data/catalog/papers.jsonl` | 11,066 works, one per line: identifiers, title, authors, journal, year, language, open-access status, and this project's tags. 1,389 of them name the disease in their title or abstract. |
| `data/catalog/trials.jsonl` | 531 registered trials from ClinicalTrials.gov. |
| `data/catalog/cases.jsonl` | 482 published single-patient reports, with age, sex, site, treatment and follow-up as far as each abstract states them. |
| `data/catalog/treatments.jsonl` | 209 reports of a drug treatment being given, and what was reported to happen. |
| `data/catalog/verification.jsonl` | 141 cited claims, each checked against its source, with the verdict. |
| `data/catalog/fulltext_held.jsonl` | The 2,945 papers held in full text, by PMC ID, with the license each one carries. The papers themselves are not here. |
| `data/catalog/` (the rest) | Centers, stains, look-alike tumors, trial eligibility, cell lines, grants, datasets, standard codes and organizations. |
| `data/read/` | What the model readers extracted, as they wrote it. |
| `harvest/` | The scripts that download from the public databases and build the catalog. `harvest/refresh.py` runs all of them as one command. |
| `site/` | The site generator and the text of the site. |
| `tests/` | The tests. Standard library, no network. |
| `notes/` | The collection plan, the instructions given to the model readers, the source check, the first findings, and the reading list for the skin form. `notes/README.md` lists them. |
| `AGENTS.md` | The manual: the rules, the layout, every command and every check, for a person or an AI agent. Its last section is for whoever carries the work on. |
| `docs/quarterly-update.md` | The runbook for bringing the records up to date. |
| `STATUS.md` | The counts and dates of the collection, written by each refresh. |

The records were last downloaded on 2026-12-09. This copy was made on
2026-12-08.

## What was left out

| Left out | Why |
| --- | --- |
| The abstracts of 8,843 papers, and of the grants | They belong to their publishers and authors. Each record says whether an abstract exists (`has_abstract`) and carries the PubMed ID or DOI where it can be read. |
| The full text of 2,945 papers | Their licenses differ. 1,508 carry a license that allows free redistribution and 1,437 do not. `harvest/fulltext.py` downloads them again from PubMed Central. |
| The raw downloads from each database | They contain the abstracts. The harvest scripts recreate them. |
| Email addresses | The databases print authors' addresses inside affiliations, and contacts inside trial and dataset records. They are replaced with "[address removed]". Each record links to its source, where the address was published. |
| The compiler's notes on his own case, his medical records and his correspondence | Private. What he has chosen to publish about his case is on the site. |
| Working files of the private repository | Session notes, plans and instructions that are not part of the record. |

## Build the site

Python 3.11 or newer. Nothing to install.

```
python site/build.py --serve
```

Then open <http://localhost:8000/myoepithelial-carcinoma/>. The site built
from this copy is the same, byte for byte, as the one built from the private
repository. The script that makes this copy checks that every time.

## Run the harvest again

From a git clone of this repository, with nothing uncommitted:

```
python harvest/refresh.py
```

It downloads every source again, rebuilds the catalog, checks that no record
was lost, rebuilds the site and writes `STATUS.md` and
`data/catalog/refresh_report.json`. When a check fails it puts the files back
as they were and says why. `python harvest/refresh.py --dry-run` does all of
it in a temporary copy. Set `OPENALEX_API_KEY` if you have one: without it,
OpenAlex allows about one full run a day. `docs/quarterly-update.md` says what
each message means and what to do next.

The downloads go to `data/raw/` and `data/fulltext/`, which this copy does
not carry and `.gitignore` keeps out. The private repository also runs a check
of the copy it publishes; here the refresh says in one line that it skips that
check, and runs every other one.

On 2026-12-07 the whole refresh was run from a fresh copy of this repository,
starting from the catalog and readings it carries, with none of the raw
downloads or full text. It took 13 minutes and passed every check this copy can
run (the publishing check is not in the copy).

Six parts of the catalog were read by a model and not matched by rule: the case
registry, the skin cases, the drug treatments, the trial eligibility, the
stains and look-alike tumors, and the source check.
`notes/reading-instructions.md` has the instructions each reader was given.
Papers from a later harvest need the same reading.

## How far to trust it

- Nothing here has been reviewed by a clinician.
- The case registry, the treatment table, the trial list and the pathology
  tables were extracted from abstracts by an AI model. An abstract leaves out
  most of a paper.
- A model checked 141 cited claims against their sources. The
  verdicts are in `data/catalog/verification.jsonl`, and what was corrected is
  in `notes/verification-summary.md`.
- Tiers, body-site tags and case-report flags are keyword rules. Expect some
  misfiled papers.
- The counts are a floor. Subscription indexes, non-English databases and most
  grey literature are not covered.
- Only open sources were used. No paywalled article was accessed.

## Reuse

- The scripts in `harvest/` and `site/` are under the MIT license. See `LICENSE`.
- The data this project compiled and added is under Creative Commons
  Attribution 4.0. Records taken from the public databases keep the terms of
  those databases. See `LICENSE-DATA.md`.
- The text of the site (`site/content.py`, `site/content_pages.py` and
  `site/translations/`), the translations included, is under the
  Creative Commons Attribution 4.0 International license (CC BY 4.0). The exception is the section "Why I
  built this", in which Peter tells his own story: it stays his, so quote it
  with a link. See `LICENSE-TEXT.md`.

To cite: Saddington P. Myoepithelial carcinoma: a reference to the published
research. <https://staas.fund/myoepithelial-carcinoma/>. `CITATION.cff` has the
same in a form reference managers read.

## Corrections and additions

A paper, a trial, a registry, a research group, or a mistake in the numbers:
write through the contact section of the site's About page,
<https://staas.fund/myoepithelial-carcinoma/about/#contact>. Patients and
families are welcome too.

## If this project has gone quiet

If the newest date in `data/catalog/harvest_log.jsonl` is more than 200 days
old, the site says that updates may have stopped. The work was built to be
carried on by someone else when that happens. You need nothing from Peter to
do it:

1. Fork or clone this repository.
2. Read `AGENTS.md`, and its last section, "If you are not Peter", in
   particular. It says what to change before you publish a copy of your own,
   what must never be claimed, and how to run a reading pass with any capable
   model.
3. Run `python harvest/refresh.py`, then the tests,
   `python -m unittest discover -s tests -t . -q`.
4. Build with your own address, `MYO_BASE_URL=https://example.org/myo/ python site/build.py`,
   and publish `site/dist/myoepithelial-carcinoma/` there.

Keep the credit and the licences as they are, and say on your copy that it
continues this one.

# Instructions given to the readers

On 2026-11-11 ten model readers extracted structured data from batches made by
`harvest/prep_reading.py`. These are the instructions each was given, kept so
the work can be repeated or checked. Every reader was told the same three
things first:

- Record only what the text states. Use null where it does not say.
- Do not infer, and do not use outside knowledge.
- A wrong value is worse than a blank.

## Case reports (four batches, one reader each)

Input: title and abstract of each single-patient report. Output: one record
per report with these fields.

- `is_myoepithelial_carcinoma`: false if the tumor is something else, or the
  disease appears only as a differential diagnosis
- `patients_in_report`; if more than one, the rest describe the first patient
- `age`, `age_unit`, `sex`
- `primary_site` (where it arose, never where it spread), `site_group`
- `arose_in` (for example pleomorphic adenoma, or de novo), `size_cm`
- `treatments`, `drugs`, `margin`
- `genes_or_fusions` found in this tumor
- `recurrence` and `metastasis`: "no" only if the text says there was none
- `metastasis_sites`, `follow_up_months`
- `status_at_last_follow_up`: alive with no evidence of disease, alive with
  disease, died of disease, died of other cause, alive with status not stated
- `confidence`

## Skin cases in full text (one reader)

Input: the body text of each skin paper held in the archive. Output: one
record per patient, with the case fields above plus depth, time before
diagnosis, first diagnosis if different, stains positive and negative, time to
recurrence, and a summary of at most 45 words. The reader first decided
whether each paper was truly a primary skin tumor.

## Drug treatments (one reader)

Input: abstracts and trial records that mention drug treatment. Output: one
line per regimen given to patients with this disease: regimen as stated, drug
class, number of patients, site, adult or child, setting, response as stated,
duration, a note of at most 25 words. A response was not to be inferred from
survival. Records with no specific treatment got one line saying why.

## Trial eligibility (one reader)

Input: 89 open interventional trials with the first 2,600 characters of their
eligibility criteria. Output: one of eight categories for each, from "names
myoepithelial carcinoma" to "not a treatment trial for cancer", with the
required marker, population, stage, treatment, and the wording that decided
it. The reader was told to choose the more cautious category when in doubt.

## Immunostains (one reader)

Input: abstracts of series that give stain rates. Output: one line per marker
per paper: site, tumor group, number of tumors, marker, positive and tested
counts or the percentage as stated. Rates for comparison tumors were skipped.

## Look-alike tumors (one reader)

Input: abstracts on differential diagnosis. Output: one line per look-alike
named: site, tumor, direction of the confusion, and how the abstract says they
are told apart, with nothing added from the reader's own knowledge.

## Source verification (one reader)

Input: the site's text and, for each cited paper, its abstract and the full
text where held. An entry marked `"abstract_not_held": true` has an abstract
that this copy does not hold: check it against its full text, and never
report that the paper has no abstract. Output: one line per claim per source:
what the claim says,
what it was checked against, a verdict (confirmed, confirmed in substance,
not found, contradicted), and what the source says. "Confirmed" meant the
source says exactly that, including every number.

## A quarterly reading pass

Four times a year, after a refresh of the records, an agent reads what is new
since the last pass. The steps:

1. `python harvest/prep_reading.py --new DIR`, with `DIR` a folder outside
   this repository. It writes batches only for the items no reader has been
   given yet: case reports, open trials, papers and trials that mention a drug
   treatment, and skin case reports newly held in full text. It prints how many
   of each, and `DIR/manifest.json` lists their ids by kind. When there is
   nothing new it says so and writes nothing, not even the folder; the pass
   ends there.
2. Each batch is read by a separate model that sees only that batch and the
   instructions above for its kind, nothing else from the collection or from
   another batch. A reader writes its records into `DIR`, one file per batch,
   named for the kind: `cases_read_DATE.jsonl` (with `_1`, `_2` and so on after
   the date for several case batches), `trials_read_DATE.jsonl`,
   `drugs_read_DATE.jsonl` and `skin_read_DATE.jsonl`, where `DATE` is the day
   of the pass written YYYY-MM-DD.
3. A second, separate model checks each batch's records against the abstracts
   (or the full texts, for the skin batch): 5 records in every 100, and at
   least 5, or every record of a batch smaller than that, chosen at random.
   One error in the sample means the whole batch is read again by a new reader
   and checked again. The checker writes nothing into `DIR`.
4. `python harvest/merge_reading.py DIR --date DATE`. It refuses the whole pass,
   and writes nothing, when a record names an id the manifest did not hand out
   for that kind, an item handed out for one of the four kinds has no record
   (the reader stopped short), a line does not parse, a kind handed out has no
   reading, a file in `DIR` is neither a batch nor a reading, a reading file is
   named for a day other than `DATE`, `DATE` is before the newest pass on
   record, or the folder was merged before under another date. Otherwise it
   adds the readers' files to `data/read/` beside the earlier ones, as
   `<name>_DATE.jsonl` (`_DATE_2` for a second pass on the same day), appends
   one entry to `reading_log.json`, records the offer in `offered.json` and
   rebuilds the catalog's reading files. It never rewrites an earlier reading.
   If the merge stops part way, run the same command again, with the same
   folder and date: it finishes the pass, and run on a pass already finished it
   changes nothing. Until the log entry is written, the files of that pass are
   left out of the catalog, and `merge_reading.py data/read` names them. If the
   folder is gone before the merge finished, delete the files it names and read
   those batches again.
5. Delete `DIR` once the merge has finished. It holds abstracts and full texts
   and is not kept.

Every reader of the four kinds writes a record for each item it is given, also
for one it found nothing in: a paper with no drug treatment gets a record
saying so, and a skin paper that is not a skin tumor gets a record saying that.
The log entry of a quarterly pass counts, for each of the four kinds, the items
handed to the readers.

Stains, look-alikes and the check of the site's sources are not part of a
quarterly pass. They are read again only in a full pass, made with
`python harvest/prep_reading.py DIR` and merged the same way; their files are
named `stains_read_DATE.jsonl`, `lookalikes_read_DATE.jsonl` and
`verification_DATE.jsonl`. The log entry of a full pass counts the four kinds
as above, and for stains and look-alikes the papers the reading returned a row
for. The check of the sources is not counted in the log. The merge of a pass
refuses the checker's `verification_summary.md` and the skin reader's
`skin_reviews.json`; after a full pass each is copied by hand into `data/read/`,
replacing the one there, and `python harvest/merge_reading.py data/read` then
puts the reviews into the catalog and the summary into
`notes/verification-summary.md`, keeping the corrections recorded below it.

A later reading of a paper or a trial replaces every row an earlier reading
gave it. A limit to know: stains and look-alikes give rows only for the papers
that report them, so when a later reading of those returns no row for a paper,
the earlier rows for that paper stay in the catalog.

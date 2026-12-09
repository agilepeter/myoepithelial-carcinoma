# AGENTS.md

The manual for any agent, or any person, who works on this repository. It
assumes you have this repository and nothing else: no memory of earlier
sessions, no conversation, and nobody to ask. Read all of it before changing
anything. The quarterly update has its own runbook,
`docs/quarterly-update.md`, which builds on this file.

Where the collection stands is in `STATUS.md`, which the refresh writes.
Counts are never typed into this manual; read them there.

## What this project is, and whom it serves

It is a reference on myoepithelial carcinoma, a rare cancer, published at
https://staas.fund/myoepithelial-carcinoma/ (short address
https://staas.fund/myo). The site serves patients and families first, then
clinicians and researchers. It is built from a catalog of every paper, trial,
dataset, organisation and published patient case that open sources hold,
with the source kept for every item. The owner and compiler is Peter
Saddington.

The goal is completeness. When choosing what to do next, prefer the step that
brings in material the collection does not have yet.

The records are brought up to date four times a year by an AI agent, following
`docs/quarterly-update.md`. The site shows a line saying updates may have
stopped once the newest download of the records is more than 200 days old
(`STALE_AFTER_DAYS` in `site/content.py`).

## The rules

### Conventions

- Raw downloads are never edited. Fix the parser and rebuild the catalog.
- Every fact in a note cites a catalog ID (`pmid:`, `doi:`, `NCT`) or a URL.
- Only download what is openly available. Paywalled papers are listed, not scraped.
  The site says so in its title block, method section and footer (Peter asked for
  this on 2026-11-11). If a paywalled paper is ever added, through a library or
  an author, those statements must be reworded first.
- Say "open sources" and name them. Do not claim the site covers everything
  online: non-English databases and subscription indexes are not harvested.
- Site tags, case-report flags and tiers in the catalog are keyword heuristics.
  Say so when quoting counts based on them.
- During a session, put anything worth keeping in `notes/`, one topic per file,
  and add a line for it to `notes/README.md`. A rehearsal of the quarterly
  update is the exception: it writes nothing, and its findings are its reply
  (`docs/quarterly-update.md`, "A rehearsal").
- Commit before running any script that rewrites a source file. One such
  script emptied `site/build.py` on 2026-11-11, and the commit saved it.

### The public page

- Design: set like a printed reference with a wiki-style top. Warm paper, ink
  text, a serif text face from the system, rules instead of boxes, numbered
  sections, a contents column that stays in view. System fonts only.
- Colour: the palette is a deep teal (structure: masthead, rules, table heads,
  links) and an ochre (emphasis: numerals, callouts), with a pale tint of each
  for bands. Keep to these two.
- The top must stay compact. The main page opens with a short lead, a compact
  index of pages and an infobox on the right. Do not put tall blocks above the
  first section.
- It must not look machine-made. Do not bring back: emoji in headings, dark
  dashboard themes, rounded cards in grids, pill buttons and tags, gradient or
  glow, count-up or hover animations, "Did you know?" blocks, Title Case
  Headings, or the Inter font.
- The same goes for the wording. Plain sentences in sentence case. Avoid
  slogans and the "it is not X, it is Y" turn.
- Every factual sentence in `site/content.py` ends with a `[[key]]` marker that
  maps to a catalog ID in `REFS`. The build fails on an unknown key. Do not add
  a claim without one.
- Report what a study found and name it. No advice, no treatment recommendations.
- Peter wants the site dense and high in value but easy to navigate. Every new
  page goes into the masthead groups and the index on the main page.
- Information comes first. Peter's own story is the last section, above the
  references. Do not move it up or add personal narrative higher on the page.
- The site is live at https://staas.fund/myoepithelial-carcinoma/ since
  2026-11-11, at Peter's request. Each later publish is still his decision:
  build and check freely, but ask before pushing a change of substance to the
  live site.
- A public record of this repository is kept at
  https://github.com/agilepeter/myoepithelial-carcinoma. Peter asked for it on
  2026-11-12. It is written from a list of files that are allowed out. Read a
  file before adding it to that list. Never push this repository itself to a
  public remote.
- A change of substance gets a dated entry in `CHANGES` in
  `site/content_pages.py`: a correction, a new page. A new download of the
  records and a reading pass each get their dated entry by themselves, from
  `data/catalog/harvest_log.jsonl` and `data/read/reading_log.json`; do not
  write one by hand for them. The About page says corrections are not made
  silently.
- The about page states facts about the site and its compiler: no advertising,
  no sponsor, what Cloudflare adds to each page, what happens to mail. Keep them
  true. They were measured on the live site on 2026-11-12. Measure again if the
  hosting changes.
- The link on the author's name goes to his account (`STORY_URL`), not to his
  profile. Contact links go to the contact section of the about page, not to
  the staas.fund contact page, which is about his consulting work.
- The site must read well on a phone. A table with sentences in it is set out
  as records under 640 px (`site/static/app.js` marks it,
  `site/static/style.css` lays it out). After a change to a table, a menu or
  the masthead, look at it at 360 and 390 px with every menu open.
- Small text in ochre uses `--ochre-text`, not `--ochre`, which fails the
  WCAG AA contrast ratio as text. `--ochre` is for rules and large numerals.
- Dates of things that happened once are not the build date. Use
  `{harvest_date}` and `{check_date}`, or a constant.
- Structured data must not claim a review that has not happened. `lastReviewed`
  and `reviewedBy` go in only when a named clinician has reviewed the site.
- Changed or new text in a translation gets an independent back-translation
  before it is published: a separate model reads only the translation, and
  the result is compared with the English.
- The build fails if an email address reaches the output, other than the one
  contact address in `site/content.py`. Fix it at the source; do not loosen
  the check.
- The share image is drawn by `site/og_card.py`, which needs Google Chrome.
  Give the image a new file name when it changes (`OG_IMAGE` in
  `site/content.py`), because PNG files are cached for seven days. Redraw it
  when the refresh reports that it no longer matches the catalog.

## Layout

- `STATUS.md`: the counts and dates of the collection, and what waits to be
  read. Written by `harvest/refresh.py`; never edited by hand.
- `AGENTS.md`: this manual. `docs/quarterly-update.md`: the runbook.
- `notes/`: working notes, decisions, findings. `notes/README.md` says what each
  one is. `notes/collection-plan.md` lists every source and whether it has been
  harvested.
- `harvest/`: Python scripts that download from public databases and build the
  catalog. Search terms live in `harvest/queries.py`. `harvest/refresh.py`
  runs all of it as one command. `harvest/identity.py` carries each work and
  trial from one harvest to the next. `harvest/reading.py` decides what is
  handed to a model reader.
- `data/raw/`: API responses exactly as downloaded, gzipped. Source of truth.
- `data/catalog/`: built from `data/raw/`. `data/catalog/papers.jsonl` has one
  line per work, `data/catalog/trials.jsonl` one line per trial,
  `data/catalog/stats.json` the counts. Also `data/catalog/grants.jsonl` (NIH
  projects), `data/catalog/datasets.jsonl` (GEO and BioProject) and
  `data/catalog/terminology.json` (codes in each standard vocabulary).
  `data/catalog/harvest_log.jsonl` dates every harvest.
- `data/fulltext/`: full-text XML for papers that allow it, one file per PMC ID.
- `data/read/`: what the model readers wrote, exactly as they wrote it, and
  `data/read/reading_log.json`, one entry per reading pass.
- `site/`: the public site. `site/content.py` holds the wording and sources of
  the main page and `site/content_pages.py` of the other pages.
  `site/build.py` builds the main page and the directory, and `site/pages.py`
  and `site/pages_more.py` the rest. `site/static/` holds the styles and
  script. `site/translations/` holds the three translations and their English
  source. `site/dist/` is generated and not committed.
- `tests/`: the tests. Standard library, no network.

## Commands

Python 3.11 or newer, standard library only. Nothing to install. Run every
command from the top of the repository.

```
python harvest/refresh.py --dry-run          # all of the refresh in a temporary copy; nothing here changes
python harvest/refresh.py                    # download every source again, rebuild, check, report
python harvest/refresh.py --allow-stale openalex   # go on when that required source could not be downloaded
python harvest/prep_reading.py --new DIR     # quarterly: batches only for what no reader has been given
python harvest/prep_reading.py DIR           # batches for a full reading (cases, drugs, trials, stains, sources)
python harvest/merge_reading.py DIR --date YYYY-MM-DD   # merge a reading pass from DIR, all or nothing
python harvest/merge_reading.py data/read    # rebuild the read fields from data/read. Always run after derive.py
python site/build.py                         # build the site into site/dist/
python site/build.py --serve                 # build, then serve http://localhost:8000/myoepithelial-carcinoma/
python site/og_card.py                       # redraw the share image. Needs Google Chrome
python site/indexnow.py --dry-run            # show what would be sent to IndexNow
python site/indexnow.py                      # after a publish is live: tell Bing and the other IndexNow engines
python -m unittest discover -s tests -t . -q # the tests, about two and a half minutes
```

The refresh runs these steps in order. Each reads what the one before wrote.
Run one alone only to rebuild after a change of code, never as a substitute
for the refresh, which checks the result and puts the tree back when a check
fails.

```
python harvest/pubmed.py          # each harvester refreshes its own data/raw/ folder
python harvest/europepmc.py
python harvest/openalex.py        # set OPENALEX_API_KEY to lift the daily limit
python harvest/ctgov.py           # also writes data/catalog/trials.jsonl
python harvest/extras.py          # grants, datasets, codes, Semantic Scholar, OpenAlex skin query
python harvest/build_catalog.py   # merge into data/catalog/papers.jsonl
python harvest/fulltext.py all    # full text for every entry with a PMC ID
python harvest/derive.py          # centers, case registry, first-seen dates (run after build_catalog)
python harvest/merge_reading.py data/read   # put the model-read fields back
python harvest/reading_list.py    # regenerate notes/reading-list-skin.md
```

`harvest/derive.py` rebuilds the case registry by rule, so
`harvest/merge_reading.py data/read` must always run after it, or the read
fields are lost from `data/catalog/cases.jsonl`. They are never lost from
`data/read/`.

## Checks, and what a failure means

Every check stops with a message that says what it found. Keep the whole
message: some of them are printed on standard error only.

- **The tests** (`python -m unittest discover -s tests -t . -q`, about two and
  a half minutes). A failure means a rule the code keeps has been broken; the
  test's name and docstring say which. A test run that is killed leaves a
  `myo-tests-` folder of about 49 MB in the temporary folder (`tests/helpers.py`
  makes it on import and removes it at exit). A run in progress has one
  too, so first check that none is running
  (`pgrep -fl "[u]nittest discover"` prints nothing), then delete it by hand.
- **A refresh in a copy of the public record** takes the abstracts and email
  addresses out of `data/catalog/` (`harvest/public_record.py`) and keeps the
  papers' text in `data/catalog_text/`, which git ignores. It stops, and puts
  the tree back, if any abstract or address is still in `data/catalog/` after
  that: add the field the message names to `harvest/public_record.py`. Never
  commit `data/catalog_text/`. The private repository's refresh keeps its
  abstracts.
- **`site/build.py`** stops when:
  - `site/content.py` cites a `[[key]]` that `REFS` does not have, or a
    reference points at a work not in the catalog. Fix the key or the reference.
  - an email address other than the contact address reaches the output ("email
    address in the built site, remove it at the source"). Fix it at the source.
  - a reading pass read a kind that `READ_KINDS` in `site/pages.py` has no words
    for. Add a line for that kind to `READ_KINDS`.
  - no pass in `data/read/reading_log.json` read the kind a page is built from.
    The reading log is missing or was cut; put it back from git.
- **`harvest/build_catalog.py`** stops, and writes nothing, when the works of a
  harvest cannot be matched to the catalog by its rules. See "When the catalog
  cannot be built" in `docs/quarterly-update.md`. Changing the matching needs
  the owner.
- **`harvest/build_catalog.py` and `harvest/ctgov.py`** stop, and write
  nothing, when no harvest is on record in `data/catalog/harvest_log.jsonl`
  and the build would date a work or a trial it no longer finds, or a value it
  keeps. The message begins "build_catalog.py stopped." or "ctgov.py stopped.",
  says "no earlier harvest is on record" and "Nothing was written: the catalog
  on disk is as it was", and then says what to do: when the catalog came from
  a logged harvest, put `data/catalog/harvest_log.jsonl` back from git
  together with the catalog files, from the same commit, and build again.
  Its other way out deletes files and drops records for good; that needs the
  owner.
- **`harvest/refresh.py`** exits 0 when it refreshed, 2 when it refreshed with a
  part of `harvest/extras.py` left stale, 1 when a check stopped it or it could
  not begin, and 128 plus the signal's number when it was stopped by a signal
  or an interrupt (130 for Ctrl-C). On 1 and on a signal the working tree is
  put back as it was. Each check and its message is listed in the runbook.
- **`harvest/merge_reading.py DIR`** refuses a whole reading pass, and writes
  nothing, when a record names an id the manifest did not hand out, an item
  handed out has no record, a line does not parse, a kind handed out has no
  reading, a file is neither a batch nor a reading, a file is named for
  another day than the pass, the pass is dated before the newest pass on
  record, or the folder was merged before. The faults are listed above its
  last line.

## Verifying a result where it lands

A command that exits 0 is not proof. Look at the result where it lands.

- A refresh: `STATUS.md` shows the new harvest date, and
  `data/catalog/refresh_report.json` lists what was added, re-identified, not
  returned and changed. `git status` shows the changed files, and nothing in
  the temporary folder starts with `myo-refresh-` once no refresh is running
  (`pgrep -fl "[h]arvest/refresh.py"` prints nothing).
- A reading pass: a new entry at the end of `data/read/reading_log.json` with
  the pass's date, new files named for that date in `data/read/`, and the
  "Waiting to be read" table of `STATUS.md` at zero after the next refresh.
- A build: open the changed pages from `site/build.py --serve` at
  http://localhost:8000/myoepithelial-carcinoma/, on a wide screen and at 360
  and 390 px. The changes page has a dated entry for the new harvest and for
  each new reading pass.

## What to trust, and how far

- **Checked against sources.** The cited claims were checked by a model, some
  against the full paper and some against the abstract only. See
  `notes/verification-summary.md`.
- **Read by a model, not by a clinician.** The registry, treatment table, trial
  list and pathology tables. Each page says so. A five-record spot check of the
  registry against its abstracts found no errors.
- **Read from abstracts.** Only eleven case reports from the skin reading list
  (six of them true skin or under-the-skin primaries) and thirteen of the
  cited sources were read in full. Everything else was read from its abstract,
  which leaves out most of a paper.
- **Trial eligibility** was judged from the first 2,600 characters of each
  record's criteria. The page presents trials as questions to ask.
- **Keyword rules.** Tiers, body-site tags and the `focus` field. The centers
  page counts OpenAlex affiliations, so one center can appear under two names.
- **Translations** were written by a model. On 2026-11-11 a separate model
  back-translated each language without seeing the English. Every number
  matches the English. Not reviewed by a native-speaking clinician, and each
  translated page says so.
- **Not reviewed by any clinician.** Nothing on the site has been.
- The counts are a floor: non-English databases, subscription indexes and most
  grey literature are not harvested.

## What an agent may do alone, and what needs the owner

An agent may, alone:

- read anything here, run the tests, build the site and serve it locally;
- run `harvest/refresh.py`, dry run or real, on a clean working tree;
- run a reading pass with `harvest/prep_reading.py --new` and
  `harvest/merge_reading.py`, following `notes/reading-instructions.md`;
- write proposals for changes to page text, each with its source id;
- fix a parser, a check or a page builder when a test shows it wrong, with a
  test first;
- write notes, and commit its own work to this repository by path.

These need the owner, or the person who holds this repository in his place:

- any publish of the site, and anything that follows it: IndexNow, the public
  record, a release;
- any change to what a page says: a new or changed sentence, number in prose,
  or section. New records and readings change the computed tables and counts
  by themselves; prose changes only when a person agrees;
- any change to how works are matched across harvests (`harvest/identity.py`);
- adding a file to the list of what goes into the public record;
- moving the author's story, changing the design rules, the licences, or the
  facts on the about page;
- adding a paywalled paper, medical records, scans, or anything naming a
  private individual.

When the owner cannot be reached, nothing new goes to staas.fund. Prepare
everything, write it down, and stop.

## If you are not Peter

This copy is the public record of the work. It is made so that the work can
go on without its compiler, Peter Saddington. If you have it and want to
keep the reference going, everything above holds for you too, with what
follows.

### Where things stand

`STATUS.md` says when the records were last downloaded, what the collection
holds and what waits to be read. A refresh writes it again. The site itself
says when its records are more than 200 days old.

### Bring the records up to date

From a git clone of this copy, with nothing uncommitted:

```
python harvest/refresh.py --dry-run
python harvest/refresh.py
python -m unittest discover -s tests -t . -q
python site/build.py --serve
```

Without an OpenAlex key, run the dry run and the real refresh on different
days: each spends the day's OpenAlex allowance. The first real refresh of a
copy must download OpenAlex (do not use `--allow-stale openalex` on it), and
so must every dry run, the first or not: `.gitignore` keeps `data/raw/` out,
and a dry run copies nothing git ignores, so its copy never holds an earlier
OpenAlex download. The reading pass needs that first real refresh, which
brings the abstracts it reads. A dry run prints its report and `STATUS.md`
on standard output, and changes nothing here.

`docs/quarterly-update.md` has every step around these: what to check
first, what the refresh's messages mean, the report, the reading pass and
the look at the changed pages.

What belongs to others never goes into this copy's git, and the refresh
keeps it that way:

- The refresh downloads the raw records and the full text again into
  `data/raw/` and `data/fulltext/`. They hold abstracts and whole papers.
  This copy does not carry them and `.gitignore` keeps them out.
- The downloads bring abstracts and authors' email addresses back into the
  catalog. In a copy the refresh takes them out of `data/catalog/` before it
  finishes (`harvest/public_record.py` says what is taken out, the same list
  the public record was made with), so `data/catalog/` is safe to commit.
  The text taken out of `data/catalog/papers.jsonl` is kept in
  `data/catalog_text/` for the reading pass; `.gitignore` keeps it out.
- Never force any of these three folders into git (`git add -f`), and keep
  them out of anything you publish: the abstracts and the papers belong to
  their publishers and authors.

The refresh ends with a check that only the private repository can run, of
the copy it publishes to staas.fund. Here it prints one line saying that
check is skipped, and runs every other one.

### Before you publish a copy of your own

A copy you publish is your site, not Peter's. Change these first:

- Who compiles it. `AUTHOR`, `AUTHOR_URL`, `AUTHOR_PROFILES`, `SITE_NAME`
  and `TWITTER` in `site/content.py`, and the line "Compiled by ... a
  patient" in the title block in `site/build.py`.
- His story. The section "Why I built this" (id `why` in `SECTIONS` in
  `site/content.py`) is Peter's own account of his illness. It stays his
  under the licence: take it out of your copy, or quote it with a link to
  the original, and never present it as yours. Point `STORY_URL` at
  whatever replaces it.
- The contact address. `CONTACT_EMAIL`, `CONTACT_SPOKEN` and
  `CONTACT_SUBJECT` in `site/content.py`. The build stops on any other email
  address in the output, so the old one cannot linger.
- The facts on the About page (`ABOUT` in `site/content_pages.py`): who
  hosts the pages, what the host adds to each page, what happens to mail,
  and that nothing is sold. They were measured on staas.fund. Measure them
  again on your own host and write what you find.
- The address of the site. Set `MYO_BASE_URL` to it, ending in `/`, when you
  build: `MYO_BASE_URL=https://example.org/myo/ python site/build.py`. The
  canonical links, the sitemap, the feed and the share tags follow it. Links
  between pages are relative. Publish the contents of
  `site/dist/myoepithelial-carcinoma/` at that address.
- `INDEXNOW_KEY` in `site/content.py` belongs to staas.fund, and
  `site/indexnow.py` runs only for `LIVE_BASE_URL`, the staas.fund address,
  with `MYO_BASE_URL` unset. To tell search engines about your copy, set
  `LIVE_BASE_URL` to your address and `INDEXNOW_KEY` to a key of your own,
  served at the top of your host; otherwise do not run it.
- Add a dated entry to `CHANGES` in `site/content_pages.py` saying who keeps
  the copy now and from when.

The scripts are MIT (`LICENSE`), the compiled data is CC BY 4.0
(`LICENSE-DATA.md`) and the text of the pages is CC BY 4.0 except Peter's
own story (`LICENSE-TEXT.md`). Credit the original as those files say.

### What must never be claimed

- That a clinician has reviewed the site, unless a named clinician has, on a
  date you can give. `lastReviewed` and `reviewedBy` stay out of the
  structured data until then, and the About page keeps saying that no
  clinician has reviewed it.
- That the records are current when they are not. Do not move a date by
  hand; only a refresh moves it.
- That the site is Peter's, or that he approved your copy.
- Medical advice. Report what a study found and name it.

### A reading pass with any capable model

The case registry, the treatment table, the trial list and the pathology
tables were read from abstracts by a model. New records wait in `STATUS.md`
under "Waiting to be read". Any capable model can read them:

```
python harvest/prep_reading.py --new WORK/batches
python harvest/merge_reading.py WORK/batches --date YYYY-MM-DD
```

`WORK` is a scratch folder outside the repository. Follow "A quarterly
reading pass" in `notes/reading-instructions.md` exactly: each batch goes to
a separate model that sees only that batch and the instructions for its
kind, a second model checks a sample of each batch against its sources, and
the readings go beside the batches under the names given there. No
particular model is needed; one that follows the instructions to the letter
and keeps to what the abstract says is enough. The merge refuses a pass with
any fault and writes nothing; step 4 of `docs/quarterly-update.md` says what
to do then. Delete `WORK` once the merge has finished: the batches hold
abstracts and full text.

"""The manual, the runbook and the indexes name only files that exist, and every note is indexed.

An agent that has this repository and nothing else runs the quarterly update from these documents, so a
path or a command in them that leads nowhere is a step the agent cannot take. The documents are checked
as they stand in the folder the tests run in. The public record carries some of them with their private
blocks cut out, and none of the private files: there each check reads what the copy holds, and skips a
document the copy does not carry. Nothing here reads the catalog, an abstract or the network.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The documents an agent works from. Each is checked when it is there.
DOCUMENTS = ["AGENTS.md", "README.md", "CLAUDE.md", "notes/README.md", ".claude/commands/quarterly-update.md"]
DOCS_FOLDER = "docs"
NOTES_INDEX = "notes/README.md"

# Paths the documents may name that a command makes and git does not hold: the built site, the raw downloads
# and full text (kept out of the public record), and the files a refresh writes. Each is named in the
# documents as the place to look after running something, so a fresh copy need not have it yet.
MADE_BY_A_COMMAND = {
    "site/dist", "site/dist/myoepithelial-carcinoma", "data/raw", "data/fulltext", "data/pdf",
    "data/catalog/refresh_report.json", "data/catalog/papers_changes.json", "data/catalog/trials_changes.json",
    # Where a refresh in a copy of the public record keeps the text it takes out of the catalog.
    "data/catalog_text",
}

PRIVATE_START, PRIVATE_END = "<!-- private:start -->", "<!-- private:end -->"
CODE_SPAN = re.compile(r"`([^`\n]+)`")
# python, then options such as -u, then the script it runs.
COMMAND = re.compile(r"\bpython3?(?:\s+-[A-Za-z]+)*\s+([\w./-]+\.py)\b")
UNITTEST = re.compile(r"\bpython3?\s+-m\s+unittest\s+discover\s+-s\s+([\w./-]+)")
SUFFIXES = (".py", ".md", ".json", ".jsonl", ".txt", ".cff", ".css", ".js", ".xml", ".png")
# Something the reader supplies: a whole segment in capitals (DIR, CLONE, WORK), or DATE or YYYY as a word of
# its own inside a name (cases_read_DATE.jsonl). A name that only contains those letters (UPDATE.md) is a path.
PLACEHOLDER = re.compile(r"(^|/)[A-Z][A-Z_]*[A-Z](/|$)|(?<![A-Za-z])(DATE|YYYY)(?![A-Za-z])")
TYPED_ARROW = re.compile(r"(?<!-)->")
HOST = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+/")


def documents() -> list[Path]:
    found = [ROOT / name for name in DOCUMENTS if (ROOT / name).is_file()]
    return found + sorted((ROOT / DOCS_FOLDER).glob("**/*.md"))


def code_spans(text: str) -> list[str]:
    """Each span in backticks, and each line of a fenced code block."""
    spans, fenced = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            spans.append(line.split("#", 1)[0].strip())
        else:
            spans += CODE_SPAN.findall(line)
    return [s for s in spans if s]


def named_path(span: str) -> str | None:
    """The repository path a span names, or None when it names none: a command, an address, a path
    outside the repository, a pattern, or something the reader supplies."""
    span = span.strip()
    if " " in span:
        # A script named with its arguments, such as "harvest/fulltext.py all": the script is a path.
        first = span.split()[0]
        return named_path(first) if "/" in first and first.endswith(SUFFIXES) else None
    if "://" in span or span.startswith(("~", "/", "$", "-", ".git/")) or HOST.match(span):
        return None
    if any(c in span for c in "<>{}*?|=()[]#\"'") or PLACEHOLDER.search(span):
        return None
    if "/" not in span and not span.endswith(SUFFIXES):
        return None
    return span.rstrip("/")


def commands(text: str) -> list[tuple[str, str]]:
    """(what the document says, the file or folder it runs) for each python command it names."""
    found = []
    for span in code_spans(text):
        found += [(span, m.group(1)) for m in COMMAND.finditer(span)]
        found += [(span, m.group(1)) for m in UNITTEST.finditer(span)]
    return found


def exists(rel: str) -> bool:
    return rel in MADE_BY_A_COMMAND or (ROOT / rel).exists()


class Documents(unittest.TestCase):

    def test_the_manual_is_there(self):
        """The repository that carries the runbook carries the manual it is part of."""
        if not (ROOT / DOCS_FOLDER).is_dir():
            self.skipTest("this copy carries no docs/ folder")
        self.assertTrue((ROOT / "AGENTS.md").is_file(), "docs/ is here and AGENTS.md is not")

    def test_every_path_named_in_the_manual_exists(self):
        checked = 0
        for doc in documents():
            for span in code_spans(doc.read_text(encoding="utf-8")):
                rel = named_path(span)
                if rel is None:
                    continue
                checked += 1
                with self.subTest(document=doc.relative_to(ROOT).as_posix(), path=rel):
                    self.assertTrue(exists(rel), "%s names %s, which is not in the repository" % (doc.name, rel))
        if not checked:
            self.skipTest("no document of the manual is in this copy")

    def test_every_command_named_runs_a_file_that_exists(self):
        checked = 0
        for doc in documents():
            for said, target in commands(doc.read_text(encoding="utf-8")):
                checked += 1
                with self.subTest(document=doc.relative_to(ROOT).as_posix(), command=said):
                    self.assertTrue((ROOT / target).exists(), "%s runs %s, which is not there" % (doc.name, target))
        if not checked:
            self.skipTest("no document of the manual is in this copy")

    def test_every_note_is_in_the_index(self):
        index = ROOT / NOTES_INDEX
        if not index.is_file():
            self.skipTest("this copy carries no index of the notes")
        listed = set(code_spans(index.read_text(encoding="utf-8")))
        for note in sorted((ROOT / "notes").iterdir()):
            if note.name == "README.md" or note.name.startswith("."):
                continue
            with self.subTest(note=note.name):
                self.assertIn("notes/" + note.name, listed, "notes/%s is not in %s" % (note.name, NOTES_INDEX))

    def test_private_blocks_open_and_close_in_order(self):
        """The public record is made by cutting each private block out, so a block that is not closed, or
        is closed before it is opened, would cut the wrong text or none."""
        for doc in documents() + sorted((ROOT / "notes").glob("*.md")):
            depth = 0
            with self.subTest(document=doc.relative_to(ROOT).as_posix()):
                for n, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
                    if PRIVATE_START in line:
                        self.assertEqual(line.strip(), PRIVATE_START, "line %d: the marker is not on a line of its own" % n)
                        self.assertEqual(depth, 0, "line %d opens a block inside a block" % n)
                        depth = 1
                    elif PRIVATE_END in line:
                        self.assertEqual(line.strip(), PRIVATE_END, "line %d: the marker is not on a line of its own" % n)
                        self.assertEqual(depth, 1, "line %d closes a block that was not opened" % n)
                        depth = 0
                self.assertEqual(depth, 0, "a private block is not closed")

    def test_the_documents_use_no_long_dash_and_no_arrow(self):
        for doc in documents():
            text = doc.read_text(encoding="utf-8")
            with self.subTest(document=doc.relative_to(ROOT).as_posix()):
                for glyph in ("\u2014", "\u2013", "\u2192", "\u21d2", "=>"):
                    self.assertNotIn(glyph, text)
                # "->" typed as an arrow; the end of an HTML comment ("-->") is not one.
                self.assertIsNone(TYPED_ARROW.search(text), "a typed arrow")

    def test_claude_code_reads_the_manual(self):
        """CLAUDE.md, where it is kept, imports the manual, so a Claude Code session gets the same rules."""
        claude = ROOT / "CLAUDE.md"
        if not claude.is_file():
            self.skipTest("this copy carries no CLAUDE.md")
        self.assertIn("@AGENTS.md", claude.read_text(encoding="utf-8").split())


class Extraction(unittest.TestCase):
    """The rules above read paths and commands out of prose, so the reading itself is checked."""

    def test_a_path_is_named_and_a_pattern_or_address_is_not(self):
        self.assertEqual(named_path("harvest/refresh.py"), "harvest/refresh.py")
        self.assertEqual(named_path("notes/"), "notes")
        self.assertEqual(named_path("STATUS.md"), "STATUS.md")
        self.assertEqual(named_path("notes/UPDATE.md"), "notes/UPDATE.md")
        self.assertEqual(named_path("harvest/fulltext.py all"), "harvest/fulltext.py")
        self.assertEqual(named_path("site/publish.py --check"), "site/publish.py")
        for span in ("DIR/manifest.json", "vYYYY.MM", "data/read/cases_read_DATE.jsonl", "<name>.<pid>.partial",
                     "staas.fund/myo", "https://example.org/a.md", "~/x/y.py", "tier == \"core\"", "myo-refresh-*",
                     "OPENALEX_API_KEY", "--dry-run", ".git/index.lock", "python site/build.py"):
            with self.subTest(span=span):
                self.assertIsNone(named_path(span))

    def test_the_end_of_a_comment_is_not_an_arrow(self):
        self.assertIsNone(TYPED_ARROW.search("<!-- private:end -->"))
        self.assertIsNotNone(TYPED_ARROW.search("build -> check"))

    def test_commands_are_read_from_spans_and_code_blocks(self):
        text = ("Run `python site/build.py --serve`.\n\n```\npython -u harvest/refresh.py --dry-run   # a comment\n"
                "python -m unittest discover -s tests -t . -q\n```\n")
        self.assertEqual([t for _, t in commands(text)], ["site/build.py", "harvest/refresh.py", "tests"])


if __name__ == "__main__":
    unittest.main()

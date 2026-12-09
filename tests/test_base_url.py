"""Whoever hosts a copy of the site at another address sets MYO_BASE_URL, and the pages follow it.

site/content.py reads the address once, when it is imported, so each build here runs as a process of its
own, into a temporary folder: with the variable unset, with it set to the default address, and with it set
to another one. The default build must be the same, byte for byte, either way.
"""

import filecmp
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT

DEFAULT = "https://staas.fund/myoepithelial-carcinoma/"
OTHER = "https://example.org/research/myo/"
SLUG = "myoepithelial-carcinoma"
# Builds the site into the folder given as the first argument, from the repository's own catalog.
DRIVER = """import sys
from pathlib import Path
sys.path.insert(0, %r)
import build
build.DIST = Path(sys.argv[1])
build.OUT = build.DIST / build.SLUG
build.build()
""" % str(ROOT / "site")


def build_at(folder: Path, base_url: str | None) -> Path:
    env = {k: v for k, v in os.environ.items() if k != "MYO_BASE_URL"}
    if base_url is not None:
        env["MYO_BASE_URL"] = base_url
    run = subprocess.run([sys.executable, "-c", DRIVER, str(folder)], env=env, capture_output=True, text=True,
                         stdin=subprocess.DEVNULL)
    if run.returncode != 0:
        raise AssertionError("the build failed:\n" + (run.stderr or run.stdout)[-2000:])
    return folder


def differences(a: Path, b: Path) -> list[str]:
    cmp = filecmp.dircmp(a, b)
    found = [str(a / x) for x in cmp.left_only + cmp.right_only + cmp.funny_files]
    found += [str(a / x) for x in filecmp.cmpfiles(a, b, cmp.common_files, shallow=False)[1]]
    for d in cmp.common_dirs:
        found += differences(a / d, b / d)
    return found


class BaseAddress(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="myo-tests-base-"))
        cls.unset = build_at(cls.tmp / "unset", None)
        cls.default = build_at(cls.tmp / "default", DEFAULT)
        cls.other = build_at(cls.tmp / "other", OTHER)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def pages(self, dist: Path) -> list[Path]:
        return sorted((dist / SLUG).rglob("index.html"))

    def test_default_build_is_unchanged(self):
        self.assertEqual(differences(self.unset, self.default), [])
        self.assertTrue(self.pages(self.unset))

    def test_another_base_address_reaches_canonical_sitemap_feed_and_share_tags(self):
        out = self.other / SLUG
        pages = self.pages(self.other)
        self.assertGreater(len(pages), 20)
        for page in pages:
            text = page.read_text(encoding="utf-8")
            rel = page.relative_to(out).parent.as_posix()
            with self.subTest(page=rel):
                expected = OTHER if rel == "." else OTHER + rel + "/"
                self.assertIn('<link rel="canonical" href="%s">' % expected, text)
                self.assertIn('<meta property="og:url" content="%s">' % expected, text)
                self.assertRegex(text, r'<meta property="og:image" content="%sstatic/[\w.-]+\.png">' % re.escape(OTHER))
        sitemap = (out / "sitemap.xml").read_text(encoding="utf-8")
        locations = re.findall(r"<loc>([^<]+)</loc>", sitemap)
        self.assertGreater(len(locations), 20)
        self.assertTrue(all(loc.startswith(OTHER) for loc in locations), locations[:5])
        feed = (out / "feed.xml").read_text(encoding="utf-8")
        self.assertIn(OTHER, feed)
        # No page, sitemap or feed of this build names the default address. The staleness note and the
        # links to the public record point at the record itself, wherever the site is.
        for path in pages + [out / "sitemap.xml", out / "feed.xml", self.other / "robots.txt"]:
            with self.subTest(file=path.relative_to(self.other).as_posix()):
                self.assertNotIn(DEFAULT, path.read_text(encoding="utf-8"))
        main = (out / "index.html").read_text(encoding="utf-8")
        self.assertRegex(main, r'<p class="stale-note"[^>]*hidden>.*href="https://github\.com/agilepeter/myoepithelial-carcinoma"')
        self.assertIn('"publisher": {"@type": "Organization", "name": "StaaS Fund", "url": "https://example.org/"}',
                      main.replace("\n", ""))

    def test_relative_links_still_resolve(self):
        """Links inside the site are relative, so they reach the same files at any address: every href
        and src that is not an address of its own leads to a file of the build."""
        out = self.other / SLUG
        checked = 0
        for page in self.pages(self.other):
            for ref in re.findall(r'(?:href|src)="([^"#?]+)', page.read_text(encoding="utf-8")):
                if ref.startswith(("http://", "https://", "mailto:", "data:", "//")):
                    continue
                checked += 1
                target = (page.parent / ref).resolve()
                if ref.endswith("/") or target.is_dir():
                    target = target / "index.html"
                with self.subTest(page=page.relative_to(out).as_posix(), link=ref):
                    self.assertTrue(target.is_file(), "%s does not lead to a file of the build" % ref)
                    self.assertIn(out.resolve(), target.parents)
        self.assertGreater(checked, 100)


class RefusedAddresses(unittest.TestCase):

    def test_an_address_without_a_host_or_a_closing_slash_is_refused(self):
        for value in ("https:///", "https:///myo/", "https://example.org/myo", "example.org/myo/", "ftp://example.org/"):
            with self.subTest(MYO_BASE_URL=value):
                env = dict(os.environ, MYO_BASE_URL=value)
                run = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import content"
                                      % str(ROOT / "site")], env=env, capture_output=True, text=True,
                                     stdin=subprocess.DEVNULL)
                self.assertEqual(run.returncode, 1)
                self.assertIn("MYO_BASE_URL must be a full address with a host", run.stderr)


if __name__ == "__main__":
    unittest.main()

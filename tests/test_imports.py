"""Every script in harvest/ and site/ imports, with only what this folder holds.

The public record carries a chosen list of scripts. A script whose import was left off that list would
fail the first time someone ran it there, so each one is imported here, in a process of its own (some read
their surroundings when imported), from the folder the tests run in.
"""

import subprocess
import sys
import unittest

from tests.helpers import ROOT

# Imports one module, with harvest/ and site/ on the path as the scripts set it for themselves.
DRIVER = """import importlib, sys
sys.path[:0] = [%r, %r]
importlib.import_module(sys.argv[1])
""" % (str(ROOT / "harvest"), str(ROOT / "site"))


class Imports(unittest.TestCase):

    def test_every_script_imports(self):
        scripts = sorted(list((ROOT / "harvest").glob("*.py")) + list((ROOT / "site").glob("*.py")))
        self.assertGreater(len(scripts), 15)
        for script in scripts:
            with self.subTest(script=script.relative_to(ROOT).as_posix()):
                run = subprocess.run([sys.executable, "-c", DRIVER, script.stem], cwd=ROOT, capture_output=True,
                                     text=True, stdin=subprocess.DEVNULL)
                self.assertEqual(run.returncode, 0, run.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()

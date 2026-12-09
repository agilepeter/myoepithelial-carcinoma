"""site/indexnow.py tells search engines about the live address only, the one its key belongs to.

With MYO_BASE_URL set, or pages built for any other address, it would send a sitemap of another host under
staas.fund's key, so it stops first. An address that is not https stops it with a message, not a crash.
Nothing here reaches the network: every case stops before the first request.
"""

import contextlib
import io
import os
import unittest
from unittest import mock

import tests.helpers  # noqa: F401  (puts site/ on the path)
import indexnow  # noqa: E402


def stopped(argv=("--dry-run",)):
    with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(indexnow, "fetch", side_effect=AssertionError):
        try:
            indexnow.main(list(argv))
        except SystemExit as stop:
            return str(stop)
    return None


class LiveAddressOnly(unittest.TestCase):

    def setUp(self):
        # Whatever the shell running the tests has set: each test starts from the live address, with
        # MYO_BASE_URL unset, and sets what it tests.
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("MYO_BASE_URL", None)
        address = mock.patch.object(indexnow.B.C, "BASE_URL", indexnow.B.C.LIVE_BASE_URL)
        address.start()
        self.addCleanup(address.stop)

    def test_the_live_host_is_taken_from_the_live_address(self):
        self.assertEqual(indexnow.live_host(), indexnow.B.C.LIVE_BASE_URL.split("/")[2])

    def test_it_stops_when_myo_base_url_is_set(self):
        with mock.patch.dict("os.environ", {"MYO_BASE_URL": "https://example.org/myo/"}):
            self.assertIn("MYO_BASE_URL is set", stopped() or "")

    def test_it_stops_when_the_pages_are_built_for_another_address(self):
        with mock.patch.object(indexnow.B.C, "BASE_URL", "https://example.org/myo/"):
            self.assertIn("not the live address", stopped() or "")

    def test_an_address_that_is_not_https_stops_it_cleanly(self):
        with mock.patch.object(indexnow.B.C, "BASE_URL", "http://example.org/myo/"), \
                mock.patch.object(indexnow.B.C, "LIVE_BASE_URL", "http://example.org/myo/"):
            self.assertIn("needs an https address", stopped() or "")


if __name__ == "__main__":
    unittest.main()

"""Checks of which pages may act for the person who is logged in."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.request_origin import same_origin  # noqa: E402


class OriginTests(unittest.TestCase):
    def test_own_pages(self):
        for headers in (
            {"host": "hpc.example.com"},
            {"host": "hpc.example.com:8000", "origin": "http://hpc.example.com:8000"},
            {"host": "HPC.example.com", "origin": "https://hpc.example.com"},
            {"host": "[2001:db8::1]:8000", "origin": "http://[2001:db8::1]:8000"},
            {"host": "127.0.0.1:8000", "x-forwarded-host": "hpc.example.com", "origin": "https://hpc.example.com"},
            {"host": "127.0.0.1:8000", "sec-fetch-site": "same-origin", "origin": "https://hpc.example.com"},
            {"host": "hpc.example.com", "sec-fetch-site": "none"},
        ):
            self.assertTrue(same_origin(headers), headers)

    def test_other_pages(self):
        for origin in ("http://hpc.example.com:9999", "http://hpc.example.com", "https://evil.example.com", "null", "http://hpc.example.com:8000.evil.com"):
            self.assertFalse(same_origin({"host": "hpc.example.com:8000", "origin": origin}), origin)

    def test_the_browser_has_the_last_word(self):
        for site in ("same-site", "cross-site"):
            self.assertFalse(same_origin({"host": "hpc.example.com", "origin": "https://hpc.example.com", "sec-fetch-site": site}))


if __name__ == "__main__":
    unittest.main()

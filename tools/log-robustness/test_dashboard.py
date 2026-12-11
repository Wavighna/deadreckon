"""The dashboard shows hand-checked numbers, says what they are not, and loads nothing from outside.

These were written with dashboard.py, so they are not independent of it. test_robustness.py is.
"""
import re
import sys
import unittest
from html import unescape
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import dashboard  # noqa: E402
import robustness  # noqa: E402

RESULT = robustness.analyse(*robustness.load(robustness.DATA))
PAGE = dashboard.render(RESULT)


def words(html):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<(style|script)>.*?</\1>", " ", html, flags=re.S)))).strip()


class Dashboard(unittest.TestCase):
    def view(self, name):
        return words(re.search(f'<div data-view="{name}"[^>]*>(.*?)(?=<div data-view=|<p class="soft">Retuned)', PAGE, re.S).group(1))

    def test_nothing_is_loaded_from_outside(self):
        for pattern in (r"https?:", r"\bsrc=", r"\bhref=", r"<link", r"@import", r"url\(", r"\bfetch\(", r"XMLHttpRequest"):
            self.assertIsNone(re.search(pattern, PAGE), pattern)

    def test_leave_one_out_by_hand(self):
        accepted = self.view("accepted30")
        # (25.08 + 7.23)/2 = 16.155, (25.54 + 7.23)/2 = 16.385, (25.54 + 25.08)/2 = 25.31
        for row in ("All in this group 20.11 m 25.08 m", "without 88a2456e 13.24 to 15.16 m 16.16 m",
                    "without c691c7f9 13.24 to 15.16 m 16.39 m", "without f9399258 25.30 to 25.32 m 25.31 m"):
            self.assertIn(row, accepted)
        # Without e2a04d76 the ten accepted windows are left. Their published median is 20.11, to the nearest 0.01.
        self.assertIn("without e2a04d76 20.10 to 20.12 m 25.08 m", self.view("all30"))

    def test_redraw_shares_by_hand(self):
        text = words(PAGE)
        # 3^4 = 81 of 4^4 = 256. Without e2a04d76 the most is 83/994 = 8.35%, from four copies of c691c7f9.
        self.assertIn("e2a04d76 is absent from 81 of them, 31.6%. Those draws reject at most 8.4% of fixes.", text)
        # With e2a04d76 once the least is three copies of 88a2456e: (781 + 18)/(837 + 7728) = 9.33%.
        self.assertIn("Every other draw rejects at least 9.3%.", text)

    def test_share_just_below_one_is_not_shown_as_certain(self):
        self.assertEqual([dashboard.percent(x) for x in (1 - 2 / 4096, 1 - 2 / 1024, 1, 0)], ["99.95%", "99.8%", "100.0%", "0.0%"])

    def test_page_says_what_it_is_not(self):
        text = words(PAGE)
        for phrase in ("Independence between recordings is assumed, not shown.", "Nothing here is evidence of safety in flight.",
                       "It does not give a population confidence interval.", "Bounds rest on ranks by size and carry no time order.",
                       *RESULT["limits"], *(f["detail"] for f in RESULT["flags"])):
            self.assertIn(re.sub(r"\s+", " ", phrase), text)


if __name__ == "__main__":
    unittest.main()

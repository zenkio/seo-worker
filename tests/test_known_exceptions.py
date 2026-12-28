import unittest
from seo_worker.core import Page, audit


def noindex_page(url):
    return Page(url, 200, url, 1, title="T "+url, description="D "+url, canonical=url, robots="noindex",
                headings=[(1, "H")], text="body", links=["https://example.com/"])


class KnownExceptionTests(unittest.TestCase):
    def run_audit(self, exceptions, url="https://example.com/home/"):
        home = Page("https://example.com/", 200, "https://example.com/", 1, title="Home", description="d",
                    canonical="https://example.com/", headings=[(1, "H")], text="b", links=[url])
        cfg = {"site": {"url": "https://example.com/"}}
        if exceptions is not None:
            cfg["known_exceptions"] = exceptions
        return [(i["url"], i["category"]) for i in audit([home, noindex_page(url)], cfg)]

    def test_matching_exception_suppresses_noindex(self):
        out = self.run_audit([{"path": "/home/", "category": "indexing", "reason": "x"}])
        self.assertNotIn(("https://example.com/home/", "indexing"), out)

    def test_no_exception_still_flags(self):
        self.assertIn(("https://example.com/home/", "indexing"), self.run_audit(None))

    def test_non_matching_path_or_category_still_flagged(self):
        for exc in ({"path": "/other/", "category": "indexing"}, {"path": "/home", "category": "indexing"},
                    {"path": "/home/", "category": "metadata"}):
            self.assertIn(("https://example.com/home/", "indexing"), self.run_audit([exc]), exc)

    def test_other_pages_and_categories_unchanged(self):
        out = self.run_audit([{"path": "/home/", "category": "indexing"}], url="https://example.com/x/")
        self.assertIn(("https://example.com/x/", "indexing"), out)

    def test_malformed_entries_ignored(self):
        bad = [None, "str", 5, [], {}, {"path": "/home/"}, {"category": "indexing"}, {"path": 1, "category": "indexing"},
               {"path": "", "category": ""}]
        self.assertIn(("https://example.com/home/", "indexing"), self.run_audit(bad))
        self.assertIn(("https://example.com/home/", "indexing"), self.run_audit("not a list"))
        self.assertIn(("https://example.com/home/", "indexing"), self.run_audit({"path": "/home/"}))


if __name__ == "__main__":
    unittest.main()

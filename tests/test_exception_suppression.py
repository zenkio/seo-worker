import unittest
from datetime import date
from seo_worker.core import Page, audit_detailed, exception_review_issues, run_state

U = "https://example.com/memory/q1/"
EXC = [{"path": "/memory/q1/", "category": "indexing", "reason": "x", "review_by": "2027-02-01"}]


def home(links=(U,)):
    return Page("https://example.com/", 200, "https://example.com/", 1, title="Home", description="Home desc",
                canonical="https://example.com/", headings=[(1, "H")], text="b", links=list(links))


def exc_page(**kw):
    base = dict(title="T" * 70, description="Same desc", canonical=U, robots="noindex", headings=[(1, "H")], text="b",
                links=["https://example.com/"])
    base.update(kw)
    status = base.pop("status", 200)
    return Page(U, status, U, 1, **base)


def run(pages, exceptions=EXC):
    other = Page("https://example.com/o/", 200, "https://example.com/o/", 1, title="O", description="Same desc",
                 canonical="https://example.com/o/", headings=[(1, "H")], text="b", links=["https://example.com/"])
    cfg = {"site": {"url": "https://example.com/"}, "known_exceptions": exceptions}
    a, s = audit_detailed([home(), other] + pages, cfg)
    return [(i["url"], i["category"], i["message"]) for i in a], [(i["url"], i["category"], i["message"]) for i in s]


class SuppressionTests(unittest.TestCase):
    def test_metadata_on_noindex_exception_page_is_suppressed_and_counted(self):
        a, s = run([exc_page()])
        self.assertFalse([x for x in a if x[0] == U], a)
        msgs = " ".join(m for _, c, m in s if c == "metadata")
        self.assertIn("Title is 70", msgs)
        self.assertIn("Duplicate meta description", msgs)
        self.assertTrue(all(x[0] == U for x in s))

    def test_metadata_on_other_pages_still_actionable(self):
        a, _ = run([exc_page()], exceptions=[])
        self.assertTrue([x for x in a if x[0] == U and x[1] == "metadata"])

    def test_missing_title_description_suppressed(self):
        a, s = run([exc_page(title="", description="")])
        self.assertFalse([x for x in a if x[0] == U and x[1] == "metadata"])
        self.assertEqual(2, len([x for x in s if x[1] == "metadata"]))

    def test_server_error_on_exception_page_still_reported(self):
        a, _ = run([exc_page(status=503, title="", description="", robots="")])
        self.assertIn((U, "http", "Page returned HTTP 503"), a)

    def test_not_found_and_broken_link_still_reported(self):
        a, _ = run([exc_page(status=404, title="", description="", robots="")])
        self.assertTrue([x for x in a if x[0] == U and x[1] == "http"])
        a2, _ = run([exc_page(links=["https://example.com/gone/"]),
                     Page("https://example.com/gone/", 404, "https://example.com/gone/", 1)])
        self.assertTrue([x for x in a2 if x[0] == U and x[1] == "broken_link"])

    def test_missing_or_bad_canonical_still_reported(self):
        a, _ = run([exc_page(canonical="")])
        self.assertTrue([x for x in a if x[0] == U and x[1] == "canonical"])
        a2, _ = run([exc_page(canonical="https://other.example.org/x/")])
        self.assertTrue([x for x in a2 if x[0] == U and x[1] == "canonical"])

    def test_robots_block_still_reported(self):
        a, _ = run([exc_page(status=0, error="blocked by robots.txt", title="", description="", robots="")])
        self.assertTrue([x for x in a if x[0] == U and x[1] == "fetch"])

    def test_exception_page_becoming_indexable_is_reported_and_metadata_not_suppressed(self):
        a, s = run([exc_page(robots="")])
        self.assertIn((U, "indexing", "Known-exception page is no longer noindex (unexpected index change)"), a)
        self.assertTrue([x for x in a if x[0] == U and x[1] == "metadata"])
        self.assertFalse([x for x in s if x[1] == "metadata"])

    def test_review_by_overdue_is_actionable(self):
        cfg = {"known_exceptions": EXC}
        self.assertEqual([], exception_review_issues(cfg, "https://example.com/", today=date(2027, 2, 1)))
        late = exception_review_issues(cfg, "https://example.com/", today=date(2027, 2, 2))
        self.assertEqual("exception_review", late[0]["category"])
        bad = exception_review_issues({"known_exceptions": [{**EXC[0], "review_by": "soon"}]}, "https://example.com/")
        self.assertIn("invalid", bad[0]["message"])


class RunStateTests(unittest.TestCase):
    def test_states(self):
        ok = Page("https://example.com/", 200, "https://example.com/", 1)
        bad = Page("https://example.com/", 0, "https://example.com/", 0, error="timeout")
        err = Page("https://example.com/", 503, "https://example.com/", 0)
        self.assertEqual("SUCCESS", run_state([ok], 0))
        self.assertEqual("SUCCESS_WITH_FINDINGS", run_state([ok], 3))
        self.assertEqual("BLOCKED", run_state([], 0))
        self.assertEqual("BLOCKED", run_state([bad], 1))
        self.assertEqual("BLOCKED", run_state([err], 0))

    def test_failed_stale_status_file(self):
        import json, tempfile
        from pathlib import Path
        from seo_worker.core import write_failure_status
        with tempfile.TemporaryDirectory() as d:
            st = write_failure_status(Path(d), Path("site.yml"), RuntimeError("boom"))
            on_disk = json.loads((Path(d) / "status.json").read_text())
        self.assertEqual("FAILED-STALE", on_disk["state"])
        self.assertIsNone(on_disk["actionable_findings"])
        self.assertEqual(st, on_disk)


if __name__ == "__main__":
    unittest.main()

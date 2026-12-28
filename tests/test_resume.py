import unittest
from unittest import mock

import seo_worker.core as core
from seo_worker.core import (MAX_RESUME_ATTEMPTS, Page, PoliteFetcher, RawResponse, audit,
                             discover_urls, parse_sitemap_locs)


class FakeServer:
    """Mock urlopen: serves `data`, cutting each response at `chunk` bytes. Honours Range unless
    ignore_range. clean=True ends short without IncompleteRead (Content-Length stays full)."""

    def __init__(self, data, chunk, clean=False, ignore_range=False, ctype="text/html"):
        self.data, self.chunk, self.clean, self.ignore_range, self.ctype = data, chunk, clean, ignore_range, ctype
        self.ranges = []

    def __call__(self, req, timeout=None):
        import http.client
        rng = req.headers.get("Range")
        self.ranges.append(rng)
        start = int(rng.split("=")[1].rstrip("-")) if rng and not self.ignore_range else 0
        part = self.data[start:]
        total = len(self.data)
        headers = {"Content-Type": self.ctype, "Content-Length": str(len(part))}
        status = 200
        if start:
            status = 206
            headers["Content-Range"] = "bytes %d-%d/%d" % (start, total - 1, total)
        sent = part[:self.chunk]
        clean, url = self.clean, req.full_url

        class Resp:
            def __init__(s): s.status = status; s.headers = headers
            def geturl(s): return url
            def read(s, n):
                if len(sent) < len(part) and not clean:
                    raise http.client.IncompleteRead(sent[:n], len(part) - len(sent))
                return sent[:n]
            def __enter__(s): return s
            def __exit__(s, *a): return False
        return Resp()


PAGE = ("<html><head><title>Full Title</title><meta name='description' content='d'>"
        "<link rel='canonical' href='https://x.test/'></head><body><h1>Hi</h1>"
        "<style>" + "a{}" * 400 + "</style><a href='/about'>about</a><p>body text</p></body></html>").encode()


def fetch(server, delay=0):
    f = PoliteFetcher("ua", delay, 5, respect_robots=False, curl_fallback=False)
    with mock.patch("urllib.request.urlopen", server):
        return f.fetch("https://x.test/")


class ResumeTests(unittest.TestCase):
    def test_range_resume_assembles_full_body(self):
        server = FakeServer(PAGE, chunk=300)
        page = fetch(server)
        self.assertFalse(page.truncated)
        self.assertEqual(page.title, "Full Title")
        self.assertIn("https://x.test/about", page.links)
        self.assertEqual(page.error, "")
        self.assertIsNone(server.ranges[0])
        self.assertEqual(server.ranges[1], "bytes=300-")
        self.assertEqual(server.ranges[2], "bytes=600-")

    def test_clean_short_read_resumed_via_total(self):
        server = FakeServer(PAGE, chunk=500, clean=True)
        page = fetch(server)
        self.assertFalse(page.truncated)
        self.assertEqual(page.title, "Full Title")
        self.assertGreater(len(server.ranges), 1)

    def test_still_truncated_after_max_attempts(self):
        server = FakeServer(PAGE, chunk=10)
        page = fetch(server)
        self.assertTrue(page.truncated)
        self.assertIn("truncated", page.error)
        self.assertEqual(len(server.ranges), 1 + MAX_RESUME_ATTEMPTS)

    def test_range_ignored_retries_up_to_max_keeping_body(self):
        server = FakeServer(PAGE, chunk=300, ignore_range=True)
        page = fetch(server)
        self.assertTrue(page.truncated)
        self.assertEqual(len(server.ranges), 1 + MAX_RESUME_ATTEMPTS)

    def test_delay_respected_between_resumes(self):
        server = FakeServer(PAGE, chunk=400)
        f = PoliteFetcher("ua", 0.5, 5, respect_robots=False, curl_fallback=False)
        with mock.patch("urllib.request.urlopen", server), mock.patch("time.sleep") as sl:
            f.fetch("https://x.test/")
        self.assertGreaterEqual(sl.call_count, 1)

    def test_body_capped(self):
        server = FakeServer(b"<title>T</title>" + b"x" * 5000, chunk=1000)
        with mock.patch.object(core, "MAX_BODY_BYTES", 2500):
            page = fetch(server)
        self.assertFalse(page.truncated)
        self.assertEqual(page.title, "T")


class TruncatedAuditTests(unittest.TestCase):
    cfg = {"site": {"url": "https://x.test/"}}

    def test_no_metadata_false_alarms(self):
        pg = Page("https://x.test/", 200, "https://x.test/", 1, truncated=True, error="truncated read", content_type="text/html")
        self.assertEqual([(i["severity"], i["category"]) for i in audit([pg], self.cfg)], [("low", "fetch")])

    def test_status_and_redirect_checks_still_apply(self):
        pg = Page("https://x.test/a", 200, "https://x.test/b", 1, truncated=True, content_type="text/html")
        self.assertEqual({i["category"] for i in audit([pg], self.cfg)}, {"redirect", "fetch"})


class SitemapPartialTests(unittest.TestCase):
    def test_partial_xml_falls_back_to_loc_regex(self):
        body = b'<?xml version="1.0"?><urlset><url><loc>https://x.test/a?x=1&amp;y=2</loc></url><url><loc> https://x.test/b </loc></url><url><loc>https://x.test/c'
        self.assertEqual(parse_sitemap_locs(body), ["https://x.test/a?x=1&y=2", "https://x.test/b"])

    def test_valid_xml_parsed_normally(self):
        body = b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://x.test/a</loc></url></urlset>'
        self.assertEqual(parse_sitemap_locs(body), ["https://x.test/a"])

    def test_discover_uses_truncated_sitemap(self):
        class RP:
            def site_maps(self): return ["https://x.test/sitemap.xml"]

        class F:
            user_agent = "ua"; timeout = 5
            _robots = {"https://x.test": RP()}
            def fetch_raw(self, url, accept=""):
                return RawResponse(200, url, "application/xml", b"<urlset><url><loc>https://x.test/s1</loc></url><url><loc>https://x.test/s2</loc></url><url><loc>https://x.t", True)
            def fetch(self, url):
                return Page(url, 200, url, 1, "T", content_type="text/html")
        self.assertEqual(discover_urls("https://x.test/", F(), 10), ["https://x.test/", "https://x.test/s1", "https://x.test/s2"])


class _Resp:
    def __init__(s, url, status, headers, read): s.url, s.status, s.headers, s._read = url, status, headers, read
    def geturl(s): return s.url
    def read(s, n): return s._read(n)
    def __enter__(s): return s
    def __exit__(s, *a): return False


class Packet3Tests(unittest.TestCase):
    def test_resume_has_range_and_no_accept(self):
        seen = []

        class Spy(FakeServer):
            def __call__(s, req, timeout=None):
                seen.append(dict(req.headers))
                return super().__call__(req, timeout)
        page = fetch(Spy(PAGE, chunk=300))
        self.assertFalse(page.truncated)
        self.assertIn("Accept", seen[0])
        self.assertGreater(len(seen), 1)
        for h in seen[1:]:
            self.assertIn("Range", h)
            self.assertNotIn("Accept", h)

    def test_empty_partial_then_fresh_get_succeeds(self):
        import http.client
        calls = []
        inner = FakeServer(PAGE, chunk=10**6)

        def boom(n): raise http.client.IncompleteRead(b"", None)

        def server(req, timeout=None):
            calls.append(dict(req.headers))
            if len(calls) == 1:
                return _Resp(req.full_url, 200, {"Content-Type": "text/html"}, boom)
            return inner(req, timeout)
        page = fetch(server)
        self.assertFalse(page.truncated)
        self.assertEqual(page.title, "Full Title")
        self.assertNotIn("Range", calls[1])
        self.assertNotIn("Accept", calls[1])

    def test_200_ignore_then_206_resume(self):
        import http.client
        calls = []
        inner = FakeServer(PAGE, chunk=10**6)

        def server(req, timeout=None):
            calls.append(dict(req.headers))
            if len(calls) <= 2:  # initial + first resume: truncated 200s (Range ignored), second longer
                cut = 200 * len(calls)
                def rd(n): raise http.client.IncompleteRead(PAGE[:cut], len(PAGE) - cut)
                return _Resp(req.full_url, 200, {"Content-Type": "text/html", "Content-Length": str(len(PAGE))}, rd)
            return inner(req, timeout)
        page = fetch(server)
        self.assertFalse(page.truncated)
        self.assertEqual(page.title, "Full Title")
        self.assertEqual(calls[2]["Range"], "bytes=400-")

    def test_exception_during_resume_keeps_trying(self):
        inner = FakeServer(PAGE, chunk=300)
        n = []

        def server(req, timeout=None):
            n.append(1)
            if len(n) == 2: raise OSError("boom")
            return inner(req, timeout)
        self.assertFalse(fetch(server).truncated)

    def test_fetch_cache_hit_makes_no_request(self):
        server = FakeServer(PAGE, chunk=10**6)
        f = PoliteFetcher("ua", 0, 5, respect_robots=False, curl_fallback=False)
        with mock.patch("urllib.request.urlopen", server):
            a = f.fetch("https://x.test/")
            b = f.fetch("https://x.test/")
        self.assertIs(a, b)
        self.assertEqual(len(server.ranges), 1)


if __name__ == "__main__":
    unittest.main()

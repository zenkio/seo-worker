import http.client
import subprocess
import unittest
from unittest import mock

import seo_worker.core as core
from seo_worker.core import Page, PoliteFetcher, audit, valid_fetch_url

URL = "https://x.test/page"
HTML = b"<html><head><title>Full</title></head><body><p>hello</p></body></html>"


def curl_out(body=HTML, code=200, final=URL, ctype="text/html; charset=utf-8"):
    return body + core.CURL_MARKER + ("%d\t%s\t%s" % (code, final, ctype)).encode()


def completed(stdout, returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=b"")


def truncating_urlopen(req, timeout=None):
    class Resp:
        status = 200; headers = {"Content-Type": "text/html"}
        def geturl(s): return req.full_url
        def read(s, n): raise http.client.IncompleteRead(b"<title>Par", 50)
        def __enter__(s): return s
        def __exit__(s, *a): return False
    return Resp()


def failing_urlopen(req, timeout=None):
    raise OSError("connection closed")


def make(**kw):
    return PoliteFetcher("test-agent/1.0", 0, 5, respect_robots=False, **kw)


class CurlFallbackTests(unittest.TestCase):
    def run_fetch(self, urlopen, run=None, which="/usr/bin/curl"):
        run = run or mock.Mock(return_value=completed(curl_out()))
        f = make()
        with mock.patch("urllib.request.urlopen", urlopen), \
                mock.patch("shutil.which", return_value=which) as w, \
                mock.patch("subprocess.run", run):
            page = f.fetch(URL)
        return page, run, w

    def check_argv(self, run):
        run.assert_called()
        argv = run.call_args[0][0]
        kwargs = run.call_args[1]
        self.assertIsInstance(argv, list)
        self.assertFalse(kwargs.get("shell", False))
        self.assertEqual(argv[0], "/usr/bin/curl")
        self.assertEqual(argv[1], "-q")  # -q must be first: no curlrc
        self.assertEqual(argv[-2:], ["--", URL])
        self.assertEqual(argv.count("--"), 1)
        self.assertEqual(argv[argv.index("-A") + 1], "test-agent/1.0")
        self.assertIn("--max-filesize", argv)
        self.assertIn("--compressed", argv)
        self.assertIn("-L", argv)

    def test_curl_used_on_urllib_truncation(self):
        page, run, _ = self.run_fetch(truncating_urlopen)
        self.assertEqual(run.call_count, 1)
        self.check_argv(run)
        self.assertEqual(page.status, 200)
        self.assertEqual(page.title, "Full")
        self.assertFalse(page.truncated)

    def test_curl_used_on_status_zero_error(self):
        page, run, _ = self.run_fetch(failing_urlopen)
        self.assertEqual(run.call_count, 1)
        self.check_argv(run)
        self.assertEqual(page.status, 200)
        self.assertEqual(page.title, "Full")

    def test_curl_captures_final_url_after_redirect(self):
        run = mock.Mock(return_value=completed(curl_out(final="https://x.test/final")))
        page, _, _ = self.run_fetch(failing_urlopen, run)
        self.assertEqual(page.final_url, "https://x.test/final")

    def test_curl_not_called_when_urllib_succeeds(self):
        def ok(req, timeout=None):
            class Resp:
                status = 200; headers = {"Content-Type": "text/html", "Content-Length": str(len(HTML))}
                def geturl(s): return req.full_url
                def read(s, n): return HTML
                def __enter__(s): return s
                def __exit__(s, *a): return False
            return Resp()
        page, run, _ = self.run_fetch(ok)
        run.assert_not_called()
        self.assertEqual(page.title, "Full")

    def test_curl_absent_keeps_urllib_result(self):
        page, run, w = self.run_fetch(failing_urlopen, which=None)
        w.assert_called()
        run.assert_not_called()
        self.assertEqual(page.status, 0)
        self.assertIn("connection closed", page.error)

    def test_curl_absent_keeps_truncated_urllib_body(self):
        page, run, _ = self.run_fetch(truncating_urlopen, which=None)
        run.assert_not_called()
        self.assertEqual(page.status, 200)
        self.assertTrue(page.truncated)

    def test_curl_failure_keeps_urllib_result(self):
        run = mock.Mock(return_value=completed(b"", returncode=7))
        page, _, _ = self.run_fetch(failing_urlopen, run)
        self.assertEqual(page.status, 0)

    def test_curl_subprocess_exception_keeps_urllib_result(self):
        run = mock.Mock(side_effect=subprocess.TimeoutExpired("curl", 1))
        page, _, _ = self.run_fetch(failing_urlopen, run)
        self.assertEqual(page.status, 0)

    def test_curl_status_zero_output_is_not_trusted(self):
        run = mock.Mock(return_value=completed(curl_out(body=b"", code=0, final="")))
        page, _, _ = self.run_fetch(failing_urlopen, run)
        self.assertEqual(page.status, 0)

    def test_curl_fallback_can_be_disabled(self):
        f = make(curl_fallback=False)
        with mock.patch("urllib.request.urlopen", failing_urlopen), \
                mock.patch("shutil.which", return_value="/usr/bin/curl"), \
                mock.patch("subprocess.run") as run:
            page = f.fetch(URL)
        run.assert_not_called()
        self.assertEqual(page.status, 0)

    def test_unsafe_url_never_reaches_subprocess(self):
        f = make()
        with mock.patch("shutil.which", return_value="/usr/bin/curl"), mock.patch("subprocess.run") as run:
            self.assertIsNone(f._curl_fetch("-o/tmp/x", "*/*"))
            self.assertIsNone(f._curl_fetch("file:///etc/passwd", "*/*"))
        run.assert_not_called()


class ValidFetchUrlTests(unittest.TestCase):
    def test_rejects_non_http_schemes(self):
        for u in ("ftp://x.test/a", "file:///etc/passwd", "gopher://x.test/", "javascript:alert(1)", "//x.test/a"):
            self.assertFalse(valid_fetch_url(u), u)

    def test_rejects_dash_leading(self):
        for u in ("-o/tmp/pwn", "--config=/etc/x", "-https://x.test/"):
            self.assertFalse(valid_fetch_url(u), u)

    def test_rejects_whitespace_and_control_chars(self):
        for u in ("https://x.test/a b", " https://x.test/", "https://x.test/\n", "https://x.test/\t",
                  "https://x.test/\x00", "https://x.test/\x7f", "https://x.test/a\r\nHeader: x"):
            self.assertFalse(valid_fetch_url(u), u)

    def test_rejects_empty_and_non_string(self):
        for u in ("", None, 5, b"https://x.test/", "https://"):
            self.assertFalse(valid_fetch_url(u), repr(u))

    def test_accepts_http_and_https(self):
        self.assertTrue(valid_fetch_url("https://x.test/"))
        self.assertTrue(valid_fetch_url("http://x.test:8080/a?b=c#d"))


class StatusZeroAuditTests(unittest.TestCase):
    cfg = {"site": {"url": "https://example.com/"}}

    def test_status_zero_page_is_low_fetch_only(self):
        home = Page("https://example.com/", 200, "https://example.com/", 1, text="body")
        dead = Page("https://example.com/dead", 0, "https://example.com/dead", 1, error="connection closed")
        issues = audit([home, dead], self.cfg)
        mine = [i for i in issues if i["url"] == dead.url]
        self.assertEqual([(i["severity"], i["category"]) for i in mine], [("low", "fetch")])
        self.assertFalse([i for i in issues if i["severity"] == "critical" or i["category"] == "http"])

    def test_link_to_status_zero_page_is_not_broken_link(self):
        home = Page("https://example.com/", 200, "https://example.com/", 1, text="body",
                    links=["https://example.com/dead"])
        dead = Page("https://example.com/dead", 0, "https://example.com/dead", 1, error="timed out")
        issues = audit([home, dead], self.cfg)
        self.assertNotIn("broken_link", {i["category"] for i in issues})

    def test_broken_link_requires_http_error_status(self):
        links = ["https://example.com/gone", "https://example.com/boom", "https://example.com/ok"]
        home = Page("https://example.com/", 200, "https://example.com/", 1, text="body", links=links)
        others = [Page(links[0], 404, links[0], 1), Page(links[1], 500, links[1], 1),
                  Page(links[2], 200, links[2], 1, text="x")]
        issues = audit([home] + others, self.cfg)
        broken = [i for i in issues if i["category"] == "broken_link"]
        self.assertEqual(len(broken), 2)
        self.assertTrue(all(("404" in i["message"] or "500" in i["message"]) for i in broken))
        self.assertTrue(all("ok" not in i["message"] for i in broken))

    def test_http_404_is_still_critical_http(self):
        home = Page("https://example.com/", 200, "https://example.com/", 1, text="body")
        gone = Page("https://example.com/gone", 404, "https://example.com/gone", 1)
        issues = audit([home, gone], self.cfg)
        self.assertIn(("critical", "http"), {(i["severity"], i["category"]) for i in issues if i["url"] == gone.url})

    def test_failed_fetch_end_to_end_yields_status_zero_low_fetch(self):
        f = make()
        with mock.patch("urllib.request.urlopen", failing_urlopen), mock.patch("shutil.which", return_value=None):
            page = f.fetch("https://example.com/dead")
        self.assertEqual(page.status, 0)
        issues = audit([Page("https://example.com/", 200, "https://example.com/", 1, text="b"), page], self.cfg)
        self.assertEqual([(i["severity"], i["category"]) for i in issues if i["url"] == page.url], [("low", "fetch")])


if __name__ == "__main__":
    unittest.main()

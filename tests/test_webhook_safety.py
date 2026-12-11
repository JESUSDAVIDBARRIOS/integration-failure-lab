import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from sandbox import server


class DestinationValidationTests(unittest.TestCase):
    def test_accepts_literal_loopback_addresses(self):
        for url in (
            "http://127.0.0.1:8790/webhook",
            "http://127.42.9.8/webhook",
            "http://[::1]:8790/webhook",
        ):
            with self.subTest(url=url):
                self.assertEqual(server.validate_webhook_destination(url), url)

    def test_rejects_spoofed_or_non_literal_hosts(self):
        for url in (
            "http://127.0.0.1.attacker.test/webhook",
            "http://localhost/webhook",
            "http://2130706433/webhook",
            "https://127.0.0.1/webhook",
            "ftp://127.0.0.1/webhook",
            "http://[::1]extra/webhook",
            "http://127.0.0.1:/webhook",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                server.validate_webhook_destination(url)

    def test_rejects_credentials_even_when_host_is_loopback(self):
        for url in (
            "http://user:pass@127.0.0.1/webhook",
            "http://@127.0.0.1/webhook",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                server.validate_webhook_destination(url)


class RedirectSafetyTests(unittest.TestCase):
    def test_redirect_response_is_not_followed(self):
        class RedirectHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self.send_response(307)
                self.send_header("Location", "http://192.0.2.1/collect")
                self.end_headers()

            def log_message(self, fmt, *args):
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            event = {"id": "evt_test", "type": "test", "data": {}}
            with patch.object(server, "EVENTS", [event]), patch.object(server.STATE, "delivery_log", []):
                server.deliver_events(f"http://127.0.0.1:{httpd.server_port}/webhook", "normal")
                attempts = server.STATE.delivery_log
            self.assertEqual(len(attempts), 3)
            self.assertTrue(all(attempt["status"] == 307 for attempt in attempts))
            self.assertTrue(all(attempt["outcome"] == "failed" for attempt in attempts[-1:]))
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()

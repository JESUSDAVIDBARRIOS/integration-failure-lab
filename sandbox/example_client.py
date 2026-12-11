"""Example integration client: pagination, retries, signed webhook receiver and idempotency."""

import hashlib
import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


BASE = os.getenv("LAB_URL", "http://127.0.0.1:8787")
SECRET = os.getenv("WEBHOOK_SECRET", "local-test-secret")
seen = set()
received = []


def fetch_items(max_attempts=4):
    all_items, page = [], 1
    while page:
        for attempt in range(1, max_attempts + 1):
            try:
                with urlopen(f"{BASE}/api/items?page={page}", timeout=3) as response:
                    data = json.loads(response.read())
                all_items.extend(data["data"])
                page = data["next_page"]
                break
            except HTTPError as exc:
                retry_after = float(exc.headers.get("Retry-After", "0.5"))
                print(f"page {page}: HTTP {exc.code}, retrying in {retry_after:g}s ({attempt}/{max_attempts})")
                if attempt == max_attempts:
                    raise
                time.sleep(retry_after)
            except (URLError, TimeoutError) as exc:
                if attempt == max_attempts:
                    raise
                delay = min(0.25 * 2 ** (attempt - 1), 2)
                print(f"page {page}: {exc}; retrying in {delay:g}s")
                time.sleep(delay)
    return all_items


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        supplied = self.headers.get("X-Webhook-Signature", "").removeprefix("sha256=")
        expected = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(supplied, expected):
            self.send_response(401); self.end_headers(); self.wfile.write(b"invalid signature"); return
        event = json.loads(body)
        if event["id"] in seen:
            self.send_response(200); self.end_headers(); self.wfile.write(b"duplicate ignored"); return
        seen.add(event["id"])
        received.append(event)
        print(f"received {event['id']} ({event['type']})")
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 8790), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("Example webhook receiver: http://127.0.0.1:8790/webhook")
    print("Paginated records:", [row["id"] for row in fetch_items()])
    print("Receiver remains active. Use another terminal to select a webhook scenario and replay:")
    print("  python -m sandbox.cli scenario duplicate-webhook")
    print("  python -m sandbox.cli replay http://127.0.0.1:8790/webhook --wait 2")
    print("Press Ctrl+C to stop the receiver.")
    try:
        while True: time.sleep(1)
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__": main()

"""Dependency-free mock provider API and webhook delivery runner."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import parse_qs, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, build_opener


ROOT = Path(__file__).resolve().parent
ITEMS = json.loads((ROOT / "fixtures" / "items.json").read_text(encoding="utf-8"))
EVENTS = json.loads((ROOT / "fixtures" / "events.json").read_text(encoding="utf-8"))
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "local-test-secret")
SCENARIOS = {
    "normal", "pagination", "rate-limit", "slow", "timeout", "server-error",
    "duplicate-webhook", "out-of-order-webhook", "invalid-signature",
}


class LabState:
    def __init__(self):
        self.lock = threading.RLock()
        self.scenario = "normal"
        self.calls: dict[str, int] = {}
        self.request_log: list[dict] = []
        self.delivery_log: list[dict] = []

    def set_scenario(self, name: str):
        if name not in SCENARIOS:
            raise ValueError(f"Unknown scenario '{name}'. Choose from: {', '.join(sorted(SCENARIOS))}")
        with self.lock:
            self.scenario = name
            self.calls.clear()

    def snapshot(self):
        with self.lock:
            return {"scenario": self.scenario, "requests": list(self.request_log), "deliveries": list(self.delivery_log)}

    def record_request(self, entry):
        with self.lock:
            self.request_log.append(entry)

    def record_delivery(self, entry):
        with self.lock:
            self.delivery_log.append(entry)

    def next_call(self, key):
        with self.lock:
            self.calls[key] = self.calls.get(key, 0) + 1
            return self.calls[key]


STATE = LabState()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def signature(body: bytes) -> str:
    return hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()


def validate_webhook_destination(url: str) -> str:
    """Return a normalized URL only when it targets a literal loopback IP over HTTP."""
    if not isinstance(url, str):
        raise ValueError("Webhook URL must be a string")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port  # Accessing this also rejects malformed or out-of-range ports.
        if host and "%" in host:
            raise ValueError("Scoped IP literals are not accepted")
        address = ipaddress.ip_address(host) if host else None
    except ValueError as exc:
        raise ValueError("Webhook URL must use a literal loopback IP address") from exc

    authority = parsed.netloc
    if address and address.version == 6:
        closing_bracket = authority.find("]")
        authority_host = authority[:closing_bracket + 1] if closing_bracket >= 0 else ""
        valid_authority = authority_host.startswith("[") and authority_host[1:-1].lower() == host.lower()
        suffix = authority[closing_bracket + 1:] if closing_bracket >= 0 else "!"
        valid_authority = valid_authority and (
            suffix == "" or (suffix.startswith(":") and suffix[1:].isascii() and suffix[1:].isdecimal())
        )
    else:
        if ":" in authority:
            authority_host, port_text = authority.rsplit(":", 1)
            valid_authority = (authority_host == host and authority.count(":") == 1
                               and port_text.isascii() and port_text.isdecimal())
        else:
            valid_authority = authority == host
    if (parsed.scheme.lower() != "http" or not address or not address.is_loopback
            or not valid_authority or parsed.username is not None or parsed.password is not None or "@" in authority):
        raise ValueError("Webhook URL must be HTTP with a literal loopback IP host and no credentials")

    # Keep the parsed authority intact (including IPv6 brackets and an explicit port).
    return urlunsplit(("http", parsed.netloc, parsed.path or "/", parsed.query, parsed.fragment))


class NoRedirectHandler(HTTPRedirectHandler):
    """Treat redirects as responses; never forward webhook bodies or headers elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


WEBHOOK_OPENER = build_opener(NoRedirectHandler)


class Handler(BaseHTTPRequestHandler):
    server_version = "IntegrationFailureLab/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, payload, headers=None):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, str(value))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # Expected when a client deliberately times out on the slow/timeout presets.
            pass

    def _body(self):
        length = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(length) if length else b""

    def _record(self, method, path, status, started, extra=None):
        STATE.record_request({"time": now(), "method": method, "path": path, "scenario": STATE.scenario,
                              "status": status, "duration_ms": round((time.monotonic() - started) * 1000), **(extra or {})})

    def do_GET(self):
        started = time.monotonic()
        parsed = urlparse(self.path)
        path = parsed.path
        scenario = STATE.scenario
        if path == "/health":
            self._send(200, {"ok": True, "scenario": scenario})
            return
        if path == "/control/scenarios":
            self._send(200, {"active": scenario, "scenarios": sorted(SCENARIOS)})
            return
        if path == "/control/logs":
            self._send(200, STATE.snapshot())
            return
        if path == "/api/items":
            count = STATE.next_call("items")
            if scenario == "rate-limit" and count <= 2:
                self._record("GET", path, 429, started, {"attempt": count, "retry_after_seconds": 1})
                self._send(429, {"error": "rate_limit", "message": "Synthetic rate limit. Retry after the indicated delay."}, {"Retry-After": "1"})
                return
            if scenario == "server-error" and count <= 2:
                self._record("GET", path, 503, started, {"attempt": count})
                self._send(503, {"error": "upstream_unavailable", "message": "Synthetic provider outage."})
                return
            if scenario in ("slow", "timeout"):
                delay = 2 if scenario == "slow" else 8
                time.sleep(delay)
            query = parse_qs(parsed.query)
            page = max(1, int(query.get("page", ["1"])[0]))
            size = 2
            start = (page - 1) * size
            rows = ITEMS[start:start + size]
            has_more = start + size < len(ITEMS)
            self._record("GET", path, 200, started, {"page": page, "attempt": count})
            self._send(200, {"data": rows, "page": page, "has_more": has_more,
                             "next_page": page + 1 if has_more else None})
            return
        self._record("GET", path, 404, started)
        self._send(404, {"error": "not_found"})

    def do_POST(self):
        started = time.monotonic()
        parsed = urlparse(self.path)
        body = self._body()
        if parsed.path == "/control/scenario":
            try:
                data = json.loads(body or b"{}")
                STATE.set_scenario(data.get("scenario", "normal"))
            except (ValueError, json.JSONDecodeError) as exc:
                self._send(400, {"error": str(exc)})
                return
            self._send(200, {"active": STATE.scenario})
            return
        if parsed.path == "/control/clear":
            with STATE.lock:
                STATE.request_log.clear()
                STATE.delivery_log.clear()
            self._send(200, {"cleared": True})
            return
        if parsed.path == "/control/replay":
            try:
                data = json.loads(body or b"{}")
                destination = validate_webhook_destination(data["url"])
                threading.Thread(target=deliver_events, args=(destination, STATE.scenario), daemon=True).start()
            except (KeyError, ValueError, json.JSONDecodeError) as exc:
                self._send(400, {"error": str(exc)})
                return
            self._send(202, {"accepted": True, "scenario": STATE.scenario, "events": len(EVENTS)})
            return
        self._record("POST", parsed.path, 404, started)
        self._send(404, {"error": "not_found"})


def deliver_events(destination: str, scenario: str):
    events = list(EVENTS)
    if scenario == "out-of-order-webhook":
        events = [events[1], events[0], events[2]]
    if scenario == "duplicate-webhook":
        events = [events[0], events[0], events[1], events[2]]
    for event in events:
        body = json.dumps(event, separators=(",", ":")).encode()
        sig = signature(body)
        if scenario == "invalid-signature":
            sig = "0" * 64
        final = "pending"
        for attempt in range(1, 4):
            sent = time.monotonic()
            req = Request(destination, data=body, method="POST", headers={
                "Content-Type": "application/json", "X-Event-Id": event["id"],
                "X-Webhook-Signature": f"sha256={sig}", "X-Delivery-Attempt": str(attempt),
            })
            status, detail = None, None
            try:
                with WEBHOOK_OPENER.open(req, timeout=3) as response:
                    status = response.status
            except HTTPError as exc:
                status = exc.code
                detail = str(exc.reason)
            except (URLError, TimeoutError, OSError) as exc:
                detail = str(exc)
            duration = round((time.monotonic() - sent) * 1000)
            success = status is not None and 200 <= status < 300
            final = "delivered" if success else "retrying" if attempt < 3 else "failed"
            STATE.record_delivery({"time": now(), "event_id": event["id"], "attempt": attempt,
                                   "status": status, "duration_ms": duration,
                                   "retry_in_seconds": 0.25 * attempt if not success and attempt < 3 else None,
                                   "outcome": final, "detail": detail, "scenario": scenario})
            if success or attempt == 3:
                break
            time.sleep(0.25 * attempt)


def serve(host="127.0.0.1", port=8787):
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"Integration Failure Lab listening at http://{host}:{port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping lab.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Run the local mock provider API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    serve(args.host, args.port)

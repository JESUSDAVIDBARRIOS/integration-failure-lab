"""Small control CLI for the local integration failure lab."""

import argparse
import json
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def call(base, path, method="GET", data=None, timeout=5):
    body = json.dumps(data).encode() if data is not None else None
    req = Request(base.rstrip("/") + path, data=body, method=method,
                  headers={"Content-Type": "application/json"} if body else {})
    try:
        with urlopen(req, timeout=timeout) as res:
            return res.status, res.headers, json.loads(res.read() or b"{}")
    except HTTPError as exc:
        return exc.code, exc.headers, json.loads(exc.read() or b"{}")


def main():
    parser = argparse.ArgumentParser(prog="python -m sandbox.cli", description="Control the local mock provider")
    parser.add_argument("--base", default="http://127.0.0.1:8787")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("scenarios", help="list scenario presets")
    select = sub.add_parser("scenario", help="select a scenario")
    select.add_argument("name")
    req = sub.add_parser("request", help="call a mock provider path")
    req.add_argument("path", nargs="?", default="/api/items")
    req.add_argument("--timeout", type=float, default=3)
    replay = sub.add_parser("replay", help="send webhook fixtures to a local endpoint")
    replay.add_argument("url")
    replay.add_argument("--wait", type=float, default=0, help="seconds to wait for delivery attempts before showing logs")
    logs = sub.add_parser("logs", help="show request and delivery logs")
    logs.add_argument("--watch", action="store_true", help="refresh every second until Ctrl+C")
    sub.add_parser("clear", help="clear in-memory request and delivery history")
    args = parser.parse_args()
    try:
        if args.command == "scenario":
            status, _, data = call(args.base, "/control/scenario", "POST", {"scenario": args.name})
            print(json.dumps(data, indent=2)); return 0 if status == 200 else 1
        if args.command == "scenarios":
            status, _, data = call(args.base, "/control/scenarios")
            print("Active:", data.get("active"))
            print("Presets:", ", ".join(data.get("scenarios", [])))
            return 0 if status == 200 else 1
        if args.command == "request":
            started = time.monotonic()
            try:
                status, headers, data = call(args.base, args.path, timeout=args.timeout)
                print(f"HTTP {status} in {time.monotonic()-started:.2f}s")
                if headers.get("Retry-After"):
                    print("Retry-After:", headers["Retry-After"], "seconds")
                print(json.dumps(data, indent=2))
                return 0
            except (TimeoutError, URLError, OSError) as exc:
                print(f"Request failed after {time.monotonic()-started:.2f}s: {exc}")
                return 2
        if args.command == "replay":
            status, _, data = call(args.base, "/control/replay", "POST", {"url": args.url})
            print(f"Replay request: HTTP {status} — {data}")
            if args.wait:
                time.sleep(args.wait)
                _, _, snapshot = call(args.base, "/control/logs")
                print(json.dumps(snapshot["deliveries"], indent=2))
            return 0 if status == 202 else 1
        if args.command == "clear":
            status, _, data = call(args.base, "/control/clear", "POST", {})
            print(data); return 0 if status == 200 else 1
        if args.command == "logs":
            try:
                while True:
                    _, _, data = call(args.base, "/control/logs")
                    print(json.dumps(data, indent=2))
                    if not args.watch: break
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
            return 0
    except (URLError, OSError) as exc:
        print(f"Cannot reach lab at {args.base}: {exc}. Start it with: python -m sandbox.server")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

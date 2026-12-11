# Integration Failure Lab

A developer sandbox for exercising API integrations against realistic provider behavior, without provider accounts, credentials, or third-party runtime dependencies. It provides a mock API and webhook sender for testing pagination, rate limits, delays, failures, duplicate or out-of-order events, and signature verification. Requires Python 3.10+.

## Start in under a minute

```powershell
python -m sandbox.server
```

In a second terminal, list scenarios and make a request:

```powershell
python -m sandbox.cli scenarios
python -m sandbox.cli request /api/items?page=1
```

Select a preset with `python -m sandbox.cli scenario <name>`. Request and webhook attempt history is held in memory until the server exits or you run `python -m sandbox.cli clear`.

## Scenario presets

| Preset | Behavior |
| --- | --- |
| `normal` | Healthy paginated API responses |
| `pagination` | Same fixture data, explicitly for page traversal |
| `rate-limit` | First two item calls return 429 and `Retry-After: 1`, then recover |
| `slow` | Item calls take 2 seconds |
| `timeout` | Item calls take 8 seconds; use a shorter client timeout |
| `server-error` | First two item calls return 503, then recover |
| `duplicate-webhook` | Replays the first event twice |
| `out-of-order-webhook` | Delivers the second event before the first |
| `invalid-signature` | Sends events with deliberately incorrect HMAC signatures |

API routes: `GET /health`, `GET /api/items?page=N`, `GET /control/scenarios`, `GET /control/logs`, `POST /control/scenario`, `POST /control/replay`, and `POST /control/clear`. The replay endpoint accepts only `http://` URLs whose host is a literal loopback IP address (any address in `127.0.0.0/8` or IPv6 `::1`), with no URL credentials. Hostnames such as `localhost`, lookalike hosts, HTTPS, and other schemes are rejected. Webhook redirects are not followed; the redirect response is recorded as a failed delivery attempt.

## Example client

Run the sample integration in another terminal:

```powershell
python -m sandbox.example_client
```

It paginates through fixture records, retries 429 responses using `Retry-After`, verifies webhook HMAC-SHA256 signatures with constant-time comparison, and deduplicates event IDs. Keep it running while you replay webhook scenarios using the commands it prints. Set `WEBHOOK_SECRET` in your environment to override the local shared secret; `.env.example` documents the defaults (the lab does not load dotenv files automatically).

## Guided failure and recovery: rate limit

1. Start the server, then select the rate-limit preset:
   ```powershell
   python -m sandbox.cli scenario rate-limit
   ```
2. Run the sample client. Its first page request receives `429` with a one-second `Retry-After`; it waits and retries until the provider returns data.
   ```powershell
   python -m sandbox.example_client
   ```
3. Inspect the request history to see the two rejected attempts followed by successful page requests:
   ```powershell
   python -m sandbox.cli logs
   ```

The scenario counter resets whenever you select a scenario. For webhook recovery, set `duplicate-webhook`, replay to the sample receiver, and inspect its output: the repeated event is acknowledged without being processed twice. `invalid-signature` demonstrates receiver rejection; the sender retries three times and records the final failed outcome.

## Architecture

```mermaid
flowchart LR
  Dev[Developer integration] -->|HTTP requests| API[Mock provider API\n127.0.0.1:8787]
  CLI[Control CLI] -->|Select scenario / replay / inspect| API
  API --> Fixtures[(Synthetic JSON fixtures)]
  API -->|Signed webhook POSTs\nwith retries| Receiver[Example client receiver\n127.0.0.1:8790]
  API --> Logs[(In-memory request and delivery logs)]
```

## Notes

The lab binds to `127.0.0.1` by default, persists no data, and uses synthetic event payloads and a development-only secret. Timeout behavior may leave a server-side request finishing after the client has timed out; that mirrors common HTTP integration behavior.

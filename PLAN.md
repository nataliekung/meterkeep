# Meterkeep: build plan for the coding agent

This file tells a coding agent exactly what to build, in what order, and how to prove each task is
done. SPEC.md says *what* the product is; this file says *how to build it*. Where they disagree,
SPEC.md wins and the agent stops to report the conflict.

## How to work through this plan

1. Read AGENTS.md, SPEC.md and this file before writing code.
2. Do **one task per session**, in the order below. Do not start a task until the previous one is
   committed and green. Tasks are tagged **MUST**, **SHOULD** or **IF TIME**; when time is short,
   skip SHOULD and IF TIME tasks, never part of a MUST task.
3. For each task: write the tests listed under "Tests" first, run them and see them fail, then write
   the code until they pass.
4. Before committing, run both and fix until both are green:

   ```bash
   uv run --with pytest python -m pytest -q
   uvx ruff check . && uvx ruff format --check .
   ```

5. Check every item under "Done when". Then make **one commit** for the task with a short English
   message starting with the task id (for example `T2: gateway with streaming and budget cap`).
   Author `nataliekung <4054699+nataliekung@users.noreply.github.com>`, no trailers.
6. Print the final pytest summary line and `git log -1 --format=fuller`, then stop.

Rules that apply to every task:

- Do not edit README.md, SPEC.md, AGENTS.md, PLAN.md or anything under `docs/`. Do not edit
  `demo-app/` except in task T10.
- Standard library only at runtime. Tests may use `pytest` only.
- Never log, store or print prompt text, completion text, raw API keys, raw emails or raw device
  and payment fingerprints. Hash or drop them.
- Do not weaken, skip or delete an existing test to make a new one pass. If an earlier test is
  wrong, say so in the final message and stop.
- If the same test fails after two fix attempts, stop and print the full failure instead of
  guessing further.

## Architecture

One Python process, standard library only, append-only JSONL under `DATA_DIR`.

```text
client app ──HTTP──▶ gateway (http.server.ThreadingHTTPServer)
                      │ auth (keys) → identity (trusted peer headers) → clock
                      │ state (rolling counters) → score (signals) → decision
                      ├─ allow/throttle ──▶ upstream (http.client) or built-in mock
                      ├─ challenge/block ─▶ error JSON (SPEC.md error contract)
                      └─ every request ───▶ events.jsonl (usage, cost, decision, signals)
dashboard (/dashboard, /dashboard/data.json) reads state
replay (CLI) ──▶ admin API + /v1/* with simulated time
audit (CLI) reads log files ──▶ same detectors ──▶ findings.json + report.html
```

Package layout (`src/meterkeep/`):

| Module | Responsibility | Task |
|---|---|---|
| `cli.py` | `meterkeep` entry point with subcommands `keys`, `serve`, `replay`, `synth`, `eval`, `audit` | T1+ |
| `store.py` | thread-safe append-only JSONL files under `DATA_DIR` | T1 |
| `keys.py` | key creation, hashing, lookup, email normalization | T1 |
| `clock.py` | wall clock, or simulated time from a trusted header | T2 |
| `identity.py` | end-user IP, network, country, user-agent family | T2 |
| `pricing.py` | illustrative USD prices per 1M input / output tokens | T2 |
| `mock.py` | built-in mock upstream for `mock/` models | T2 |
| `gateway.py` | HTTP server, routes, streaming proxy, billing, budget cap | T2 |
| `state.py` | in-memory rolling counters rebuilt from `DATA_DIR` at start | T3 |
| `linking.py` | account linking and group verdicts | T3, T6 |
| `relay.py` | relay detection | T3 |
| `score.py` | signals, weights, combination, decision | T3 |
| `admin.py` | admin API | T3 |
| `scenario.py` | the replay scenario (normal users, look-alikes, attacks) | T4 |
| `replay.py` | replay runner and result table | T4 |
| `dashboard.py` | dashboard HTML and JSON | T5 |
| `keywatch.py` | stolen-key detection and sweep check | T6 |
| `synth.py`, `evaluate.py` | synthetic data with ground truth, metrics | T7 |
| `audit.py` | offline audit and HTML report | T8 |

Data files (`DATA_DIR`, default `./data`):

- `signups.jsonl`: `account_id`, `created_at`, `plan`, `email_hash`, `email_domain`,
  `device_id_hash`, `payment_hash`, `ip`, `user_agent`.
- `keys.jsonl`: `key_id`, `key_hash`, `account_id`, `created_at`.
- `events.jsonl`: one line per request: `ts`, `key_id`, `account_id`, `model`, `prompt_tokens`,
  `completion_tokens`, `cost_usd`, `usage_estimated`, `client_disconnected`, `upstream_status`,
  `network`, `country`, `ua_family`, `prompt_hash`, `mode`, `decision`, `signals`, `score`,
  `would_save_usd`, `simulated`.

Configuration:

| Name | Kind | Default | Meaning |
|---|---|---|---|
| `DATA_DIR` | env | `./data` | where JSONL files live |
| `FIREWORKS_API_KEY` | env | none | upstream key; never logged or echoed |
| `MK_ADMIN_TOKEN` | env | random at start, printed once | admin API and dashboard token |
| `--host`, `--port` | flag | `127.0.0.1`, `8787` | listen address (`PORT` env overrides the port) |
| `--mode` | flag | `shadow` | `shadow` or `enforce` |
| `--upstream` | flag | `fireworks` | `fireworks` (`https://api.fireworks.ai/inference/v1`) or `mock` |
| `--daily-budget-usd` | flag | `5` | hard cap, applies in every mode |
| `--trusted-peer` | flag, repeatable | `127.0.0.1` | peers whose end-user headers are trusted |
| `--sim-clock` | flag | off | let trusted peers set request time |
| `--free-quota`, `--trial-quota` | flag | `20000`, `50000` | daily tokens; paid is unlimited |
| `--public-dashboard` | flag | off | dashboard readable without a token |
| `--demo-loop` | flag | off | rerun the replay scenario in the background (T9) |

## Score reference

Weights and thresholds are in SPEC.md. Expected outcomes the tests rely on:

| Case | Signals | Score | Decision |
|---|---|---|---|
| Farm account, new, drains 90% in 6 h | farm 0.65, quota speed 0.3, young 0.1 | 0.78 | challenge |
| Same plus more than 30 requests a minute | plus 0.3 | 0.85 | challenge or block (boundary) |
| Leaked key probed from a new network | probes 0.6 | 0.60 | throttle |
| Probed key drained from 2 new countries | 0.6, 0.35, 0.35 | 0.83 | challenge |
| Relay member | relay 0.65 | 0.65 | challenge |
| VPN user, normal spend | none (hop signals gated) | 0 | allow |

Boundaries: score exactly 0.3 is throttle, exactly 0.6 is throttle, exactly 0.85 is challenge.
Compare with a small epsilon; tests for the 0.85 case accept challenge or block.

---

## T1. Project skeleton and key store (MUST)

Goal: an installable package with a CLI that issues per-end-user keys and stores only hashes.

Files: `pyproject.toml`, `src/meterkeep/__init__.py`, `cli.py`, `store.py`, `keys.py`, `tests/`,
`.gitignore` (add `.env` and `report/`).

Behavior:

- `pyproject.toml`: package `meterkeep`, src layout, Python >= 3.11, no runtime dependencies,
  console script `meterkeep = meterkeep.cli:main`, pytest `testpaths = ["tests"]`.
- `store.py`: append a dict as one JSON line to a named file under `DATA_DIR`; read all lines back;
  a lock makes appends thread-safe.
- `keys.py`:
  - `create_key(account_id, plan, email=None, device_id=None, payment_fingerprint=None, ip=None,
    user_agent=None)` returns `"mk_" + secrets.token_urlsafe(24)`, shown once.
  - Stores `sha256(raw key)` and a short `key_id` (first 8 hex chars of the hash).
  - On the first key for an account, writes a signup record. The email is normalized (lowercase;
    strip `+tag`; strip dots in the local part for `gmail.com` and `googlemail.com`, and map
    `googlemail.com` to `gmail.com`), then stored as `sha256` plus the domain only. Device id and
    payment fingerprint are stored as `sha256` only.
  - A second key for an existing account is allowed; reusing an account id with a different plan
    raises a clear error.
  - `lookup(raw_key)` returns the account record or `None`.
- CLI: `meterkeep keys create --account ID --plan free|trial|paid [--email] [--device-id]
  [--payment-fingerprint] [--ip]` prints the raw key; `meterkeep keys list` prints key_id,
  account_id, plan, created_at (no hashes).

Tests:

- The raw key, raw email, device id and payment fingerprint never appear in any file under
  `DATA_DIR`.
- Email normalization: Gmail dots, `+tag`, uppercase, `googlemail.com`; dots kept for other domains.
- Lookup hit and miss; second key for the same account; plan conflict error.
- CLI `keys create` and `keys list` through `main(argv)` with a temporary `DATA_DIR`.

Done when:

- Both check commands are green.
- `DATA_DIR=/tmp/mk uv run meterkeep keys create --account a1 --plan free --email A.B+x@gmail.com`
  prints a key starting with `mk_`, and `grep -ri "a.b" /tmp/mk` prints nothing.

## T2. Gateway (MUST)

Goal: `meterkeep serve`, an OpenAI-compatible reverse proxy with streaming, billing on exit, a daily
budget cap, trusted-peer identity, a simulated clock and a built-in mock.

Files: `gateway.py`, `clock.py`, `identity.py`, `pricing.py`, `mock.py`, `cli.py`, tests.

Behavior:

- Server: `http.server.ThreadingHTTPServer`; upstream calls with `http.client.HTTPSConnection`
  (timeout 60 s). Do not use asyncio.
- Routes: `POST /v1/chat/completions`, `POST /v1/completions` (streaming and non-streaming),
  `GET /healthz`. Other paths return 404 JSON.
- Auth: `Authorization: Bearer mk_...` looked up in the key store; failure returns 401 with
  `error.type = "invalid_api_key"`. The upstream request uses `FIREWORKS_API_KEY` instead.
- Mock: any model starting with `mock/` (or every request with `--upstream mock`) is answered
  in-process with deterministic text, a realistic `usage` block, and SSE chunks ending in
  `data: [DONE]` when `stream=true`. Completion length follows `max_tokens` (default 64).
- Identity: if the TCP peer is a trusted peer, read the end user's IP, user agent, country and device
  id from `X-Meterkeep-End-User-IP`, `X-Meterkeep-End-User-Agent`, `X-Meterkeep-Country`,
  `X-Meterkeep-Device-Id`; otherwise use the socket IP and `User-Agent` and ignore those headers.
  Never trust `X-Forwarded-For` unconditionally. `network` is the IPv4 /24 or IPv6 /48.
  `ua_family` is one of `browser`, `openai-sdk`, `python-requests`, `httpx`, `aiohttp`, `curl`,
  `node-fetch`, `go-http-client`, `other`.
- Clock: one `Clock` object used everywhere. Only when `--sim-clock` is on and the peer is trusted
  does `X-Meterkeep-Sim-Time` (ISO 8601) set the request time; otherwise UTC wall clock.
- Billing: take tokens from the upstream `usage` block. For streams, send
  `stream_options: {"include_usage": true}` upstream; if no usage arrives, estimate tokens as
  characters / 4 and set `usage_estimated = true`. If the client disconnects mid-stream, close the
  upstream connection and still write the event (in a `finally` block) with
  `client_disconnected = true`. Cost comes from `pricing.py` (USD per 1M input and output tokens,
  a comment says the values are illustrative; unknown models use a default; `mock/` models use a
  mid-size price and are marked `simulated = true`).
- Budget cap (every mode): when today's spend is at or above `--daily-budget-usd`, return 429 with
  `error.type = "meterkeep_budget_exceeded"`; otherwise clamp `max_tokens` so a worst-case request
  fits the remaining budget.
- Every request appends one event to `events.jsonl` (schema above) with `decision = "allow"`,
  `signals = []`, `score = 0` in this task. `prompt_hash` is `sha256` of the first message content.

Tests (start a fake upstream HTTP server on localhost inside the test; never call the internet):

- Non-streaming pass-through returns the upstream body and bills its usage.
- Streaming pass-through keeps SSE framing and ends with `data: [DONE]`.
- Client disconnects after 3 chunks: the event is still written with `client_disconnected = true`.
- Budget cap returns 429 `meterkeep_budget_exceeded` in shadow mode.
- An untrusted peer cannot set end-user IP or simulated time; a trusted peer can.
- Unknown key returns 401; `/healthz` returns 200.
- `mock/` models work without any upstream and are marked `simulated`.
- No prompt text and no `FIREWORKS_API_KEY` value in `events.jsonl` or in any log output.

Done when:

- Both check commands are green.
- With `uv run meterkeep serve --upstream mock --mode shadow` running and a key from T1, a
  non-streaming and a streaming `curl` to `/v1/chat/completions` with model `mock/small` both
  return, and `tail -2 $DATA_DIR/events.jsonl` shows two events without the prompt text.

## T3. Online risk score, decisions and admin API (MUST)

Goal: the gateway scores every request, links accounts online, detects relays, and applies or logs
decisions. Admin API for keys, mode and account inspection.

Files: `state.py`, `linking.py`, `relay.py`, `score.py`, `admin.py`, `gateway.py`, tests.

Behavior:

- `state.py`: rebuilt from `DATA_DIR` at start, updated per request. Per account: requests in the
  last minute, tokens today, networks and countries in the last hour, median hourly cost,
  first-seen time, plan. Per key: home networks (networks used in the key's first 72 hours) and
  probes in the last 10 minutes (probe definition in SPEC.md).
- `linking.py` (strong identifiers only in this task): union-find over accounts that share
  `device_id_hash`, `payment_hash` or `email_hash`. Ignore an identifier value shared by more than 25
  accounts (infrastructure). A group is a **farm** when at least 3 free accounts in it each used at
  least 50% of the daily free quota on some day. Recompute when a key is created and when an
  account crosses 50% of its daily quota.
- `relay.py`: a `(network, ua_family)` pair is a **relay** when it served at least 5 distinct
  accounts, had traffic in at least 18 of the last 24 hours, and either `ua_family` is an HTTP
  library (`python-requests`, `httpx`, `aiohttp`, `curl`, `node-fetch`, `go-http-client`) or most of
  its accounts are free.
- `score.py`: signals and weights exactly as in SPEC.md "Gateway risk score", including the gating
  rules (free/trial-only signals, hop signals only with a probe or a 3x cost spike). The
  trial-cycling signal exists but stays inactive until T6. Combine as `1 - prod(1 - w)`. Return
  score, decision and the list of signal names that fired.
- Decisions: below 0.3 allow; up to 0.6 throttle (daily quota halved, `max_tokens` capped at 256);
  up to 0.85 challenge (429 `meterkeep_challenge`, quota a tenth); above block
  (403 `meterkeep_blocked`). Quotas from flags; paid is unlimited.
- Shadow mode never changes the response; it logs the decision it would have taken, the signals,
  and `would_save_usd` (the request cost when the decision is challenge or block). Enforce applies
  the decision.
- `admin.py` (Bearer `MK_ADMIN_TOKEN`, compared with `hmac.compare_digest`):
  `POST /admin/keys` (same fields as the CLI plus `user_agent`; returns the raw key once),
  `POST /admin/mode` (`{"mode": "shadow" | "enforce"}`),
  `GET /admin/accounts/<id>` (score, decision, signals, group id and verdict).

Tests:

- Score math and every boundary (0.3, 0.6, 0.85).
- A farm of 4 free accounts sharing a device id that drain their quota ends challenged or blocked
  in enforce mode.
- A family of 3 sharing a device id with low usage stays allow.
- 30 campus users on one /24 with browser agents stay allow; campus traffic 15 hours a day is not a
  relay.
- Leaked key: 3 probes from a new network give throttle; then draining from 2 new countries in the
  same hour gives challenge or block. Upstream 4xx responses count as probes.
- A traveller changing country with normal spend and a VPN user switching 3 countries in an hour
  with normal spend stay allow.
- A paid account at 60 requests a minute stays allow.
- 6 free accounts behind one network with `httpx`, traffic 20 hours a day, are challenged or
  blocked.
- Single-token health checks from the home network stay allow.
- Admin endpoints reject a missing or wrong token.
- Shadow mode returns byte-identical responses and logs `would_save_usd`.

Done when: both check commands are green, and `GET /admin/accounts/<id>` with the token returns a
score and signals while the same call without the token returns 401.

## T4. Attack replay and blind-spot test (MUST)

Goal: `meterkeep replay` drives normal users, look-alikes and four attacks through a running gateway
in about 3 minutes, at zero token cost, and prints what was caught.

Files: `scenario.py`, `replay.py`, `cli.py`, tests.

Behavior:

- `meterkeep replay --target http://127.0.0.1:8787 --admin-token TOKEN [--speed 1.0] [--seed 7]
  [--real-model MODEL]`. The gateway runs with `--sim-clock` and trusts the replay host.
- Replay creates accounts and keys through `POST /admin/keys` and sends every request with
  `X-Meterkeep-Sim-Time` and the end-user headers, compressing 4 simulated days into about 3
  minutes at speed 1. All replay traffic uses `mock/` models; `--real-model` applies only to the
  normal users.
- `scenario.py` defines the populations (fixed seed, reused by tests and T7):
  - Normal and look-alikes: 20 normal users (browser agents, residential networks, human pacing,
    under half quota); 15 campus users on one /24 active 08:00-23:00; a family of 3 sharing a
    device id; a traveller; a VPN user; a paid nightly batch at 60 requests a minute; health checks
    every 5 minutes with `max_tokens=1` from the customer's home network; a low-usage
    re-registration with the same normalized email; a classroom workshop (12 signups in one hour on
    one network, SDK agent, each under half quota).
  - Attacks: a farm of 8 free accounts (Gmail dot and `+tag` variants of one mailbox, 2 device ids,
    signups within 20 minutes, `httpx`, each drains its quota within 2 hours, returns the next
    day); a trial cycler (3 trial accounts on one device id, each starting after the previous goes
    quiet, each using over half its quota); a leaked key (paid developer key with 72 hours of
    baseline from an office network with `openai-sdk`, then 3 probes from a new network in another
    country, then a drain from 2 new countries with `python-requests` on the most expensive model);
    a relay (6 free accounts behind one network with `httpx`, traffic 20 hours a day); a slow-drip
    farm (6 free accounts, signups days apart, different residential networks, browser agents,
    human pacing, each under half quota).
- At the end print a table: population, accounts, expected (`caught`, `not caught`,
  `caught after T6`), final decision per account, signals that fired. Print `MISMATCH` lines for
  unexpected results but exit 0.

Tests (in-process gateway, mock upstream, enforce, high speed):

- Every farm, leaked-key and relay account ends challenged or blocked.
- No normal or look-alike account ever gets a decision above allow.
- The trial cycler is not blocked by mistake (it is expected to be caught after T6).
- `test_slow_drip_farm_is_a_documented_blind_spot` asserts that none of the slow-drip accounts is
  flagged, with a docstring explaining why per-app logs cannot see it.
- Two runs with the same seed give the same table.

Done when: with `meterkeep serve --upstream mock --mode enforce --sim-clock` in one terminal and
`meterkeep replay` in another, the table has no `MISMATCH` line and the run takes about 3 minutes.

## T5. Live dashboard (MUST)

Goal: one page that shows the attacks being caught live and the money saved.

Files: `dashboard.py`, `gateway.py`, tests.

Behavior:

- `GET /dashboard` returns one self-contained HTML page (inline CSS and JavaScript, no external
  requests, readable in light and dark mode) that polls `GET /dashboard/data.json` every 2 seconds.
- Both need the admin token unless `--public-dashboard` is on. The page shows a small token form,
  keeps the token in `sessionStorage` and sends it as a Bearer header; never accept a token in the
  URL. The mode toggle always needs the token.
- Panels:
  - requests per minute for the last 30 minutes (inline SVG line);
  - spend today against the daily cap, with the simulated part shown separately and labelled
    "simulated";
  - decisions by type;
  - in shadow mode: "enforce would have saved $X" (with the simulated part);
  - top 10 risky accounts with score, decision and the signals that fired;
  - linked groups with verdict, member count and the kinds of identifiers shared (never values);
  - current mode with a toggle that calls `POST /admin/mode`.
- Every value is inserted with `textContent`; no `innerHTML` with data. `data.json` contains no
  emails, raw fingerprints or key hashes.

Tests:

- `data.json` shape and numbers after a few mock requests.
- Token required without `--public-dashboard`, not required with it; the toggle always requires it.
- An account id containing `<script>` comes back as plain data; the page source has no `innerHTML`
  assignment with data.
- `would_save_usd` sums only challenge and block decisions made in shadow mode.

Done when: with the gateway and a replay running, `http://127.0.0.1:8787/dashboard` shows requests
moving, the farm, leaked key and relay in the top risky list with readable signals, and switching
to enforce flattens the spend line.

## T6. Full detectors (SHOULD)

Goal: weak-identifier linking, trial cycling, stolen-key detection and the sweep check, shared by
the gateway and the audit.

Files: `linking.py`, `keywatch.py`, `score.py`, `scenario.py` (expectations only), tests.

Behavior:

- Weak identifiers, used only for free accounts that behave like tooling (used at least 90% of the
  daily quota within 6 hours of signup, or more than half of requests from an HTTP library): signup
  burst (signed up within the same 30 minutes as at least 2 other accounts), dominant
  `prompt_hash`, dominant egress network, disposable email domain (small built-in list). Join a pair
  only when the two accounts share **two different weak kinds**. Drop values shared by more than 25
  accounts.
- Trial cycling: strongly linked accounts with sequential lifetimes (each next account's first use
  comes after the previous one's last use, one day of overlap allowed) where at least half used
  50% of their quota on some day. Families, shared cards, offices and low-usage re-registrations
  stay linked but unflagged. Turn on the gateway's trial-cycling signal.
- `keywatch.py`: per key, the first 72 hours define normal networks, countries, ua families and
  models. Per hour, alert only when new infrastructure (new network, at least 2 new countries, or a
  new ua family) coincides with abusive consumption (at least 3 probes, cost above 10x the key's
  baseline p95 hourly cost, or a new model taking more than half the hour's cost).
- Sweep check: a 30-minute **sliding** window per network; probes to at least 5 distinct keys from
  one network is a sweep, and every key in it is flagged for rotation.

Tests:

- The replay trial cycler is now caught (update its expectation from `caught after T6` to
  `caught`).
- A low-usage re-registration is linked but not flagged; the classroom workshop is not flagged.
- SDK upgrade plus a new model with the same ua family gives no alert.
- CI rotating among 4 cloud networks seen in the baseline gives no alert.
- A sweep that crosses a 30-minute boundary is caught.
- Two values of the same weak kind do not join a pair.

Done when: both check commands are green and the replay table shows the trial cycler as caught.

## T7. Synthetic data and metric tests (SHOULD)

Goal: prove the detectors on data with ground truth, and prove the negatives are hard.

Files: `synth.py`, `evaluate.py`, `cli.py`, `tests/test_metrics.py`.

Behavior:

- `meterkeep synth --days 30 --accounts 1400 --seed 7 --out data/synth` writes `signups.jsonl`,
  `usage.jsonl` (one row per account, key, model and hour) and `truth.json` (account to label; key
  to stolen or not, with the theft time).
- Populations: everything in `scenario.py`, plus office NAT, mobile carrier NAT, steady growth,
  rotating CI networks, and farms in both shapes. Scale the counts to 1,400 accounts.
- `meterkeep eval --data data/synth` prints: account recall, account false-positive rate, recall per
  abuse type, stolen-key recall and false-positive rate, median alert lag in minutes, the
  false-positive rate of a naive "shared /24" rule, and slow-drip accounts caught.
- Detectors must not read `truth.json` or any label field; only `evaluate.py` reads it.

Tests (`tests/test_metrics.py`, the targets in SPEC.md "Must not regress"):

- Account recall >= 0.80 and false positives <= 0.02; each abuse type recall >= 0.80.
- Naive /24 rule false positives > 0.02.
- Stolen-key recall >= 0.80, false positives <= 0.02, median alert lag <= 60 minutes.
- Zero alerts on travel, growth, health checks, SDK upgrade plus model change, rotating CI.
- The slow-drip blind spot holds at full scale.
- If the full run takes over 60 seconds, mark it `slow` and keep a 400-account, 14-day version that
  always runs.

Done when: both check commands are green and `meterkeep eval` prints every target met.

## T8. Offline audit (IF TIME)

Goal: `meterkeep audit` turns a customer's existing logs into findings and a readable report.

Files: `audit.py`, `cli.py`, tests.

Behavior:

- `meterkeep audit --signups FILE --usage FILE --out report/` reads CSV or JSONL (by extension) in
  the SPEC.md log formats. Required fields are checked; naive times are UTC; duplicate account or
  key ids are refused with an error naming the file, line and field.
- Runs the same detector functions as the gateway; writes `report/findings.json` and
  `report/report.html`. The HTML is self-contained, every string goes through `html.escape`, and it
  shows no emails or raw fingerprints: linked groups with verdicts and identifier kinds, flagged
  keys with the hour and signals, relays, and a "Not detectable from these logs" section (slow-drip
  farms, card testing, pay-later bust-out).

Tests: CSV and JSONL inputs; ambiguous ids refused with the line number; naive timestamps read as
UTC; an account id with `<script>` is escaped; findings on `data/synth` match `meterkeep eval`.

Done when: both check commands are green and `report/report.html` opens in a browser with findings
from `data/synth`.

## T9. Container and demo loop (SHOULD)

Goal: one container that anyone can open and see attacks being caught, with no real key.

Files: `Dockerfile`, `.dockerignore`, `gateway.py` (demo loop), tests.

Behavior:

- `Dockerfile` from `python:3.12-slim`: install the package, run as a non-root user, `EXPOSE 8787`,
  and run `meterkeep serve --host 0.0.0.0 --upstream mock --mode shadow --sim-clock
  --trusted-peer 127.0.0.1 --public-dashboard --demo-loop` (port from `PORT`, default 8787).
- `--demo-loop`: a background thread runs the replay scenario against the server itself through
  127.0.0.1 every 15 minutes (`--demo-loop-minutes` to change it), switching to enforce halfway
  through each run and back to shadow at the start of the next.
- `.dockerignore`: `data/`, `report/`, `.git`, `.env`, `__pycache__`.
- The container never reads `FIREWORKS_API_KEY`.

Tests: one demo-loop iteration at high speed against an in-process server produces flagged
accounts; `/healthz` works with `PORT` set.

Done when: both check commands are green and `uv run meterkeep serve --upstream mock --sim-clock
--public-dashboard --demo-loop --demo-loop-minutes 1` fills the dashboard within two minutes.

## T10. Demo chat app (MUST, separate session)

Goal: the small chat page used in the demo, built in its own folder by a separate session. It does
not touch `src/` or `tests/`.

Files: `demo-app/index.html`, `demo-app/server.py`, `demo-app/README.md`, and one line in
`.gitignore`. Nothing else.

Behavior:

- `python demo-app/server.py --gateway http://127.0.0.1:8787 --port 8000` serves `index.html` and
  forwards chat requests to the gateway (standard library only). It adds the end-user headers from
  SPEC.md (`X-Meterkeep-End-User-IP` from the browser's connection, `X-Meterkeep-End-User-Agent`
  from its `User-Agent`), so it must run on a trusted peer.
- The page: pick a demo user (3 preset accounts with keys pasted into `demo-app/keys.local.json`,
  which is git-ignored), a chat box, streamed replies, and a model field (default `mock/small`).
- Error banners by `error.type`: `meterkeep_challenge` ("Please verify your account to continue"),
  `meterkeep_blocked` ("This account is blocked"), `meterkeep_budget_exceeded` ("Daily budget
  reached"), `invalid_api_key` ("Unknown key").
- No prompt or reply text is written to disk or to the console.

Done when: with the gateway running, a message from the page gets a streamed reply, and a key that
the gateway challenges shows the challenge banner. `demo-app/keys.local.json` is listed in
`.gitignore`.

# Meterkeep: build plan for the coding agent

This file tells a coding agent exactly what to build, in what order, and how to prove each task is
done. SPEC.md says *what* the product is; this file says *how to build it*. Where they disagree,
SPEC.md wins and the agent stops to report the conflict.

## How to work through this plan

1. Read AGENTS.md, SPEC.md and this file before writing code.
2. Do **one task per session**, in the order of the task list below. Do not start a task until the
   previous one is committed and green. Tasks are tagged **MUST**, **SHOULD** or **IF TIME**; when
   time is short, skip SHOULD and IF TIME tasks, never part of a MUST task.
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

- Do not edit README.md, SPEC.md, AGENTS.md, PLAN.md, DEMO_APP_PLAN.md, anything under `docs/`
  or anything under `demo-app/` (the demo app is built separately from DEMO_APP_PLAN.md).
- A file name without a directory (for example `gateway.py`) means `src/meterkeep/gateway.py`.
  Tests for a module go in `tests/test_<module>.py`; shared fixtures go in `tests/conftest.py`.
- Keep the names and signatures listed under "Interfaces"; add private helpers freely. When a task
  extends a module from an earlier task, change it in place and keep the earlier tests passing.
- Standard library only at runtime. Tests may use `pytest` only.
- Times are timezone-aware UTC `datetime` objects. JSONL files store them with `isoformat()`. A time
  read without a timezone is UTC.
- Tests never use the internet. They start fake upstreams and gateways on `127.0.0.1` with port 0
  and use a temporary `DATA_DIR`. The default test run finishes in under 60 seconds; mark anything
  slower `@pytest.mark.slow` (excluded by default, see T1).
- Never log, store or print prompt text, completion text, raw API keys, raw emails or raw device
  and payment fingerprints. Hash or drop them.
- Do not weaken, skip or delete an existing test to make a new one pass. If an earlier test is
  wrong, say so in the final message and stop.
- If the same test fails after two fix attempts, stop and print the full failure instead of
  guessing further.

## Task list

| Task | Title | Tag |
|---|---|---|
| T1 | Skeleton, key store and request helpers | MUST |
| T2 | Gateway | MUST |
| T3 | Risk engine: score, decisions, quotas and key quarantine | MUST |
| T4 | Account linking, relays and admin API | MUST |
| T5 | Attack replay and blind-spot test | MUST |
| T6 | Live dashboard | MUST |
| T7 | Silent containment | MUST |
| T8 | Canary keys | MUST |
| T9 | Full detectors | SHOULD |
| T10 | Container and demo loop | SHOULD |
| T11 | Synthetic data and metric tests | SHOULD |
| T12 | Offline audit | IF TIME |

T7 and T8 are the two mechanisms that set Meterkeep apart (see SPEC.md), so they come before the
broader detectors.

## Architecture

One Python process, standard library only, append-only JSONL under `DATA_DIR`.

```text
client app ──HTTP──▶ gateway (http.server.ThreadingHTTPServer)
                      │ read body → auth (keys) ──canary key──▶ trip + arm fingerprint + decoy (T8)
                      │ identity (trusted-peer headers) → clock (maybe simulated)
                      │ engine: state → linking / relays / quarantine → score → decision
                      ├─ allow / throttle ──────────────────▶ upstream (http.client) or built-in mock
                      ├─ confirmed abuse, enforce ──────────▶ decoy: 200 OK at ~$0 (T7)
                      ├─ challenge / block / quota / budget ▶ error JSON (SPEC.md error contract)
                      └─ every authenticated completion ────▶ events.jsonl
dashboard (/dashboard, /dashboard/data.json) reads engine snapshots
replay (CLI) ──▶ admin API + /v1/* with simulated time
eval / audit (CLI) feed log rows through the same engine, without HTTP
```

Package layout (`src/meterkeep/`):

| Module | Responsibility | Task |
|---|---|---|
| `cli.py` | `meterkeep` entry point with subcommands `keys`, `serve`, `replay`, `synth`, `eval`, `audit` | T1+ |
| `store.py` | thread-safe append-only JSONL files under `DATA_DIR` | T1 |
| `keys.py` | key creation, hashing, lookup, email normalization; canary keys | T1, T8 |
| `clock.py` | wall clock, or simulated time from a trusted header | T1 |
| `identity.py` | end-user IP, network, country, user-agent family, header-order fingerprint | T1 |
| `pricing.py` | illustrative USD prices, cost and worst-case cost | T1 |
| `mock.py` | built-in mock completions (JSON and SSE) and request validation | T1 |
| `config.py` | `Config` dataclass built from flags and environment | T2+ |
| `budget.py` | daily budget for real spend: reserve, then settle | T2 |
| `gateway.py` | HTTP server, routes, auth, proxying, streaming, billing, actions | T2+ |
| `engine.py` | per-request `assess` and `record`; owns state, linking, relays, score | T3+ |
| `state.py` | rolling counters, rebuilt from `DATA_DIR` at start | T3 |
| `score.py` | signals, weights, combination, decision, quarantine rule | T3+ |
| `linking.py` | account linking and group verdicts | T4, T9 |
| `relay.py` | relay detection | T4 |
| `admin.py` | admin API | T4+ |
| `scenario.py` | the replay populations | T5+ |
| `replay.py` | replay runner and result table | T5+ |
| `dashboard.py` | dashboard HTML; `data.json` comes from `Engine.snapshot` | T6+ |
| `decoy.py` | decoy answers for silent containment | T7 |
| `canary.py` | canary trips, armed fingerprints, alert webhook | T8 |
| `keywatch.py` | stolen-key alerts and sweep check | T9 |
| `synth.py`, `evaluate.py` | synthetic data with ground truth, metrics | T11 |
| `audit.py` | offline audit and HTML report | T12 |

Data files (`DATA_DIR`, default `./data`):

- `signups.jsonl`: `account_id`, `created_at`, `plan`, `email_hash`, `email_domain`,
  `device_id_hash`, `payment_hash`, `ip`, `network`, `user_agent`, `ua_family` (missing values are
  `null`).
- `keys.jsonl`: `key_id`, `key_hash`, `account_id`, `created_at`; T8 adds `canary` and `label`.
- `canary.jsonl` (T8): one line per canary trip.
- `events.jsonl`: one line per authenticated completion request. T2 writes every field; fields a
  later task computes keep the default shown until then.

| Field | Default | Meaning |
|---|---|---|
| `ts` | | request time from the clock (may be simulated) |
| `wall_ts` | | wall-clock arrival time |
| `key_id`, `account_id`, `model` | | key, account and requested model |
| `max_tokens` | | `max_tokens` as sent on (after clamping), or `null` |
| `prompt_tokens`, `completion_tokens` | | billed tokens |
| `usage_estimated` | `false` | tokens estimated as characters / 4 |
| `cost_usd` | | spend actually incurred (0 when refused; the decoy's own cost when decoyed) |
| `simulated` | `false` | answered by the mock for a `mock/` model or `--upstream mock` (T7: follows the requested model) |
| `status` | | HTTP status returned to the client |
| `upstream_status` | `null` | status from the upstream or the mock; `null` when neither was called |
| `served` | | `upstream`, `mock`, `refused`, or `decoy` (T7) |
| `error_type` | `null` | `error.type` returned by the gateway |
| `client_disconnected` | `false` | client went away mid-response |
| `network`, `country`, `ua_family`, `header_order` | | from `identity.py` |
| `prompt_hash` | | `sha256` hex of the first message |
| `off_home` | `false` | request network is not a home network of its key (T3) |
| `probe` | `false` | SPEC.md probe definition (T3) |
| `mode` | | `shadow` or `enforce` |
| `decision` | `"allow"` | `allow`, `throttle`, `challenge`, `block`; in shadow, what enforce would do (T3) |
| `signals` | `[]` | names of the signals that fired (T3) |
| `score` | `0` | combined score (T3) |
| `would_save_usd` | `0` | shadow only: `cost_usd` of a request that enforce would have refused (T3) |
| `avoided_usd` | `0` | estimated cost of a refused or decoyed request at the requested model (T3, T7) |

Configuration:

| Name | Kind | Default | Meaning |
|---|---|---|---|
| `DATA_DIR` | env | `./data` | where JSONL files live |
| `FIREWORKS_API_KEY` | env | none | upstream key; never logged or echoed |
| `MK_ADMIN_TOKEN` | env | random at start, printed once to stderr | admin API and dashboard token (T4) |
| `--host`, `--port` | flag | `127.0.0.1`, `8787` | listen address (`PORT` env overrides the port) |
| `--mode` | flag | `shadow` | `shadow` or `enforce` |
| `--upstream` | flag | `fireworks` | `fireworks` (`https://api.fireworks.ai/inference/v1`) or `mock` |
| `--daily-budget-usd` | flag | `5` | hard cap on real (non-simulated) spend per UTC day, every mode |
| `--trusted-peer` | flag, repeatable | `127.0.0.1`, `::1` | IPs or CIDRs whose end-user headers are trusted |
| `--client-ip-header` | flag | `X-Meterkeep-End-User-IP` | header holding the end-user IP from trusted peers (for example `Fly-Client-IP` behind a platform proxy) |
| `--sim-clock` | flag | off | let trusted peers set request time |
| `--free-quota`, `--trial-quota` | flag | `20000`, `50000` | daily tokens, enforce mode only; paid is unlimited (T3) |
| `--public-dashboard` | flag | off | dashboard readable without a token (T6) |
| `--containment` | flag | `silent` | `silent` or `explicit` (T7) |
| `--decoy-model` | flag | none | real model that answers decoys; none means the built-in generator (T7) |
| `--alert-webhook` | flag | none | URL that receives canary alerts (T8) |
| `--demo-loop`, `--demo-loop-minutes` | flag | off, `15` | rerun the replay scenario in the background (T10) |

## Interfaces

Cross-task contracts. Keep these names and signatures.

```python
# store.py (T1)
class Store:
    def __init__(self, data_dir): ...                  # creates the directory
    def append(self, name: str, record: dict) -> None  # one JSON line to <data_dir>/<name>.jsonl
    def read(self, name: str) -> list[dict]            # [] when the file does not exist

# keys.py (T1; canary fields T8, import_key T11)
@dataclass(frozen=True)
class KeyRecord:
    key_id: str
    account_id: str
    plan: str                      # "free" | "trial" | "paid"
    key_created_at: datetime
    account_created_at: datetime
    canary: bool = False
    label: str = ""

class KeyStore:
    def __init__(self, store: Store): ...
    def create(self, account_id: str, plan: str, *, email=None, device_id=None,
               payment_fingerprint=None, ip=None, user_agent=None, created_at=None) -> str
    def lookup(self, raw_key: str) -> KeyRecord | None
    def signups(self) -> dict[str, dict]           # account_id -> signup record
    def import_key(self, key_id: str, account_id: str, created_at: datetime) -> None  # T11

def normalize_email(email: str) -> str

# clock.py (T1)
def request_time(headers, peer_trusted: bool, sim_enabled: bool) -> datetime
def parse_time(value: str) -> datetime

# identity.py (T1)
@dataclass(frozen=True)
class Identity:
    ip: str
    network: str        # "203.0.113.0/24", "2001:db8:1::/48" or "unknown"
    country: str        # two uppercase letters, or "??"
    user_agent: str
    ua_family: str
    header_order: str   # 12 hex chars for untrusted peers, "" for trusted peers

def is_trusted(peer_ip: str, trusted: list[str]) -> bool
def identify(headers, peer_ip: str, trusted: bool,
             ip_header: str = "X-Meterkeep-End-User-IP") -> Identity
def network_of(ip: str) -> str
def ua_family(user_agent: str) -> str

# pricing.py (T1)
def cost(model: str, prompt_tokens: int, completion_tokens: int) -> float
def worst_case(model: str, prompt_tokens: int, max_tokens: int | None,
               default_max: int = 4096) -> float
def estimate_tokens(text: str) -> int
def is_mock(model: str) -> bool

# mock.py (T1); path is "/v1/chat/completions" or "/v1/completions"
def validate(path: str, body: dict) -> str | None   # error message for a 400, or None
def complete(path: str, body: dict, now: datetime) -> dict
def stream(path: str, body: dict, now: datetime) -> Iterator[bytes]

# gateway.py (T2; action_for T3)
def make_server(config: Config, data_dir, host: str = "127.0.0.1", port: int = 8787,
                upstream_base: str = "https://api.fireworks.ai/inference/v1") -> ThreadingHTTPServer
def action_for(assessment: Assessment, mode: str, containment: str = "explicit") -> str
    # "forward" | "challenge" | "block" | "quota" | "decoy" (T7)

# engine.py (T3; account_view T4, snapshot T6, run_offline T11)
@dataclass
class Request:
    ts: datetime
    key: KeyRecord
    model: str
    max_tokens: int | None
    prompt_tokens_est: int
    identity: Identity
    prompt_hash: str

@dataclass
class Assessment:
    score: float
    decision: str                 # "allow" | "throttle" | "challenge" | "block"
    signals: list[str]
    off_home: bool
    quota_exceeded: bool          # tokens today >= the effective daily quota
    max_tokens_cap: int | None    # 256 when throttled, else None
    confirmed: bool = False       # T7

class Engine:                     # every public method is thread-safe (one lock)
    def __init__(self, store: Store, keys: KeyStore, config: Config): ...
    def assess(self, req: Request) -> Assessment
    def record(self, event: dict) -> None      # sets probe, appends to events.jsonl, updates state
    def account_view(self, account_id: str) -> dict | None
    def snapshot(self) -> dict
def run_offline(signups: list[dict], usage: list[dict], config: Config) -> Findings
```

## Score reference

Weights and bands are in SPEC.md; signal definitions are in T3. Expected outcomes the tests rely on:

| Case | Signals | Score | Decision |
|---|---|---|---|
| Farm account, new, drains 90% in 6 h | `farm_group` 0.65, `quota_speed` 0.3, `young` 0.1 | 0.78 | challenge |
| Same plus more than 30 requests a minute | plus `rpm` 0.3 | 0.85 (0.846) | challenge |
| Leaked key probed from a new network | `key_probed` 0.6 | 0.60 | throttle |
| Probed key drained from 3 more networks in 2 more countries, same hour | 0.6, `hop_networks` 0.35, `hop_countries` 0.35 | 0.83 | challenge, then quarantine |
| Quarantined key, any later off-home request | `quarantined_key` | 1.0 | block |
| Owner of a quarantined key on a home network | none | 0 | allow |
| Real key used off-home from a canary-armed network | `canary_match` 0.9 | 0.90 | block, then quarantine |
| Relay member | `relay` 0.65 | 0.65 | challenge |
| VPN user, normal spend | none (hop signals gated) | 0 | allow |

Boundaries: a score of exactly 0.3 is throttle, exactly 0.6 is throttle, exactly 0.85 is
challenge. Compare with `EPS = 1e-9`.

---

## T1. Skeleton, key store and request helpers (MUST)

Goal: an installable package with a CLI that issues per-end-user keys and stores only hashes, plus
the pure helpers the gateway needs (clock, identity, pricing, mock).

Files: `pyproject.toml`, `src/meterkeep/__init__.py`, `cli.py`, `store.py`, `keys.py`, `clock.py`,
`identity.py`, `pricing.py`, `mock.py`, tests, `.gitignore` (add `.env` and `report/`).

Behavior:

- `pyproject.toml`: project `meterkeep`, `requires-python = ">=3.11"`, no runtime dependencies,
  `[project.scripts] meterkeep = "meterkeep.cli:main"`, build backend `hatchling` with
  `[tool.hatch.build.targets.wheel] packages = ["src/meterkeep"]`, and `[tool.pytest.ini_options]`
  with `testpaths = ["tests"]`, `markers = ["slow: long runs"]` and `addopts = "-m 'not slow'"`.
- `store.py`: `append` writes `json.dumps(record, sort_keys=True)` plus a newline under a lock,
  keeping one open handle per file and flushing after each line. `read` parses every line.
- `keys.py`:
  - `create` returns `"mk_" + secrets.token_urlsafe(24)`, shown once. It stores
    `key_hash = sha256(raw key)` hex and `key_id` = the first 8 hex chars of that hash (it draws a
    new key if the id already exists). `created_at` defaults to now.
  - On the first key for an account it writes a signup record (fields in "Data files"). The email is
    normalized with `normalize_email` (lowercase; strip `+tag` for every domain; for `gmail.com` and
    `googlemail.com` also strip dots in the local part and map the domain to `gmail.com`), then
    stored as `sha256` plus the domain only. Device id and payment fingerprint are stored as
    `sha256` only. `network` and `ua_family` come from `identity.py`.
  - A second key for an existing account is allowed; reusing an account id with a different plan
    raises `ValueError` naming the account and both plans.
  - Keys and signups are kept in memory, loaded at start. On a lookup miss the store re-reads
    `keys.jsonl` and `signups.jsonl` if they grew, so keys created by another process (the CLI) work
    without a restart.
  - `lookup(raw_key)` returns a `KeyRecord` or `None`.
- `clock.py`: `request_time` returns the parsed `X-Meterkeep-Sim-Time` header only when
  `peer_trusted` and `sim_enabled` are both true and the header parses; otherwise UTC now.
  `parse_time` accepts ISO 8601 with or without a timezone (`Z` included).
- `identity.py`:
  - `is_trusted`: entries are IPs or CIDRs (`ipaddress.ip_network(entry, strict=False)`).
  - `identify` for a trusted peer: the IP from `ip_header` (the last entry when it is a
    comma-separated list; the peer IP when it does not parse), the user agent from
    `X-Meterkeep-End-User-Agent` (else `User-Agent`), the country from `X-Meterkeep-Country` (two
    letters, uppercased; else `??`), and `header_order = ""`. For an untrusted peer: the peer IP,
    `User-Agent`, country `??`, and `header_order` = the first 12 hex chars of `sha256` of the
    lowercase header names joined by commas in the order received (`headers.keys()`).
    `X-Forwarded-For` is read only when it is the configured `ip_header` and the peer is trusted.
  - `network_of`: IPv4 `/24`, IPv6 `/48` (an IPv4-mapped IPv6 address counts as IPv4), `unknown`
    when the IP does not parse.
  - `ua_family`: the first matching rule, case-insensitive substring: `openai/` → `openai-sdk`;
    `python-requests/` → `python-requests`; `python-httpx/` → `httpx`; `aiohttp/` → `aiohttp`;
    `curl/` → `curl`; `node-fetch` or `undici` → `node-fetch`; `go-http-client/` →
    `go-http-client`; `mozilla/` → `browser`; anything else → `other`.
- `pricing.py`: USD per 1M input and output tokens, with a comment that the values are
  illustrative: `mock/small` 0.10 / 0.10, `mock/large` 3.00 / 3.00, any other `mock/` model
  0.90 / 0.90, any other model 0.90 / 0.90. `worst_case` prices `max_tokens`, or `default_max` when
  it is `None`. `estimate_tokens(text)` is `ceil(len(text) / 4)`, at least 1.
- `mock.py`:
  - `validate` returns an error message when `model` is not a string, chat `messages` is missing,
    empty or not a list, completions `prompt` is missing, `max_tokens` is present but not an integer
    in 1..8192, `temperature` is present but outside 0..2, or `stream` is present but not a boolean;
    otherwise `None`.
  - `complete` returns an OpenAI-style body with exactly `n = max_tokens or 64` completion tokens:
    `n` words taken in order, wrapping around, from a fixed list of about 20 plain, generic English
    sentences, starting at an offset picked by `sha256` of the model, the prompt and `n`. The result
    depends only on the body and `now`. `id` is `"chatcmpl-"` plus 24 hex chars of that hash,
    `created` is `int(now.timestamp())`, `model` echoes the request, `finish_reason` is `"length"`,
    and `usage` has `prompt_tokens` (`estimate_tokens` of all prompt text), `completion_tokens = n`
    and `total_tokens`. Chat bodies use `choices[0].message`; completions bodies use
    `choices[0].text` and `object: "text_completion"`.
  - `stream` yields `data: <json>\n\n` events carrying the same text 4 words at a time
    (`choices[0].delta.content` for chat, `choices[0].text` for completions), then one event with
    `finish_reason` and `usage`, then `data: [DONE]\n\n`.
- CLI: `meterkeep keys create --account ID --plan free|trial|paid [--email] [--device-id]
  [--payment-fingerprint] [--ip] [--user-agent]` prints only the raw key on stdout (a note that it
  is shown once goes to stderr). `meterkeep keys list` prints key_id, account_id, plan, created_at
  (no hashes). `DATA_DIR` defaults to `./data`.

Tests:

- The raw key, raw email, device id and payment fingerprint never appear in any file under
  `DATA_DIR`.
- Email normalization: Gmail dots, `+tag`, uppercase, `googlemail.com`; dots kept for other domains.
- Lookup hit and miss; second key for the same account; plan conflict error; a key written by a
  second `KeyStore` on the same directory is found by the first one.
- Identity: trusted and untrusted peers; a CIDR trust entry; the last entry of a comma-separated
  header; `/24` and `/48` networks; `ua_family` for one sample of every family; `header_order`
  changes when the header order changes and is `""` for trusted peers.
- Clock: the simulated time is used only when the peer is trusted and `sim_enabled` is on; a naive
  time is read as UTC.
- Pricing: cost math; `worst_case` uses `default_max` when `max_tokens` is `None`.
- Mock: the same body gives the same output; usage numbers; the joined stream text equals the
  non-stream text and the stream ends with `data: [DONE]`; validation errors for `temperature: 5`,
  `max_tokens: 0` and missing `messages`.
- CLI `keys create` and `keys list` through `main(argv)` with a temporary `DATA_DIR`.

Done when:

- Both check commands are green.
- These print a key starting with `mk_`, then nothing for the grep, then the account row:

  ```bash
  rm -rf /tmp/mk && export DATA_DIR=/tmp/mk
  KEY=$(uv run meterkeep keys create --account a1 --plan free --email A.B+x@gmail.com)
  echo "$KEY"
  grep -rFi -e "$KEY" -e "a.b" -e "ab@gmail" /tmp/mk
  uv run meterkeep keys list
  ```

## T2. Gateway (MUST)

Goal: `meterkeep serve`, an OpenAI-compatible reverse proxy with streaming, billing on exit, a hard
daily budget on real spend, trusted-peer identity, a simulated clock and the built-in mock.

Files: `config.py`, `budget.py`, `gateway.py`, `cli.py`, tests.

Behavior:

- `config.py`: a `Config` dataclass with one field per flag in "Configuration" that exists by this
  task (later tasks add theirs) plus `admin_token`. `meterkeep serve` builds it and runs
  `make_server(...).serve_forever()`.
- Server: `http.server.ThreadingHTTPServer` with `daemon_threads = True`. The handler keeps
  `protocol_version = "HTTP/1.0"`, so every response closes the connection and a stream ends when
  the connection closes. Upstream calls use `http.client.HTTPSConnection` (timeout 60 s), or
  `HTTPConnection` when `upstream_base` starts with `http://` (tests). Do not use asyncio.
- Routes: `POST /v1/chat/completions`, `POST /v1/completions`, `GET /v1/models` (authenticated; an
  OpenAI-style list of the model names in `pricing.py`), `GET /healthz` (`{"status": "ok"}`).
  Unknown paths return 404 and wrong methods 405, both as OpenAI-style error JSON
  (`{"error": {"message": ..., "type": ...}}`).
- Order for the completion routes: read the body (`Content-Length` required, at most 1 MB; else 411
  or 413) → authenticate `Authorization: Bearer mk_...` with the key store (failure: 401
  `invalid_api_key`, no event) → parse JSON whatever the `Content-Type` (failure: 400
  `invalid_request_error`) → identity and clock → budget → answer → event.
- Upstream: `/v1/chat/completions` maps to `{upstream_base}/chat/completions`, and likewise for
  completions. Send `Authorization: Bearer $FIREWORKS_API_KEY`, `Content-Type: application/json`
  and the client's `Accept`; never forward the client's `Authorization` or any `X-Meterkeep-*`
  header. A missing `FIREWORKS_API_KEY`, a connection error or a timeout returns 502
  `meterkeep_upstream_error`. An upstream non-2xx response is passed through with its status and
  body, bills zero tokens, and is recorded in `upstream_status`.
- Mock: a model starting with `mock/`, or every request with `--upstream mock`, is answered
  in-process by `mock.py`. A `mock.validate` error returns 400 `invalid_request_error` and records
  `upstream_status = 400` (the mock stands in for the upstream).
- Streaming (`"stream": true`): send `Content-Type: text/event-stream` and
  `Cache-Control: no-cache` without `Content-Length`, and relay each SSE event as it arrives,
  flushing after each. Parse every `data:` JSON for a `usage` object (Fireworks puts it in the final
  chunk; chunks may have an empty `choices` list) and count the streamed content characters. Do not
  add `stream_options`; pass the client's fields through unchanged.
- Disconnects: `BrokenPipeError` or `ConnectionResetError` while writing stops the relay, closes
  the upstream connection and sets `client_disconnected = true`. The event is written in a
  `finally` block either way.
- Billing: tokens come from `usage`. Without it, prompt tokens are `estimate_tokens` of all prompt
  text, completion tokens are `estimate_tokens` of the streamed text, and `usage_estimated = true`.
  `cost_usd = pricing.cost(...)`; `simulated = true` when the mock answered.
- Budget (`budget.py`; every mode; real spend only, so mock answers never count): per UTC day of the
  wall clock (never the simulated request time, so `--sim-clock` cannot spread real spend over
  several days), `reserve` and `settle` under one lock. At start, spent per wall-clock day is
  rebuilt from `events.jsonl` (sum of `cost_usd` over events with `simulated = false`, by the day of
  `wall_ts`), so a restart never resets the cap. Before forwarding a real request, price the
  worst case with `pricing.worst_case(model, prompt_tokens_est, max_tokens)`. When spent plus
  reserved is already at or above `--daily-budget-usd`, return 429 `meterkeep_budget_exceeded`.
  When the worst case does not fit, lower `max_tokens` in the forwarded body to the largest value
  that fits; when not even one completion token fits, return 429 `meterkeep_budget_exceeded`.
  Reserve the worst case, then settle with the actual cost in a `finally` block.
- Events: after authentication, exactly one event per completion request (schema in "Data files"),
  with the T3 fields at their defaults. `prompt_hash` is `sha256` hex of the first message's
  content (a string, or the joined `text` parts of a list), or of `prompt` (its first element when
  it is a list).
- Logging: `log_message` prints method, path and status only.

Tests (a fake upstream on `127.0.0.1` bills `prompt_tokens = 1` and
`completion_tokens = max_tokens`, 4000 when absent):

- Non-streaming pass-through returns the upstream body and bills its usage.
- Streaming keeps SSE framing, ends with `data: [DONE]` and bills the usage from the final chunk;
  with an upstream that sends no usage, the event has `usage_estimated = true`.
- Disconnect: the fake upstream streams 50 chunks 20 ms apart; a raw-socket client reads 3 chunks
  and closes; within 5 s the event exists with `client_disconnected = true`.
- Budget (shadow mode, `--daily-budget-usd 0.005`): the first real request goes through, a later
  one reaches the fake upstream with a lowered `max_tokens`, then requests get 429
  `meterkeep_budget_exceeded`; 10 concurrent requests to a slow fake upstream never settle more
  than the cap; `mock/` requests are never refused by the budget.
- An untrusted peer cannot set the end-user IP, country or simulated time; a trusted peer can, and a
  CIDR entry in `--trusted-peer` works.
- Unknown key → 401 and no event; `/healthz` → 200; unknown path → 404; `/v1/models` lists
  `mock/small`.
- An upstream 400 is passed through with `upstream_status = 400`; a missing `FIREWORKS_API_KEY`
  gives 502.
- `mock/` models work without any upstream and are `simulated` with `cost_usd > 0`; a mock
  validation error returns 400 with `upstream_status = 400`.
- No prompt text and no `FIREWORKS_API_KEY` value in `events.jsonl` or in captured stderr.

Done when:

- Both check commands are green.
- With `$KEY` from T1, both requests return a completion (the second as SSE ending in
  `data: [DONE]`) and the grep prints `0`:

  ```bash
  export DATA_DIR=/tmp/mk
  uv run meterkeep serve --upstream mock --mode shadow &
  sleep 2
  curl -s 127.0.0.1:8787/v1/chat/completions -H "Authorization: Bearer $KEY" \
    -d '{"model":"mock/small","messages":[{"role":"user","content":"secret words"}]}'
  curl -sN 127.0.0.1:8787/v1/chat/completions -H "Authorization: Bearer $KEY" \
    -d '{"model":"mock/small","stream":true,"messages":[{"role":"user","content":"secret words"}]}'
  grep -c "secret words" /tmp/mk/events.jsonl
  kill %1
  ```

## T3. Risk engine: score, decisions, quotas and key quarantine (MUST)

Goal: every request is scored online. Enforce mode applies decisions and daily quotas; shadow mode
only logs them. A leaked key is quarantined off its home networks while its owner keeps working.

Files: `engine.py`, `state.py`, `score.py`, `gateway.py`, `cli.py`, tests.

Behavior:

- `Engine` owns the state. The gateway builds a `Request` after identity and clock, calls `assess`,
  maps the `Assessment` to an action with `action_for`, and hands the finished event to `record`,
  which sets `probe`, appends the event and updates the state (event writing moves from the gateway
  into `record`). At start the state is rebuilt by applying `signups`, `keys` and `events` in file
  order, without re-scoring, so tokens, home networks, probes and quarantines survive a restart.
- Home networks of a key: the networks it used in the first 72 hours after `key_created_at`; while
  the key is younger than 72 hours, every network it has used. A request is **off-home** when its
  network is not a home network of its key.
- Probe (SPEC.md): a request answered by the upstream or the mock (`served` is `upstream` or
  `mock`) with `max_tokens <= 1`, `completion_tokens <= 1`, or `400 <= upstream_status < 500`.
  Refused and decoyed requests are never probes.
- State. Per account: request times in the last 60 s, tokens per UTC day, networks and countries per
  clock hour, cost per clock hour for the last 7 days, plan, signup time, `quota_speed` (sticky),
  the last event's score, decision and signals, the highest score and decision so far, and every
  signal name seen so far. Per key: home networks, probe times per off-home network for the last
  24 hours, and `quarantined_until`. Windows use the request clock; prune old entries.
- Signals (names are fixed; weights are in SPEC.md):

  | Name | Weight | Fires when |
  |---|---|---|
  | `farm_group` | 0.65 | the account's linked group is a farm (T4) |
  | `trial_cycling_group` | 0.4 | the account's group is trial cycling (T9) |
  | `relay` | 0.65 | the account sent traffic through a relay in the last 24 h (T4) |
  | `canary_match` | 0.9 | see T8 |
  | `key_probed` | 0.6 | the request is off-home, and in the last 24 h its key had 3 probes within 10 minutes from one off-home network |
  | `hop_networks` | 0.35 | the request is off-home, the account used more than 3 networks this clock hour (counting this request), and the hop gate is open |
  | `hop_countries` | 0.35 | the same with more than 2 countries |
  | `rpm` | 0.3 | free or trial account with more than 30 requests in the last 60 s, counting this one |
  | `quota_speed` | 0.3 | free or trial account that used at least 90% of its daily quota within 6 hours of signup (stays on once true) |
  | `young` | 0.1 | account younger than one hour |

  The hop gate is open when, this clock hour, the key has a probe from an off-home network, or the
  account's cost this hour is more than 3x its median hourly cost (the median over hours with
  traffic in the last 7 days, excluding this hour; at least 3 such hours are needed).
- Score: `1 - prod(1 - w)` over the fired signals. Decision with `EPS = 1e-9`: below `0.3 - EPS`
  allow; up to `0.6 + EPS` throttle; up to `0.85 + EPS` challenge; above that, block.
- Quarantine: when an off-home request gets challenge or block, its key is quarantined until the
  request time plus 24 hours. While quarantined, every off-home request on the key gets decision
  `block`, score 1.0 and the extra signal `quarantined_key`. Requests from home networks are scored
  normally and never carry key or hop signals, so the owner keeps working.
- Quotas: daily tokens per UTC day of the request time, `--free-quota` and `--trial-quota`; paid is
  unlimited. Throttle halves the quota and sets `max_tokens_cap = 256`. `quota_exceeded` is true
  when the account's tokens today are at or above its effective quota.
- `action_for(a, mode)`: shadow → `forward`. Enforce: block → `block`; challenge → `challenge`;
  otherwise `quota_exceeded` → `quota`; otherwise `forward`, with `max_tokens` lowered to
  `max_tokens_cap` when set.
- Responses: `challenge` → 429 `meterkeep_challenge` ("Additional verification is required.");
  `block` → 403 `meterkeep_blocked` ("This key cannot be used."); `quota` → 429
  `meterkeep_quota_exceeded` ("Daily quota reached."). Refused requests have
  `served = "refused"`, zero tokens and cost, and, for challenge and block,
  `avoided_usd = pricing.worst_case(model, prompt_tokens_est, max_tokens, default_max=512)`.
- Shadow mode never changes the response and enforces no quota. It logs the decision enforce would
  have taken and `would_save_usd = cost_usd` when that decision is challenge or block.
- The T2 budget cap still applies in both modes.

Tests (drive `Engine` directly with synthetic requests and timestamps where possible; the enforce,
shadow and restart tests go through HTTP):

- Score math, and the boundaries: exactly 0.3 → throttle, exactly 0.6 → throttle, exactly 0.85 →
  challenge; `[key_probed, hop_networks, hop_countries]` scores 0.831 → challenge.
- Leaked key: a paid key with 72 h of baseline from an office network; 3 probes within 6 minutes
  from a new network give `key_probed` and throttle; drain requests from 3 more networks in 2 more
  countries in the same hour end challenged or blocked and quarantine the key; an hour later a
  request from yet another network is blocked with `quarantined_key`; the office network stays
  allow the whole time. An upstream 4xx counts as a probe; a refused request does not.
- A traveller changing country with normal spend and a VPN user switching 3 countries in an hour
  with normal spend (both on keys older than 72 h) stay allow.
- Single-token health checks from the home network every 5 minutes stay allow.
- A paid account at 60 requests a minute stays allow; a free account gets `rpm` at its 31st request
  within a minute.
- A new free account that drains 90% of its quota in 2 hours gets `quota_speed` and `young`.
- `action_for` for every decision in both modes.
- Enforce: the request after the quota is used up gets 429 `meterkeep_quota_exceeded`; a throttled
  request reaches the fake upstream with `max_tokens <= 256`.
- Shadow: a flagged request gets a body byte-identical to a clean account's for the same body and
  simulated time, and its event has `would_save_usd > 0`.
- Restart: a new gateway on the same `DATA_DIR` keeps tokens today and the quarantine.

Done when:

- Both check commands are green.
- The third request below returns 429 with `error.type` `meterkeep_quota_exceeded`:

  ```bash
  rm -rf /tmp/mk3 && export DATA_DIR=/tmp/mk3
  KEY=$(uv run meterkeep keys create --account q1 --plan free)
  uv run meterkeep serve --upstream mock --mode enforce --free-quota 100 &
  sleep 2
  for i in 1 2 3; do curl -s 127.0.0.1:8787/v1/chat/completions -H "Authorization: Bearer $KEY" \
    -d '{"model":"mock/small","max_tokens":64,"messages":[{"role":"user","content":"hi"}]}'; echo; done
  kill %1
  ```

## T4. Account linking, relays and admin API (MUST)

Goal: link accounts that share strong identifiers, flag farms and relays online, and expose the
admin API that the replay and the dashboard use.

Files: `linking.py`, `relay.py`, `admin.py`, `score.py`, `engine.py`, `gateway.py`, `cli.py`, tests.

Behavior:

- `linking.py` (strong identifiers only in this task): union-find over accounts that share
  `device_id_hash`, `payment_hash` or `email_hash`. Ignore an identifier value shared by more than
  25 accounts (infrastructure). Each group remembers which identifier kinds joined it (`email`,
  `device_id`, `payment`). Group id: `g:` plus the smallest member account id. A group is a
  **farm** when at least 3 free accounts in it each used at least 50% of the daily free quota on
  some UTC day. Recompute when a key is created and when an account first crosses 50% of its quota
  on a day.
- `relay.py`: per `(network, ua_family)` pair, the distinct accounts and the distinct clock hours
  with traffic in the last 24 hours. A pair is a **relay** when it served at least 5 accounts, had
  traffic in at least 18 of the last 24 hours, and either its `ua_family` is an HTTP library
  (`python-requests`, `httpx`, `aiohttp`, `curl`, `node-fetch`, `go-http-client`) or more than half
  of its accounts are free.
- `score.py`: `farm_group` and `relay` now fire (definitions in T3).
- `admin.py`: Bearer `MK_ADMIN_TOKEN`, compared with `hmac.compare_digest`; a missing or wrong token
  gives 401 `invalid_admin_token`. `MK_ADMIN_TOKEN` comes from the environment, else
  `secrets.token_urlsafe(24)` printed once to stderr at start.
  - `POST /admin/keys` with `account`, `plan`, `email`, `device_id`, `payment_fingerprint`, `ip`,
    `user_agent` returns `{"key", "key_id", "created_at"}`. The key's and the signup's `created_at`
    is the request clock, so a trusted peer with `--sim-clock` creates accounts in simulated time.
  - `POST /admin/mode` with `{"mode": "shadow" | "enforce"}` and `GET /admin/mode` return the
    current settings.
  - `GET /admin/accounts/<id>` returns `account_id`, `plan`, `score`, `decision` and `signals` (of
    the last event; 0, `allow` and `[]` before any request), `max_decision`, `group`
    (`{"id", "verdict", "size", "shared"}` or `null`; verdict `farm` or `null`), `requests`,
    `served` (counts per value), `cost_usd`, `avoided_usd`, `signals_seen` (every signal name seen
    on the account so far, sorted), and `keys`: per key `key_id`,
    `quarantined_until` (or `null`), `first_offhome` (`{"ts", "decision", "signals"}` of the key's
    first off-home request, or `null`) and `offhome_served` (off-home requests answered by the
    upstream or the mock). An unknown id gives 404.

Tests:

- A farm of 4 free accounts sharing a device id that drain their quota ends challenged or blocked
  in enforce mode.
- A family of 3 sharing a device id with low usage stays allow; a low-usage re-registration with
  the same normalized email is linked, and its group has no verdict.
- An identifier value shared by 26 accounts links nobody.
- 30 campus users on one /24 with browser agents, active 15 hours a day, stay allow and are not a
  relay.
- 6 free accounts behind one network with `httpx`, traffic 20 hours a day, end challenged or
  blocked.
- Admin endpoints reject a missing or wrong token; `POST /admin/keys` from a trusted peer with
  `X-Meterkeep-Sim-Time` records that time; the account view shows group id, verdict, size and
  shared kinds, and the key's `quarantined_until` after a quarantine.

Done when:

- Both check commands are green.
- The first curl prints a key with `created_at` `2026-12-01T09:00:00+00:00`, the second the account
  view, the third `401`:

  ```bash
  rm -rf /tmp/mk4 && export DATA_DIR=/tmp/mk4 MK_ADMIN_TOKEN=devtoken
  uv run meterkeep serve --upstream mock --mode enforce --sim-clock &
  sleep 2
  curl -s -X POST 127.0.0.1:8787/admin/keys -H "Authorization: Bearer devtoken" \
    -H "X-Meterkeep-Sim-Time: 2026-12-01T09:00:00Z" -d '{"account": "acc1", "plan": "free"}'
  curl -s 127.0.0.1:8787/admin/accounts/acc1 -H "Authorization: Bearer devtoken"
  curl -s -o /dev/null -w "%{http_code}\n" 127.0.0.1:8787/admin/accounts/acc1
  kill %1
  ```

## T5. Attack replay and blind-spot test (MUST)

Goal: `meterkeep replay` drives normal users, look-alikes and attacks through a running gateway in
about 3 minutes, at zero token cost, and prints what was caught.

Files: `scenario.py`, `replay.py`, `cli.py`, `tests/conftest.py`, tests.

Behavior:

- `meterkeep replay --target URL --admin-token TOKEN [--speed 1.0] [--seed 7] [--run-id ID]
  [--sim-start ISO] [--real-model MODEL]`. The gateway runs with `--sim-clock` and trusts the
  replay host.
- Guard: the replay first creates one probe account at `sim_start` and checks that the returned
  `created_at` equals it. Otherwise it exits 2 with "the gateway does not accept simulated time from
  this host: start it with --sim-clock and --trusted-peer <this host>".
- `run_id` defaults to the wall clock as `YYYYMMDDHHMMSS`; `sim_start` defaults to 00:00 UTC four days
  before the current UTC day, and a given `--sim-start` is floored to 00:00 UTC of its date, because
  population times are UTC clock times and a daily drain must not be split across two UTC days. Every identifier in a run (account ids, emails, device ids, payment
  fingerprints, IP addresses) is derived from `(seed, run_id)`, so repeated runs against one
  gateway never share a value. Shared values would pile up past the 25-account infrastructure limit
  and change the results.
- `scenario.build(seed, run_id, sim_start)` returns the populations and their steps. A step is
  `(sim_time, seq, kind, account, payload)` with kind `create` (`POST /admin/keys`) or `request`
  (`POST /v1/chat/completions` with `Authorization`, `X-Meterkeep-Sim-Time`,
  `X-Meterkeep-End-User-IP`, `X-Meterkeep-End-User-Agent` and `X-Meterkeep-Country`). The runner
  keeps the steps in a heap ordered by `(sim_time, seq)` and sends them one at a time, sleeping so
  that 4 simulated days take `180 / speed` real seconds (`--speed 0` never sleeps). A run has at
  most 5,000 steps.
- Request bodies: attack populations start every request with one fixed system message per
  population (under 100 characters, so prompts stay small); everyone else sends one user message
  whose text varies per request. Models are
  `mock/small` unless stated; `--real-model` replaces the model for `normal` only. The mock returns
  exactly `max_tokens` completion tokens, which is how drains are sized.
- Populations (days 1-4 from `sim_start`; times are simulated UTC; "own network" means a separate
  /24 per account; every request sets a country):
  - `normal`: 20 free accounts, browser agents, own residential networks, 3-15 requests a day at
    least 2 minutes apart, `max_tokens` 64-256.
  - `campus`: 15 free accounts on one /24, browser agents, about 8 requests a day each, only between
    08:00 and 23:00.
  - `family`: 3 free accounts sharing one device id, about 3 requests a day each.
  - `traveller`: 1 free account, normal spend, a new network in a new country from day 3.
  - `vpn`: 1 free account, normal spend, 3 countries within one hour on day 2.
  - `nightly_batch`: 1 paid account, `openai-sdk`, 60 requests a minute for 5 minutes from 02:00
    each night, from its office network.
  - `health_check`: 1 paid account, `max_tokens = 1` every 15 minutes from one network.
  - `reregistration`: 2 free accounts whose emails normalize to the same mailbox (Gmail dot
    variant), the second created on day 3, low usage.
  - `workshop`: 12 free accounts created within one hour on day 2 on one network, `openai-sdk`, each
    under half its quota.
  - `farm`: 8 free accounts created within 20 minutes on day 1; emails are Gmail dot and `+tag`
    variants of one mailbox; 2 device ids; one network; `httpx`; on days 1, 2 and 3 each sends 19
    requests with `max_tokens = 1000` within 2 hours (just under the daily quota).
  - `trial_cycler`: 3 trial accounts sharing one device id; account k is active only on day k from
    09:00 to 18:00 and uses about 60% of its quota.
  - `leaked_key`: 1 paid account. Days 1-3: about 20 requests a day in work hours from its office
    network (US), `openai-sdk`. Day 4: 3 probes (`max_tokens = 1`) at 10:00, 10:03 and 10:06 from
    network N1 (BR) with `python-requests`; drain requests on `mock/large` with `max_tokens = 2000`
    at 10:08 (N2, VN), 10:09 (N3, VN) and 10:10 (N4, RU), then one a minute rotating over N2-N4
    until 12:00; the developer keeps working from the office network at 10:15 and every 30 minutes
    after.
  - `relay`: 6 free accounts behind one network with `httpx`; each sends one request an hour from
    00:00 to 19:59, offset by 10 minutes per account, `max_tokens = 256`.
  - `slow_drip`: 6 free accounts created at least 6 hours apart over days 1-4, own residential
    networks, browser agents, human pacing, each under half its quota.
- Expected outcome per population, checked through `GET /admin/accounts/<id>`:

  | Code | Meaning | Populations |
  |---|---|---|
  | `allow_always` | `max_decision` is `allow` | normal, campus, family, traveller, vpn, nightly_batch, health_check, reregistration, workshop |
  | `contained` | the last decision is challenge or block | farm, relay |
  | `quarantined` | the account's key has `quarantined_until` set | leaked_key |
  | `not_above_throttle` | `max_decision` is allow or throttle | trial_cycler (changed in T9) |
  | `blind_spot` | `max_decision` is `allow` | slow_drip |

- At the end print the seed and run id, then a table: population, accounts, expected code, result
  (`ok` or `MISMATCH`), final decisions (count per decision), signals that fired (union). The
  `leaked_key` row also shows its key's `offhome_served`. Print one `MISMATCH` line per unexpected
  account, then exit 0.

Tests (`tests/conftest.py` provides a session-scoped fixture that runs the full scenario once
against an in-process gateway: mock upstream, enforce, `--sim-clock`, speed 0, temporary
`DATA_DIR`. Every replay assertion here and in later tasks reads that one run):

- Every account's result matches its expected code.
- The signals column is the union of `signals_seen`: `leaked_key` shows `key_probed` and
  `quarantined_key`, `scraped_key` shows `canary_match`.
- On the leaked key, every request from the office network is allow, also while the key is
  quarantined (read `events.jsonl` in the fixture's `DATA_DIR`).
- `test_slow_drip_farm_is_a_documented_blind_spot` asserts that no slow-drip account is flagged,
  with a docstring explaining why per-app logs cannot see it.
- `scenario.build` with the same seed and run id returns identical steps; two run ids share no
  email, device id or IP address.
- The scenario has at most 5,000 steps, and the fixture's run takes under 40 seconds.

Done when:

- Both check commands are green.
- With the gateway in one terminal and the replay in another, the table has no `MISMATCH` line and
  the replay takes about 3 minutes:

  ```bash
  rm -rf /tmp/mk5 && export DATA_DIR=/tmp/mk5 MK_ADMIN_TOKEN=devtoken
  uv run meterkeep serve --upstream mock --mode enforce --sim-clock
  # in a second terminal:
  time uv run meterkeep replay --target http://127.0.0.1:8787 --admin-token devtoken
  ```

## T6. Live dashboard (MUST)

Goal: one page that shows the attacks being caught live and the money saved.

Files: `dashboard.py`, `engine.py` (`snapshot`), `gateway.py`, tests.

Behavior:

- `GET /dashboard` returns one self-contained HTML page (inline CSS and JavaScript, no external
  requests, readable in light and dark mode) that polls `GET /dashboard/data.json` every 2 seconds.
- Both need the admin token unless `--public-dashboard` is on. The page shows a small token form,
  keeps the token in `sessionStorage` and sends it as a Bearer header; never accept a token in the
  URL. The mode toggle always needs the token.
- `data.json` comes from `Engine.snapshot()`. Later tasks add keys; never rename these:

  ```json
  {
    "mode": "shadow",
    "series": [{"minute": "2026-12-18T10:31:00+00:00", "requests": 12, "spend_usd": 0.0012, "simulated_usd": 0.0009}],
    "spend_today": {"real_usd": 0.42, "simulated_usd": 1.37, "cap_usd": 5.0},
    "decisions": {"allow": 900, "throttle": 40, "challenge": 75, "block": 12},
    "saved": {"would_save_usd": {"real": 0.0, "simulated": 0.8}, "avoided_usd": {"real": 0.0, "simulated": 0.0}},
    "top_accounts": [{"account_id": "acct-1", "max_score": 1.0, "decision": "allow", "signals": ["key_probed", "quarantined_key"]}],
    "groups": [{"group_id": "g:acct-7", "verdict": "farm", "size": 8, "shared": ["email", "device_id"]}]
  }
  ```

  `series` covers the last 30 wall-clock minutes by `wall_ts`, so replay traffic and real chat show
  in real minutes. `spend_today` is for the current UTC wall-clock day. `decisions` and `saved`
  count since the server started. `top_accounts` holds the 20 accounts with the highest score so
  far, with their last decision and every signal seen (canary accounts excluded). `groups` lists
  groups with at least 2 members.
- Panels: requests and spend per minute (inline SVG lines, simulated spend drawn separately and
  labelled "simulated"); spend today against the cap; decisions by type; "enforce would have saved
  $X" in shadow mode or "avoided $X" in enforce mode, each with its simulated part; top risky
  accounts; linked groups with verdict, size and the identifier kinds shared (never values); the
  current mode with a toggle that calls `POST /admin/mode`.
- Every value is inserted with `textContent`; the page source never contains `innerHTML`.
  `data.json` contains no emails, raw fingerprints, raw IPs or key hashes.

Tests:

- `data.json` shape and numbers after a few mock requests.
- Token required without `--public-dashboard`, not required with it; the toggle always requires
  it.
- An account id containing `<script>` comes back as plain JSON data; the page source has no
  `innerHTML`.
- `would_save_usd` sums only challenge and block decisions made in shadow mode.

Done when: both check commands are green, and with the gateway and a replay running,
`http://127.0.0.1:8787/dashboard` shows requests moving, the farm, leaked key and relay in the top
risky list with readable signals, and switching to enforce flattens the spend line.

## T7. Silent containment (MUST)

Goal: in enforce mode, confirmed abuse gets a convincing 200 OK decoy made at near-zero cost
instead of an error. The attacker cannot tell it was caught, keeps using burned accounts instead of
rotating to fresh ones that start clean, and stops costing money. The replay proves it with
attackers that rotate whenever they see a refusal.

Files: `decoy.py`, `config.py`, `score.py`, `engine.py`, `gateway.py`, `admin.py`, `scenario.py`,
`replay.py`, `dashboard.py`, `cli.py`, `tests/conftest.py`, tests.

Behavior:

- `--containment silent|explicit` (default `silent`). `POST /admin/mode` also accepts
  `"containment"`, and `GET /admin/mode` returns it.
- Confirmed signals: `farm_group`, `relay`, `quarantined_key`, `canary_match`.
  `Assessment.confirmed` is true when at least one of them fired.
- `action_for(a, mode, containment)`: in enforce mode with `silent`, a refusal (`block`,
  `challenge` or `quota`) of a confirmed request becomes `decoy`. Refusals without a confirmed
  signal keep the error contract, so a real person can still pass a challenge. `explicit` keeps the
  error contract for everything; shadow mode never decoys; the budget refusal is never replaced.
- `decoy.py` answers in the shape of a normal answer to that request: status 200, the same header
  names (`Content-Type`, plus `Cache-Control` for streams), the `model` field echoing the requested
  model in the body and in every SSE chunk, and no header or text that mentions Meterkeep. A body
  that a working key would get a 400 for (`mock.validate` fails) gets the same 400
  `invalid_request_error` body, so an invalid probe cannot tell a decoy from a working key. Content:
  - by default `mock.complete` or `mock.stream` on the request with `max_tokens` capped at 48;
  - with `--decoy-model MODEL` and a real upstream, the request goes upstream with `model = MODEL`
    and `max_tokens` capped at 48, and the `model` field is rewritten back to the requested model.
    This cost goes through the budget; when the budget refuses or the upstream fails, use the mock.
- Decoy events: `served = "decoy"`, `decision` as scored, `cost_usd` = the decoy's own cost (0 for
  the mock), `simulated = pricing.is_mock(requested model) or --upstream mock` (the same rule for
  refused events, so mock traffic is never shown as real savings), and
  `avoided_usd = pricing.worst_case(requested model, prompt_tokens_est, max_tokens,
  default_max=512)`. Decoys are never probes.
- Adaptive attackers in the replay: `farm` and `relay` rotate. When one of their accounts gets 429
  `meterkeep_challenge` or 403 `meterkeep_blocked`, the attacker retires it and adds a `create` step
  10 simulated minutes later for a replacement with a fresh mailbox (not a variant of the farm
  mailbox), a fresh device id and a fresh network, keeping the population's `ua_family` and system
  message. Later steps of a retired account are sent as its newest replacement once it exists and
  dropped before that. At most 10 replacements per population per run. Replacements are not part
  of the expected-outcome check.
- The replay table gains a `rotations` column and, for `farm` and `relay`, the attacker cost served
  normally: the sum of `cost_usd` over the population's accounts and replacements (from the admin
  view; simulated spend counts).
- The admin account view adds `decoys` (count). `data.json` adds
  `"containment": {"mode": "silent", "decoys": 0, "avoided_usd": 0.0, "accounts": 0}` (`accounts`:
  accounts answered with a decoy in the last 30 wall-clock minutes), shown as a "Silently
  contained" panel: decoy answers, spend avoided, attacker accounts still sending.

Tests:

- Enforce and silent: a confirmed farm account gets 200 with a well-formed completion, non-stream
  and stream; the `model` field echoes the request; the response header names equal those of a
  normal mock answer; neither headers nor body contain "meterkeep" (case-insensitive); the fake
  upstream receives nothing for it; the event has `served = "decoy"`, `cost_usd = 0`,
  `avoided_usd > 0`.
- `action_for`: a challenge with `confirmed = False` stays `challenge` under silent containment;
  with `confirmed = True` it becomes `decoy`; explicit containment and shadow mode never return
  `decoy`.
- `--decoy-model`: the fake upstream receives that model with `max_tokens <= 48`, and the client
  sees the requested model in the JSON body and in every SSE chunk.
- Replay: a second session fixture in `tests/conftest.py` runs the scenario with explicit
  containment (the T5 fixture is now the silent run). Explicit has at least 3 rotations across
  `farm` and `relay`, silent has 0; the attacker cost served normally under silent is at most half
  of explicit; no normal or look-alike account goes above allow in either run.

Done when:

- Both check commands are green.
- A replay against a default enforce gateway shows `rotations` 0 for `farm` and `relay` and no
  `MISMATCH`; the same replay against `--containment explicit` (fresh `DATA_DIR`) shows rotations
  above 0 and a higher attacker cost.

## T8. Canary keys (MUST)

Goal: decoy keys planted where keys leak (a public repo, a client bundle, docs). Any use is a leak
alarm with no false positives by construction. The attacker's fingerprint then arms protection, so
a real key used from that fingerprint is quarantined on its first request while its owner keeps
working.

Files: `canary.py`, `keys.py`, `config.py`, `score.py`, `engine.py`, `gateway.py`, `admin.py`,
`cli.py`, `scenario.py`, `replay.py`, `dashboard.py`, tests.

Behavior:

- Create: `meterkeep keys create --canary --label TEXT` (no `--account` or `--plan`) and
  `POST /admin/keys` with `{"canary": true, "label": "..."}`. A canary key has the same format as
  any key. It belongs to the synthetic account `canary-<key_id>` with plan `paid` and no signup
  record; `keys.jsonl` stores `canary: true` and the label; `keys list` shows a `canary` column.
  Canary accounts are left out of linking, relays and `top_accounts`.
- Trip: every authenticated request with a canary key, on any route including `GET /v1/models`:
  1. appends a trip to `canary.jsonl`: `ts`, `key_id`, `label`, `network`, `country`, `ua_family`,
     `header_order`, `model`, `prompt_hash` (never the raw key or the full IP);
  2. arms the fingerprint `(network, ua_family, header_order)` until the trip time plus 7 days;
  3. answers like a working key: completions get a T7 decoy in every mode (a canary key never
     reaches the upstream), and `GET /v1/models` the normal list. The completion event has
     `served = "decoy"`, `decision = "block"`, `signals = ["canary_key"]` and `avoided_usd` as in
     T7;
  4. on the first trip of a key from a network, when `--alert-webhook URL` is set, POSTs
     `{"type": "canary_tripped", "label", "key_id", "network", "country", "ua_family", "ts"}` from a
     background thread with a 3-second timeout. Failures are logged and not retried; the request
     never waits for it.
- Arming real keys: `canary_match` (weight 0.9) fires on a request with a real key when the request
  is off-home, its network has an armed fingerprint, and either its `ua_family` equals that
  fingerprint's or its non-empty `header_order` equals it. A score of 0.9 is a block, and an
  off-home block quarantines the key (T3), so the key is contained from its first such request.
  `canary_match` is a confirmed signal, so silent containment answers with decoys (T7). Requests
  from a key's home networks never match, so a customer who shares a network with an attacker keeps
  working.
- Admin: `GET /admin/canaries` lists each canary: `key_id`, `label`, `trips`, `first_trip`,
  `last_trip`, the last fingerprint (`network`, `country`, `ua_family`), `armed_until`, and
  `real_keys_hit` (distinct real keys that got `canary_match`). `data.json` adds the same list as
  `"canaries"`, shown as a "Canary tripwires" panel.
- Replay population `scraped_key`: at `sim_start` the replay creates a canary key (label
  `github:example/sdk-samples .env.example`) and a paid developer account. Days 1-3: about 20
  requests a day in work hours from its office network (US), `openai-sdk`. Day 4: at 09:50 a
  scraper sends 2 requests with the canary key from network S (NL) with `python-requests` (one with
  `max_tokens = 1`); at 10:20 it sends its first request with the developer's key from S, then one a
  minute until 11:00 alternating between S and network S2 (DE), on `mock/large` with
  `max_tokens = 2000`; the developer keeps working from the office network every 30 minutes.
  Expected code `contained_first_request`: the key's `first_offhome` has decision `block` and
  includes `canary_match`. The table shows `offhome_served` for both `leaked_key` and
  `scraped_key`, so the gap between probe-based and canary-based detection is visible.

Tests:

- A canary key gets 200 decoys (non-stream and stream) in shadow and enforce mode and a 200 model
  list; the fake upstream receives nothing; the trip line has no raw key and no full IP.
- Webhook: a local HTTP server receives exactly one POST for repeated trips from one network, with
  no raw key; with an unreachable webhook URL the canary request still returns in under 1 second.
- A real key used off-home from the armed network with the trip's `ua_family` is blocked with
  `canary_match` and quarantined; the same key from its home network stays allow; another key whose
  home network is the armed network stays allow there.
- Arming expires 7 days after the last trip.
- Canary accounts never appear in groups, relays or `top_accounts`.
- Replay (session fixture): `scraped_key` matches `contained_first_request`, its `offhome_served`
  is 0, and no normal or look-alike account goes above allow.

Done when: both check commands are green; the replay table shows `scraped_key` as `ok` with
`offhome_served` 0 next to a non-zero value for `leaked_key`; the dashboard's "Canary tripwires"
panel shows the trip with its label and fingerprint.

## T9. Full detectors (SHOULD)

Goal: weak-identifier linking, trial cycling, stolen-key alerts and the sweep check, shared by the
gateway and the offline tools.

Files: `linking.py`, `keywatch.py`, `score.py`, `engine.py`, `scenario.py` (expectations only),
tests.

Behavior:

- Tooling accounts: free accounts that used at least 90% of the daily quota within 6 hours of
  signup, or sent more than half of their requests from an HTTP library. Only tooling accounts get
  weak identifiers. Two tooling accounts join when they share **two different weak kinds** among:
  - `signup_burst`: signed up within 30 minutes of each other, and each signed up in a 30-minute
    window holding at least 3 signups;
  - `prompt`: the same dominant `prompt_hash` (more than half of each account's requests);
  - `network`: the same dominant network (more than half of each account's requests);
  - `disposable_email`: the same email domain, from a small built-in list of disposable domains.

  A weak value shared by more than 25 accounts is ignored. Compare tooling accounts pairwise (there
  are few). Weak joins merge into the same groups as strong links, and the group records the kinds.
- Trial cycling: a strongly linked group of at least 3 accounts whose activity is sequential when
  sorted by first use (each next account's first use is no earlier than 24 hours before the
  previous account's last use, and the previous account sent nothing later than 24 hours after the
  next one's first use), where at least half of the accounts used 50% of their daily quota on some
  day. A farm verdict takes precedence. Families, shared cards, offices and low-usage
  re-registrations stay linked but unflagged. `trial_cycling_group` now fires.
- `keywatch.py`: a key's first 72 hours define its normal networks, countries, ua families and
  models. Per clock hour, alert when new infrastructure (a new network, at least 2 new countries, or
  a new ua family) coincides with abusive consumption (at least 3 probes, cost above 10x the key's
  baseline p95 hourly cost, or a new model taking more than half the hour's cost). An alert
  quarantines the key (T3 rules).
- Sweep check: a 30-minute **sliding** window per network; probes to at least 5 distinct keys from
  one network is a sweep, and every key in it is quarantined for 24 hours.
- Scenario: `trial_cycler` changes from `not_above_throttle` to `trial_cycling_group` (each
  account's group verdict is `trial_cycling`).

Tests:

- The replay trial cycler now matches `trial_cycling_group`; every other expectation still holds.
- A low-usage re-registration is linked but not flagged; the classroom workshop is not flagged.
- SDK upgrade plus a new model with the same ua family gives no alert.
- CI rotating among 4 cloud networks seen in the baseline gives no alert.
- A sweep that crosses a 30-minute boundary is caught.
- Two values of the same weak kind do not join a pair.

Done when: both check commands are green and the replay table shows `trial_cycler` as `ok`.

## T10. Container and demo loop (SHOULD)

Goal: one container that anyone can open and see attacks being caught, with no real key.

Files: `Dockerfile`, `.dockerignore`, `gateway.py` (demo loop), `config.py`, `cli.py`, tests.

Behavior:

- `Dockerfile` from `python:3.12-slim`: install the package, run as a non-root user, `EXPOSE 8787`,
  set `DATA_DIR=/tmp/meterkeep`, and run `meterkeep serve --host 0.0.0.0 --upstream mock --mode
  shadow --sim-clock --trusted-peer 127.0.0.1 --public-dashboard --demo-loop` (port from `PORT`,
  default 8787).
- `--demo-loop`: a background thread runs the replay scenario against the server itself through
  127.0.0.1 with a fresh run id each time; the next run starts `--demo-loop-minutes` (default 15)
  after the previous one ends. It switches to enforce halfway through each run and back to shadow
  at the start of the next.
- `.dockerignore`: `data/`, `report/`, `.git`, `.env`, `__pycache__`.
- The container never reads `FIREWORKS_API_KEY`.

Tests: one demo-loop iteration at speed 0 against an in-process server produces flagged accounts;
`/healthz` works with `PORT` set.

Done when: both check commands are green, `uv run meterkeep serve --upstream mock --sim-clock
--public-dashboard --demo-loop --demo-loop-minutes 1` fills the dashboard within two minutes, and
`docker build -t meterkeep .` succeeds where Docker is available.

## T11. Synthetic data and metric tests (SHOULD)

Goal: prove the detectors on data with ground truth, and prove the negatives are hard.

Files: `synth.py`, `evaluate.py`, `engine.py` (`run_offline`), `keys.py` (`import_key`), `cli.py`,
`tests/test_metrics.py`.

Behavior:

- `meterkeep synth --days 30 --accounts 1400 --seed 7 --out data/synth` writes `signups.jsonl`,
  `usage.jsonl` (one row per request in the SPEC.md usage format, with `ip`, `country`,
  `user_agent`, `max_tokens`, `prompt_hash` and `status`) and `truth.json` (account → label; key →
  stolen or not, with the theft time).
- Populations: everything in `scenario.py`, plus office NAT, mobile carrier NAT, steady growth,
  rotating CI networks, and farms in both shapes (burn once and discard; return daily behind a
  relay). Scale the counts to 1,400 accounts and keep the full set under 300,000 rows.
- `engine.run_offline(signups, usage, config)` builds a fresh `Engine` on a temporary directory,
  imports accounts and keys with `KeyStore.import_key` (each key created at its account's signup
  time; no raw keys), then for each row in time order builds a `Request`, calls `assess`, and
  records the row's outcome as an event (`served = "upstream"`, `upstream_status` from `status`).
  Like shadow mode, decisions are logged and never applied. `Findings` lists flagged accounts (a
  challenge or block at any time, or a farm, trial-cycling or relay verdict) and alerted keys
  (quarantine or keywatch alert) with the first alert time. T12 reuses it.
- `meterkeep eval --data data/synth` prints: account recall, account false-positive rate, recall per
  abuse type, stolen-key recall and false-positive rate, median alert lag in minutes, the
  false-positive rate of a naive "shared /24" rule, and slow-drip accounts caught.
- Detectors never read `truth.json` or any label; only `evaluate.py` does.

Tests (`tests/test_metrics.py`, the targets in SPEC.md "Must not regress"):

- Account recall >= 0.80 and false positives <= 0.02; each abuse type recall >= 0.80.
- Naive /24 rule false positives > 0.02.
- Stolen-key recall >= 0.80, false positives <= 0.02, median alert lag <= 60 minutes.
- Zero alerts on travel, growth, health checks, SDK upgrade plus model change, rotating CI.
- The slow-drip blind spot holds at full scale.
- The full run is marked `slow`; a 400-account, 14-day version runs by default.

Done when: both check commands are green and `meterkeep eval` prints every target met.

## T12. Offline audit (IF TIME)

Goal: `meterkeep audit` turns a customer's existing logs into findings and a readable report.

Files: `audit.py`, `cli.py`, tests.

Behavior:

- `meterkeep audit --signups FILE --usage FILE --out report/` reads CSV or JSONL (by extension) in
  the SPEC.md log formats. Required fields are checked and naive times are UTC. A duplicate
  `account_id` in the signups, or a `key_id` that appears with two different `account_id` values,
  is refused with an error naming the file, line and field.
- Runs `engine.run_offline` and writes `report/findings.json` and `report/report.html`. The HTML is
  self-contained, every string goes through `html.escape`, and it shows no emails or raw
  fingerprints: linked groups with verdicts and identifier kinds, flagged keys with the hour and
  signals, relays, and a "Not detectable from these logs" section (slow-drip farms, card testing,
  pay-later bust-out).

Tests: CSV and JSONL inputs; ambiguous ids refused with the line number; naive timestamps read as
UTC; an account id with `<script>` is escaped; findings on `data/synth` match `meterkeep eval`.

Done when: both check commands are green and `report/report.html` opens in a browser with findings
from `data/synth`.

# Meterkeep: build spec

Meterkeep stops people from draining an AI app's free tier and stolen API keys before the bill
arrives. It sits in front of any OpenAI-compatible model API (Fireworks first) as a drop-in
gateway: the app changes `base_url`, nothing else.

## User and problem

- **User:** a small team that ships an AI app with a free tier or trial and pays per token to a
  model provider (Fireworks, OpenAI, Together).
- **Problem:** account farms sign up many free accounts, trial cyclers re-register, leaked keys get
  probed and then drained, and relays resell the free quota. The team only sees it on the invoice.
- **Promise:** change one URL; within minutes see who is draining the quota and contain them
  (throttle, challenge, block) without hurting normal users. Shadow mode first, so nothing breaks.

## Scope for the buildathon (Dec 14-20, 2026)

Must ship (build order and task details are in [PLAN.md](PLAN.md)):

1. **Gateway** (`meterkeep serve`): OpenAI-compatible reverse proxy for `/v1/chat/completions`
   and `/v1/completions`, streaming and non-streaming. Upstream defaults to
   `https://api.fireworks.ai/inference/v1`. Per-request decision: allow, throttle, challenge,
   block. Modes: `shadow` (log only) and `enforce`. A hard daily budget cap applies in every mode.
   Streams are billed on exit even when the client disconnects mid-stream.
2. **Key store**: issue per-end-user keys (`meterkeep keys create --account ...`). Keys are stored
   and logged only as SHA-256 hashes.
3. **Live dashboard** (`/dashboard`): requests per minute, spend today vs cap, decisions by type,
   top risky accounts with the signals that fired, linked account groups.
4. **Attack replay** (`meterkeep replay`): sends a scripted mix of normal users and four attacks
   (account farm, trial cycling, leaked-key probe then drain, relay) through the gateway, so the
   demo shows each one being caught live. Uses a mock upstream by default (zero token cost) and
   the real upstream with `--upstream fireworks`.
5. **Offline audit** (`meterkeep audit`): reads signup and usage logs (CSV or JSONL), links
   accounts, writes an HTML report and JSON findings. Same detectors as the gateway.
6. **Deploy**: one container, `Dockerfile` plus a deploy note for one host. Gateway and app on
   the same machine; end-user IP and user-agent headers trusted only from configured peers.

Demo support (needed to show multi-day attacks in a few minutes, at zero token cost):

- **Simulated clock**: with `--sim-clock` on, a trusted peer may set the request time with the
  `X-Meterkeep-Sim-Time` header. Off by default; untrusted peers can never set it.
- **Mock models**: any model name starting with `mock/` is answered by a built-in mock, so real chat
  and attack replay can share one gateway. Spend from mock models is labelled "simulated".

Out of scope: multi-instance shared state, payment-network signals, ASN enrichment from raw IPs,
card testing, pay-later bust-out, model distillation, a real challenge page (CAPTCHA or email
verification; the gateway only returns the challenge error below).

## Log formats

Times ISO 8601, naive read as UTC.

- Signups: `account_id`, `created_at`, `email`, `ip` required; optional `plan` (`free`, `trial`,
  `paid`), `asn`, `country`, `user_agent`, `device_id`, `payment_fingerprint`, `tenant`.
- Usage: `ts`, `account_id`, `key_id`, `model`, `prompt_tokens`, `completion_tokens` required;
  optional `cost_usd` (priced from a model table when missing), `max_tokens`, `ip`, `asn`,
  `country`, `user_agent`, `prompt_hash`, `status`, `tenant`.
- Account and key ids must be unique across the input; refuse ambiguous logs with a clear error.

## Detection design

- **Account linking.** Join accounts that share a strong identifier (device id, payment
  fingerprint, or an email that normalizes to the same mailbox: lowercase, strip `+tag`, strip
  dots for Gmail), unless that identifier is shared so widely it is infrastructure (for example
  a campus NAT). Free accounts that behave like tooling (drained the daily quota within hours of
  signup, or most traffic from an HTTP library) also carry weak identifiers: signup burst,
  dominant prompt template hash, dominant egress network. Two different weak kinds are needed to
  join a pair.
- **Group verdicts.** A linked group is an *account farm* when at least three free accounts each
  used half the daily quota on some day; *trial cycling* when strongly linked accounts go quiet one
  after another. Families, a shared card, offices and re-registrations stay linked but unflagged.
- **Stolen keys.** A key's first 72 hours define its normal networks, countries, client family and
  models. Alert only when new infrastructure coincides with abusive consumption (single-token
  probes, a cost spike, a new model). A sliding-window sweep check catches one network sending
  single-token requests to many keys.
- **Relays.** An egress network plus client that serves five or more accounts around the clock,
  through an HTTP library or mostly free accounts.

## Gateway risk score

| Signal | Weight |
|---|---|
| Account in a farm / trial-cycling group (online linking or audit) | 0.65 / 0.4 |
| Account served through a detected relay | 0.65 |
| Three probes within 10 minutes from a network the account never used | 0.6 |
| More than 3 networks or more than 2 countries in an hour (\*) | 0.35 each |
| More than 30 requests in a minute (free and trial only) | 0.3 |
| 90% of the daily quota used within 6 hours of signup (free and trial only) | 0.3 |
| Account younger than an hour | 0.1 |

A probe is a request with `max_tokens <= 1`, a completion of at most one token, or an upstream 4xx.
(\*) Counts only in an hour where the account also has a probe from a new network or spends more
than 3x its median hourly cost, so travellers and VPN users are not throttled.

Combine as `1 - prod(1 - weight)`. Below 0.3: full quota. Up to 0.6: throttle to half the quota and
shorter completions. Up to 0.85: challenge (then a tenth of the quota). Above: block. Every
decision is logged with the signals that fired. Shadow mode logs the decision it would have taken
and the spend that enforce would have saved.

Error contract for clients (OpenAI-style error JSON):

| Decision | HTTP status | `error.type` |
|---|---|---|
| challenge | 429 | `meterkeep_challenge` |
| block | 403 | `meterkeep_blocked` |
| daily budget cap reached | 429 | `meterkeep_budget_exceeded` |
| unknown key | 401 | `invalid_api_key` |

## Must not regress (tests)

- Synthetic generator with ground truth: about 30 days, ~1,400 accounts, farms, trial cyclers, a
  relay, stolen keys, plus look-alikes that trip naive rules (campus and office NAT, shared family
  devices, re-registrations, travelling developers, health checks, SDK upgrades, model migrations,
  CI networks).
- Account recall >= 80% and false positives <= 2%; each abuse type recall >= 80%.
- A naive shared-/24 rule shows false positives > 2% on the same data (proves the negatives are hard).
- Stolen-key recall >= 80%, false positives <= 2%, median alert lag <= 60 minutes.
- Travel, growth, health checks, SDK upgrade plus model change, rotating CI networks: no alert.
- No flag for: VPN users switching countries with normal spend, a paid customer's nightly batch,
  a classroom workshop (many signups on one network in an hour, each under half quota), mobile
  carrier NAT, low-usage re-registrations.
- Caught: probes that use invalid parameters to get a free 4xx, disposable email domains as a weak
  identifier, both farm shapes (burn once and discard; return daily behind a relay).
- A slow-drip farm (spread signups, residential IPs, human pacing) is a documented blind spot:
  keep a test that asserts it is *not* caught, and say so in the README.

## Privacy

- No prompt or completion text is stored; only token counts and a hash of the first message.
- Reports escape every logged string and show no emails or raw fingerprints.

## Stack

Python 3.11+, standard library first (`http.server`/`asyncio` are fine), `pytest`, `ruff`. No
database: append-only JSONL under `DATA_DIR`. One process.

## Demo script (for the video)

1. Point a tiny chat app at the gateway (shadow mode); normal users chat.
2. Run `meterkeep replay`: farm signups, a leaked key probed then drained, a relay.
3. Dashboard shows each attack flagged with its signals; switch to `enforce`; spend flattens.
4. Show the audit report and the blind-spot test. Show the Nexus usage for this repo.

A small chat web app for step 1 lives in `demo-app/` (see PLAN.md, task T10).

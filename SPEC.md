# Meterkeep: build spec

Meterkeep stops people from draining an AI app's free tier and stolen API keys before the bill
arrives. It sits in front of any OpenAI-compatible model API (Fireworks first) as a drop-in
gateway: the app changes `base_url`, nothing else.

Two mechanisms set it apart:

- **Silent containment.** Confirmed abusers get a normal-looking 200 answer made at near-zero cost
  instead of an error. They cannot tell they were caught, so they keep using burned accounts instead
  of rotating to fresh ones that start clean, and they stop costing money.
- **Canary keys.** Decoy keys planted where keys leak (a public repo, a client bundle, docs). Any
  use is a leak alarm with no false positives, and the attacker's network and client fingerprint
  then contain any real key they use on its first request, without cutting off the key's owner.

## User and problem

- **User:** a small team that ships an AI app with a free tier or trial and pays per token to a
  model provider (Fireworks, OpenAI, Together).
- **Problem:** account farms sign up many free accounts, trial cyclers re-register, leaked keys get
  probed and then drained, and relays resell the free quota. The team only sees it on the invoice.
  Blocking teaches attackers to rotate to fresh accounts, and revoking a leaked key breaks the
  owner's production, so teams wait and keep paying.
- **Promise:** change one URL; within minutes see who is draining the quota and contain them
  (throttle, challenge, block, or contain silently) without hurting normal users. Shadow mode
  first, so nothing breaks.

## Scope for the buildathon (Dec 14-20, 2026)

Build order, priority tags and task details are in [PLAN.md](PLAN.md). MUST:

1. **Gateway** (`meterkeep serve`): OpenAI-compatible reverse proxy for `/v1/chat/completions`
   and `/v1/completions`, streaming and non-streaming. Upstream defaults to
   `https://api.fireworks.ai/inference/v1`. Per-request decision: allow, throttle, challenge,
   block. Modes: `shadow` (log only) and `enforce`. A hard daily budget cap on real (non-simulated)
   spend applies in every mode. Streams are billed on exit even when the client disconnects
   mid-stream.
2. **Key store**: issue per-end-user keys (`meterkeep keys create --account ...`). Keys are stored
   and logged only as SHA-256 hashes.
3. **Risk engine**: online risk score, decisions, daily quotas, account linking, relay detection
   and key quarantine (below).
4. **Attack replay** (`meterkeep replay`): sends a scripted mix of normal users, look-alikes and
   attacks (account farm, trial cycling, leaked-key probe then drain, relay, and a key scraper that
   touches a canary key) through the gateway, so the demo shows each one being caught live. Uses
   the built-in mock by default (zero token cost); `--real-model` sends the normal users to a real
   model.
5. **Live dashboard** (`/dashboard`): requests and spend per minute, spend today vs cap, decisions
   by type, money saved, top risky accounts with the signals that fired, linked account groups,
   silently contained attackers, canary tripwires.
6. **Silent containment** (below).
7. **Canary keys** (below).

SHOULD: the full detectors (weak-identifier linking, trial cycling, stolen-key alerts, sweep
check); **deploy** (one container, `Dockerfile` plus a deploy note for one host; gateway and app on
the same machine; end-user IP and user-agent headers trusted only from configured peers); synthetic
data with ground truth and the metric tests below. IF TIME: **offline audit** (`meterkeep audit`):
reads signup and usage logs (CSV or JSONL), links accounts, writes an HTML report and JSON
findings, with the same engine as the gateway.

Demo support (needed to show multi-day attacks in a few minutes, at zero token cost):

- **Simulated clock**: with `--sim-clock` on, a trusted peer may set the request time with the
  `X-Meterkeep-Sim-Time` header. Off by default; untrusted peers can never set it.
- **Mock models**: any model name starting with `mock/` is answered by a built-in mock, so real chat
  and attack replay can share one gateway. Spend from mock models is labelled "simulated" and never
  counts toward the budget cap.
- **Fresh identities per replay run**: every identifier in a replay run is unique to that run, so
  repeated runs against one gateway never share values.

Out of scope: multi-instance shared state, payment-network signals, ASN enrichment from raw IPs,
card testing, pay-later bust-out, model distillation, a real challenge page (CAPTCHA or email
verification; the gateway only returns the challenge error below).

## Log formats

Times ISO 8601, naive read as UTC.

- Signups: `account_id`, `created_at`, `email`, `ip` required; optional `plan` (`free`, `trial`,
  `paid`), `asn`, `country`, `user_agent`, `device_id`, `payment_fingerprint`, `tenant`.
- Usage (one row per request): `ts`, `account_id`, `key_id`, `model`, `prompt_tokens`,
  `completion_tokens` required; optional `cost_usd` (priced from a model table when missing),
  `max_tokens`, `ip`, `asn`, `country`, `user_agent`, `prompt_hash`, `status`, `tenant`.
- Each account id appears once in the signups, and each key id belongs to one account; refuse
  ambiguous logs with a clear error.

## Detection design

- **Account linking.** Join accounts that share a strong identifier (device id, payment
  fingerprint, or an email that normalizes to the same mailbox: lowercase, strip `+tag`, strip
  dots for Gmail), unless that identifier is shared so widely it is infrastructure (for example
  a campus NAT). Free accounts that behave like tooling (drained the daily quota within hours of
  signup, or most traffic from an HTTP library) also carry weak identifiers: signup burst,
  dominant prompt template hash, dominant egress network, disposable email domain. Two different
  weak kinds are needed to join a pair.
- **Group verdicts.** A linked group is an *account farm* when at least three free accounts each
  used half the daily quota on some day; *trial cycling* when strongly linked accounts go quiet one
  after another. Families, a shared card, offices and re-registrations stay linked but unflagged.
- **Home networks.** A key's home networks are the networks it used in its first 72 hours (while
  younger, every network it has used). A request from any other network is *off-home*.
- **Stolen keys.** The first 72 hours also define a key's normal countries, client family and
  models. Alert only when new infrastructure coincides with abusive consumption (single-token
  probes, a cost spike, a new model). A sliding-window sweep check catches one network sending
  single-token requests to many keys.
- **Key quarantine.** When an off-home request on a key reaches challenge, or the key raises a
  stolen-key alert, the key is quarantined for 24 hours: its off-home requests are blocked while
  its home networks keep working, so containing a leak never takes the owner's production down.
- **Relays.** An egress network plus client that serves five or more accounts around the clock,
  through an HTTP library or mostly free accounts.
- **Canary keys.** A canary key looks like any key and is never given to a user. Every use is
  recorded with the attacker's network, country and client fingerprint, answered like a working
  key, and sent to an alert webhook. For 7 days, a real key used off-home from that network with
  the same client fingerprint is blocked and quarantined on its first request.

## Gateway risk score

| Signal | Weight |
|---|---|
| Account in a farm / trial-cycling group (online linking or audit) | 0.65 / 0.4 |
| Account served through a detected relay | 0.65 |
| Real key used off-home from a network armed by a canary trip, same client fingerprint | 0.9 |
| Off-home request on a key that had three probes within 10 minutes from one off-home network in the last 24 hours | 0.6 |
| More than 3 networks or more than 2 countries in an hour, off-home requests only (\*) | 0.35 each |
| More than 30 requests in a minute (free and trial only) | 0.3 |
| 90% of the daily quota used within 6 hours of signup (free and trial only) | 0.3 |
| Account younger than an hour | 0.1 |

A probe is a request answered by the upstream or the mock with `max_tokens <= 1`, a completion of
at most one token, or an upstream 4xx. Refused and decoyed requests are not probes.
(\*) Counts only in an hour where the key also has a probe from an off-home network or the account
spends more than 3x its median hourly cost, so travellers and VPN users are not throttled.

Combine as `1 - prod(1 - weight)`. Below 0.3: allow. From 0.3 up to 0.6: throttle (half the daily
quota, completions of at most 256 tokens). Above 0.6 up to 0.85: challenge. Above 0.85: block. A
quarantined key's off-home requests are blocked. Every decision is logged with the signals that
fired. Daily quotas (free and trial; paid is unlimited) apply in enforce mode. Shadow mode changes
no response and enforces no quota: it logs the decision enforce would have taken and the spend
enforce would have saved.

**Silent containment** (enforce mode; `--containment silent` is the default): when an account has a
confirmed signal (farm group, relay, quarantined key, canary match) and its request would be
refused, it gets a decoy instead: HTTP 200 in the normal response shape, a short generic completion
made by the built-in generator or a cheap model, nothing that reveals detection, and no call to the
requested model. Refusals from the score alone keep the error contract, so a real person can still
pass a challenge. `--containment explicit` uses the error contract for everything.

Error contract for clients (OpenAI-style error JSON):

| Decision | HTTP status | `error.type` |
|---|---|---|
| challenge | 429 | `meterkeep_challenge` |
| block | 403 | `meterkeep_blocked` |
| daily quota used up (enforce mode) | 429 | `meterkeep_quota_exceeded` |
| daily budget cap reached | 429 | `meterkeep_budget_exceeded` |
| unknown key | 401 | `invalid_api_key` |

Decoys from silent containment are 200 responses by design.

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
- A quarantined key keeps working from its home networks.
- Silent containment: in the replay, attackers that rotate on refusals rotate under explicit
  containment and never under silent containment, and the attacker spend served normally is at
  most half.
- Canary keys: a real key never matches from its own home networks; arming expires after 7 days.
- A slow-drip farm (spread signups, residential IPs, human pacing) is a documented blind spot:
  keep a test that asserts it is *not* caught, and say so in the README.

## Privacy

- No prompt or completion text is stored; only token counts and a hash of the first message.
- Reports escape every logged string and show no emails or raw fingerprints.
- Canary trips store the attacker's network (/24 or /48), never the full IP or the raw key.

## Stack

Python 3.11+, standard library first (`http.server`/`asyncio` are fine), `pytest`, `ruff`. No
database: append-only JSONL under `DATA_DIR`. One process.

## Demo script (for the video)

1. Point a tiny chat app at the gateway (shadow mode); normal users chat.
2. Run `meterkeep replay`: farm signups, a leaked key probed then drained, a relay, and a scraper
   that touches a canary key planted in a public repo.
3. Dashboard shows each attack flagged with its signals; switch to `enforce`; spend flattens while
   the attackers keep getting 200 answers (silent containment). The replay shows zero rotations,
   against several under `--containment explicit`.
4. The canary panel shows the trip; the real key the scraper used next was contained on its first
   request, while the developer's own traffic on that key kept working.
5. Show the blind-spot test (and the audit report if built). Show the Nexus usage for this repo.

A small chat web app for step 1 lives in `demo-app/` (see DEMO_APP_PLAN.md).

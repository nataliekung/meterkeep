# Meterkeep

Drop-in gateway that catches free-tier farms, trial cycling, leaked API keys and quota relays in
front of an OpenAI-compatible model API. The app changes `base_url`; nothing else. See
[SPEC.md](SPEC.md) for the full design.

Built for the Fireworks Ultra-fast Buildathon (Startup track, Dec 14-20, 2026).

Fastest look, no key needed: `docker build -t meterkeep . && docker run -p 8787:8787 meterkeep`, then
open `http://127.0.0.1:8787/dashboard` and watch a replayed mix of users and attacks being caught
(shadow mode first, enforce from halfway through each run).

## What sets it apart

- **Silent containment.** Confirmed abusers (account farm, relay, quarantined key, canary match)
  get a normal-looking `200` answer made at near-zero cost instead of an error. They cannot tell
  they were caught, so they keep using burned accounts instead of rotating to fresh ones, and they
  stop costing money. Refusals from the score alone keep the error contract, so a real person can
  still pass a challenge.
- **Canary keys.** Decoy keys you plant where keys leak (a public repo, a client bundle, docs). Any
  use is a leak alarm, and the attacker's network and client fingerprint then contain any real key
  they use on its first request, while the key's owner keeps working from their home networks.

## Quick start

Python 3.11+ and [uv](https://docs.astral.sh/uv/). Standard library only at runtime.

```bash
export DATA_DIR=./data
uv run meterkeep serve --upstream mock --mode shadow
```

In another terminal, issue a key (shown once, stored only as a hash) and call the gateway:

```bash
export DATA_DIR=./data
KEY=$(uv run meterkeep keys create --account alice --plan free --email alice@example.com)
curl -s 127.0.0.1:8787/v1/chat/completions -H "Authorization: Bearer $KEY" \
  -d '{"model":"mock/small","messages":[{"role":"user","content":"hello"}]}'
```

Point an OpenAI-compatible client at `http://127.0.0.1:8787/v1` with a Meterkeep key. Models named
`mock/...` are answered by a built-in generator at zero token cost; any other model goes to
Fireworks (`FIREWORKS_API_KEY`), under a hard daily budget cap on real spend
(`--daily-budget-usd`, default 5).

Any OpenAI-compatible provider works as the upstream: pass `--upstream-url` (or set `MK_UPSTREAM_URL`)
with its base URL, for example `https://api.openai.com/v1` for OpenAI, `https://api.together.xyz/v1`
for Together, or `http://127.0.0.1:8000/v1` for a self-hosted vLLM, and put its key in
`MK_UPSTREAM_API_KEY` (falls back to `FIREWORKS_API_KEY`). The key is never logged.

Start in `--mode shadow` (logs what enforce would do, changes no response), then switch to
`enforce` from the dashboard or `POST /admin/mode`.

## Drop in with the OpenAI SDK

Point the official OpenAI Python SDK at the gateway; nothing else changes:

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8787/v1", api_key=key)
reply = client.chat.completions.create(
    model="mock/small", messages=[{"role": "user", "content": "hello"}]
)
```

Streaming works the same way (`stream=True`). Meterkeep refusals arrive as `openai.APIStatusError`
(`RateLimitError` for 429): read `e.status_code` and the `type` in `e.body`
(`meterkeep_quota_exceeded`, `meterkeep_challenge`). [examples/openai_sdk.py](examples/openai_sdk.py)
runs both calls and that error handling: `uv run --with openai python examples/openai_sdk.py`.

## See it catch attacks

```bash
export MK_ADMIN_TOKEN=devtoken
uv run meterkeep serve --upstream mock --mode enforce --sim-clock
# second terminal: four simulated days of normal users, look-alikes and attacks in under 4 minutes
uv run meterkeep replay --target http://127.0.0.1:8787 --admin-token devtoken
```

Open `http://127.0.0.1:8787/dashboard` (token `devtoken`) to watch requests, spend against the cap,
decisions, top risky accounts with the signals that fired, linked groups, silently contained
attackers and canary tripwires.

The replay prints one row per population with its expected outcome. Run it again against a gateway
started with `--containment explicit` (fresh `DATA_DIR`) to compare: attackers that rotate on every
refusal rotate under explicit containment and never under silent containment.

Plant a canary key:

```bash
uv run meterkeep keys create --canary --label "github:example/sdk-samples .env.example"
uv run meterkeep serve --alert-webhook https://hooks.example.com/meterkeep ...
```

## Results

From `meterkeep replay` against `--upstream mock --mode enforce` (seed 7, four simulated days,
about 4,300 requests):

| Population | What it is | Expected | Result |
|---|---|---|---|
| normal, campus, family, traveller, vpn, nightly batch, health check, re-registration, workshop | 56 legitimate accounts, including the usual look-alikes | never above allow | all ok |
| farm | 8 free accounts, one mailbox in Gmail dot and `+tag` variants, 2 devices | contained | ok (`farm_group`) |
| relay | 6 free accounts behind one `httpx` egress, 20 hours a day | contained | ok (`relay`) |
| trial_cycler | 3 trial accounts on one device, one after another | trial-cycling group | ok |
| leaked_key | paid key probed from Brazil, then drained from Vietnam and Russia | quarantined | ok (`key_probed`, `hop_networks`, `hop_countries`, `quarantined_key`); 5 off-home requests served before quarantine |
| scraped_key | scraper touches a canary key, then uses a real key | contained on first request | ok (`canary_match`); 0 off-home requests served |
| slow_drip | 6 spread-out accounts on home networks | blind spot (not caught) | ok, not caught |

Silent against explicit containment on the same replay (attackers retire an account on every
refusal and sign up a replacement):

| | Rotations (farm + relay) | Attacker spend served normally, farm / relay |
|---|---|---|
| `--containment silent` (default) | 0 | $0.0077 / $0.0028 |
| `--containment explicit` | 16 (10 + 6) | $0.0270 / $0.0131 |

Spend is simulated (mock models), but the ratio is the point: under silent containment the attackers
keep using burned accounts and cost 3.5x (farm) and 4.6x (relay) less. Seeds 7, 11, 23 and 42 print
identical tables under both modes: the seed moves request times and normal users' token counts,
while the attacker scripts are fixed, so these figures describe the scripted attackers, not a sample.

Synthetic logs with ground truth, 1,400 accounts over 30 days (`meterkeep synth --days 30
--accounts 1400 --seed 7 [--hard]`, then `meterkeep eval`):

| Metric | Normal set | Hard set (`--hard`) | Target |
|---|---|---|---|
| Account recall | 1.000 | 0.850 | >= 0.80 |
| Account false-positive rate | 0.0000 | 0.0101 | <= 0.02 |
| Recall: farm / relay / trial cycling | 1.000 / 1.000 / 1.000 | 1.000 / 1.000 / 1.000 | >= 0.80 |
| Recall: stealth farm (one weak identifier only) | n/a | 0.000 | >= 0.80 |
| Recall: quiet key theft (no probes, no cost spike) | n/a | 0.000 | >= 0.80 |
| Stolen-key recall / false-positive rate | 1.000 / 0.0000 | 0.857 / 0.0000 | >= 0.80 / <= 0.02 |
| Median alert lag | 10 min | 10 min | <= 60 min |
| Naive shared-/24 rule false-positive rate | 0.4313 | 0.4676 | > 0.02 (proves look-alikes are hard) |
| Slow-drip accounts caught | 0 of 12 | 0 of 12 | 0 (documented blind spot) |

Read these with care. Both sets are synthetic logs generated to the populations in SPEC.md, so the
normal set mostly shows that the detectors do what they were designed to do, and that the
look-alikes defeat a naive rule (a shared-/24 rule flags 43% of normal accounts). The hard set adds
attacks built to slip past the current rules (stealth farms, quiet key thefts) and noisy normal
users; Meterkeep misses those two attack types entirely, and no detector was tuned for this set.
Neither set is a measurement on real traffic, where recall will be lower.

## What it saves

This is an estimate, not a measurement on real traffic. It uses the replay ratio from Results and
defaults measured in this repository; replace each assumption with your own numbers.

Assumptions:

- 10,000 free signups per month and 10% of them abusive (1,000 accounts). These two are assumptions
  about your traffic; `meterkeep audit` prints the real flagged share of your own logs.
- Each abusive account burns the default free quota of 20,000 tokens per day (measured: `free_quota`
  default in `src/meterkeep/config.py`) for 10 days before it is stopped (assumption).
- $0.90 per 1M tokens (measured: default price in `src/meterkeep/pricing.py`; replace with your
  provider's rate, since the built-in prices are illustrative).
- Silent containment serves about 1/3.5 (farm) to 1/4.6 (relay) of the attacker spend that explicit
  containment serves (measured: the replay table in Results, $0.0270 to $0.0077 and $0.0131 to
  $0.0028; same scripted attackers, identical across seeds 7, 11, 23 and 42).

Arithmetic:

- 20,000 tokens/day x 10 days = 200,000 tokens (0.2M) per abusive account.
- 1,000 accounts x 0.2M tokens = 200M tokens, or $180 per month at $0.90 per 1M tokens.
- How much of that $180 a gateway serves before refusing is not measured here. If explicit
  containment serves half ($90), silent containment serves about $19 to $26 (1/3.5 to 1/4.6) and
  avoids about $64 to $71 per month, while the attackers also stop rotating: the replay shows 0
  rotations under silent containment against 16 under explicit.

To measure it on your own logs, run `meterkeep audit` and read the headline "Flagged accounts spent
$X of $Y in this log (Z%)": X is the spend that went to accounts Meterkeep flags, the ceiling for
what containment can save, and the replay ratio estimates the share of it that silent containment
avoids. The hard synthetic set shows the other side of that ceiling: farms linked by one weak
identifier and quiet key thefts are missed (recall 0.000 on both).

On the bundled synthetic set (seed 7, 1400 accounts, 30 days), the headline reads "Flagged accounts
spent $22.58 of $27.29 in this log (82.7%)"; this is synthetic data, not real traffic. Reproduce it
with:

```bash
uv run meterkeep synth --days 30 --accounts 1400 --seed 7 --out data/synth
uv run meterkeep audit --signups data/synth/signups.jsonl --usage data/synth/usage.jsonl --out report/
```

## Known blind spot

A **slow-drip farm** (signups spread over days, residential IPs, browser agents, human pacing, each
account under half its quota, no shared device, card or mailbox) is not caught. Per-app logs carry
no signal that links those accounts or separates them from real users. The test
`test_slow_drip_farm_is_a_documented_blind_spot` asserts that the gateway does *not* flag them, so
this limit stays visible instead of being tuned away. The hard synthetic set shows two more gaps: farms
linked by only one weak identifier, and a stolen key drained slowly from one new network without
probes or a cost spike. Card testing and pay-later bust-out are out of
scope for the same reason; `meterkeep audit` lists them under "Not detectable from these logs".

## Offline audit

```bash
uv run meterkeep audit --signups signups.csv --usage usage.csv --out report/
```

Reads signup and usage logs (CSV or JSONL, formats in SPEC.md), runs the same engine as the gateway
and writes `report/findings.json` and a self-contained `report/report.html`. The report opens with a
headline of the form "Flagged accounts spent $X of $Y in this log (Z%)": the share of logged spend
that went to the accounts Meterkeep flags, which is the spend at risk rather than a guaranteed saving.

## Deploy on one host

```bash
docker build -t meterkeep .
docker run -p 8787:8787 meterkeep
```

The image runs the mock upstream in shadow mode with a public dashboard and a background replay
(`--demo-loop`), so anyone can open it and watch attacks being caught with no real key. For real
traffic, run the gateway on the same host as your app, pass `FIREWORKS_API_KEY`, set
`MK_ADMIN_TOKEN`, keep `--public-dashboard` off, and list your app server in `--trusted-peer` so its
`X-Meterkeep-End-User-IP` and `X-Meterkeep-End-User-Agent` headers are trusted (behind a platform
proxy, set `--client-ip-header`, for example `Fly-Client-IP`). Without a trusted peer, the gateway
uses the connecting IP.

The image was built and smoke-tested locally (Docker 29.5.2 via colima: `/healthz`, dashboard and
demo loop); there is no CI pipeline building it.

## Integrate in three steps

1. **Change `base_url`.** Point your OpenAI-compatible client at the gateway, for example
   `http://127.0.0.1:8787/v1` instead of your provider's URL. Pass `--upstream-url` and
   `MK_UPSTREAM_API_KEY` so the gateway forwards to your provider (see Quick start).
2. **Issue one Meterkeep key per end user.** From your signup flow call `POST /admin/keys` with
   `{"account": "<user id>", "plan": "free"}` (or `meterkeep keys create --account <user id> --plan
   free --email <email>` for a quick test). Each key is shown once and stored only as a hash; one key
   per user is what lets quotas and account linking apply per account.
3. **Run in shadow for a few days, then enforce.** Start with `--mode shadow` (logs the decision
   enforce would take and changes no response), watch the dashboard and the audit report, then switch
   to `enforce` from the dashboard or `POST /admin/mode`.

Apps that call the gateway from a backend should list the backend's address in `--trusted-peer` so
the `X-Meterkeep-End-User-IP` and `X-Meterkeep-End-User-Agent` headers are trusted; behind a platform
proxy set `--client-ip-header` (for example `Fly-Client-IP`). Without a trusted peer the gateway uses
the connecting IP.

## Limits

- One process, append-only JSONL under `DATA_DIR`, state rebuilt at start. No shared state across
  instances.
- The challenge is an error response only; there is no CAPTCHA or email-verification page.
- No ASN or payment-network enrichment; networks are /24 (IPv4) and /48 (IPv6).
- Prices in `pricing.py` are illustrative.

## Privacy

No prompt or completion text is stored: only token counts and a SHA-256 hash of the first message.
Keys, emails, device ids and payment fingerprints are stored only as SHA-256 hashes, canary trips
store the attacker's /24 or /48 network, never the full IP, and reports escape every logged string.

## Tests

```bash
uv run --with pytest python -m pytest -q          # default run, about a minute or two
uv run --with pytest python -m pytest -q -m slow  # full-scale synthetic metrics
```

## How this was built

The product idea and detection design come from earlier research notes and an earlier private
experiment on AI compute abuse. No code from either is in this repository: all code here was
written during the buildathon, following [PLAN.md](PLAN.md).

- **Fireworks Nexus wrote all product code and tests.** It ran on Nexus Auto with open-weight
  models only (almost every turn on DeepSeek V4.1 Flash Ultrafast, the rest on GLM). An unattended
  driver gave it one PLAN.md task per fresh session and fed test and lint failures back. T1-T12
  landed overnight in about 70 minutes of commits.
- **Checks after the build.** Every "Done when" check was then run, including real-speed replays.
  The bugs found went back to Nexus as written fix lists, and Nexus made the fixes (the `Fix:`
  commits) and the later feature commits (`F1:`-`F5:`).

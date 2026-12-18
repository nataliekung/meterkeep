# Meterkeep

Drop-in gateway that catches free-tier farms, trial cycling, leaked API keys and quota relays in
front of an OpenAI-compatible model API. See [SPEC.md](SPEC.md).

Built for the Fireworks Ultra-fast Buildathon (Startup track, Dec 14-20, 2026).

## How this was built

The product idea and detection design come from my earlier research notes and an earlier
private experiment on AI compute abuse. No code from either is in this repository: all code here
was written during the buildathon, following [PLAN.md](PLAN.md).

AI assistance:

- **Fireworks Nexus** (open-weight models only, via Claude Code): product code and tests.
- **Claude Code outside Nexus**: the build spec (SPEC.md), code review, deployment and demo
  materials.

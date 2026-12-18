# Meterkeep: demo app plan

A separate session builds this, after the gateway task (T2 in PLAN.md) is merged, so the page has
something to talk to. Work rules: standard library only, no edits outside the files listed below,
one commit, author `nataliekung <4054699+nataliekung@users.noreply.github.com>` unless the person
building it commits as themselves, no trailers, English only.

## Demo chat app

Goal: the small chat page used in the demo (SPEC.md demo step 1). It never touches `src/` or `tests/`.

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
  `meterkeep_blocked` ("This account is blocked"), `meterkeep_quota_exceeded` ("Daily free quota
  used up"), `meterkeep_budget_exceeded` ("Daily budget reached"), `invalid_api_key` ("Unknown
  key"); any other error shows `error.message`.
- No prompt or reply text is written to disk or to the console.

Done when: with the gateway running, a message from the page gets a streamed reply, and a key that
the gateway challenges shows the challenge banner. `demo-app/keys.local.json` is listed in
`.gitignore`.

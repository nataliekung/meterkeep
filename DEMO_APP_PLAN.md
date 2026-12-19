# Meterkeep: demo app plan

A separate session builds this, after the gateway task (T2 in PLAN.md) is merged, so the page has
something to talk to. Work rules: standard library only, no edits outside the files listed below.
Commit only if the person running the build asks for a commit; otherwise leave the files
uncommitted. When a commit is made, make one commit with author
`nataliekung <4054699+nataliekung@users.noreply.github.com>` unless the person running the build
commits as themselves, and no trailers. English only.

## Demo chat app

Goal: the small chat page used in the demo (SPEC.md demo step 1). It never touches `src/` or `tests/`.

Files: `demo-app/index.html`, `demo-app/server.py`, `demo-app/README.md`, and one line in
`.gitignore`. Nothing else. If `uv run` creates `uv.lock` at the repo root, delete it; it is not
part of the demo app.

Behavior:

- `python3 demo-app/server.py --gateway http://127.0.0.1:8787 --port 8000` serves `index.html` and
  forwards chat requests to the gateway (standard library only). Another free port may be used if
  8000 or 8787 is taken, with the matching `--port` / `--gateway` flags. It adds the end-user
  headers from SPEC.md (`X-Meterkeep-End-User-IP` from the browser's connection,
  `X-Meterkeep-End-User-Agent` from its `User-Agent`), so it must run on a trusted peer.
- The page: pick a demo user (3 preset accounts with keys pasted into `demo-app/keys.local.json`,
  which is git-ignored), a chat box, streamed replies, and a model field (default `mock/small`).
  `keys.local.json` is `{"users": [{"name": "Alice", "key": "mk_..."}, ...]}`; `server.py` reads it
  at start, serves only the names to the page (`GET /users`) and adds the matching key as
  `Authorization: Bearer ...` when it forwards, so keys never reach the browser. Create the keys with
  `uv run meterkeep keys create --account demo-alice --plan free` (and `demo-bob`, `demo-carol`)
  against the same `DATA_DIR` as the gateway. When the file is missing, `server.py` exits with a
  message that says how to create it.
- Error banners by `error.type`: `meterkeep_challenge` ("Please verify your account to continue"),
  `meterkeep_blocked` ("This account is blocked"), `meterkeep_quota_exceeded` ("Daily free quota
  used up"), `meterkeep_budget_exceeded` ("Daily budget reached"), `invalid_api_key` ("Unknown
  key"); any other error shows `error.message`.
- With `"stream": true`, a refused request still comes back as plain JSON (HTTP 4xx, not SSE), so
  the page checks the status and `Content-Type` before reading the stream.
- Changing the selected demo user clears the chat history, so one user's conversation is never sent
  under another user's key.
- No prompt or reply text is written to disk or to the console.

Done when, with the gateway running as `uv run meterkeep serve --upstream mock --mode enforce
--free-quota 300` and the demo server on port 8000 (or another free port with `--port`):

- a message from the page gets a streamed reply;
- after three or four messages the same user sees the "Daily free quota used up" banner;
- changing one key in `keys.local.json` to `mk_wrong` and restarting `server.py` shows the "Unknown
  key" banner for that user;
- `demo-app/keys.local.json` is listed in `.gitignore`.

The challenge, blocked and budget banners use the same code path keyed by `error.type`; the gateway
tests already prove the gateway returns those types.

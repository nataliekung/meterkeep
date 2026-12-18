# Instructions for the coding agent

- Build what SPEC.md describes by following PLAN.md: one task per session, in PLAN.md order, tests
  first. Each task lists its files, behavior, tests and "Done when" checks.
- Run `uv run --with pytest python -m pytest -q` and `uvx ruff check . && uvx ruff format --check .`
  before every commit. Keep all of them green.
- One commit per task, message starting with the task id (for example `T3: ...`).
- Do not edit README.md, SPEC.md, AGENTS.md, PLAN.md, DEMO_APP_PLAN.md or `docs/`. `demo-app/` is
  built only from DEMO_APP_PLAN.md, in its own session.
- Standard library first; add a dependency only with a one-line reason in the commit message.
- Never log prompt text, completion text, raw API keys or emails.
- Commit author: `nataliekung <4054699+nataliekung@users.noreply.github.com>`. No co-author trailers.
- English only in code, comments, docs and commit messages.

# Instructions for the coding agent

- Build what SPEC.md describes, in its "Must ship" order. One feature per session, tests first.
- Run `uv run --with pytest python -m pytest -q` and `uvx ruff check . && uvx ruff format --check .`
  before every commit. Keep all of them green.
- Standard library first; add a dependency only with a one-line reason in the commit message.
- Never log prompt text, completion text, raw API keys or emails.
- Commit author: `nataliekung <4054699+nataliekung@users.noreply.github.com>`. No co-author trailers.
- English only in code, comments, docs and commit messages.

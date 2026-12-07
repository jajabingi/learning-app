## What and why

<!-- What does this change, and what problem does it solve? Link the issue if there is one. -->

## How it was tested

<!-- Tests added or updated, manual steps, screenshots for UI changes. -->

## Checklist

- [ ] Tests cover the happy path, validation errors and access (401 / 403 / 404 for another user's object)
- [ ] `ruff check .`, `pytest`, `npm run typecheck` and `npm run build` pass locally
- [ ] Model change: Alembic migration included, `alembic heads` shows one head, downgrade implemented
- [ ] New setting: added to `.env.example` (and `docker-compose.yml` if the container needs it)
- [ ] No hard-coded UI language; new strings go through `t()` / `tt()`
- [ ] No long work or AI call holding a DB transaction inside a request; files only through `services/storage.py`
- [ ] Docs updated (README, docs/, CLAUDE.md or a skill) if behaviour or conventions changed

## Deploy notes

<!-- Migrations, new env vars, data backfills, anything to do before or after merging. Write "none" if none. -->

---
name: db-migration
description: How to change the database schema safely in this repo - SQLAlchemy model edits plus Alembic migrations that must run on PostgreSQL (production, CI) and SQLite (local dev, tests), with data backfills and zero-downtime rollout for multi-replica AWS deploys. Use whenever a model in backend/app/models changes, a table/column/index/constraint is added, renamed or dropped, data needs backfilling, or a migration fails or conflicts between branches.
---

# Database migrations (Alembic, PostgreSQL + SQLite)

Production runs PostgreSQL; local dev and the test suite run SQLite; CI upgrades an empty PostgreSQL 16 to head.
A migration must work on both, never lose data, and (for the AWS rollout) must not break the version of the code that
is still running while it is applied.

## Workflow

1. **Change the model** in backend/app/models/. A new model module must be imported in `app/models/__init__.py`, or
   autogenerate won't see it.
2. **Generate** with the repo's numeric ids (next number after the highest in migrations/versions/):
   ```bash
   cd backend
   .venv/Scripts/alembic revision --autogenerate --rev-id 0010 -m "short_slug"   # -> migrations/versions/0010_short_slug.py
   ```
3. **Read and edit the generated file.** Autogenerate is a draft:
   - keep ALTERs inside `with op.batch_alter_table(...)` (env.py renders batch mode for SQLite, which can't ALTER most things);
   - a NOT NULL column on an existing table needs a `server_default` (see 0002 `role`, 0007 `status`) or a
     nullable-then-backfill-then-enforce sequence;
   - check types: `sa.Uuid()`, `sa.DateTime(timezone=True)`, JSON as `sa.JSON().with_variant(postgresql.JSONB(...), 'postgresql')`;
   - name indexes and constraints explicitly (`uq_...`, `ix_...`) so they can be dropped on every backend;
   - write a real `downgrade()`.
4. **Backfills** go in the same migration with `op.execute(...)` SQL that both databases accept (see 0002, 0007): no
   PostgreSQL-only functions, no ORM imports (models change later; the migration must not).
5. **Test**:
   ```bash
   .venv/Scripts/alembic upgrade head                          # your local SQLite (back it up first if it has data you care about)
   .venv/Scripts/python -m pytest -q tests/test_migration.py   # upgrades a 0001 database with data to head
   ```
   Extend tests/test_migration.py when the migration moves or derives data. CI then runs it on PostgreSQL.

## Rules and why

- **Never edit a migration that has reached `main`.** Databases already ran it; a changed file silently diverges them.
  Fix forward with a new migration.
- **Additive by default.** Add tables/columns/indexes freely. Dropping or renaming is a two-release change
  (expand/contract): release 1 adds the new column and writes both; backfill; release 2 switches reads; release 3 drops
  the old one. With several replicas, old and new code run against the same schema during a deploy.
- **Big tables**: on PostgreSQL create indexes with `postgresql_concurrently=True` inside
  `with op.get_context().autocommit_block():`, and keep long backfills out of the deploy-time migration (run them as a
  job in batches).
- **One head.** Two branches that both add `0010` produce two heads. Before merging, rebase, renumber yours to the next
  free id, set its `down_revision`, and confirm `alembic heads` prints one revision.
- **Migrations run once per release**, as a release step, not from every app container at startup
  (`AUTO_MIGRATE=false` in containers; the Dockerfile currently runs `alembic upgrade head` before uvicorn - fine for one
  instance, to be moved to a release task on AWS).
- **Back up before risky migrations** in production (docs/DEPLOY.md).

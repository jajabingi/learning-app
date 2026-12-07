# Contributing

## One-time setup

```bash
git clone https://github.com/jajabingi/learning-app.git && cd learning-app
git config core.hooksPath .githooks        # enables the pre-commit secret scan (needs Node 18+)

# backend: Python 3.12 (matches CI and Docker)
cd backend
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt     # Linux/macOS: .venv/bin/pip
cp ../.env.example .env                               # local settings; never commit it

# frontend: Node 22
cd ../frontend && npm ci
```

Run the app with the commands in README.md. AI features need `ANTHROPIC_API_KEY` in `backend/.env`; without it they
return 503 and everything else works.

## Branches and commits

- `main` is always deployable. Work on a branch: `feat/<topic>`, `fix/<topic>`, `chore/<topic>`, `docs/<topic>`,
  `ci/<topic>`.
- Commit subjects use a type prefix and the imperative: `Feat: generate lesson quizzes from the outline`,
  `Fix: stop reusing expired refresh tokens`. Other types: `Chore:`, `Docs:`, `CI:`, `Ops:`, `Refactor:`, `Test:`.
- Keep commits focused; a schema change and its migration go in the same commit.
- Never commit `.env` files, keys, databases, uploads or build output. The pre-commit hook and CI both run
  `scripts/check-secrets.mjs`; if it flags a false positive, add `check-secrets: allow` on that line and say why in
  the PR.

## Before opening a pull request

```bash
cd backend  && .venv/Scripts/python -m ruff check . && .venv/Scripts/python -m pytest -q
cd frontend && npm run typecheck && npm run build
node scripts/check-secrets.mjs --all
```

New or changed behaviour needs tests: the happy path, validation errors, and access (anonymous 401, wrong role 403,
another user's object 404). Model changes need an Alembic migration (see `.claude/skills/db-migration/SKILL.md`).

## Pull requests

- Fill in the template: what changed, why, how it was tested, migrations, new settings, screenshots for UI.
- CI must be green: lint, secret scan, backend tests, frontend typecheck and build, PostgreSQL migrations, Docker build.
- At least one review before merging. Squash or merge commits are both fine; delete the branch afterwards.
- A merge to `main` deploys (see docs/DEPLOY.md and docs/CICD.md).

## Working with Claude Code

The repo ships project skills (`.claude/skills/`) and hooks (`.claude/settings.json`) that lint each edit, block
committing secrets or pushing to `main`, and run the related tests at the end of each turn. `CLAUDE.md` is the entry
point. Keep personal settings in `.claude/settings.local.json` (git-ignored).

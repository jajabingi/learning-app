# Recall: AI learning platform

Users upload their own material (lecture notes, slides, books) and the platform generates a full course from it:
modules, lessons, quizzes and tests. They can also build or edit a course by hand. A good course can be published as an
open course for anyone. The current code is a teacher/student LMS with AI-assisted authoring; the upload-to-course
pipeline is being built (docs/ROADMAP.md).

## Product decisions (don't re-litigate)

- **Multilingual.** Content and UI in any language, not only Hebrew. Never hard-code a language.
- **Self-serve creators + open publishing** is the target model. Today course creation is staff-only.
- **Cloud: AWS.** Stateless containers, S3 for files, managed PostgreSQL, a job queue for long work.
- **AI provider: Claude for now**, behind a provider-agnostic interface (services/ai/provider.py), because OpenAI or an
  open model may replace it.

## Commands

```bash
# backend (Python 3.12 in CI/Docker; 3.10+ works locally)
cd backend
.venv/Scripts/python -m uvicorn app.main:app --reload       # http://localhost:8000/api/docs, auto-migrates local SQLite
.venv/Scripts/python -m pytest -q                            # full suite, ~30 s
.venv/Scripts/python -m pytest -q tests/test_lms.py -k quiz   # one area
.venv/Scripts/python -m ruff check .                         # lint (config in backend/pyproject.toml)
.venv/Scripts/alembic upgrade head                           # migrations

# frontend
cd frontend
npm run dev          # http://localhost:5173, proxies /api to :8000
npm run typecheck
npm run build

# repo
node scripts/check-secrets.mjs --all      # secret / forbidden-file scan (same check as the pre-commit hook and CI)
```
On Linux/macOS use `.venv/bin/...`.

## Architecture map

```
backend/app
  main.py            app factory, router registration (role gates), CORS, security headers
  core/              config.py (Settings from env), db.py (one transaction per request), security.py (JWT, bcrypt,
                     rate limiters), permissions.py (roles, P_* permissions, require_staff/admin/student/permission)
  api/deps.py        DB (request session), CurrentUser, owned() for personal-workspace rows
  api/routes/        HTTP layer. Personal workspace: library, questions, notes, study, insights, ai, transfer, media.
                     LMS: teach*.py (courses and curriculum, practice, exams, students, institutions, ai,
                     sources, builds),
                     student*.py, public.py, admin.py, auth.py
  services/          business logic. ai/ (provider.py = only vendor code; service.py = prompts, drafts, parsing),
                     lms.py (ownership), lms_blocks.py (16 block schemas, clean_block), access.py (student access),
                     storage.py (uploads), jobs.py (background jobs on a DB table), ingest.py (course-builder
                     sources: validation, PDF/DOCX/PPTX/MD/TXT extraction, chunking), course_builder.py (generation
                     runs: section map, outline job, normalisation; prompt in ai/outline.py), fsrs.py, learning.py,
                     analytics.py, transfer.py
  worker.py          standalone job worker (`python -m app.worker`); the API also runs one in-process by default
  models/            SQLAlchemy 2 models; register new modules in models/__init__.py
  schemas/           Pydantic request/response models
backend/migrations   Alembic, sequential ids 0001..; tests/test_migration.py upgrades 0001 -> head
frontend/src         api/client.ts (only HTTP entry), hooks/queries.ts, pages/ (one per screen),
                     components/ui (design system), i18n/ (t() keys in he.ts, tt() teacher strings in teach.he.ts)
docs/                LMS_ARCHITECTURE.md, AUTH.md, USERS.md, DEPLOY.md, CICD.md, ROADMAP.md
```

Content model: LmsCourse -> LmsModule -> LmsLesson -> LmsBlock (typed JSON validated by `clean_block`). Questions live
in the owner's private bank; quiz blocks link practice sets; exams freeze question snapshots.

## Skills (load before working in these areas)

- `.claude/skills/feature-development`: any backend/frontend change (layers, auth/ownership, settings, storage, i18n,
  tests, AWS-readiness rules, definition of done).
- `.claude/skills/course-generation-schema`: anything that generates or validates course content, questions, prompts,
  or the upload-to-course pipeline.
- `.claude/skills/db-migration`: any model or schema change.

## Hooks (.claude/settings.json) and what they expect

- **After every Edit/Write**: Python files under backend/ are linted with ruff; JSON files must parse. A block means
  fix the reported lines.
- **Before Bash**: `git commit`/`git push` are checked. Secrets, `.env`, databases, uploads and build output can't be
  committed; `--no-verify` and pushes to `main` are refused. Never work around a block: fix the cause.
- **When you finish a turn**: ruff, the tests related to the changed files (full suite for core/models/migrations),
  and `tsc` if frontend files changed. Failures are reported back; fix them before calling the work done.
  `CLAUDE_SKIP_VERIFY=1` disables this for a session.

## Working rules

- Branch from `main` (`feat/...`, `fix/...`, `chore/...`), small commits (`Feat:`, `Fix:`, `Chore:`, `Docs:`, `CI:`,
  `Ops:`), push the branch and open a PR. Never push to or merge into `main` directly. See CONTRIBUTING.md.
- **Stop after opening the PR.** Do not poll, watch, or wait on GitHub Actions, PR checks, or post-deploy runs in a
  background loop—once local verification passes and the PR is created, hand off the PR link and stop.
- **One PR per session.** Keep work scoped to the current branch/PR; after a PR merges, start a fresh session on a new
  branch from `main`.
- Every endpoint: authenticate, gate by role/permission, check ownership, return 404 for objects the caller can't see.
- Call AI from routes only through `run_ai(db, ...)` (it releases the DB first); don't add long synchronous work to
  requests; files only via services/storage.py.
- AI output is always a draft the user confirms; the fake provider is used in tests, never a live key.

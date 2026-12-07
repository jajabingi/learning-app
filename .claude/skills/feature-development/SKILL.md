---
name: feature-development
description: Conventions for building or changing features in this repo (FastAPI + SQLAlchemy backend, React + TypeScript + TanStack Query frontend) - routers, services, Pydantic schemas, auth/roles/permissions, ownership checks, settings, storage, AI calls, i18n, tests, and the cloud-readiness rules for the AWS move. Use for any new endpoint, page, model field, background work, upload handling, settings change or refactor in backend/ or frontend/, and when reviewing such changes, even for "small" additions like one more field or button.
---

# Building features in this codebase

The app must move to AWS, run as several stateless replicas, and become a self-serve platform where any user can turn
their own material into a course and publish it openly. Most rules below exist to keep that move cheap.

## 1. Backend layout and request flow

```
api/routes/<area>.py   thin HTTP layer: parse (Pydantic), authorise, call a service, shape the response
services/<area>.py     business logic; no FastAPI request objects; raise HTTPException only for user-facing errors
schemas/<area>.py      Pydantic request/response models - every input field has a type and a length/range limit
models/<area>.py       SQLAlchemy 2 typed models (IdMixin + TimestampMixin from models/base.py)
core/                  config (Settings), db (session per request), security (JWT, bcrypt, limiters), permissions
```

- **Transactions**: `DB` (api/deps.py) is one session per request; `get_db` commits on success and rolls back on any
  exception. In routes and services use `db.flush()` when you need ids, never `db.commit()`. The one exception is
  `run_ai(db, fn, ...)` (api/deps.py), which ends the transaction before a model call; call AI only through it.
- **Register routers** in app/main.py with the right gate. The personal-workspace routers are mounted with
  `require_staff`; LMS routers declare their own dependencies.
- **Settings**: add a typed field to `Settings` in core/config.py (env var = upper-case name), document it in
  `.env.example` (and docker-compose.yml when the container needs it). Never read `os.environ` in app code. Secrets
  have empty defaults and features degrade gracefully when they're missing (AI returns 503 with a clear message).

## 2. Authorisation (every endpoint, no exceptions)

1. Authenticate: `CurrentUser` / `get_current_user`. The role comes from the DB, never from the token.
2. Gate by role/permission: `require_staff`, `require_admin`, `require_student`, `require_permission(P_...)`
   (core/permissions.py). Public endpoints are explicit, read-only and use `public_limiter`.
3. Check the object: personal data via `owned(db, Model, id, user)`; LMS content via `lms.own_course/own_module/
   own_lesson/own_block`; student reads via `services/access.py` (published + enrolled + not expired).
4. **Return 404, not 403**, for objects the caller can't see, so ids can't be probed.
5. Students never receive answer keys or the teacher's question bank; use the student projection
   (`lms_blocks.student_view`).

The product is moving to "every user can create" (self-serve creators who may publish open courses). Until that lands,
course creation is staff-only; don't widen a gate as a side effect of another change.

## 3. Cloud-readiness rules (AWS: stateless containers, S3, managed Postgres)

- **No local state.** Files go through services/storage.py only (it will gain an S3 backend). Don't build paths under
  the upload dir, read files by path, or return local paths from services. Store the storage key in the DB.
- **Nothing long inside a request.** Anything that can exceed ~10 s (AI generation of more than one block, document
  parsing, video processing, bulk email) becomes a background job with persisted status the client polls. Use
  services/jobs.py: register `@jobs.handler("kind", on_fail=...)`, call `jobs.enqueue(db, "kind", payload)` in the
  request, keep the status on your own row for the UI (see services/ingest.py). Handlers open their own short
  sessions (never one across an AI call), are idempotent (they may run again after a crash), and raise
  `JobError("user-facing message")` for permanent failures. Tests run jobs with `jobs.run_pending()`.
- **Don't hold a DB transaction across a network call** (AI, email, payment gateway, S3). Read what you need, release,
  call out, then write in a short transaction. For AI, `run_ai` does the release; build every argument (context,
  ownership checks) before calling it.
- **No in-process shared state** (caches, counters, locks) that must agree across replicas. Rate limits go through
  `RateLimiter` (core/security.py): counted per user when signed in, per client IP otherwise, in Redis when
  `REDIS_URL` is set. Client IPs come from `client_ip(request)` only, which trusts `TRUSTED_PROXY_HOPS` proxies;
  never read `X-Forwarded-For` yourself.
- **Idempotency** for anything retried by a queue or webhook (see the payments webhook pattern).
- **Logging**: `logging.getLogger("recall.<area>")`; never log tokens, keys, passwords, uploaded content or AI provider
  response bodies.

## 4. AI features

Go through services/ai/service.py; generation returns drafts the user explicitly saves; meter and rate-limit every
call. For anything that produces course content or questions, follow the `course-generation-schema` skill.

## 5. Frontend conventions (frontend/src)

- **HTTP**: only `@/api/client` (`get/post/patch/del`, `uploadWithProgress`); it adds auth, refreshes tokens and
  translates error messages. Response types live in `api/types.ts`.
- **Server state**: TanStack Query (`useQuery`/`useMutation`); shared queries in `hooks/queries.ts`; invalidate the
  affected keys on success. Don't mirror server data in local state.
- **UI**: build from `@/components/ui` (Button, Modal, Field, Tabs, Loading...) and Tailwind theme tokens
  (`text-muted`, `bg-raised`, `border-warn/40`), not raw colours.
- **Text and languages**: the UI must become multilingual. Teacher/creator screens use `tt("English source text")`;
  student/public screens use `t('dotted.key')` with i18n/he.ts. Never hard-code a language in a component (placeholders
  and labels included), use `dir="auto"` for user content, and prefer logical spacing (`ms-`/`me-`, `start`/`end`) so
  RTL and LTR both work.
- **Pages** are one file per screen under `pages/`; routes in App.tsx are chosen by role.

## 6. Tests (backend/tests, pytest)

- Fixtures in tests/conftest.py: `client`, `auth`/`admin_auth` (admin), `teacher_auth`, `teacher2_auth`,
  `student_auth`, `student2_auth`; `make_user` / `make_staff` helpers. Each test gets a fresh SQLite schema.
- For each endpoint test: the happy path, validation (422), and access - anonymous 401, wrong role 403, another
  owner's object 404.
- AI: fake provider only (`set_provider_override`, reset in `finally`).
- Full suite: `cd backend && .venv/Scripts/python -m pytest -q` (~30 s). The Stop hook runs related tests automatically.

## 7. Definition of done

- `ruff check .` clean (backend), `npm run typecheck` clean (frontend), tests added and passing.
- Model change -> a migration (use the `db-migration` skill) and tests/test_migration.py still green.
- New setting -> `.env.example` (+ compose); new behaviour -> docs/ or README updated.
- No secrets, `.env`, databases, uploads or build output staged (hooks enforce this).
- Branch + PR workflow from CONTRIBUTING.md; never push to `main`.

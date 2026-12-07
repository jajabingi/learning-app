# Roadmap: from PoC to the upload-to-course platform

Last updated 2026-12-07. Source: the Phase 1 architecture audit.

## Vision and decisions

Anyone uploads their own material (for example university notes on a topic nobody teaches well online) and the
platform generates a full course: modules, lessons, quizzes and tests. They can also author or edit it by hand. A
course they're happy with can be published as an open course that others can take and share.

| Decision | Choice |
|---|---|
| Languages | Any language for content and UI (not Hebrew-only) |
| Who creates | Any user (self-serve), with optional open publishing |
| Cloud | AWS |
| AI provider | Claude for now; provider-agnostic interface so OpenAI or an open model can replace it |
| Payments | Open question (a payments branch exists, not merged) |

## Where the PoC stands

Working: auth with roles and permissions, course builder (modules, lessons, 16 block types), student portal,
enrollments, practice sets and exams, AI drafts for one module or one question set from a prompt, Docker and CI.

Blockers and bugs found in the audit (by priority):

1. **Generation can't scale to a course.** A whole module is generated in one call (8,000-token output, 120 s timeout)
   with no truncation check, so larger requests fail and lose everything.
2. **No ingestion.** Uploads can't be turned into source text; generation is from a prompt only and isn't grounded.
3. **Long AI calls run inside requests** and hold a DB transaction for the whole call.
4. **Rate limits are in-process and spoofable** (the leftmost `X-Forwarded-For` is trusted) and per-IP limits penalise
   classrooms; `/api/ai/*` personal-workspace calls aren't metered.
5. **Local-disk storage** (`services/storage.py`, `media.py` file paths): breaks with more than one replica.
6. **Branch drift**: payments (0008) and the student tutor with AI quotas (0009) live on unmerged, stacked branches.
7. **Hebrew hard-coded** in the student tutor prompt and much of the UI.
8. Smaller: JSON extraction is brittle; a first-insert race in the quota table; `FRONTEND_URL` port mismatch (5174 vs
   5173); tokens kept in `localStorage`; deprecated Starlette status constants.

## Phases

### Phase 2: professional workflow (this PR)
Lint baseline (ruff), fast test suite (30 s), secret and forbidden-file scanning (git hook, Claude hook, CI), Claude
Code hooks (lint on edit, guard commits and pushes, verify on stop), project skills, CLAUDE.md, CONTRIBUTING.md, PR
template, Dependabot.

### Phase 3a: repair (before building on it)
- [ ] Decide and land the payments / AI-quota branches (rebase onto main, renumber migrations to a single head).
  Waiting on the payments decision. The AI-quota branch's daily quotas move to the shared store when it lands.
- [x] Truncation-aware provider responses (stop reason; refusals reported), tolerant JSON extraction, validation and
  one retry with the error (`fix/ai-reliability`). Native structured outputs (`output_config.format`) are a follow-up
  once a live key can verify them per provider.
- [x] Release the DB connection before AI calls (`run_ai`); rate limits per user for signed-in callers, per IP otherwise.
- [x] Trust only `TRUSTED_PROXY_HOPS` proxies for client IPs; rate-limit counters in Redis when `REDIS_URL` is set.
- [x] One language rule for any BCP-47 code (or the material's language); no hard-coded Hebrew in prompts, requests
  or the AI Studio / lesson-assist UI.

### Phase 3b: the agentic course builder
Stages, each a persisted, resumable job step (contracts in `.claude/skills/course-generation-schema`):
1. [x] **Ingest**: PDF, DOCX, PPTX, Markdown and plain text -> text with structure -> chunks with heading paths.
   Background jobs on a DB table (services/jobs.py) with an in-app or standalone worker; Sources page in the UI.
2. [x] **Outline**: objectives, modules, lessons, prerequisites, source references, gaps. The user reviews and edits it.
   One bounded call over a section map of the chosen sources (services/course_builder.py); Course builder page in the UI.
3. **Lessons**: one bounded call per lesson, grounded in its chunks, validated by `clean_block`.
4. **Assessments**: lesson checks, module tests, optional final exam; every objective covered.
5. **Validate**: deterministic checks and a report; invalid items dropped and counted.
6. **Import** as an unpublished draft course the user edits and publishes.
Progress UI with per-stage status, retry of one stage or one lesson, and a cost budget per run.

### Phase 3c: cloud readiness (AWS)
- Storage interface with a local and an S3 backend (presigned uploads and downloads).
- Job queue and worker (SQS + a worker service, or a Postgres-backed queue to start) for ingestion and generation.
- Managed PostgreSQL (RDS) with pooled connections; migrations as a release step, not at container start.
- Containers on ECS Fargate (or App Runner) behind an ALB; secrets in Secrets Manager / SSM; logs and metrics in
  CloudWatch; infrastructure as code.

### Phase 4: open courses and growth
Self-serve creator accounts, open publishing with moderation and licensing (attribution, reporting), discovery and
search, course forking, multilingual UI (English first, then more), analytics for creators, and payments if decided.

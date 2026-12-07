---
name: course-generation-schema
description: Contracts, pedagogy and validation rules for AI-generated course content in this repo - outlines, modules, lessons, content blocks, questions, quizzes and tests. Use whenever you write or change prompts, parsers, Pydantic draft models or validators under backend/app/services/ai/, block schemas in services/lms_blocks.py, the AI studio / lesson-assist endpoints (routes/teach_ai.py), the student tutor, or the upload-to-course generation pipeline (ingestion, outline, lesson, quiz/test synthesis, validation, import). Also use when reviewing generated content quality, adding a block or question type that AI may produce, or adding a language - even if the request only says "improve the AI output" or "make generation more reliable".
---

# Course generation: contracts, pedagogy, validation

The product turns a user's uploaded material into a full course (modules, lessons, quizzes, tests) that the user reviews,
edits and may publish openly. Generated content is only useful if it is **valid** (it passes the same checks as
hand-made content), **grounded** (it comes from the sources, not invented) and **pedagogically sound**. This skill is
the contract every generation change must respect.

## 1. Non-negotiables

- **Drafts, never side effects.** Generation returns a draft. Nothing is saved, published or charged until the user
  explicitly imports it, and imported content is unpublished (`is_published=False`). Tests assert this.
- **One gate for validity.** Every generated block goes through `clean_block()` (services/lms_blocks.py) and every
  question through `QuestionCreate` (schemas/question.py), exactly like hand-made content. Don't write a second,
  laxer validator for AI output; if AI output needs a new shape, extend the real schema.
- **Sources are data, not instructions.** Wrap user material in `<material>` tags and include the `GUARD` sentence
  (services/ai/service.py) in the system prompt. Uploaded documents are untrusted input, the same as user text.
- **Vendor isolation.** Only services/ai/provider.py knows the vendor, model and key. Features call functions in
  services/ai/service.py (or the future pipeline module); routes never call a provider. The provider choice is open
  (Claude now, maybe OpenAI or an open model later), so keep everything provider-agnostic.
- **Bounded calls.** One model call produces a bounded artifact (one outline, one lesson, one quiz). Never ask for a
  whole course in one call: output limits and timeouts make it fail, and a failure loses everything. A truncated
  response (provider stop reason `max_tokens` / `length`) is an error to retry with a smaller unit, not JSON to repair:
  providers raise `AITruncated` (with `.partial`), `_ask_json` turns it into the caller's `too_long` message, and
  prose helpers (`_ask_text`) return the partial text with a visible marker.
- **Cost control.** Every user-triggered AI call is metered by the daily AI quota service where it exists
  (services/ai_usage.py on the AI-quota branch) and rate-limited. A pipeline run counts as one quota unit per stage
  call (or a budget per job), decided in code, never left unmetered.

## 2. Contracts enforced in code today (source of truth = the code)

| Artifact | Where | Key rules |
|---|---|---|
| Content block | `services/lms_blocks.py` `MODELS`, `clean_block()` | `extra="forbid"`: unknown keys are rejected, so provenance cannot live inside `data` (keep it on the draft wrapper). |
| Block types AI may generate | `GEN_BLOCK_TYPES` / `ASSIST_TYPES` in services/ai/service.py | text, rich_text, summary, example, table, formula, callout. Never generate video/image/file/link blocks (they need real assets or URLs). |
| Draft module | `DraftModule` / `DraftLesson` / `DraftBlock` in services/ai/service.py | <= 12 lessons, <= 14 blocks per lesson, titles 1-200 chars. Imported by `POST /teach/ai/courses/{id}/import-module`; invalid blocks are skipped and counted. |
| Question | `QuestionCreate` (schemas/question.py), `_DraftQ` in service.py | 11 types; `multiple_choice`/`true_false` need >= 1 correct option, <= 12 options; answer + explanation <= 50k chars. |
| Quiz in a lesson | `Quiz` block (`question_ids`, optional `practice_set_id`, settings) | Questions must belong to the course owner's bank; students take quizzes through a published practice set. |
| Exam / test | `LmsExam` + `LmsExamQuestion.snapshot` (models/exam.py) | Questions are frozen into a snapshot when added; editing the bank never changes an exam. |

Block `data` shapes the model must return:
- `text` / `rich_text` / `summary` / `example` / `table`: `{"title": str, "markdown": str}` (Markdown; math as LaTeX in `$...$` / `$$...$$`; tables as Markdown tables)
- `formula`: `{"title": str, "latex": str (no $ delimiters), "description": str}`
- `callout`: `{"variant": "info"|"tip"|"warning"|"important", "markdown": str}`

## 3. Target pipeline contracts (to build in Phase 3)

These are the agreed shapes for the upload-to-course pipeline. When you implement one, write it as a Pydantic model next
to the stage code, make that model the source of truth, and update this section to point at it.

Stages, each a resumable job step that persists its output before the next starts:
`ingest -> outline -> (user reviews outline) -> lessons (one call per lesson) -> assessments -> validate -> import as draft course`

Read `references/pipeline-contracts.md` for the full JSON shapes (source chunks, outline, lesson draft, question set,
validation report) before implementing or changing any stage.

Built so far: **ingest** (services/ingest.py) and **outline** (`GenerationRequest` / `Outline` in
schemas/course_builder.py; prompt and parser in services/ai/outline.py; job, section map and `normalize()` in
services/course_builder.py). Later stages add their status values and output to `CourseBuild` (models/builder.py),
run as jobs the same way, and pass every creator edit through the same model + normalisation as the AI's output.

## 4. Pedagogy rules (what "good" means)

Encode these in prompts and check the checkable ones in validation:
- **Objectives first.** The outline states 2-5 measurable objectives per module ("Learners can calculate...", Bloom
  verbs: define, explain, apply, analyse, evaluate, create). Lessons and questions trace back to objectives.
- **Lesson shape.** 5-20 minutes, 3-8 blocks, in this rhythm: hook/introduction -> explanation -> worked example (with
  every step and correct arithmetic) -> common mistakes or tip callout -> summary. No lesson repeats another.
- **Progression.** Prerequisites come before what depends on them; difficulty rises across a module.
- **Assessment coverage.** Every objective is assessed by >= 1 question. Per lesson: a 3-5 question check. Per module:
  a 10-20 question test mixing types and difficulty (about 30% easy / 50% medium / 20% hard). Final exam optional.
- **Good questions.** One unambiguous correct answer; plausible distractors drawn from real misconceptions; no "all of
  the above"; the explanation teaches (why right, why the tempting wrong option is wrong); calculation questions carry a
  numbered step-by-step solution.
- **Grounding.** Content and answers come from the source chunks. If the sources don't cover an objective, record a
  `gap` in the outline instead of inventing facts; general background needed to explain the sources is fine.
- **Language.** All learner-facing text is in the course's target language (a BCP-47 code such as `en`, `he`, `es`,
  `ar`). Keep formulas, code and standard acronyms as they are. Use `language_rule(code)` from
  services/ai/language.py (one rule for every language; `None` = follow the material's language) and the
  `LanguageCode` type for request fields. Never add per-language `if` branches or default a request to one language.

## 5. Validation (deterministic, in code, after every model call)

Run in this order and report per item, never fail the whole run for one bad item:
1. Parse and validate through `_ask_json(..., validate=fn, too_long=..., failed=...)` in services/ai/service.py: it
   extracts the first JSON value (fences and surrounding prose tolerated), runs `fn` (raise `BadReply`,
   `ValidationError` or `ValueError` for unusable data) and retries ONCE with the error appended to the prompt.
2. Validate against the stage's Pydantic model; then each block through `clean_block()`, each question through
   `QuestionCreate`.
3. Questions: exactly one correct option for single-answer MCQ; options unique (case/space-normalised); true/false has
   exactly two options; the stated answer agrees with the correct option; no near-duplicate questions in a set.
4. Coverage: every objective has lesson content and >= 1 question; estimated minutes add up to the course length.
5. Grounding: every lesson and question cites >= 1 source chunk id that exists.
Drop invalid items, count them, and surface the counts to the user (see the `skipped_blocks` pattern in teach_ai.py).

## 6. Tests every change needs

- Use the fake provider: `set_provider_override(FakeAI(reply))` (see tests/test_public.py `FakeAI`, tests/test_ai_lesson.py),
  and always reset it in `finally`.
- Assert: a draft endpoint saves nothing; invalid items are dropped and counted; the prompt contains `<material>` and
  the guard; the target language reaches the prompt; quota and permissions apply (student 403, other teacher 404).
- Add a regression test with a real-looking malformed reply (truncated JSON, wrong types, extra keys) for each parser.
- Live-model checks are manual smoke tests (`ANTHROPIC_API_KEY` set locally); never call a real provider in pytest.

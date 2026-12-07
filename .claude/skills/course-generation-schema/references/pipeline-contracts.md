# Upload-to-course pipeline: target JSON contracts

Status: sections 1-3 (ingest, request, outline) are **implemented**; section 1: models/builder.py (`SourceDocument`, `SourceChunk`), services/ingest.py
(extraction and `make_chunks`), routes/teach_sources.py. Chunk ids are the `SourceChunk` UUIDs; `tokens` is a
4-characters-per-token estimate. Sections 4-7 are **design** (Phase 3b). When a stage is built, its Pydantic model becomes the source of
truth; update this file to link to it and remove the duplicated shape. All ids are strings; all text fields are
Markdown unless noted; `language` is a BCP-47 code.

## Contents
1. Source document and chunks (ingest)
2. Generation request (what the user asks for)
3. Outline (curriculum)
4. Lesson draft
5. Question set (lesson check, module test, final exam)
6. Validation report
7. Import mapping to existing tables

## 1. Source document and chunks

```json
{
  "document": {"id": "doc_1", "filename": "lecture-03.pdf", "media_type": "application/pdf", "pages": 42,
               "storage_key": "<storage key>", "sha256": "<hex>", "language": "en"},
  "chunks": [
    {"id": "doc_1#c12", "document_id": "doc_1", "ordinal": 12, "page_start": 7, "page_end": 8,
     "heading_path": ["Chapter 2", "Net present value"], "text": "...", "tokens": 610}
  ]
}
```
Rules: chunk on structure first (headings, slides, pages), then size (about 400-800 tokens, small overlap). Keep
`heading_path`: it is the cheapest signal for outlining. Never send whole documents to every call: retrieve the chunks a
stage needs.

## 2. Generation request (implemented)

Source of truth: `GenerationRequest` in backend/app/schemas/course_builder.py (`POST /api/teach/builds`). Stored on
`CourseBuild.request`. `source_document_ids` (1-20) must be the caller's documents with status `ready`;
`language` is optional (None = the material's language); `time_budget_minutes` is optional (15-6000);
`assessments` is stored for the assessments stage.

## 3. Outline (implemented)

Source of truth: `Outline` / `OutlineModule` / `OutlineLesson` / `Gap` in backend/app/schemas/course_builder.py,
stored on `CourseBuild.outline`. Limits: 1-20 modules, 1-12 lessons per module, 5-30 minutes per lesson.

- **Section map.** The model never sees chunk UUIDs. services/course_builder.py `source_map()` lists the material as
  labelled sections (`[s12] D1: Chapter 2 › NPV (pp. 7-8)` plus an excerpt). Up to 3 consecutive chunks under one
  heading share a label. Excerpts shrink to fit `MAP_CHARS`, down to headings only, before the job fails with a
  "select fewer documents" message. services/ai/outline.py maps cited labels back to chunk ids and drops unknown ones.
- **Keys.** `normalize()` numbers a model reply by position (`m1`, `m1-l1`). It keeps the creator's existing keys on
  edit, giving new or duplicate items fresh ones, so later stages can refer to lessons by key across edits.
  Prerequisites keep only earlier lessons. `source_refs` keep only chunks of the build's own sources.
- **Review warnings** (`issues()`, never blocking): `module_objectives` (not 2-5), `lesson_without_sources`,
  `missing_sources` (a cited chunk was deleted or re-ingested), `time_budget` (total more than 25% off).
- **Lifecycle.** `CourseBuild.status`: `outlining` -> `outline_ready` | `failed`. The job result is applied only if
  `CourseBuild.job_id` still names that job. AI errors fail the build with the user-facing message and are not retried
  by the job runner (`_ask_json` already retried a bad reply once). At most 3 builds generate at once per creator.

## 4. Lesson draft

```json
{
  "lesson_key": "m1-l1",
  "title": "...", "summary": "...", "estimated_minutes": 15,
  "blocks": [
    {"type": "text", "data": {"title": "...", "markdown": "..."}, "source_refs": ["doc_1#c12"]},
    {"type": "formula", "data": {"title": "...", "latex": "...", "description": "..."}, "source_refs": ["doc_1#c13"]}
  ]
}
```
`data` must pass `clean_block(type, data)` unchanged. `source_refs` sits beside `data` (block schemas forbid extra
keys) and is stored separately (e.g. a provenance table), not inside the block.

## 5. Question set

```json
{
  "scope": "lesson_check | module_test | final_exam",
  "target_key": "m1-l1",
  "questions": [
    {"title": "...", "content": "...", "question_type": "multiple_choice", "difficulty": "medium",
     "objective": "Learners can ...", "bloom": "apply",
     "options": [{"text": "...", "is_correct": true}, {"text": "...", "is_correct": false}],
     "answer": {"answer": "...", "explanation": "why it is right; why the tempting distractor is wrong"},
     "source_refs": ["doc_1#c12"]}
  ]
}
```
Each question minus `objective`/`bloom`/`source_refs`/`scope` must validate as `QuestionCreate`.

## 6. Validation report

```json
{
  "ok": false,
  "counts": {"lessons": 12, "blocks": 71, "questions": 64, "dropped_blocks": 2, "dropped_questions": 3},
  "issues": [
    {"severity": "error|warning", "stage": "assessments", "item": "m2-l3/q4",
     "code": "mcq_multiple_correct", "message": "..."}
  ],
  "coverage": {"objectives_without_questions": ["..."], "lessons_without_sources": []}
}
```
Warnings let the import proceed (shown to the user); errors on an item drop that item; a stage with no valid items fails.

## 7. Import mapping

| Draft | Table / model |
|---|---|
| outline | `LmsCourse` (status `draft`), `LmsModule` (unpublished) |
| lesson draft | `LmsLesson` (unpublished) + `LmsBlock` rows via `clean_block` |
| lesson_check | questions in the owner's bank (`create_question`) + an `LmsPracticeSet` + a `quiz` block linking it |
| module_test / final_exam | questions in the bank + `LmsExam` (status `draft`) with `LmsExamQuestion` snapshots |
| source_refs | provenance table (to design) linking blocks/questions to chunk ids |

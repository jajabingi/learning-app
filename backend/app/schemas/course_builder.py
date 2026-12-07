"""Course builder contracts (source of truth; .claude/skills/course-generation-schema/references/pipeline-contracts.md
points here). The same `Outline` model validates the AI's reply and the creator's edits."""
import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.services.ai.language import LanguageCode

Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Key = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,19}$")]

MAX_MODULES, MAX_LESSONS, MIN_MINUTES, MAX_MINUTES = 20, 12, 5, 30


# ---------------- generation request ----------------
class Audience(BaseModel):
    level: Literal["beginner", "intermediate", "advanced"] = "beginner"
    prior_knowledge: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(default=[], max_length=10)
    goal: str = Field(default="", max_length=500)


class Assessments(BaseModel):
    """Stored now, used by the assessments stage."""
    lesson_checks: bool = True
    module_tests: bool = True
    final_exam: bool = False


class GenerationRequest(BaseModel):
    source_document_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)
    language: LanguageCode | None = None          # None = the language of the material
    title_hint: str = Field(default="", max_length=200)
    audience: Audience = Audience()
    time_budget_minutes: int | None = Field(default=None, ge=15, le=6000)
    assessments: Assessments = Assessments()


# ---------------- outline ----------------
class OutlineLesson(BaseModel):
    key: Key | Literal[""] = ""                   # "" = new; the server assigns one
    title: Line
    summary: str = Field(default="", max_length=2000)
    objectives: list[Line] = Field(default=[], max_length=6)
    estimated_minutes: int = Field(default=15, ge=MIN_MINUTES, le=MAX_MINUTES)
    prerequisites: list[Key] = Field(default=[], max_length=12)      # keys of earlier lessons
    source_refs: list[str] = Field(default=[], max_length=40)          # SourceChunk ids


class OutlineModule(BaseModel):
    key: Key | Literal[""] = ""
    title: Line
    summary: str = Field(default="", max_length=4000)
    objectives: list[Line] = Field(default=[], max_length=8)
    lessons: list[OutlineLesson] = Field(min_length=1, max_length=MAX_LESSONS)


class Gap(BaseModel):
    objective: Line
    note: str = Field(default="", max_length=1000)


class Outline(BaseModel):
    schema_version: Literal[1] = 1
    language: LanguageCode | None = None
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    subtitle: str = Field(default="", max_length=300)
    summary: str = Field(default="", max_length=5000)
    objectives: list[Line] = Field(default=[], max_length=12)
    modules: list[OutlineModule] = Field(min_length=1, max_length=MAX_MODULES)
    gaps: list[Gap] = Field(default=[], max_length=30)

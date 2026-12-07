"""Course builder, outline stage: one bounded model call that turns a map of the creator's material into a course
outline (modules, lessons, objectives, source references, gaps). Returns a DRAFT; nothing is saved here.

The material reaches the model as a compact "section map" (services/course_builder.py builds it): each entry has a short
label such as `s12`, its document and heading path, and an excerpt. The model cites labels; this module maps them back
to chunk ids and drops labels that don't exist, so every reference in the outline points at real material."""
import re

from app.schemas.course_builder import MAX_LESSONS, MAX_MINUTES, MAX_MODULES, MIN_MINUTES, Outline
from app.services.ai.language import BCP47, language_rule
from app.services.ai.service import GUARD, BadReply, _ask_json

OUTLINE_MAX_TOKENS = 16000
LEVELS = {"beginner": "beginners with no prior exposure", "intermediate": "learners with the basics",
          "advanced": "advanced learners"}

SYSTEM = (
    "You are an expert instructional designer. You turn a creator's own teaching material into a course outline. "
    + GUARD + " "
    "Rules: build the course ONLY from the material; where the course needs something the material does not cover, "
    "add it to `gaps` instead of inventing content (general background needed to explain the material is fine). "
    "Order topics so prerequisites come before what depends on them, with difficulty rising inside each module. "
    "Give each module 2-5 measurable objectives that start 'Learners can' followed by a verb such as define, explain, "
    "apply, calculate, analyse, evaluate or create; each lesson lists the objectives it serves (1-3). "
    f"Lessons take {MIN_MINUTES}-{MAX_MINUTES} minutes each, never repeat one another, and each cites the section labels "
    "(like s12) it is built from in `source_refs`. "
    f"Limits: 1-{MAX_MODULES} modules, 1-{MAX_LESSONS} lessons per module. "
    "Respond with ONLY one JSON object: "
    '{"language": BCP-47 code of the text you wrote, "title": str, "subtitle": str, "summary": str (Markdown, 2-4 sentences), '
    '"objectives": [str], "modules": [{"key": "m1", "title": str, "summary": str, "objectives": [str], '
    '"lessons": [{"key": "m1-l1", "title": str, "summary": str (1-2 sentences), "objectives": [str], '
    '"estimated_minutes": int, "prerequisites": [keys of earlier lessons], "source_refs": ["s12", "s13"]}]}], '
    '"gaps": [{"objective": str, "note": str}]}.'
)


def _request_text(req: dict) -> str:
    aud = req.get("audience") or {}
    lines = [f"Audience: {LEVELS.get(aud.get('level'), LEVELS['beginner'])}."]
    if aud.get("prior_knowledge"):
        lines.append("They already know: " + "; ".join(aud["prior_knowledge"]) + ".")
    if aud.get("goal"):
        lines.append("Their goal: " + aud["goal"])
    if req.get("title_hint"):
        lines.append("Working title: " + req["title_hint"])
    if req.get("time_budget_minutes"):
        lines.append(f"Total course length: about {req['time_budget_minutes']} minutes of lessons; size the outline to fit.")
    else:
        lines.append("Choose the course length the material needs.")
    return "\n".join(lines)


def _str(v, n: int) -> str:
    return v.strip()[:n] if isinstance(v, str) else ""


def _lines(v, count: int, n: int = 300) -> list[str]:
    return [s for s in (_str(x, n) for x in (v if isinstance(v, list) else [])) if s][:count]


def _key(v) -> str:
    k = _str(v, 20).lower()
    return k if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,19}", k) else ""


def _keys(v) -> list[str]:
    return [k for k in (_key(x) for x in (v if isinstance(v, list) else [])) if k][:12]


def _refs(v, labels: dict[str, list[str]]) -> list[str]:
    out: list[str] = []
    for raw in v if isinstance(v, list) else []:
        for cid in labels.get(_str(raw, 20).strip("[]# ").lower(), []):
            if cid not in out:
                out.append(cid)
    return out[:40]


def _minutes(v) -> int:
    try:
        return min(max(int(v), MIN_MINUTES), MAX_MINUTES)
    except (TypeError, ValueError):
        return 15


def parse_outline(data, labels: dict[str, list[str]]) -> Outline:
    """The model's reply as an `Outline`: tolerant of over-long lists, stray types and out-of-range minutes; strict
    about structure (raises BadReply / ValidationError, which `_ask_json` sends back to the model once)."""
    if not isinstance(data, dict):
        raise BadReply("Expected one JSON object for the outline.")
    modules = []
    for m in data.get("modules") if isinstance(data.get("modules"), list) else []:
        if not isinstance(m, dict):
            continue
        lessons = [{"key": _key(les.get("key")), "title": _str(les.get("title"), 200), "summary": _str(les.get("summary"), 2000),
                    "objectives": _lines(les.get("objectives"), 6), "estimated_minutes": _minutes(les.get("estimated_minutes")),
                    "prerequisites": _keys(les.get("prerequisites")),
                    "source_refs": _refs(les.get("source_refs"), labels)}
                   for les in (m.get("lessons") if isinstance(m.get("lessons"), list) else []) if isinstance(les, dict) and _str(les.get("title"), 200)]
        if lessons and _str(m.get("title"), 200):
            modules.append({"key": _key(m.get("key")), "title": _str(m.get("title"), 200), "summary": _str(m.get("summary"), 4000),
                            "objectives": _lines(m.get("objectives"), 8), "lessons": lessons[:MAX_LESSONS]})
    if not modules:
        raise BadReply("The outline has no modules with lessons.")
    gaps = [{"objective": _str(g.get("objective"), 300), "note": _str(g.get("note"), 1000)}
            for g in (data.get("gaps") if isinstance(data.get("gaps"), list) else []) if isinstance(g, dict) and _str(g.get("objective"), 300)]
    lang = _str(data.get("language"), 35)
    return Outline.model_validate({   # a ValidationError (e.g. no title) is sent back to the model by _ask_json
        "language": lang if re.fullmatch(BCP47, lang) else None,
        "title": _str(data.get("title"), 200), "subtitle": _str(data.get("subtitle"), 300), "summary": _str(data.get("summary"), 5000),
        "objectives": _lines(data.get("objectives"), 12), "modules": modules[:MAX_MODULES], "gaps": gaps[:30]})


def generate_outline(*, source_map: str, labels: dict[str, list[str]], request: dict) -> Outline:
    """One call. ``labels`` maps each section label in ``source_map`` to its chunk ids."""
    system = SYSTEM + " " + language_rule(request.get("language"))
    user = (_request_text(request) + "\n\nThe creator's material, as a map of its sections (label, document, headings, "
            "pages, opening text):\n<material>\n" + source_map + "\n</material>")
    return _ask_json(system, user, max_tokens=OUTLINE_MAX_TOKENS, validate=lambda d: parse_outline(d, labels),
                     too_long="The outline was too long for one response. Select fewer documents or set a shorter course length.",
                     failed="The AI did not return a usable outline. Try again.")

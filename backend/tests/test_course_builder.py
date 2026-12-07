"""Course builder, outline stage: request validation, the background job, grounding and key normalisation, review
edits, regeneration, failures and access."""
import json
import uuid

import pytest

from app.core.db import SessionLocal
from app.models.builder import CourseBuild, Job, SourceChunk, SourceDocument
from app.models.lms import LmsCourse
from app.schemas.course_builder import Outline
from app.services import course_builder as cb
from app.services import jobs
from app.services.ai.provider import AITruncated, set_provider_override
from app.services.ai.service import GUARD
from tests.test_ai_reliability import Scripted
from tests.test_sources import upload

URL = "/api/teach/builds"
MD = b"# Finance\nWhy money has a time value.\n## NPV\nNPV discounts cash flows to today.\n## Bonds\nBonds pay coupons.\n"


@pytest.fixture
def fake():
    """fake(*replies) installs a scripted provider (the last reply repeats); always removed after the test."""
    def use(*replies):
        f = Scripted(*replies)
        set_provider_override(f)
        return f

    yield use
    set_provider_override(None)


def outline_reply(**over) -> str:
    o = {"language": "en", "title": "Finance basics", "subtitle": "From NPV to bonds", "summary": "A short course.",
         "objectives": ["Learners can value cash flows"],
         "modules": [
             {"key": "a", "title": "Time value", "objectives": ["Learners can explain discounting", "Learners can calculate NPV"],
              "lessons": [
                  {"key": "x1", "title": "Why time matters", "objectives": ["Learners can explain discounting"],
                   "estimated_minutes": 90, "prerequisites": ["x2"], "source_refs": ["s1", "[S2]", "s99"]},
                  {"key": "x2", "title": "NPV", "estimated_minutes": "12", "prerequisites": ["x1", "x1", "nope"], "source_refs": ["s2"]}]},
             {"key": "a", "title": "Bonds", "objectives": ["Learners can price a bond", "Learners can explain coupons"],
              "lessons": [{"key": "x1", "title": "Coupons", "estimated_minutes": 15, "prerequisites": ["x2"], "source_refs": ["s3"]},
                          {"title": ""}]}],
         "gaps": [{"objective": "Learners can value options", "note": "not covered by the material"}, {"note": "no objective"}]}
    o.update(over)
    return json.dumps(o)


def ready_doc(client, h, data=MD, name="notes.md") -> str:
    r = upload(client, h, name, data)
    assert r.status_code == 202, r.text
    jobs.run_pending()
    return r.json()["document"]["id"]


def start(client, h, doc_ids, **kw):
    return client.post(URL, json={"source_document_ids": doc_ids, **kw}, headers=h)


def chunk_ids(doc_id: str) -> list[str]:
    with SessionLocal() as db:
        return [str(c.id) for c in db.query(SourceChunk).filter_by(document_id=uuid.UUID(doc_id)).order_by(SourceChunk.ordinal)]


def built(client, h, doc_id, **kw) -> dict:
    r = start(client, h, [doc_id], **kw)
    assert r.status_code == 202, r.text
    assert r.json()["build"]["status"] == "outlining"
    jobs.run_pending()
    return client.get(f"{URL}/{r.json()['build']['id']}", headers=h).json()


# ---------------- generation ----------------
def test_outline_is_generated_grounded_and_normalised(client, teacher_auth, fake):
    doc = ready_doc(client, teacher_auth)
    f = fake(outline_reply())
    res = built(client, teacher_auth, doc, title_hint="My finance course", time_budget_minutes=60,
                audience={"level": "beginner", "goal": "pass the midterm"})
    b, o = res["build"], res["build"]["outline"]
    c1, c2, c3 = chunk_ids(doc)
    assert b["status"] == "outline_ready" and b["title"] == "Finance basics" and (b["modules"], b["lessons"]) == (2, 3)
    assert [m["key"] for m in o["modules"]] == ["m1", "m2"]
    l1, l2 = o["modules"][0]["lessons"]
    assert (l1["key"], l2["key"], o["modules"][1]["lessons"][0]["key"]) == ("m1-l1", "m1-l2", "m2-l1")
    assert l1["source_refs"] == [c1, c2] and l2["source_refs"] == [c2]        # labels -> chunk ids; unknown dropped
    assert l1["estimated_minutes"] == 30 and l2["estimated_minutes"] == 12      # clamped / coerced
    assert l1["prerequisites"] == [] and l2["prerequisites"] == ["m1-l1"]       # only earlier lessons, renamed, deduped
    assert o["modules"][1]["lessons"][0]["prerequisites"] == ["m1-l2"]
    assert o["gaps"] == [{"objective": "Learners can value options", "note": "not covered by the material"}]
    assert set(res["sources"]) == {c1, c2, c3} and res["sources"][c2]["heading_path"] == ["Finance", "NPV"]
    codes = {i["code"] for i in res["issues"]}
    assert "time_budget" not in codes and codes == set()                        # 30+12+15 = 57 ~ 60
    system, user = f.calls[0]
    assert GUARD in system and "same language as the material" in system
    assert "<material>" in user and "[s2] D1: Finance › NPV" in user and "NPV discounts cash flows" in user
    assert "pass the midterm" in user and "My finance course" in user and "about 60 minutes" in user
    with SessionLocal() as db:
        assert db.query(LmsCourse).count() == 0                                # a draft: no course is created


def test_target_language_reaches_the_prompt_and_the_outline(client, teacher_auth, fake):
    doc = ready_doc(client, teacher_auth)
    f = fake(outline_reply(language="en"))
    o = built(client, teacher_auth, doc, language="es")["build"]["outline"]
    assert "Spanish" in f.calls[0][0] and o["language"] == "es"


def test_a_bad_reply_is_retried_once_with_the_error(client, teacher_auth, fake):
    doc = ready_doc(client, teacher_auth)
    f = fake('{"title": "No modules"}', outline_reply())
    assert built(client, teacher_auth, doc)["build"]["status"] == "outline_ready"
    assert len(f.calls) == 2 and "could not be used" in f.calls[1][1]


@pytest.mark.parametrize("reply,message", [
    ("not json at all", "did not return a usable outline"),
    (AITruncated('{"title": "cut'), "too long for one response"),
])
def test_failures_are_reported_and_not_retried_by_the_job(client, teacher_auth, fake, reply, message):
    doc = ready_doc(client, teacher_auth)
    fake(reply)
    b = built(client, teacher_auth, doc)["build"]
    assert b["status"] == "failed" and message in b["error"] and b["outline"] is None
    with SessionLocal() as db:
        assert db.query(Job).filter_by(kind=cb.OUTLINE_JOB).one().attempts == 1


def test_superseded_or_deleted_builds_ignore_the_old_job(client, teacher_auth, fake):
    doc = ready_doc(client, teacher_auth)
    f = fake(outline_reply())
    bid = start(client, teacher_auth, [doc]).json()["build"]["id"]
    with SessionLocal() as db:
        db.get(CourseBuild, uuid.UUID(bid)).job_id = None    # as if a newer job had taken over
        db.commit()
    jobs.run_pending()
    assert f.calls == [] and client.get(f"{URL}/{bid}", headers=teacher_auth).json()["build"]["status"] == "outlining"
    bid2 = start(client, teacher_auth, [doc]).json()["build"]["id"]
    assert client.delete(f"{URL}/{bid2}", headers=teacher_auth).status_code == 204
    jobs.run_pending()
    assert f.calls == []


# ---------------- review and edits ----------------
def test_creator_edits_keep_keys_and_are_cleaned(client, teacher_auth, teacher2_auth, fake):
    doc = ready_doc(client, teacher_auth)
    other = ready_doc(client, teacher2_auth)
    fake(outline_reply())
    res = built(client, teacher_auth, doc)
    bid, o = res["build"]["id"], res["build"]["outline"]
    c1 = chunk_ids(doc)[0]
    m1 = o["modules"][0]
    m1["lessons"].reverse()                                   # m1-l2 now comes first
    m1["lessons"].append({"title": "Practice", "estimated_minutes": 20, "prerequisites": ["m1-l1"],
                          "source_refs": [c1, chunk_ids(other)[0], "not-a-chunk"]})
    m1["lessons"].append({"key": "m1-l1", "title": "Duplicate key"})
    o["title"] = "Renamed course"
    r = client.put(f"{URL}/{bid}/outline", json=o, headers=teacher_auth)
    assert r.status_code == 200, r.text
    les = r.json()["build"]["outline"]["modules"][0]["lessons"]
    assert [x["key"] for x in les[:2]] == ["m1-l2", "m1-l1"]                  # existing keys survive reordering
    assert les[2]["key"] not in {"m1-l1", "m1-l2"} and les[3]["key"] not in {x["key"] for x in les[:3]}
    assert les[0]["prerequisites"] == [] and les[1]["prerequisites"] == []   # m1-l2 -> m1-l1 is no longer "earlier"
    assert les[2]["prerequisites"] == ["m1-l1"] and les[2]["source_refs"] == [c1]  # foreign and unknown refs dropped
    assert r.json()["build"]["title"] == "Renamed course"


@pytest.mark.parametrize("change", [
    lambda o: o.update(modules=[]),
    lambda o: o["modules"][0]["lessons"][0].update(estimated_minutes=100),
    lambda o: o["modules"][0].update(lessons=[]),
    lambda o: o["modules"][0]["lessons"][0].update(key="Bad Key!"),
    lambda o: o.update(title=" "),
    lambda o: o.update(language="not a language"),
])
def test_invalid_edits_are_rejected(client, teacher_auth, fake, change):
    doc = ready_doc(client, teacher_auth)
    fake(outline_reply())
    res = built(client, teacher_auth, doc)
    o = res["build"]["outline"]
    change(o)
    assert client.put(f"{URL}/{res['build']['id']}/outline", json=o, headers=teacher_auth).status_code == 422


def test_review_warnings(client, teacher_auth, fake):
    doc = ready_doc(client, teacher_auth)
    reply = json.loads(outline_reply())
    reply["modules"][0]["objectives"] = ["Only one"]
    reply["modules"][1]["lessons"][0]["source_refs"] = []
    fake(json.dumps(reply))
    res = built(client, teacher_auth, doc, time_budget_minutes=300)
    assert {(i["code"], i["item"]) for i in res["issues"]} == {
        ("module_objectives", "m1"), ("lesson_without_sources", "m2-l1"), ("time_budget", "course")}
    with SessionLocal() as db:                                 # the source is re-processed: its chunk ids change
        db.query(SourceChunk).filter_by(document_id=uuid.UUID(doc)).delete()
        db.commit()
    res = client.get(f"{URL}/{res['build']['id']}", headers=teacher_auth).json()
    assert ("missing_sources", "m1-l1") in {(i["code"], i["item"]) for i in res["issues"]} and res["sources"] == {}


def test_regenerate_replaces_the_outline(client, teacher_auth, fake):
    doc = ready_doc(client, teacher_auth)
    fake(outline_reply())
    bid = start(client, teacher_auth, [doc]).json()["build"]["id"]
    assert client.post(f"{URL}/{bid}/regenerate", headers=teacher_auth).status_code == 409     # still running
    valid = {"title": "T", "modules": [{"title": "M", "lessons": [{"title": "L"}]}]}
    assert client.put(f"{URL}/{bid}/outline", json=valid, headers=teacher_auth).status_code == 409
    jobs.run_pending()
    fake(outline_reply(title="Second take"))
    r = client.post(f"{URL}/{bid}/regenerate", headers=teacher_auth)
    assert r.status_code == 202 and r.json()["build"]["status"] == "outlining"
    jobs.run_pending()
    assert client.get(f"{URL}/{bid}", headers=teacher_auth).json()["build"]["outline"]["title"] == "Second take"
    client.delete(f"/api/teach/sources/{doc}", headers=teacher_auth)
    assert client.post(f"{URL}/{bid}/regenerate", headers=teacher_auth).status_code == 409    # its sources are gone


# ---------------- request validation, limits, access ----------------
def test_request_validation(client, teacher_auth, teacher2_auth, fake):
    fake(outline_reply())
    mine, theirs = ready_doc(client, teacher_auth), ready_doc(client, teacher2_auth)
    assert start(client, teacher_auth, []).status_code == 422
    assert start(client, teacher_auth, [mine], language="xx_not").status_code == 422
    assert start(client, teacher_auth, [mine], time_budget_minutes=5).status_code == 422
    assert start(client, teacher_auth, [mine, theirs]).status_code == 404
    pending = upload(client, teacher_auth, "b.md", b"# B\nNot processed yet.").json()["document"]["id"]
    assert start(client, teacher_auth, [mine, pending]).status_code == 409
    with SessionLocal() as db:
        assert db.query(CourseBuild).count() == 0


def test_ai_must_be_configured(client, teacher_auth):
    doc = ready_doc(client, teacher_auth)
    assert start(client, teacher_auth, [doc]).status_code == 503


def test_active_builds_are_limited(client, teacher_auth, fake):
    fake(outline_reply())
    doc = ready_doc(client, teacher_auth)
    for _ in range(cb.MAX_ACTIVE_BUILDS):
        assert start(client, teacher_auth, [doc]).status_code == 202
    assert start(client, teacher_auth, [doc]).status_code == 429


def test_access_rules(client, teacher_auth, teacher2_auth, student_auth, fake):
    fake(outline_reply())
    doc = ready_doc(client, teacher_auth)
    bid = start(client, teacher_auth, [doc]).json()["build"]["id"]
    jobs.run_pending()
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers=student_auth).status_code == 403
    assert client.get(URL, headers=teacher2_auth).json()["builds"] == []
    o = client.get(f"{URL}/{bid}", headers=teacher_auth).json()["build"]["outline"]
    for method, path, body in (("get", "", None), ("put", "/outline", o), ("post", "/regenerate", None), ("delete", "", None)):
        kw = {"json": body} if body is not None else {}
        assert client.request(method.upper(), f"{URL}/{bid}{path}", headers=teacher2_auth, **kw).status_code == 404
    assert client.get(URL, headers=teacher_auth).json()["builds"][0]["lessons"] == 3


# ---------------- the section map ----------------
def _chunks(n: int, heading: list[str], text: str = "word " * 200):
    d = SourceDocument(id=uuid.uuid4(), owner_id=uuid.uuid4(), filename="f.md", media_type="text/markdown", size_bytes=1,
                       sha256="x", storage_key="k", title="Doc")
    return d, [SourceChunk(id=uuid.uuid4(), document_id=d.id, ordinal=i, heading_path=heading, page_start=i + 1,
                           page_end=i + 1, text=text, tokens=10) for i in range(n)]


def test_source_map_groups_shrinks_and_gives_up():
    d, chunks = _chunks(7, ["A"])
    text, labels = cb.source_map([d], chunks)
    assert list(labels) == ["s1", "s2", "s3"] and [len(v) for v in labels.values()] == [3, 3, 1]
    assert "[s1] D1: A (pp. 1-3)" in text and "D1 = Doc" in text
    d, chunks = _chunks(300, ["A long heading for this section"])
    text, labels = cb.source_map([d], chunks, budget=12000)
    assert len(text) <= 12000 and len(labels) == 100 and "word" not in text   # headings only
    with pytest.raises(jobs.JobError):
        cb.source_map([d], chunks, budget=2000)


def test_outline_schema_is_the_shared_contract():
    o = Outline.model_validate(json.loads(outline_reply(modules=[{"title": "M", "lessons": [{"title": "L"}]}], gaps=[])))
    assert o.modules[0].lessons[0].estimated_minutes == 15 and o.schema_version == 1

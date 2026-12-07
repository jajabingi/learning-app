"""AI reliability: JSON parsing and retry, truncation and refusals, languages, DB release, per-user rate limits."""
import httpx
import pytest
from starlette.requests import Request

from app.core import security
from app.core.db import engine
from app.services.ai import service as ai
from app.services.ai.language import language_name, language_rule
from app.services.ai.provider import AIError, AITruncated, AnthropicProvider, OpenAIProvider, set_provider_override
from tests.test_ai_lesson import draft
from tests.test_phase3 import two_lessons

MODULE = ('{"title":"Compound interest","summary":"s","lessons":[{"title":"L1","summary":"s","estimated_minutes":10,'
          '"blocks":[{"type":"text","data":{"title":"Intro","markdown":"Hello"}}]}]}')


class Scripted:
    """Fake provider that plays a list of replies; an Exception in the list is raised instead."""
    name, model = "fake", "fake-1"

    def __init__(self, *replies, probe=None):
        self.replies, self.calls, self.probe = list(replies), [], probe

    def complete(self, system, user, *, max_tokens=None):
        self.calls.append((system, user))
        if self.probe:
            self.probe()
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def fake():
    holder = {}

    def use(*replies, probe=None):
        holder["f"] = Scripted(*replies, probe=probe)
        set_provider_override(holder["f"])
        return holder["f"]

    yield use
    set_provider_override(None)


def module_draft(client, h, **kw):
    return client.post("/api/teach/ai/module-draft", json={"prompt": "Compound interest for beginners", "lessons": 1, **kw}, headers=h)


# ---------------- JSON extraction ----------------
@pytest.mark.parametrize("reply,expected", [
    ('{"a": 1}', {"a": 1}),
    ('```json\n{"a": 1}\n```', {"a": 1}),
    ('Here you go:\n{"a": {"b": [1, 2]}}\nHope this helps! {not json}', {"a": {"b": [1, 2]}}),
    ('[{"a": "}"}] trailing', [{"a": "}"}]),
])
def test_extract_json_tolerates_fences_and_prose(reply, expected):
    assert ai._extract_json(reply) == expected


def test_extract_json_rejects_non_json():
    with pytest.raises(ai.BadReply):
        ai._extract_json("I cannot do that.")
    with pytest.raises(ai.BadReply):
        ai._extract_json('{"title": "cut off mid-')


# ---------------- retry with the validation error ----------------
def test_bad_reply_is_retried_once_with_the_error(client, teacher_auth, fake):
    f = fake('{"title": "No lessons"}', MODULE)
    r = module_draft(client, teacher_auth)
    assert r.status_code == 200, r.text
    assert r.json()["draft"]["title"] == "Compound interest"
    assert len(f.calls) == 2
    retry_prompt = f.calls[1][1]
    assert "could not be used" in retry_prompt and "lessons" in retry_prompt   # the model is told what was wrong
    assert retry_prompt.startswith(f.calls[0][1])                             # same task, error appended


def test_two_bad_replies_fail_cleanly(client, teacher_auth, fake):
    f = fake("not json at all")
    r = module_draft(client, teacher_auth)
    assert r.status_code == 502 and "incomplete module" in r.json()["detail"]
    assert len(f.calls) == 2


def test_questions_keep_valid_items_and_retry_when_none_are_usable(client, teacher_auth, fake):
    good = '[{"content": "What is NPV?", "question_type": "open_ended", "answer": "Net present value"}]'
    f = fake('[{"content": ""}, 42]', good)
    r = client.post("/api/teach/ai/question-drafts", json={"prompt": "Questions about NPV", "count": 2}, headers=teacher_auth)
    assert r.status_code == 200, r.text
    assert [q["content"] for q in r.json()["questions"]] == ["What is NPV?"]
    assert len(f.calls) == 2


# ---------------- truncation and refusals ----------------
def test_truncated_json_is_not_retried_and_says_ask_for_less(client, teacher_auth, fake):
    f = fake(AITruncated('{"title": "Comp'))
    r = module_draft(client, teacher_auth)
    assert r.status_code == 502 and "fewer lessons" in r.json()["detail"]
    assert len(f.calls) == 1


def test_truncated_prose_returns_the_partial_text(fake):
    fake(AITruncated("Step 1: discount each cash flow"))
    assert ai.tutor(action="explain", context="NPV").endswith("cash flow\n\n…")


def _response(status, body):
    return httpx.Response(status, json=body, request=httpx.Request("POST", "https://example.test"))


@pytest.mark.parametrize("body,error", [
    ({"content": [{"type": "text", "text": '{"a":'}], "stop_reason": "max_tokens"}, AITruncated),
    ({"content": [], "stop_reason": "refusal"}, AIError),
])
def test_anthropic_stop_reasons(monkeypatch, body, error):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: _response(200, body))
    with pytest.raises(error) as e:
        AnthropicProvider("k", "m", 100).complete("s", "u")
    if error is AITruncated:
        assert e.value.partial == '{"a":'
    else:
        assert e.value.status_code == 422


def test_anthropic_normal_reply(monkeypatch):
    body = {"content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "ok"}], "stop_reason": "end_turn"}
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: _response(200, body))
    assert AnthropicProvider("k", "m", 100).complete("s", "u") == "ok"


@pytest.mark.parametrize("choice,error", [
    ({"message": {"content": "{"}, "finish_reason": "length"}, AITruncated),
    ({"message": {"content": None, "refusal": "no"}, "finish_reason": "stop"}, AIError),
    ({"message": {"content": ""}, "finish_reason": "content_filter"}, AIError),
])
def test_openai_stop_reasons(monkeypatch, choice, error):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: _response(200, {"choices": [choice]}))
    with pytest.raises(error):
        OpenAIProvider("k", "m", "https://example.test/v1", 100).complete("s", "u")


# ---------------- languages ----------------
def test_language_names():
    assert language_name("es") == "Spanish"
    assert language_name("pt-BR") == "Brazilian Portuguese"
    assert language_name("es-MX") == "Spanish"                           # falls back to the primary language
    assert "BCP-47 code tlh" in language_name("tlh")                     # unknown but valid: the model gets the code
    assert "same language as the material" in language_rule(None)
    with pytest.raises(ValueError):
        language_name("Spanish please")


def test_any_language_reaches_the_prompt_and_none_follows_the_material(client, teacher_auth, fake):
    f = fake(MODULE)
    assert module_draft(client, teacher_auth, language="es").status_code == 200
    assert "Write ALL learner-facing text in Spanish" in f.calls[-1][0]
    assert module_draft(client, teacher_auth).status_code == 200
    assert "same language as the material" in f.calls[-1][0]
    assert "Hebrew" not in f.calls[-1][0]                                # no language is hard-coded
    assert module_draft(client, teacher_auth, language="Spanish!").status_code == 422


def test_translate_rewrite_accepts_any_language(client, teacher_auth, fake):
    _c, (l1, _l2) = two_lessons(client, teacher_auth)
    f = fake('{"title": "T", "markdown": "Bonjour"}')
    r = draft(client, teacher_auth, l1, rewrite="translate_fr", current={"title": "T", "markdown": "Hello"})
    assert r.status_code == 200, r.text
    assert "Translate it to French" in f.calls[-1][1]
    assert draft(client, teacher_auth, l1, rewrite="translate_he").status_code == 200      # the old values still work
    assert "Translate it to Hebrew" in f.calls[-1][1]
    assert draft(client, teacher_auth, l1, rewrite="delete_everything").status_code == 422


# ---------------- no DB connection held during the model call ----------------
def test_db_connection_is_released_before_the_ai_call(client, teacher_auth, fake):
    _c, (l1, _l2) = two_lessons(client, teacher_auth)
    seen = []
    fake('{"title": "T", "markdown": "x"}', probe=lambda: seen.append(engine.pool.checkedout()))
    assert draft(client, teacher_auth, l1).status_code == 200                       # reads the lesson, then calls AI
    assert module_draft(client, teacher_auth).status_code in (200, 502)            # auth-only DB use before the call
    assert seen and all(n == 0 for n in seen), seen


# ---------------- rate limits ----------------
@pytest.fixture
def ai_limit(monkeypatch):
    monkeypatch.setattr(security.settings, "rate_limit_ai_per_min", 2)
    security.set_counter(security.MemoryCounter())
    yield
    security.set_counter(None)


def test_ai_limit_is_per_user_not_per_ip(client, teacher_auth, teacher2_auth, fake, ai_limit):
    fake(MODULE)
    assert [module_draft(client, teacher_auth).status_code for _ in range(3)] == [200, 200, 429]
    assert module_draft(client, teacher2_auth).status_code == 200      # same IP (test client), different user


def _request(peer, xff=None, auth=None):
    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    if auth:
        headers.append((b"authorization", auth.encode()))
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers, "client": (peer, 1234)})


def test_client_ip_trusts_only_the_configured_proxies(monkeypatch):
    forged = _request("10.0.0.5", xff="6.6.6.6, 203.0.113.7")    # client sent 6.6.6.6; our proxy appended the real IP
    monkeypatch.setattr(security.settings, "trusted_proxy_hops", 0)
    assert security.client_ip(forged) == "10.0.0.5"               # header ignored without trusted proxies
    monkeypatch.setattr(security.settings, "trusted_proxy_hops", 1)
    assert security.client_ip(forged) == "203.0.113.7"
    monkeypatch.setattr(security.settings, "trusted_proxy_hops", 2)
    assert security.client_ip(_request("10.0.0.5", xff="198.51.100.2, 10.0.0.9")) == "198.51.100.2"


def test_forged_or_expired_tokens_are_counted_by_ip(monkeypatch):
    monkeypatch.setattr(security.settings, "trusted_proxy_hops", 0)
    good = security.create_access_token(__import__("uuid").uuid4())
    assert security._caller_key(_request("1.1.1.1", auth=f"Bearer {good}")).startswith("u:")
    assert security._caller_key(_request("1.1.1.1", auth="Bearer forged.token.value")) == "ip:1.1.1.1"
    refresh = security.create_refresh_token(__import__("uuid").uuid4())
    assert security._caller_key(_request("1.1.1.1", auth=f"Bearer {refresh}")) == "ip:1.1.1.1"


class FakeRedis:
    def __init__(self, fail=False):
        self.store, self.ttl, self.fail = {}, {}, fail

    def incr(self, k):
        if self.fail:
            raise ConnectionError("down")
        self.store[k] = self.store.get(k, 0) + 1
        return self.store[k]

    def expire(self, k, s):
        self.ttl[k] = s


def test_redis_counter_shares_counts_and_fails_open():
    r = FakeRedis()
    a, b = security.RedisCounter(r), security.RedisCounter(r)   # two workers, one store
    assert [a.hit("ai:u:1", 2), b.hit("ai:u:1", 2), a.hit("ai:u:1", 2)] == [True, True, False]
    assert all(v == 120 for v in r.ttl.values())
    assert security.RedisCounter(FakeRedis(fail=True)).hit("ai:u:1", 1) is True

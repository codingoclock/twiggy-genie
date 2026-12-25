"""The LLM layer with FAKE provider clients (no network): chain parsing, fallback rules,
streaming assembly, usage, audit records."""

import json
import time
from types import SimpleNamespace as NS
from typing import Any

import httpx2
import openai
import pytest

from app.agent.llm import (
    AllModelsFailed,
    AttemptStart,
    LLMChain,
    LLMRequestError,
    LLMResult,
    Retract,
    TextDelta,
    estimate_tokens,
    parse_chain,
    provider_messages,
)

REQ = httpx2.Request("POST", "http://provider.test/chat/completions")


def status_error(cls: type, code: int) -> Exception:
    return cls("boom", response=httpx2.Response(code, request=REQ), body=None)


# ------------------------------------------------------------- fake provider client
def reply(
    text: str = "", calls: list[tuple[str, str, str]] | None = None, usage: bool = True
) -> Any:
    tool_calls = [
        NS(id=i, function=NS(name=n, arguments=a), extra_content=None) for i, n, a in calls or []
    ]
    message = NS(content=text, tool_calls=tool_calls or None)
    return NS(
        choices=[NS(message=message)],
        usage=NS(prompt_tokens=120, completion_tokens=15) if usage else None,
    )


def chunk(content: str | None = None, calls: list[Any] | None = None, usage: Any = None) -> Any:
    return NS(
        choices=[NS(delta=NS(content=content, tool_calls=calls))] if (content or calls) else [],
        usage=usage,
    )


def delta(index: int, id: str | None = None, name: str | None = None, args: str | None = None,
          extra: dict | None = None) -> Any:  # fmt: skip
    return NS(index=index, id=id, function=NS(name=name, arguments=args), extra_content=extra)


def as_stream(plain: Any) -> Any:
    """Re-express a plain reply as the chunks a streaming provider would send."""
    if not plain.choices:
        return
    message = plain.choices[0].message
    if message.content:
        yield chunk(message.content)
    for i, tc in enumerate(message.tool_calls or []):
        yield chunk(calls=[delta(i, tc.id, tc.function.name, tc.function.arguments)])
    yield chunk(usage=plain.usage)


class FakeClient:
    """chat.completions.create(**kw) returns/raises the next scripted item."""

    def __init__(self, *items: Any):
        self.items = list(items)
        self.requests: list[dict[str, Any]] = []
        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **kw: Any) -> Any:
        self.requests.append(kw)
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item()
        if kw.get("stream") and hasattr(item, "choices"):
            return as_stream(item)
        return item


def chain(clients: dict[str, FakeClient], entries: str, **kw: Any) -> LLMChain:
    return LLMChain(parse_chain(entries), clients, **kw)


def run(c: LLMChain, recorder: Any = None) -> tuple[list[Any], LLMResult]:
    events = list(c.complete([{"role": "user", "content": "hi"}], [], recorder))
    final = events[-1]
    assert isinstance(final, LLMResult)
    return events, final


# ------------------------------------------------------------------------- parsing
def test_chain_parses_in_order_and_keeps_colons_in_model_ids() -> None:
    raw = (
        "gemini:gemini-3.5-flash-lite,groq:openai/gpt-oss-120b,"
        "openrouter:nvidia/nemotron-3.5-super-vl:free"
    )
    assert parse_chain(raw) == [
        ("gemini", "gemini-3.5-flash-lite"),
        ("groq", "openai/gpt-oss-120b"),
        ("openrouter", "nvidia/nemotron-3.5-super-vl:free"),
    ]


def test_bad_chain_entries_are_skipped() -> None:
    assert parse_chain("nope:model, ,groq:,justtext,groq:ok") == [("groq", "ok")]


def test_entries_without_a_client_are_skipped() -> None:
    c = chain({"groq": FakeClient(reply("hi"))}, "gemini:a,groq:b")
    assert c.usable_entries() == [("groq", "b")]
    _, final = run(c)
    assert (final.provider, final.model) == ("groq", "b")


# ------------------------------------------------------------------------- fallback
@pytest.mark.parametrize(
    ("error", "klass"),
    [
        (openai.APITimeoutError(request=REQ), "timeout"),
        (openai.APIConnectionError(request=REQ), "connection"),
        (status_error(openai.RateLimitError, 429), "rate_limit"),
        (status_error(openai.InternalServerError, 503), "http_503"),
        (status_error(openai.InternalServerError, 500), "http_500"),
        (status_error(openai.AuthenticationError, 401), "http_401"),
        (status_error(openai.NotFoundError, 404), "http_404"),
    ],
)
def test_falls_back_on_provider_failures(error: Exception, klass: str) -> None:
    first, second = FakeClient(error), FakeClient(reply("from the second"))
    events, final = run(chain({"gemini": first, "groq": second}, "gemini:a,groq:b"))
    assert final.text == "from the second" and final.provider == "groq"
    assert [(a.provider, a.ok, a.error_class) for a in final.attempts] == [
        ("gemini", False, klass),
        ("groq", True, None),
    ]
    assert [e.attempt for e in events if isinstance(e, AttemptStart)] == [1, 2]


@pytest.mark.parametrize(
    "bad",
    [
        NS(choices=[], usage=None),
        reply(""),  # nothing to say and no tool calls
        reply("", [("c1", "view_cart", "{not json")]),  # malformed tool-call JSON
        reply("", [("c1", "view_cart", "[1,2]")]),  # arguments not an object
    ],
)
def test_falls_back_on_an_invalid_response(bad: Any) -> None:
    c = chain({"gemini": FakeClient(bad), "groq": FakeClient(reply("ok"))}, "gemini:a,groq:b")
    _, final = run(c)
    assert final.provider == "groq"
    assert final.attempts[0].error_class == "invalid_response"


@pytest.mark.parametrize("code", [400, 422])
def test_no_fallback_on_our_own_bad_request(code: int) -> None:
    second = FakeClient(reply("never used"))
    first = FakeClient(status_error(openai.BadRequestError, code))
    c = chain({"gemini": first, "groq": second}, "gemini:a,groq:b")
    with pytest.raises(LLMRequestError):
        list(c.complete([{"role": "user", "content": "hi"}], []))
    assert second.requests == []  # the next model was never tried


def test_all_models_failing_raises_with_every_attempt() -> None:
    clients = {
        "gemini": FakeClient(openai.APITimeoutError(request=REQ)),
        "groq": FakeClient(status_error(openai.RateLimitError, 429)),
    }
    with pytest.raises(AllModelsFailed) as info:
        list(chain(clients, "gemini:a,groq:b").complete([], []))
    assert [a.error_class for a in info.value.attempts] == ["timeout", "rate_limit"]


# ---------------------------------------------------------------------- streaming
def test_streaming_yields_text_as_it_arrives_not_at_the_end() -> None:
    log: list[str] = []

    def stream() -> Any:
        for piece in ["Hel", "lo ", "there"]:
            log.append(f"provider sent {piece}")
            yield chunk(piece)
        log.append("provider finished")
        yield chunk(usage=NS(prompt_tokens=50, completion_tokens=3))

    c = chain({"groq": FakeClient(stream)}, "groq:m")
    gen = c.complete([{"role": "user", "content": "hi"}], [])
    seen = []
    for ev in gen:
        if isinstance(ev, TextDelta):
            seen.append(ev.text)
            if len(seen) == 1:
                # The first delta reached us while the provider had only sent ONE chunk.
                assert log == ["provider sent Hel"]
        if isinstance(ev, LLMResult):
            final = ev
    assert seen == ["Hel", "lo ", "there"]
    assert final.text == "Hello there" and final.streamed
    assert (final.prompt_tokens, final.completion_tokens) == (50, 3)


def test_streamed_tool_call_fragments_are_assembled() -> None:
    sig = {"google": {"thought_signature": "abc"}}
    items = [
        chunk(calls=[delta(0, "c1", "search_restaurants", "")]),
        chunk(calls=[delta(0, None, None, '{"spice_')]),
        chunk(calls=[delta(0, None, None, 'min": 3}', extra=sig)]),
        chunk(calls=[delta(1, "c2", "view_cart", "{}")]),
    ]
    _, final = run(chain({"groq": FakeClient(lambda: iter(items))}, "groq:m"))
    assert [(t.id, t.name, json.loads(t.arguments)) for t in final.tool_calls] == [
        ("c1", "search_restaurants", {"spice_min": 3}),
        ("c2", "view_cart", {}),
    ]
    assert final.tool_calls[0].extra_content == sig


def test_calls_at_the_same_index_with_new_ids_are_separate_calls() -> None:
    items = [
        chunk(calls=[delta(0, "c1", "view_cart", "{}")]),
        chunk(calls=[delta(0, "c2", "get_profile", "{}")]),
    ]
    _, final = run(chain({"groq": FakeClient(lambda: iter(items))}, "groq:m"))
    assert [t.name for t in final.tool_calls] == ["view_cart", "get_profile"]


def test_a_call_without_an_id_gets_one() -> None:
    items = [chunk(calls=[delta(0, None, "view_cart", "{}")])]
    _, final = run(chain({"groq": FakeClient(lambda: iter(items))}, "groq:m"))
    assert final.tool_calls[0].id == "call_0"


def test_failure_after_text_was_shown_retracts_it() -> None:
    def broken() -> Any:
        yield chunk("partial ")
        raise openai.APIConnectionError(request=REQ)

    c = chain(
        {"gemini": FakeClient(broken), "groq": FakeClient(reply("clean answer"))}, "gemini:a,groq:b"
    )
    events, final = run(c)
    kinds = [type(e).__name__ for e in events]
    assert kinds.index("Retract") > kinds.index("TextDelta")
    assert final.text == "clean answer"


def test_a_stream_that_trickles_past_its_deadline_is_a_timeout() -> None:
    def slow() -> Any:
        for _ in range(50):
            time.sleep(0.02)
            yield chunk("x")

    c = chain({"gemini": FakeClient(slow), "groq": FakeClient(reply("ok"))}, "gemini:a,groq:b",
              timeout_s=0.1)  # fmt: skip
    _, final = run(c)  # deadline is 3x the timeout = 0.3 s, far less than the 1 s stream
    assert final.provider == "groq" and final.attempts[0].error_class == "timeout"


def test_known_bad_streamers_use_a_plain_call_and_say_so() -> None:
    client = FakeClient(reply("whole answer"))
    c = chain({"groq": client}, "groq:m", non_streaming={"groq:m"})
    events, final = run(c)
    assert "stream" not in client.requests[0]
    assert final.streamed is False
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["whole answer"]


# ------------------------------------------------------------------ usage + audit
def test_usage_and_recorder_payloads() -> None:
    rows: list[dict[str, Any]] = []
    c = chain(
        {
            "gemini": FakeClient(openai.APITimeoutError(request=REQ)),
            "groq": FakeClient(reply("ok")),
        },
        "gemini:a,groq:b",
    )
    _, final = run(c, rows.append)
    assert final.prompt_tokens == 120 and final.completion_tokens == 15
    assert [(r["provider"], r["ok"], r["error_class"]) for r in rows] == [
        ("gemini", False, "timeout"),
        ("groq", True, None),
    ]
    assert set(rows[1]) == {
        "provider", "model", "ok", "error_class", "latency_ms", "prompt_tokens",
        "completion_tokens", "step",
    }  # fmt: skip
    assert "content" not in json.dumps(rows)  # never message content


def test_missing_usage_is_estimated_not_blank() -> None:
    _, final = run(chain({"groq": FakeClient(reply("ok", usage=False))}, "groq:m"))
    assert final.prompt_tokens and final.prompt_tokens > 0


def test_request_carries_temperature_tools_and_no_hidden_retries() -> None:
    client = FakeClient(reply("ok"))
    tools = [{"type": "function", "function": {"name": "t", "description": "", "parameters": {}}}]
    c = chain({"groq": client}, "groq:m", non_streaming={"groq:m"}, temperature=0)
    list(c.complete([{"role": "user", "content": "hi"}], tools))
    req = client.requests[0]
    assert req["temperature"] == 0 and req["tools"] == tools and req["tool_choice"] == "auto"


# ----------------------------------------------------------------- message adapting
def test_extra_content_is_only_sent_to_gemini() -> None:
    msgs = [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c", "type": "function", "function": {"name": "n", "arguments": "{}"},
             "extra_content": {"google": {"thought_signature": "s"}}}]},
    ]  # fmt: skip
    assert "extra_content" in provider_messages(msgs, "gemini")[0]["tool_calls"][0]
    assert "extra_content" not in provider_messages(msgs, "groq")[0]["tool_calls"][0]
    assert "extra_content" in msgs[0]["tool_calls"][0]  # the stored history is untouched


def test_estimate_tokens_scales_with_size() -> None:
    small = estimate_tokens([{"role": "user", "content": "hi"}], [])
    big = estimate_tokens([{"role": "user", "content": "hi" * 1000}], [])
    assert big > small * 10


def test_retract_exists_for_the_ui() -> None:
    assert Retract() is not None


def test_gemini_gets_a_dummy_signature_for_tool_calls_another_model_made() -> None:
    """L5 eval X09: Groq made a tool call after a Gemini 503, then Gemini got it back unsigned
    and answered 400. Unsigned calls get Google's documented dummy signature; signed ones stay."""
    signed = {"id": "a", "type": "function", "function": {"name": "t", "arguments": "{}"},
              "extra_content": {"google": {"thought_signature": "real"}}}  # fmt: skip
    unsigned = {"id": "b", "type": "function", "function": {"name": "t", "arguments": "{}"}}
    msgs = [{"role": "assistant", "content": "", "tool_calls": [signed, unsigned]}]
    calls = provider_messages(msgs, "gemini")[0]["tool_calls"]
    assert calls[0]["extra_content"]["google"]["thought_signature"] == "real"
    assert (
        calls[1]["extra_content"]["google"]["thought_signature"]
        == "skip_thought_signature_validator"
    )
    assert "extra_content" not in msgs[0]["tool_calls"][1]  # the stored history is untouched
    assert "extra_content" not in provider_messages(msgs, "groq")[0]["tool_calls"][1]

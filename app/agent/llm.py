"""The LLM layer: one call interface over a CHAIN of providers/models with fallback.

All three providers (Groq, Gemini, OpenRouter) speak OpenAI's chat-completions protocol,
so one `openai` SDK client per provider is enough. WE control retries (max_retries=0):
the SDK's hidden retries would multiply our latency and burn the tiny free quotas.

THE CHAIN (LLM_CHAIN env: "provider:model,provider:model,..."): tried left to right. The
order is about QUOTA, not raw speed: Gemini Flash-Lite first (15 requests/min, 250K tokens/
min), the three Groq models next (about 1 s each but only 8K tokens/min), and the slow
OpenRouter free model last. Each entry is only a fallback for the one before it.

WHEN WE FALL BACK: timeout, HTTP 429, 5xx, 401/403/404 (this provider is misconfigured,
another one may work), connection errors, or an invalid reply (no choices, nothing to say,
malformed tool-call JSON). WHEN WE DO NOT: HTTP 400/422. That means OUR request is wrong
(bad message order, bad schema); trying the next model would hide a bug and fail the same
way. We log it and raise LLMRequestError.

STREAMING IS REAL: with stream=True we read the provider's chunks as they arrive and yield
each text delta immediately. Tool-call deltas are assembled by index (OpenAI format). We
never cut a finished string into pieces to fake it. If a model's streaming is known to be
broken (NON_STREAMING below) we make an ordinary call and the UI gets the text as one event.
"""

import json
import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx2
import openai
from openai import OpenAI

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

# provider -> (Settings field for the base URL, Settings field for the API key)
PROVIDERS: dict[str, tuple[str, str]] = {
    "groq": ("groq_base_url", "groq_api_key"),
    "gemini": ("gemini_base_url", "gemini_api_key"),
    "openrouter": ("openrouter_base_url", "openrouter_api_key"),
}

# "provider:model" entries whose streaming tool calls misbehave (filled in from live tests).
NON_STREAMING: set[str] = set()

# Gemini 3 attaches a "thought signature" to each tool call and wants it echoed back.
GEMINI = "gemini"
# For a tool call another model made: tells Gemini to skip its signature check.
UNSIGNED = {"google": {"thought_signature": "skip_thought_signature_validator"}}


class LLMRequestError(Exception):
    """The provider rejected OUR request (400/422). A bug on our side: never fall back."""


class AllModelsFailed(Exception):
    """Every entry in the chain failed. `attempts` explains each failure."""

    def __init__(self, attempts: list["Attempt"]):
        super().__init__("all models failed")
        self.attempts = attempts


class StreamTooSlow(Exception):
    """A stream kept trickling past its deadline (the SDK timeout only fires on silence)."""


class InvalidResponse(Exception):
    """The provider answered 200 but the answer is unusable (counts as a failure)."""


@dataclass
class Attempt:
    provider: str
    model: str
    ok: bool
    error_class: str | None
    latency_ms: int


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON text, exactly as the model wrote it (validated to parse)
    extra_content: dict[str, Any] | None = None  # Gemini thought signature, echoed back


@dataclass
class LLMResult:
    text: str
    tool_calls: list[ToolCall]
    provider: str
    model: str
    latency_ms: int
    prompt_tokens: int | None
    completion_tokens: int | None
    attempts: list[Attempt]
    streamed: bool


@dataclass
class AttemptStart:
    provider: str
    model: str
    attempt: int  # 1-based position in this call's tries


@dataclass
class TextDelta:
    text: str


@dataclass
class Retract:
    """A model failed after we had already shown some of its text: the UI must discard it."""


LLMEvent = AttemptStart | TextDelta | Retract | LLMResult
Recorder = Callable[[dict[str, Any]], None]


def parse_chain(raw: str) -> list[tuple[str, str]]:
    """'groq:openai/gpt-oss-120b,gemini:x' -> [('groq','openai/gpt-oss-120b'),('gemini','x')].

    Split on the FIRST colon only: model ids can contain colons ('...:free').
    """
    entries: list[tuple[str, str]] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        provider, sep, model = part.partition(":")
        if not sep or not model or provider not in PROVIDERS:
            logger.warning("LLM_CHAIN entry ignored (unknown provider or no model): %r", part)
            continue
        entries.append((provider, model))
    return entries


def make_clients(settings: Settings, providers: set[str]) -> dict[str, Any]:
    """One OpenAI-SDK client per provider that has a key. Missing key = provider skipped."""
    clients: dict[str, Any] = {}
    for provider in providers:
        url_field, key_field = PROVIDERS[provider]
        key = getattr(settings, key_field)
        if not key:
            logger.warning(
                "%s has no API key (%s): its chain entries are skipped", provider, key_field.upper()
            )
            continue
        clients[provider] = OpenAI(
            base_url=getattr(settings, url_field),
            api_key=key,
            max_retries=0,
            # Total per-request timeout: also covers a server that connects and then hangs.
            timeout=httpx2.Timeout(settings.llm_timeout_s, connect=5.0),
            # Groq is behind Cloudflare, which answers a bare client UA with 403 (code 1010).
            default_headers={"User-Agent": settings.llm_user_agent},
        )
    return clients


def classify(exc: Exception) -> tuple[bool, str]:
    """(should we try the next model?, a short error class for logs and the trace)."""
    if isinstance(exc, openai.APITimeoutError | StreamTooSlow):
        return True, "timeout"
    if isinstance(exc, openai.APIConnectionError):
        return True, "connection"
    if isinstance(exc, openai.APIStatusError):
        code = exc.status_code
        if code in (400, 422):
            return False, f"http_{code}"
        return True, "rate_limit" if code == 429 else f"http_{code}"
    if isinstance(exc, InvalidResponse):
        return True, "invalid_response"
    return True, type(exc).__name__


def estimate_tokens(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> int:
    """Rough prompt size without a tokenizer (JSON is about 3.3 characters per token)."""
    chars = len(json.dumps(messages, ensure_ascii=False)) + len(json.dumps(tools))
    return round(chars / 3.3)


def provider_messages(messages: list[dict[str, Any]], provider: str) -> list[dict[str, Any]]:
    """Adapt the stored history to one provider.

    Only Gemini understands the `extra_content` (thought signature) on a tool call; the
    others may reject an unknown field, so it is stripped for them.

    The reverse also matters (found by the L5 evals, case X09): when Gemini failed with a 503
    and Groq made the tool call, the next Gemini request replayed a tool call WITHOUT a
    signature and Gemini answered 400 (and a 400 never falls back, by design). Google's
    documented way to hand over a history it did not produce is a dummy signature, so every
    unsigned tool call gets one for Gemini. Verified live: without it 400, with it 200.
    """
    if provider == GEMINI:
        out = []
        for m in messages:
            if m.get("tool_calls"):
                calls = [
                    c if c.get("extra_content") else {**c, "extra_content": UNSIGNED}
                    for c in m["tool_calls"]
                ]
                m = {**m, "tool_calls": calls}
            out.append(m)
        return out
    out = []
    for m in messages:
        if m.get("tool_calls"):
            calls = [{k: v for k, v in c.items() if k != "extra_content"} for c in m["tool_calls"]]
            m = {**m, "tool_calls": calls}
        out.append(m)
    return out


def _check_calls(calls: list[ToolCall]) -> None:
    for c in calls:
        try:
            args = json.loads(c.arguments or "{}")
        except json.JSONDecodeError as exc:
            raise InvalidResponse(f"malformed tool-call JSON for {c.name}") from exc
        if not isinstance(args, dict):
            raise InvalidResponse(f"tool-call arguments for {c.name} are not an object")


def _extra(obj: Any) -> dict[str, Any] | None:
    """The `extra_content` field the OpenAI SDK keeps as an unknown extra on its models."""
    extra = getattr(obj, "extra_content", None)
    if extra is None and getattr(obj, "model_extra", None):
        extra = obj.model_extra.get("extra_content")
    return extra if isinstance(extra, dict) else None


@dataclass
class _Partial:
    """A tool call being assembled from streaming deltas."""

    id: str = ""
    name: str = ""
    arguments: str = ""
    extra_content: dict[str, Any] | None = None


@dataclass
class LLMChain:
    entries: list[tuple[str, str]]
    clients: dict[str, Any]
    timeout_s: float = 20
    temperature: float = 0
    non_streaming: set[str] = field(default_factory=lambda: set(NON_STREAMING))

    def usable_entries(self) -> list[tuple[str, str]]:
        return [(p, m) for p, m in self.entries if p in self.clients]

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        recorder: Recorder | None = None,
        step: int = 0,
    ) -> Iterator[LLMEvent]:
        """Try each model in order. Yields AttemptStart, TextDelta (live), then LLMResult."""
        attempts: list[Attempt] = []
        for number, (provider, model) in enumerate(self.usable_entries(), start=1):
            yield AttemptStart(provider, model, number)
            started = time.monotonic()
            shown = False  # did the UI already receive text from this attempt?
            try:
                stream = f"{provider}:{model}" not in self.non_streaming
                text = ""
                calls: list[ToolCall] = []
                usage: tuple[int | None, int | None] = (None, None)
                for item in self._call(provider, model, messages, tools, stream, started):
                    if isinstance(item, str):
                        shown = True
                        yield TextDelta(item)
                    else:
                        text, calls, usage = item
                _check_calls(calls)
                if not text.strip() and not calls:
                    raise InvalidResponse("empty reply")
            except Exception as exc:
                fall_back, error_class = classify(exc)
                latency = round((time.monotonic() - started) * 1000)
                attempts.append(Attempt(provider, model, False, error_class, latency))
                self._record(
                    recorder, provider, model, False, error_class, latency, None, None, step
                )
                if shown:
                    yield Retract()
                if not fall_back:
                    logger.error("LLM rejected our request (%s %s): %s", provider, model, exc)
                    raise LLMRequestError(
                        f"{provider}:{model} rejected the request: {exc}"
                    ) from exc
                logger.warning(
                    "LLM %s %s failed (%s), trying the next", provider, model, error_class
                )
                continue
            latency = round((time.monotonic() - started) * 1000)
            attempts.append(Attempt(provider, model, True, None, latency))
            prompt_tokens, completion_tokens = usage
            if prompt_tokens is None:  # provider sent no usage: estimate, never report a blank
                prompt_tokens = estimate_tokens(messages, tools)
            self._record(
                recorder,
                provider,
                model,
                True,
                None,
                latency,
                prompt_tokens,
                completion_tokens,
                step,
            )
            yield LLMResult(
                text,
                calls,
                provider,
                model,
                latency,
                prompt_tokens,
                completion_tokens,
                attempts,
                stream,
            )
            return
        raise AllModelsFailed(attempts)

    # ------------------------------------------------------------------ one call
    def _call(
        self,
        provider: str,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        stream: bool,
        started: float,
    ) -> Iterator[str | tuple[str, list[ToolCall], tuple[int | None, int | None]]]:
        """Yields text deltas (str) as they arrive, then ONE final (text, calls, usage)."""
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": provider_messages(messages, provider),
            "temperature": self.temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        client = self.clients[provider]
        if not stream:
            reply = client.chat.completions.create(**kwargs)
            final = self._from_reply(reply)
            if final[0]:
                yield final[0]  # the whole text as ONE event (not chopped up to look streamed)
            yield final
            return

        text_parts: list[str] = []
        partials: dict[int, _Partial] = {}
        usage: tuple[int | None, int | None] = (None, None)
        deadline = started + self.timeout_s * 3  # a slow trickle must not run forever either
        chunks = client.chat.completions.create(
            stream=True, stream_options={"include_usage": True}, **kwargs
        )
        for chunk in chunks:
            if time.monotonic() > deadline:
                raise StreamTooSlow()
            if getattr(chunk, "usage", None):
                usage = (chunk.usage.prompt_tokens, chunk.usage.completion_tokens)
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                text_parts.append(delta.content)
                yield delta.content
            for tc in delta.tool_calls or []:
                self._merge_delta(partials, tc)
        calls = [
            ToolCall(p.id or f"call_{i}", p.name, p.arguments or "{}", p.extra_content)
            for i, p in enumerate(partials.values())
        ]
        yield "".join(text_parts), calls, usage

    @staticmethod
    def _merge_delta(partials: dict[int, "_Partial"], tc: Any) -> None:
        """Fold one streamed tool-call fragment into the call being built.

        OpenAI streams a call as many fragments sharing an `index`: the first carries id and
        name, the rest carry slices of the JSON arguments. Some providers send every call at
        index 0 but with a NEW id: a new id at a used index therefore starts a new call.
        """
        index = tc.index if tc.index is not None else 0
        current = partials.get(index)
        if current is not None and tc.id and current.id and tc.id != current.id:
            index = max(partials) + 1
            current = None
        if current is None:
            current = partials.setdefault(index, _Partial())
        if tc.id:
            current.id = tc.id
        if tc.function:
            if tc.function.name:
                current.name += tc.function.name
            if tc.function.arguments:
                current.arguments += tc.function.arguments
        extra = _extra(tc)
        if extra:
            current.extra_content = extra

    @staticmethod
    def _from_reply(reply: Any) -> tuple[str, list[ToolCall], tuple[int | None, int | None]]:
        if not getattr(reply, "choices", None):
            raise InvalidResponse("no choices in the reply")
        message = reply.choices[0].message
        calls = [
            ToolCall(
                tc.id or f"call_{i}", tc.function.name, tc.function.arguments or "{}", _extra(tc)
            )
            for i, tc in enumerate(message.tool_calls or [])
        ]
        usage = reply.usage
        counts = (usage.prompt_tokens, usage.completion_tokens) if usage else (None, None)
        return message.content or "", calls, counts

    @staticmethod
    def _record(
        recorder: Recorder | None,
        provider: str,
        model: str,
        ok: bool,
        error_class: str | None,
        latency_ms: int,
        prompt_tokens: int | None,
        completion_tokens: int | None,
        step: int,
    ) -> None:
        """One `llm_call` audit payload per attempt (no message content, ever)."""
        if recorder is None:
            return
        recorder(
            {
                "provider": provider,
                "model": model,
                "ok": ok,
                "error_class": error_class,
                "latency_ms": latency_ms,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "step": step,
            }
        )


def build_chain(settings: Settings | None = None) -> LLMChain:
    """The chain from LLM_CHAIN, keeping only entries whose provider has an API key."""
    settings = settings or get_settings()
    entries = parse_chain(settings.llm_chain)
    clients = make_clients(settings, {p for p, _ in entries})
    return LLMChain(
        entries=entries,
        clients=clients,
        timeout_s=settings.llm_timeout_s,
        temperature=settings.llm_temperature,
    )

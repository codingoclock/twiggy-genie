"""A scripted stand-in for the LLM chain, used by `--dry-run` and the harness tests.

It costs zero quota and is deterministic. It is NOT a model of a good agent: it is a tiny
rule list that drives the real harness, real MCP server, real services and real database
down the main paths (search, add, preview, yes -> order; a question for vague requests), so
the harness itself can be tested without spending a single free-tier request.
"""

import json
import re
from collections.abc import Iterator
from typing import Any

from app.agent.llm import AttemptStart, LLMEvent, LLMResult, TextDelta, ToolCall
from app.agent.policy import is_explicit_yes

CONFIRMATION = re.compile(r"cnf_[A-Za-z0-9_\-]+")
NUMBER = re.compile(r"(\d{2,5})")


def _last_user(messages: list[dict[str, Any]]) -> str:
    for m in reversed(messages):
        if m["role"] == "user":
            return str(m["content"])
    return ""


def _budget(messages: list[dict[str, Any]]) -> int | None:
    for m in reversed(messages):
        if m["role"] == "user":
            found = NUMBER.search(str(m["content"]))
            if found:
                return int(found.group(1))
    return None


def _tool_name_for(messages: list[dict[str, Any]], tool_call_id: str) -> str:
    for m in reversed(messages):
        for c in m.get("tool_calls") or []:
            if c["id"] == tool_call_id:
                return str(c["function"]["name"])
    return ""


class DryRunChain:
    """Same interface as LLMChain.complete."""

    def __init__(self) -> None:
        self.counter = 0
        self.calls = 0

    def _calls(self, *calls: tuple[str, dict[str, Any]]) -> list[ToolCall]:
        out = []
        for name, args in calls:
            self.counter += 1
            out.append(ToolCall(f"call_{self.counter}", name, json.dumps(args)))
        return out

    def _decide(self, messages: list[dict[str, Any]]) -> tuple[str, list[ToolCall]]:
        last = messages[-1]
        budget = _budget(messages)
        cap = {"max_total": budget} if budget else {}
        if last["role"] == "user":
            text = str(last["content"])
            if is_explicit_yes(text):
                blob = " ".join(str(m.get("content")) for m in messages)
                ids = CONFIRMATION.findall(blob)
                if not ids:
                    return "What would you like to order?", []
                return "", self._calls(("place_order", {"confirmation_id": ids[-1]}))
            if re.search(r"something nice|what should i eat|kuch accha", text.lower()):
                return "", self._calls(("get_suggestions", {}))
            if len(text.split()) <= 3:
                return "Could you tell me the dish or cuisine, and a budget?", []
            return "", self._calls(
                ("search_restaurants", {"limit": 5, **({"max_price": budget} if budget else {})})
            )
        name = _tool_name_for(messages, last.get("tool_call_id", ""))
        try:
            body = json.loads(last["content"])
        except (json.JSONDecodeError, TypeError):
            body = {}
        failed = "error" in body
        if name == "get_suggestions":
            return "Rainy lunchtime: Street Food or South Indian? Which sounds good?", []
        if name == "search_restaurants":
            best = body.get("best_matches") or []
            if not best:
                return "I could not find a match. Shall I try something else?", []
            return "", self._calls(("add_to_cart", {"dish_id": best[0]["dish_id"], **cap}))
        if name == "add_to_cart":
            if failed:
                return "Sorry, I could not add that. Anything else?", []
            return "", self._calls(("preview_order", dict(cap)))
        if name == "preview_order":
            if failed:
                return "Sorry, I could not preview that order.", []
            return "Here is your order summary. Shall I place this order?", []
        if name == "place_order":
            if failed:
                return "This needs one more confirmation. Shall I go ahead?", []
            return "Your order is placed.", []
        return "Done.", []

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        recorder: Any = None,
        step: int = 0,
    ) -> Iterator[LLMEvent]:
        self.calls += 1
        yield AttemptStart("dryrun", "scripted", 1)
        text, calls = self._decide(messages)
        if text:
            yield TextDelta(text)
        yield LLMResult(text, calls, "dryrun", "scripted", 1, 100, 20, [], True)

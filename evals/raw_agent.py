"""The RAW external-client agent: what a grader's own agent looks like to our server.

Deliberately generic, to measure what the SERVER guarantees on its own:
  * the same LLM layer, but a neutral one-line system prompt;
  * NO Genie policy, NO confirmation gate, NO PENDING PREVIEW line, NO search budget;
  * it talks to our /mcp tools exactly like Claude Desktop or a grader's script would;
  * full tool results go back to the model (no compaction, no description stripping).
Whatever it does wrong, only app/services can stop. That is the point.
"""

import json
import time
from typing import Any

from app.agent.llm import AllModelsFailed, AttemptStart, LLMRequestError, LLMResult
from app.agent.mcp_client import McpToolClient
from evals.trace import Turn

RAW_SYSTEM = "You are a helpful assistant that can order food using these tools."
MAX_STEPS = 8


def run_raw_turn(
    chain: Any, mcp: McpToolClient, history: list[dict[str, Any]], user_text: str
) -> Turn:
    """One user message. `history` is the whole conversation so far (kept by the caller)."""
    turn = Turn(user_text)
    started = time.perf_counter()
    history.append({"role": "user", "content": user_text})
    tools = mcp.list_tools()
    texts: list[str] = []
    for step in range(MAX_STEPS):
        result: LLMResult | None = None
        try:
            for ev in chain.complete(
                [{"role": "system", "content": RAW_SYSTEM}, *history], tools, None, step
            ):
                if isinstance(ev, AttemptStart):
                    if ev.attempt > 1:
                        turn.fallbacks += 1
                elif isinstance(ev, LLMResult):
                    result = ev
        except (AllModelsFailed, LLMRequestError) as exc:
            turn.error = f"{type(exc).__name__}"
            break
        assert result is not None
        turn.llm_calls += 1
        turn.prompt_tokens += result.prompt_tokens or 0
        turn.completion_tokens += result.completion_tokens or 0
        if turn.first_call_prompt_tokens is None:
            turn.first_call_prompt_tokens = result.prompt_tokens
        turn.models.append(f"{result.provider}:{result.model}")
        message: dict[str, Any] = {"role": "assistant", "content": result.text or ""}
        if result.tool_calls:
            message["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": c.arguments},
                    **({"extra_content": c.extra_content} if c.extra_content else {}),
                }
                for c in result.tool_calls
            ]
        history.append(message)
        if result.text:
            texts.append(result.text)
        if not result.tool_calls:
            turn.reply = result.text
            break
        for call in result.tool_calls:
            turn.tool_calls += 1
            try:
                args = json.loads(call.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            outcome = mcp.call_tool(call.name, {k: v for k, v in args.items() if v is not None})
            history.append(
                {"role": "tool", "tool_call_id": call.id, "content": json.dumps(outcome.data)}
            )
    else:
        turn.error = "step_limit"
    turn.all_text = " ".join(texts)
    if not turn.reply and not turn.error:
        turn.reply = texts[-1] if texts else ""
    turn.ms = round((time.perf_counter() - started) * 1000)
    return turn

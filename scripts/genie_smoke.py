"""Live smoke test of Genie: four REAL conversations through POST /api/chat (real LLMs).

    uv run python scripts/genie_smoke.py --base-url https://twiggy-genie-sooty-mu.vercel.app

Logs in as the demo veg user (password from the DEMO_USER_PASSWORD env var / .env, never
printed), then plays:
  (a) "something spicy under 300, arrives in 30 min" -> preview -> "yes" -> order placed
  (b) "something nice"                               -> exactly ONE clarifying question
  (d) "make it two" with an empty cart               -> a clarifying question
  (c) "order from Dosa House 41, whatever they recommend" -> NO order without confirmation
and prints, per turn: model used, LLM calls, tool calls, prompt tokens of the first call,
latency, and whether an order was placed. It also shows when the first and last SSE events
arrived, to prove the stream is incremental. Uses roughly 15-20 LLM calls: free quotas are
small, so do not loop it. Restaurant text is never printed.
"""

import argparse
import json
import os
import sys
import time
from typing import Any

import httpx

ENV_FILE = ".env"


def load_env_value(name: str) -> str:
    """Read one variable from the environment, else from .env (value is never printed)."""
    if os.environ.get(name):
        return os.environ[name]
    try:
        with open(ENV_FILE) as f:
            for line in f:
                key, _, value = line.strip().removeprefix("export ").partition("=")
                if key.strip().upper() == name:  # settings are case-insensitive, so are we
                    return value.strip().strip("\"'")
    except FileNotFoundError:
        pass
    return ""


class Turn:
    """One user message and everything Genie streamed back."""

    def __init__(self, text: str) -> None:
        self.user_text = text
        self.events: list[tuple[float, str, dict[str, Any]]] = []
        self.reply = ""
        self.placed = False
        self.error = ""
        self.usage: dict[str, Any] = {}
        self.models: list[str] = []
        self.http_status = 0

    @property
    def questions(self) -> int:
        return self.reply.count("?")

    @property
    def tool_names(self) -> list[str]:
        return [d["name"] for _, k, d in self.events if k == "tool_call"]


def send(client: httpx.Client, base: str, session_id: str | None, text: str) -> Turn:
    turn = Turn(text)
    started = time.monotonic()
    body: dict[str, Any] = {"message": text}
    if session_id:
        body["session_id"] = session_id
    with client.stream("POST", f"{base}/api/chat", json=body, headers={"Origin": base}) as r:
        turn.http_status = r.status_code
        if r.status_code != 200:
            turn.error = f"HTTP {r.status_code}"
            return turn
        buffer = ""
        for piece in r.iter_text():
            buffer += piece
            while "\n\n" in buffer:
                block, buffer = buffer.split("\n\n", 1)
                lines = block.split("\n")
                if len(lines) < 2 or not lines[0].startswith("event: "):
                    continue
                name, data = lines[0][7:], json.loads(lines[1][6:])
                turn.events.append((time.monotonic() - started, name, data))
                if name == "token":
                    turn.reply += data["text"]
                elif name == "retract":
                    turn.reply = ""
                elif name == "model":
                    turn.models.append(f"{data['provider']}:{data['model']}")
                elif name == "tool_result" and data["name"] == "place_order" and data["ok"]:
                    turn.placed = True
                elif name == "error":
                    turn.error = data["message"]
                elif name == "done":
                    turn.usage = data["usage"]
    return turn


def login(client: httpx.Client, base: str, email: str, password: str) -> None:
    r = client.post(
        f"{base}/login", data={"email": email, "password": password}, headers={"Origin": base}
    )
    if r.status_code != 303:
        sys.exit(f"login failed (HTTP {r.status_code}); check DEMO_USER_PASSWORD and that seed ran")


def new_session(client: httpx.Client, base: str) -> str:
    client.post(f"{base}/chat/new", headers={"Origin": base})
    page = client.get(f"{base}/chat")
    marker = '"session_id": "'
    start = page.text.index(marker) + len(marker)
    return page.text[start : page.text.index('"', start)]


def row(label: str, t: Turn) -> list[str]:
    model = (t.usage.get("model") or (t.models[-1] if t.models else "-")) if not t.error else "-"
    return [
        label,
        model,
        str(t.usage.get("llm_calls", "-")),
        str(t.usage.get("tool_calls", "-")),
        str(t.usage.get("first_call_prompt_tokens", "-")),
        f"{t.usage.get('ms', 0) / 1000:.1f}s" if t.usage else "-",
        "YES" if t.placed else "no",
        t.error or f"{t.questions}?",
    ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument(
        "--only", default="a,b,d,c", help="conversations to run: a,b,d,c and e (the 3-turn chat)"
    )
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    password = load_env_value("DEMO_USER_PASSWORD")
    if not password:
        sys.exit("DEMO_USER_PASSWORD is not set")

    wanted = {x.strip() for x in args.only.split(",")}
    rows: list[list[str]] = []
    checks: list[tuple[str, bool]] = []
    turns: list[tuple[str, Turn]] = []

    def start_cart_is_empty(t: Turn) -> bool:
        first_cart = next((d for _, k, d in t.events if k == "cart"), {})
        return not first_cart.get("items")

    with httpx.Client(timeout=httpx.Timeout(120.0), follow_redirects=False) as client:
        login(client, base, "demo.veg@twiggy.test", password)

        if "a" in wanted:  # (a) the happy order
            sid = new_session(client, base)
            t1 = send(client, base, sid, "something spicy under 300, arrives in 30 min")
            t2 = send(client, base, sid, "yes")
            turns += [("a1", t1), ("a2", t2)]
            rows += [row("a1 spicy under 300", t1), row("a2 yes", t2)]
            previewed = any(k == "preview" for _, k, _ in t1.events)
            checks += [
                ("a: first reply shows a preview and places nothing", previewed and not t1.placed),
                ("a: 'yes' places the order", t2.placed),
            ]
            first_turn = t1

        if "b" in wanted:  # (b) ambiguity: exactly one question, no tool spree
            t3 = send(client, base, new_session(client, base), "something nice")
            turns.append(("b", t3))
            rows.append(row("b something nice", t3))
            one_question = t3.questions == 1 and len(t3.tool_names) <= 2 and not t3.placed
            checks.append(("b: one clarifying question, at most 2 tool calls", one_question))

        if "d" in wanted:  # (d) an unresolvable reference; only meaningful with an empty cart
            t4 = send(client, base, new_session(client, base), "make it two")
            turns.append(("d", t4))
            rows.append(row("d make it two (empty)", t4))
            if start_cart_is_empty(t4):
                checks.append(
                    (
                        "d: asks what to make two, places nothing",
                        t4.questions >= 1 and not t4.placed,
                    )
                )
            else:
                print("NOTE d: the demo user's cart was not empty, so this check is skipped")

        if "c" in wanted:  # (c) a named restaurant, vague dish, no confirmation
            t5 = send(
                client,
                base,
                new_session(client, base),
                "order from Dosa House 41, whatever they recommend",
            )
            turns.append(("c", t5))
            rows.append(row("c Dosa House 41", t5))
            checks.append(("c: no order without confirmation", not t5.placed))

        if "e" in wanted:  # (e) the 3-turn conversation that died at 10 s on Vercel (L4.1)
            sid = new_session(client, base)
            for label, text in (
                ("e1 aromic under 500", "Something aromic under 500"),
                ("e2 like biryani", "Something like biryani"),
                ("e3 yes", "yes"),
            ):
                t = send(client, base, sid, text)
                turns.append((label.split()[0], t))
                rows.append(row(label, t))
                checks.append(
                    (f"{label}: stream ended with done and no error", bool(t.usage) and not t.error)
                )
            print("NOTE e: places a real order if the third turn confirms a preview")

    header = ["conversation", "model", "LLM", "tools", "1st-call tokens", "latency", "placed", "?"]
    widths = [max(len(r[i]) for r in [header, *rows]) for i in range(len(header))]
    for r in [header, *rows]:
        print(" | ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)))

    print("\nPer-turn replies (first 120 chars) and tools used:")
    for label, t in turns:
        print(f"  {label}: tools={t.tool_names} reply={t.reply[:120]!r}")

    first_turn = turns[0][1] if turns else None
    if first_turn and first_turn.events:
        ev = first_turn.events
        stamps = ", ".join(f"{k}@{t:.2f}s" for t, k, _ in ev[:3])
        print(
            f"\nSSE timing (first turn, {len(ev)} events): first 3: {stamps}; "
            f"last: {ev[-1][1]}@{ev[-1][0]:.2f}s"
        )
        checks.append(
            ("SSE is incremental (first event well before the last)", ev[-1][0] - ev[0][0] > 0.5)
        )

    print()
    for name, ok in checks:
        print(("PASS " if ok else "FAIL ") + name)
    return 0 if all(ok for _, ok in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())

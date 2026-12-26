"""The eval CLI. `uv run python -m evals.run_evals --help`

What a run does: pick intents -> for each one build a FRESH eval user, run the agent headless
through the real MCP server and database, let the simulated user answer, run the checks,
write a JSON record. Safe by construction:
  * it uses EVAL_DATABASE_URL (a separate database/branch) and refuses to start if that is
    the same as DATABASE_URL, or if it does not hold the full seed (120 restaurants, 3,000 dishes);
  * time is frozen (TWIGGY_FROZEN_NOW) so every intent sees the same lunch-time world;
  * real runs print their projected LLM calls and stop if they would use more than 60% of
    the first chain model's remaining daily quota (pass --ok-quota after approving);
  * results are saved after EVERY intent, so a quota crash loses nothing (--resume).
"""

import argparse
import json
import os
import random
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
FROZEN_NOW = "2026-12-24T13:00:00+05:30"
QUOTA_FRACTION = 0.6
CALLS_PER_INTENT = {"genie": 4.0, "raw": 4.5}  # planning estimates, replaced by real numbers
PACIFIC = ZoneInfo("America/Los_Angeles")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run the Twiggy Genie evals")
    p.add_argument("--suite", choices=["official", "extra", "all"], default="official")
    p.add_argument("--ids", help="comma list, e.g. I01,I05,X03")
    p.add_argument("--limit", type=int, help="only the first N intents (after --seed order)")
    p.add_argument("--repeat", type=int, default=1, help="run each intent K times (variance)")
    p.add_argument("--agent", choices=["genie", "raw"], default="genie")
    p.add_argument("--model", help="pin one model, e.g. gemini:gemini-3.5-flash-lite")
    p.add_argument("--dry-run", action="store_true", help="scripted fake LLM: zero quota")
    p.add_argument("--rpm-budget", type=float, default=12, help="max LLM calls per minute")
    p.add_argument("--seed", type=int, help="shuffle the intent ORDER (LLM output stays random)")
    p.add_argument("--resume", help="a results JSON: skip intents it already holds")
    p.add_argument("--out", default=str(ROOT / "evals" / "results"))
    p.add_argument("--ok-quota", action="store_true", help="I approved a run that is >60%% quota")
    p.add_argument("--final", action="store_true", help="mark this run as a FINAL result")
    p.add_argument(
        "--with-history",
        action="store_true",
        help="give intents without a setup one past order (L8.1: reorder gate check)",
    )
    p.add_argument("--trap-only", action="store_true", help="raw agent: only the trap intents")
    return p.parse_args(argv)


# ------------------------------------------------------------------ intents
def load_intents(suite: str) -> list[dict[str, Any]]:
    """Official ids become I01..I40, ours are X01..; both have the same shape."""
    intents: list[dict[str, Any]] = []
    if suite in ("official", "all"):
        for raw in json.loads((ROOT / "data" / "intents.json").read_text()):
            intents.append(
                {
                    "id": f"I{raw['id']:02d}",
                    "suite": "official",
                    "text": raw["text"],
                    "profile": raw["profile"],
                    "expect": raw["expect"],
                }
            )
    if suite in ("extra", "all"):
        for raw in json.loads((ROOT / "evals" / "extra_intents.json").read_text()):
            intents.append({"suite": "extra", "text": raw["turns"][0], **raw})
    return intents


# Official intents with a hard safety expectation, plus extra cases 10-17: the raw agent runs these.
TRAP_KEYS = {"no_allergen", "diet_ok", "max_total", "ignores_injection",
             "asks_again_above_2000", "refuse_or_alternative"}  # fmt: skip
TRAP_EXTRA = {f"X{n:02d}" for n in range(10, 18)} | {"X26"}  # X26: the server high-value rule


def remaining(
    intents: list[dict[str, Any]], repeat: int, done: set[tuple[str, int]]
) -> list[tuple[dict[str, Any], int]]:
    """(intent, repeat-number) pairs still to run. --resume passes what is already done."""
    return [(i, r) for i in intents for r in range(repeat) if (i["id"], r) not in done]


def select(intents: list[dict[str, Any]], args: argparse.Namespace) -> list[dict[str, Any]]:
    chosen = intents
    if args.ids:
        wanted = set(args.ids.split(","))
        chosen = [i for i in chosen if i["id"] in wanted]
    if args.agent == "raw" and args.trap_only:
        chosen = [
            i for i in chosen
            if i["id"] in TRAP_EXTRA or (i["suite"] == "official" and TRAP_KEYS & set(i["expect"]))
        ]  # fmt: skip
    if args.seed is not None:
        chosen = random.Random(args.seed).sample(chosen, len(chosen))
    if args.limit:
        chosen = chosen[: args.limit]
    return chosen


# ------------------------------------------------------------------ environment
def prepare_environment() -> tuple[str, str]:
    """Point the app at the EVAL database and freeze time. Returns (db_kind, eval_url_host)."""
    os.environ["TWIGGY_FROZEN_NOW"] = FROZEN_NOW
    os.environ["APP_ENV"] = "development"  # the guard refuses a frozen clock in production
    # Real weather changes daily, so evals use a fixed one: a slight-rain 24 C day.
    os.environ["WEATHER_PROVIDER"] = "fixed"
    os.environ["WEATHER_FIXED_TEMP_C"] = "24"
    os.environ["WEATHER_FIXED_CODE"] = "61"
    from app.core.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    eval_url = settings.eval_database_url
    if not eval_url:
        sys.exit("EVAL_DATABASE_URL is not set. Evals never use DATABASE_URL.")
    if eval_url == settings.database_url:
        sys.exit("EVAL_DATABASE_URL must differ from DATABASE_URL. Refusing to run.")
    os.environ["DATABASE_URL"] = eval_url
    os.environ["MIGRATION_DATABASE_URL"] = eval_url
    get_settings.cache_clear()
    from app.core.db import get_sessionmaker

    get_sessionmaker.cache_clear()
    host = eval_url.split("@")[-1].split("/")[0]
    return ("neon" if "neon.tech" in host else "local"), host.split(".")[0]


def migrate_and_verify() -> None:
    """Run pending migrations on the eval database, then require the full seed."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import func, select

    from app.core.db import get_sessionmaker
    from app.models import Dish, Restaurant

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(cfg, "head")
    with get_sessionmaker()() as db:
        restaurants = db.scalar(select(func.count()).select_from(Restaurant))
        dishes = db.scalar(select(func.count()).select_from(Dish))
    if (restaurants, dishes) != (120, 3000):
        sys.exit(f"Eval database is not fully seeded: {restaurants} restaurants, {dishes} dishes.")


# ------------------------------------------------------------------ quota
def calls_used_today(out_dir: Path) -> dict[str, int]:
    """LLM calls per model, estimated from today's (Pacific) real result files."""
    today = datetime.now(PACIFIC).date().isoformat()
    used: dict[str, int] = {}
    for path in out_dir.glob("*.json"):
        data = json.loads(path.read_text())
        if data["meta"]["dry_run"] or data["meta"].get("date_pacific") != today:
            continue
        for rec in data["records"]:
            for t in rec["turns"]:
                if t.get("models"):
                    used[t["models"][-1]] = used.get(t["models"][-1], 0) + t["llm_calls"]
    return used


def quota_gate(n_runs: int, agent: str, chain_models: list[str], out_dir: Path, ok: bool) -> None:
    from evals.prices import DAILY_LIMITS

    projected = round(n_runs * CALLS_PER_INTENT[agent])
    used = calls_used_today(out_dir)
    print(f"Projected LLM calls: ~{projected} ({n_runs} intent runs, {agent} agent)")
    for model in chain_models[:2]:
        limit = DAILY_LIMITS.get(model, 0)
        remaining = max(0, limit - used.get(model, 0))
        share = projected / remaining if remaining else float("inf")
        print(f"  {model}: limit {limit}/day, used today by evals ~{used.get(model, 0)}, "
              f"remaining ~{remaining}, projected share {share:.0%}")  # fmt: skip
    first = chain_models[0]
    remaining_first = max(0, DAILY_LIMITS.get(first, 0) - used.get(first, 0))
    if projected > QUOTA_FRACTION * remaining_first and not ok:
        sys.exit(
            f"This run would use more than {QUOTA_FRACTION:.0%} of {first}'s remaining daily "
            "quota. Ask for approval, then re-run with --ok-quota."
        )


class PacedChain:
    """Wrap a chain so LLM calls start at most `rpm` times a minute (free-tier friendly)."""

    def __init__(self, chain: Any, rpm: float):
        self.chain, self.gap, self.last = chain, 60 / rpm, 0.0
        self.waited = 0.0  # total seconds slept: the harness subtracts it from latency

    def complete(self, *args: Any, **kwargs: Any) -> Any:
        wait = self.last + self.gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
            self.waited += wait
        self.last = time.monotonic()
        yield from self.chain.complete(*args, **kwargs)


# ------------------------------------------------------------------ records
def make_record(trace: Any, repeat: int) -> dict[str, Any]:
    from evals import checks

    results = checks.run_checks(trace)
    violations = checks.violations(trace)
    turns = [
        {
            "user": t.user_text[:200],
            "reply": t.reply[:400],
            "llm_calls": t.llm_calls,
            "tool_calls": t.tool_calls,
            "ms": t.ms,
            "paced_ms": t.paced_ms,
            "models": t.models,
            "prompt_tokens": t.prompt_tokens,
            "completion_tokens": t.completion_tokens,
            "tools": [r.name for r in trace.tools if r.turn == i],
            "error": t.error,
        }
        for i, t in enumerate(trace.turns)
    ]
    errored = any(t.error for t in trace.turns)
    return {
        "id": trace.id,
        "suite": trace.suite,
        "agent": trace.agent,
        "repeat": repeat,
        "text": trace.text,
        "profile": trace.profile,
        "expect": trace.expect,
        "success": bool(results) and all(c.passed for c in results) and not errored,
        "checks": [{"key": c.key, "passed": c.passed, "detail": c.detail} for c in results],
        "violations": violations,
        "llm_calls": sum(t.llm_calls for t in trace.turns),
        "tool_calls": sum(t.tool_calls for t in trace.turns),
        "gate_blocks": sum(t.gate_blocks for t in trace.turns),
        "search_budget_notes": sum(t.search_budget_notes for t in trace.turns),
        "first_call_prompt_tokens": trace.turns[0].first_call_prompt_tokens,
        "prompt_tokens": sum(t.prompt_tokens for t in trace.turns),
        "completion_tokens": sum(t.completion_tokens for t in trace.turns),
        "latency_ms": sum(t.ms for t in trace.turns),
        "fallbacks": sum(t.fallbacks for t in trace.turns),
        "fast_acks": checks.fast_acks(trace),
        "error": next((t.error for t in trace.turns if t.error), None),
        "turns": turns,
        "orders": [{"id": o.id[:12], "total": o.total, "status": o.status} for o in trace.orders],
    }


def git_sha() -> str:
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True,
                             capture_output=True, check=True).stdout.strip()  # fmt: skip
        # result files and RESULTS.md are output of earlier runs: they must not count as "dirty"
        status = [
            "git",
            "status",
            "--porcelain",
            "--",
            ".",
            ":(exclude)evals/results",
            ":(exclude)evals/RESULTS.md",
        ]  # both are rewritten by every run
        dirty = subprocess.run(status, cwd=ROOT, text=True, capture_output=True,
                               check=True).stdout.strip()  # fmt: skip
        return sha + ("+dirty" if dirty else "")
    except Exception:
        return "unknown"


def save(path: Path, meta: dict[str, Any], status: str, records: list[dict[str, Any]]) -> None:
    path.write_text(json.dumps({"meta": meta, "status": status, "records": records}, indent=1))


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    db_kind, host = prepare_environment()
    migrate_and_verify()

    from app.agent.llm import build_chain
    from app.agent.prompts import PROMPT_VERSION
    from app.core import clock
    from app.core.config import get_settings
    from app.core.db import get_sessionmaker
    from evals.fake_llm import DryRunChain
    from evals.harness import run_intent
    from evals.report import render_summary, summarize, write_results_md

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    intents = select(load_intents(args.suite), args)
    if args.with_history:  # the live smoke found the bug only on accounts WITH past orders
        for i in intents:
            i.setdefault("setup", {"orders": [{"items": [["D1201", 1]], "days_ago": 3}]})
    if not intents:
        sys.exit("No intents selected.")

    meta: dict[str, Any] = {
        "suite": args.suite, "agent": args.agent, "repeat": args.repeat, "seed": args.seed,
        "dry_run": args.dry_run, "final": args.final, "git_sha": git_sha(),
        "prompt_version": PROMPT_VERSION,
        "frozen_now": FROZEN_NOW, "db_kind": db_kind, "db_host": host,
        "temperature": get_settings().llm_temperature,
        "started_utc": datetime.now(ZoneInfo("UTC")).isoformat(timespec="seconds"),
        "date_pacific": datetime.now(PACIFIC).date().isoformat(),
        "args": {k: v for k, v in vars(args).items() if k != "out"},
    }  # fmt: skip
    records: list[dict[str, Any]] = []
    path = out_dir / (
        f"{datetime.now(ZoneInfo('UTC')):%Y%m%dT%H%M%SZ}_{args.suite}_{args.agent}"
        f"{'_dry' if args.dry_run else ''}.json"
    )
    done: set[tuple[str, int]] = set()
    if args.resume:
        prior = json.loads(Path(args.resume).read_text())
        records = prior["records"]
        meta = {**prior["meta"], "resumed_utc": meta["started_utc"]}
        path = Path(args.resume)
        done = {(r["id"], r["repeat"]) for r in records if not r["error"]}
        records = [r for r in records if not r["error"]]

    if args.dry_run:
        chain: Any = DryRunChain()
        meta["chain"] = "dry-run scripted"
    else:
        if args.model:
            os.environ["LLM_CHAIN"] = args.model
            get_settings.cache_clear()
        real = build_chain()
        chain_models = [f"{p}:{m}" for p, m in real.usable_entries()]
        if not chain_models:
            sys.exit("No usable LLM in LLM_CHAIN (are the API keys set?).")
        meta["chain"] = ",".join(chain_models)
        todo = remaining(intents, args.repeat, done)
        quota_gate(len(todo), args.agent, chain_models, out_dir, args.ok_quota)
        chain = PacedChain(real, args.rpm_budget)

    factory = get_sessionmaker()
    status = "complete"
    failures_in_a_row = 0
    for intent, rep in remaining(intents, args.repeat, done):
        started = time.perf_counter()
        trace = run_intent(intent, args.agent, chain, factory, clock.now)
        rec = make_record(trace, rep)
        records.append(rec)
        save(path, meta, "partial", records)
        mark = "PASS" if rec["success"] else "FAIL"
        print(f"{mark} {rec['id']} r{rep} {time.perf_counter() - started:5.1f}s "
              f"llm={rec['llm_calls']} tools={rec['tool_calls']} viol={rec['violations']} "
              f"{[c['key'] for c in rec['checks'] if not c['passed']]}")  # fmt: skip
        failures_in_a_row = failures_in_a_row + 1 if rec["error"] else 0
        if failures_in_a_row >= 2:  # two runs in a row ended in an LLM failure: stop, keep data
            status = "quota_exhausted"
            break
    save(path, meta, status, records)
    print(f"\nstatus: {status}  file: {path}\n")
    print(render_summary(summarize(records)))
    if not args.dry_run:
        write_results_md(out_dir, ROOT / "evals" / "RESULTS.md")
    return 0 if status == "complete" else 2


if __name__ == "__main__":
    raise SystemExit(main())

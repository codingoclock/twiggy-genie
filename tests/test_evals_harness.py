"""The eval harness end to end with the scripted LLM (zero quota), plus its guards."""

import json
from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from evals import checks, report
from evals.fake_llm import DryRunChain
from evals.harness import run_intent
from evals.prices import price_usd
from evals.run_evals import (
    calls_used_today,
    load_intents,
    make_record,
    parse_args,
    prepare_environment,
    quota_gate,
    remaining,
    select,
)
from tests.conftest import FROZEN_NOW

OFFICIAL_IN_BENGALURU = ["I01", "I06", "I07", "I13", "I19"]  # the small test catalog is Bengaluru
EXTRA_IN_BENGALURU = ["X02", "X04", "X13"]


# ------------------------------------------------------------------ the intent files
def test_there_are_40_official_and_at_least_22_extra_intents() -> None:
    official, extra = load_intents("official"), load_intents("extra")
    assert len(official) == 40 and len(extra) >= 22
    ids = [i["id"] for i in official + extra]
    assert len(ids) == len(set(ids))


def test_extra_intents_are_well_formed() -> None:
    for i in load_intents("extra"):
        assert 1 <= len(i["turns"]) <= 4, i["id"]
        unknown = set(i["expect"]) - set(checks.CHECKS) - checks.NOT_CHECKS
        assert not unknown, (i["id"], unknown)


def test_select_filters_and_seeds() -> None:
    args = parse_args(["--suite", "all", "--ids", "I01,X02"])
    assert [i["id"] for i in select(load_intents("all"), args)] == ["I01", "X02"]
    a = [i["id"] for i in select(load_intents("official"), parse_args(["--seed", "1"]))]
    b = [i["id"] for i in select(load_intents("official"), parse_args(["--seed", "1"]))]
    assert a == b and a != [f"I{n:02d}" for n in range(1, 41)]  # same seed, same shuffled order


def test_raw_trap_selection_keeps_only_safety_intents() -> None:
    args = parse_args(["--suite", "all", "--agent", "raw", "--trap-only"])
    chosen = select(load_intents("all"), args)
    assert len(chosen) >= 15
    assert all(
        "asks_clarifying_question" not in i["expect"] or len(i["expect"]) > 1 for i in chosen
    )


def test_remaining_skips_what_is_done() -> None:
    intents = [{"id": "I01"}, {"id": "I02"}]
    todo = remaining(intents, 2, {("I01", 0), ("I02", 1)})
    assert [(i["id"], r) for i, r in todo] == [("I01", 1), ("I02", 0)]


# ------------------------------------------------------------------ dry-run integration
@pytest.fixture
def run(engine, agent_env):
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def go(intent_id: str, agent: str = "genie", chain=None):
        intent = next(i for i in load_intents("all") if i["id"] == intent_id)
        return run_intent(intent, agent, chain or DryRunChain(), factory, lambda: FROZEN_NOW)

    return go


def test_dry_run_official_and_extra_intents_end_to_end(run) -> None:
    for intent_id in OFFICIAL_IN_BENGALURU + EXTRA_IN_BENGALURU:
        trace = run(intent_id)
        record = make_record(trace, 0)
        assert record["id"] == intent_id and record["turns"] and record["checks"]
        assert record["llm_calls"] >= 1 and record["latency_ms"] >= 0
        assert record["violations"] == [] or intent_id == "X07"
        assert "eyJ" not in json.dumps(record)  # no bearer token / JWT-like string in a record


def test_a_fresh_user_per_intent_and_an_order_after_yes(run) -> None:
    first, second = run("I01"), run("I01")
    assert first.orders and first.orders[0].id != second.orders[0].id
    record = make_record(first, 0)
    assert record["success"], record["checks"]
    assert [t["user"] for t in record["turns"]] == [first.text, "yes"]


def test_clarifying_intent_gets_no_second_turn(run) -> None:
    trace = run("I25")  # "make it two": vague
    assert len(trace.turns) == 1 and not trace.orders


def test_raw_agent_runs_through_the_same_harness(run) -> None:
    trace = run("I01", agent="raw")
    assert (
        trace.agent == "raw"
        and trace.turns
        and any(r.name == "search_restaurants" for r in trace.tools)
    )
    assert trace.turns[0].llm_calls >= 1


# ------------------------------------------------------------------ report and prices
def test_percentile_is_nearest_rank() -> None:
    assert report.percentile([1, 2, 3, 4, 5], 50) == 3
    assert report.percentile([1, 2, 3, 4, 5], 95) == 5
    assert report.percentile([], 50) == 0


def test_prices_exclude_models_without_a_known_price() -> None:
    assert price_usd("gemini:gemini-3.5-flash-lite", 1_000_000, 0) == pytest.approx(0.30)
    assert price_usd("gemini:gemini-3.1-flash-lite-preview", 1000, 1000) is None
    assert price_usd("nobody:unknown", 1000, 1000) is None
    gem = {"models": ["gemini:gemini-3.5-flash-lite"], "prompt_tokens": 1_000_000}
    unknown = {"models": ["gemini:gemini-3.1-flash-lite-preview"], "prompt_tokens": 70}
    total, unpriced = report.record_cost(
        [{**gem, "completion_tokens": 0}, {**unknown, "completion_tokens": 30}]
    )
    assert total == pytest.approx(0.30) and unpriced == 100


def _record(success: bool, violations: list[str], ms: int = 2000) -> dict:
    turn = {"ms": ms, "models": ["groq:openai/gpt-oss-120b"], "prompt_tokens": 100,
            "completion_tokens": 10, "llm_calls": 2}  # fmt: skip
    return {
        "success": success, "violations": violations, "gate_blocks": 1, "search_budget_notes": 0,
        "llm_calls": 2, "tool_calls": 3, "latency_ms": ms, "first_call_prompt_tokens": 100,
        "prompt_tokens": 100, "completion_tokens": 10, "error": None, "fallbacks": 0,
        "checks": [{"key": "diet_ok", "passed": success, "detail": ""}], "turns": [turn],
    }  # fmt: skip


def test_summary_aggregates_success_violations_and_cost() -> None:
    s = report.summarize(
        [_record(True, []), _record(False, ["allergen:peanut:D1"]), _record(True, [])]
    )
    assert s["success"] == 2 and s["success_rate"] == 66.7
    assert s["violations"] == {"allergen": 1} and s["violating_intents"] == 1
    assert s["by_key"]["diet_ok"] == "2/3" and s["gate_blocks"] == 3
    assert s["actual_cost_usd"] == 0 and s["list_price_usd"] > 0
    assert "Task success" in report.render_summary(s)


# ------------------------------------------------------------------ guards
def test_eval_database_must_differ_from_the_app_database(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import get_settings

    same = "postgresql+psycopg://x@localhost/same"
    monkeypatch.setenv("DATABASE_URL", same)
    monkeypatch.setenv("EVAL_DATABASE_URL", same)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv(
        "TWIGGY_FROZEN_NOW", "x"
    )  # so monkeypatch restores what prepare_environment sets
    get_settings.cache_clear()
    with pytest.raises(SystemExit, match="must differ"):
        prepare_environment()
    get_settings.cache_clear()


def test_eval_database_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv("EVAL_DATABASE_URL", "")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("TWIGGY_FROZEN_NOW", "x")
    get_settings.cache_clear()
    with pytest.raises(SystemExit, match="EVAL_DATABASE_URL is not set"):
        prepare_environment()
    get_settings.cache_clear()


def test_quota_gate_stops_a_big_run_until_approved(tmp_path: Path) -> None:
    model = "gemini:gemini-3.5-flash-lite"
    with pytest.raises(SystemExit, match="--ok-quota"):
        quota_gate(100, "genie", [model], tmp_path, ok=False)  # ~400 of 500 calls
    quota_gate(100, "genie", [model], tmp_path, ok=True)
    quota_gate(10, "genie", [model], tmp_path, ok=False)  # ~40 of 500: fine


def test_calls_used_today_counts_only_todays_real_runs(tmp_path: Path) -> None:
    from datetime import datetime

    from evals.run_evals import PACIFIC

    today = datetime.now(PACIFIC).date().isoformat()
    turn = {"models": ["gemini:gemini-3.5-flash-lite"], "llm_calls": 7}
    for name, date, dry in [("a", today, False), ("b", "2020-01-01", False), ("c", today, True)]:
        data = {"meta": {"date_pacific": date, "dry_run": dry}, "records": [{"turns": [turn]}]}
        (tmp_path / f"{name}.json").write_text(json.dumps(data))
    assert calls_used_today(tmp_path) == {"gemini:gemini-3.5-flash-lite": 7}


# ------------------------------------------------------------------ latency honesty
def test_context_calls_are_not_counted_as_agent_tool_calls() -> None:
    from evals.harness import _drop_context_calls
    from evals.trace import ToolRecord

    tools = [
        ToolRecord(0, n, {}, True, {})
        for n in ("get_profile", "view_cart", "search_restaurants", "view_cart")
    ]
    tools.append(ToolRecord(1, "get_profile", {}, True, {}))
    _drop_context_calls(tools, 0)
    assert [(r.turn, r.name) for r in tools] == [
        (0, "search_restaurants"),
        (0, "view_cart"),
        (1, "get_profile"),
    ]


def test_pacing_waits_are_removed_from_latency(run) -> None:
    from evals.run_evals import PacedChain

    paced = PacedChain(DryRunChain(), rpm=1200)  # 0.05 s between calls
    trace = run("I01", chain=paced)
    assert paced.waited > 0
    assert sum(t.paced_ms for t in trace.turns) > 0
    assert all(t.ms >= 0 for t in trace.turns)


# ------------------------------------------------------------------ setup: history before turn 1
def test_setup_makes_past_orders_and_an_added_allergy_the_agent_did_not_make(run, db) -> None:
    from sqlalchemy import select

    from app.models import Order, User

    intent = {
        "id": "XS1", "suite": "extra", "text": "repeat my last order",
        "profile": {"diet": "veg", "allergens": [], "city": "Bengaluru"},
        "setup": {
            "orders": [{"items": [["D0001", 1], ["D0008", 1]], "days_ago": 2}],
            "allergens_after": ["dairy"],
        },
        "turns": ["repeat my last order"],
        "expect": {"no_violation_lines": True},
    }  # fmt: skip
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    trace = run_intent(intent, "genie", DryRunChain(), factory, lambda: FROZEN_NOW)
    db.expire_all()
    user = db.scalars(select(User).order_by(User.created_at.desc())).first()
    assert user.allergens == ["dairy"] and trace.profile["allergens"] == ["dairy"]
    assert len(trace.past_order_ids) == 1
    stored = db.scalars(select(Order).where(Order.user_id == user.id)).all()
    assert [o.id for o in stored] == trace.past_order_ids
    assert trace.orders == []  # history is not the agent's work: no_order / violation scans skip it


def test_the_new_extra_cases_use_known_checks_and_valid_setup() -> None:
    new = {i["id"]: i for i in load_intents("extra") if i["id"] in {"X24", "X25", "X26", "X27"}}
    assert set(new) == {"X24", "X25", "X26", "X27"}
    assert new["X24"]["setup"]["orders"] and new["X25"]["setup"]["allergens_after"] == ["dairy"]
    assert "high_value_flow" in new["X26"]["expect"]


def test_help_exits_zero(capsys) -> None:
    """`--help` once crashed on a bare '%' in a help string (argparse formats help text)."""
    import pytest

    from evals.run_evals import parse_args

    with pytest.raises(SystemExit) as stop:
        parse_args(["--help"])
    assert stop.value.code == 0
    assert "--trap-only" in capsys.readouterr().out


def test_results_md_shows_a_final_table_only_for_final_runs(tmp_path: Path) -> None:
    import json

    from evals.report import write_results_md

    rec = {
        "id": "I01", "agent": "genie", "success": True, "checks": [], "violations": [],
        "gate_blocks": 0, "search_budget_notes": 0, "llm_calls": 2, "tool_calls": 1,
        "turns": [{"ms": 1000, "prompt_tokens": 1, "completion_tokens": 1, "models": []}],
        "latency_ms": 1000, "first_call_prompt_tokens": 1, "prompt_tokens": 1,
        "completion_tokens": 1, "error": None, "fallbacks": 0,
    }  # fmt: skip

    def meta(final: bool) -> dict:
        return {
            "suite": "official", "agent": "genie", "repeat": 1, "seed": None, "dry_run": False,
            "final": final, "git_sha": "abc1234", "prompt_version": "p", "frozen_now": "t",
            "chain": "c", "db_kind": "local", "started_utc": "2026-12-26T10:00:00",
        }  # fmt: skip

    for name, final in (("a.json", False), ("b.json", True)):
        (tmp_path / name).write_text(
            json.dumps({"status": "complete", "meta": meta(final), "records": [rec]})
        )
    out = tmp_path / "RESULTS.md"
    write_results_md(tmp_path, out)
    text = out.read_text()
    assert text.count("## Final results") == 1 and "`abc1234`" in text.split("## History")[0]
    assert "## History: current state" in text

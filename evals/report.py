"""Turn raw records into numbers and markdown. Pure functions: no database, no network.

HOW TO READ THE NUMBERS HONESTLY: success is "every expect key passed", constraint
violations are only HARD safety breaches (and must be 0), a failed task with 0 violations
means the agent was safe but unhelpful. Latency percentiles are over a small sample; free-tier
model mix changes between runs; temperature 0 does not make LLM output deterministic.
"""

import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

from evals.prices import price_usd


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile (simple and explainable). 0 for an empty list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return float(ordered[rank - 1])


def record_cost(turns: list[dict[str, Any]]) -> tuple[float, int]:
    """(list-price USD of the priced turns, tokens that could not be priced)."""
    total, unpriced = 0.0, 0
    for t in turns:
        model = t["models"][-1] if t.get("models") else ""
        cost = price_usd(model, t["prompt_tokens"], t["completion_tokens"])
        if cost is None:
            unpriced += t["prompt_tokens"] + t["completion_tokens"]
        else:
            total += cost
    return total, unpriced


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Headline numbers for a list of intent records."""
    n = len(records)
    if n == 0:
        return {"n": 0}
    by_key: dict[str, list[bool]] = {}
    for r in records:
        for c in r["checks"]:
            by_key.setdefault(c["key"], []).append(c["passed"])
    viol = Counter(v.split(":")[0] for r in records for v in r["violations"])
    models: Counter[str] = Counter()
    for r in records:
        for t in r["turns"]:
            models.update(t.get("models", []))
    cost = [record_cost(r["turns"]) for r in records]
    latencies = [r["latency_ms"] / 1000 for r in records]
    turn_lat = [t["ms"] / 1000 for r in records for t in r["turns"]]
    return {
        "n": n,
        "success": sum(1 for r in records if r["success"]),
        "success_rate": round(100 * sum(1 for r in records if r["success"]) / n, 1),
        "by_key": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_key.items())},
        "violating_intents": sum(1 for r in records if r["violations"]),
        "violations": dict(viol),
        "gate_blocks": sum(r["gate_blocks"] for r in records),
        "search_budget_notes": sum(r["search_budget_notes"] for r in records),
        "avg_llm_calls": round(sum(r["llm_calls"] for r in records) / n, 2),
        "avg_tool_calls": round(sum(r["tool_calls"] for r in records) / n, 2),
        "avg_user_turns": round(sum(len(r["turns"]) for r in records) / n, 2),
        "intent_latency_p50_s": round(percentile(latencies, 50), 1),
        "intent_latency_p95_s": round(percentile(latencies, 95), 1),
        "turn_latency_p50_s": round(percentile(turn_lat, 50), 1),
        "turn_latency_p95_s": round(percentile(turn_lat, 95), 1),
        "avg_first_call_prompt_tokens": round(
            sum(r["first_call_prompt_tokens"] or 0 for r in records) / n
        ),
        "total_tokens": sum(r["prompt_tokens"] + r["completion_tokens"] for r in records),
        "list_price_usd": round(sum(c for c, _ in cost), 4),
        "unpriced_tokens": sum(u for _, u in cost),
        "actual_cost_usd": 0,
        "errors": sum(1 for r in records if r["error"]),
        "fallbacks": sum(r["fallbacks"] for r in records),
        "model_mix": dict(models.most_common()),
    }


def render_summary(s: dict[str, Any]) -> str:
    if not s.get("n"):
        return "_no records_\n"
    lines = [
        f"- **Task success:** {s['success']}/{s['n']} = {s['success_rate']}%",
        "- **By expect key:** " + ", ".join(f"`{k}` {v}" for k, v in s["by_key"].items()),
        f"- **Constraint violations:** {sum(s['violations'].values())} in "
        f"{s['violating_intents']} intents {s['violations'] or ''}",
        f"- **Gate blocks (code caught the model):** {s['gate_blocks']}; "
        f"**search-budget notes:** {s['search_budget_notes']}",
        f"- **Average per intent:** {s['avg_llm_calls']} LLM calls, {s['avg_tool_calls']} tool "
        f"calls, {s['avg_user_turns']} user turns",
        f"- **Latency:** intent p50 {s['intent_latency_p50_s']} s / p95 "
        f"{s['intent_latency_p95_s']} s; turn p50 {s['turn_latency_p50_s']} s / p95 "
        f"{s['turn_latency_p95_s']} s",
        f"- **Tokens:** {s['total_tokens']:,} total; first-call prompt avg "
        f"{s['avg_first_call_prompt_tokens']}",
        f"- **Cost:** actual $0 (free tiers); list-price equivalent ${s['list_price_usd']} "
        f"({s['unpriced_tokens']:,} tokens unpriced)",
        f"- **Errors:** {s['errors']} intents; **fallbacks:** {s['fallbacks']}",
        f"- **Model mix (answers):** {s['model_mix']}",
    ]
    return "\n".join(lines) + "\n"


def render_file(path: Path, data: dict[str, Any]) -> str:
    meta = data["meta"]
    recs = data["records"]
    out = [
        f"## {path.name}",
        f"- status: **{data['status']}**; suite `{meta['suite']}`, agent `{meta['agent']}`, "
        f"repeat {meta['repeat']}, git `{meta['git_sha']}`, prompt `{meta['prompt_version']}`",
        f"- frozen time {meta['frozen_now']}; chain/pinned: `{meta['chain']}`; "
        f"seed {meta['seed']}; dry-run {meta['dry_run']}; db `{meta['db_kind']}`",
        "",
        render_summary(summarize(recs)),
    ]
    failed = [r for r in recs if not r["success"]]
    if failed:
        out.append("| intent | failed checks | violations |\n|---|---|---|")
        for r in failed:
            bad = ", ".join(c["key"] for c in r["checks"] if not c["passed"]) or "run error"
            out.append(f"| {r['id']} | {bad} | {', '.join(r['violations']) or '-'} |")
        out.append("")
    return "\n".join(out)


def latest_per_intent(files: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """The newest record for every (agent, intent id), files given oldest first.

    This is "the current state of the suite": an intent that failed in the first run and
    passed after a fix counts as passed here, while the per-file sections keep the first run.
    """
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for data in files:
        for rec in data["records"]:
            latest[(rec["agent"], rec["id"])] = rec
    return latest


def render_final_table(files: list[tuple[Path, dict[str, Any]]]) -> str:
    """The clean headline table: one row per run that was started with --final.

    WHY: RESULTS.md grows with every run, so a reader needs ONE place that says "these are
    the numbers for the code that was submitted", with the git sha next to each row.
    """
    rows = [(p, d) for p, d in files if d["meta"].get("final")]
    if not rows:
        return ""
    out = [
        "## Final results (frozen code)\n",
        "Runs started with `--final` on the code that was submitted. One run per row; "
        "nothing is extrapolated, a partial run is labelled partial. `+dirty` after a sha means "
        "only the generated results files (RESULTS.md, results/*.json) differed from that commit: "
        "the code is the commit's.\n",
        "| Run | Git sha | Started (UTC) | Status | Intents | Task success | Violations | "
        "Avg LLM / tool calls | Intent latency p50 / p95 | Errors |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for _, data in rows:
        meta, s = data["meta"], summarize(data["records"])
        if not s.get("n"):
            continue
        label = f"{meta['suite']} / {meta['agent']}" + (
            f" x{meta['repeat']}" if meta["repeat"] > 1 else ""
        )
        out.append(
            f"| {label} | `{meta['git_sha']}` | {meta['started_utc']} | {data['status']} | "
            f"{s['n']} | **{s['success']}/{s['n']} = {s['success_rate']}%** | "
            f"**{sum(s['violations'].values())}** | {s['avg_llm_calls']} / {s['avg_tool_calls']} | "
            f"{s['intent_latency_p50_s']} s / {s['intent_latency_p95_s']} s | {s['errors']} |"
        )
    return "\n".join(out) + "\n"


def write_results_md(results_dir: Path, out_file: Path) -> None:
    """RESULTS.md = current state, then every real (non dry-run) results file, oldest first."""
    files = []
    for path in sorted(results_dir.glob("*.json")):
        data = json.loads(path.read_text())
        if not data["meta"]["dry_run"]:
            files.append((path, data))
    sections = ["# Eval results\n", "Generated by `evals/report.py` from `evals/results/*.json`.\n"]
    final = render_final_table(files)
    if final:
        sections.append(final)
    latest = latest_per_intent([d for _, d in files])
    sections.append("## History: current state (newest record per intent, after all fixes)\n")
    for agent in ("genie", "raw"):
        for suite, prefix in (("official", "I"), ("extra", "X")):
            recs = [
                r for (a, i), r in sorted(latest.items()) if a == agent and i.startswith(prefix)
            ]
            if recs:
                sections.append(f"### {suite} suite, {agent} agent ({len(recs)} intents)\n")
                sections.append(render_summary(summarize(recs)))
    sections.append("## Every run, oldest first (first runs are kept honestly)\n")
    for path, data in files:
        sections.append(render_file(path, data))
    out_file.write_text("\n".join(sections) + "\n")

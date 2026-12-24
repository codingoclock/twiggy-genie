#!/usr/bin/env python3
"""Probe LLM providers: find candidate model ids and test a 2-step tool-call round trip.
Reads API keys from .env / environment. Prints no secrets. Uses ~2 requests per model."""

import json
import os
import time
import urllib.error
import urllib.request


def load_env(path=".env"):
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env()

PROVIDERS = {
    "groq": (
        "https://api.groq.com/openai/v1",
        "GROQ_API_KEY",
        lambda m: (
            any(x in m for x in ("gpt-oss-120b", "gpt-oss-20b", "qwen3")) and "safeguard" not in m
        ),
    ),
    "gemini": (
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "GEMINI_API_KEY",
        lambda m: (
            (
                "flash-lite" in m
                and ("3.5" in m or "3.1" in m)
                and not any(x in m for x in ("tts", "image", "audio"))
            )
            or "gemma-4" in m
        ),
    ),
    "openrouter": (
        "https://openrouter.ai/api/v1",
        "OPENROUTER_API_KEY",
        lambda m: (
            m.endswith(":free")
            and any(x in m for x in ("nemotron-3-ultra", "nemotron-3.5-super", "gemma-4"))
        ),
    ),
}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_restaurants",
            "description": (
                "Search restaurants in the user's city. Returns only dishes safe for the user."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "dish_query": {"type": "string"},
                    "max_price": {"type": "integer"},
                    "spice_min": {"type": "integer", "minimum": 0, "maximum": 5},
                    "veg_only": {"type": "boolean"},
                },
            },
        },
    }
]

BASE_MSGS = [
    {
        "role": "system",
        "content": "You are Genie, a food-ordering assistant. Use tools to find food. Be brief.",
    },
    {"role": "user", "content": "Find me something spicy and vegetarian under 300 rupees."},
]


def http(url, key, body=None):
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode() if body else None,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "twiggy-genie-probe/1.0",
        },
    )
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, json.load(r), int((time.time() - t) * 1000)
    except urllib.error.HTTPError as e:
        return (
            e.code,
            e.read().decode(errors="replace")[:160].replace("\n", " "),
            int((time.time() - t) * 1000),
        )
    except Exception as e:
        return 0, type(e).__name__, int((time.time() - t) * 1000)


def list_models(base, key, name):
    url = base + ("/models?supported_parameters=tools" if name == "openrouter" else "/models")
    code, data, _ = http(url, key)
    if code != 200:
        print(f"[{name}] list models failed: HTTP {code} {data}")
        return []
    return sorted({m["id"].removeprefix("models/") for m in data.get("data", [])})


def probe(base, key, model):
    body = {
        "model": model,
        "temperature": 0,
        "messages": BASE_MSGS,
        "tools": TOOLS,
        "tool_choice": "auto",
    }
    code, d, ms1 = http(base + "/chat/completions", key, body)
    if code != 200:
        return f"step1 HTTP {code}: {d}", "-", ms1, "-"
    msg = d["choices"][0]["message"]
    calls = msg.get("tool_calls") or []
    usage = (d.get("usage") or {}).get("prompt_tokens", "?")
    if not calls:
        return "NO TOOL CALL", "-", ms1, usage
    c = calls[0]
    step1 = f"OK {c['function']['name']}({c['function']['arguments'][:70]})"
    msgs = BASE_MSGS + [
        {"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls},
        {
            "role": "tool",
            "tool_call_id": c.get("id", "call_0"),
            "content": json.dumps(
                {
                    "restaurants": [
                        {
                            "id": "R025",
                            "name": "Spice Hub 25",
                            "matching_dishes": [
                                {
                                    "id": "D0612",
                                    "name": "Paneer Tikka",
                                    "price": 249,
                                    "spice_level": 4,
                                }
                            ],
                        }
                    ]
                }
            ),
        },
    ]
    code, d2, ms2 = http(
        base + "/chat/completions",
        key,
        {"model": model, "temperature": 0, "messages": msgs, "tools": TOOLS},
    )
    if code != 200:
        return step1, f"step2 HTTP {code}: {d2}", ms1 + ms2, usage
    text = (d2["choices"][0]["message"].get("content") or "").strip().replace("\n", " ")
    return step1, ("OK " + text[:70]) if text else "EMPTY REPLY", ms1 + ms2, usage


rows = []
for name, (base, env, pick) in PROVIDERS.items():
    key = os.environ.get(env, "")
    if not key:
        print(f"[{name}] {env} not set, skipping")
        continue
    models = [m for m in list_models(base, key, name) if pick(m)]
    print(f"[{name}] candidates: {models or 'none found'}")
    for m in models:
        rows.append((name, m, *probe(base, key, m)))
        time.sleep(7 if name == "groq" else 3)  # stay under per-minute limits

print(
    "\nPROVIDER | MODEL ID | STEP 1 (tool call) | STEP 2 (reply from tool result)"
    " | TOTAL ms | PROMPT TOKENS"
)
for r in rows:
    print(" | ".join(str(x) for x in r))

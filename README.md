# Twiggy Genie

Twiggy Genie is a food-ordering system built for India AI Open (Round 2). It has a commerce API
(restaurants, menus, carts, orders, an order-status simulator), a remote MCP server at `/mcp`
with bearer-token auth and eight tools, and "Genie", a streaming web chat agent that uses those
same tools. Stack: FastAPI, Neon Postgres, Vercel.

## Live link
https://twiggy-genie-sooty-mu.vercel.app (health: `/api/health`)

## Architecture
See [ARCHITECTURE.md](ARCHITECTURE.md) (coming).

## Setup
```bash
uv sync
cp .env.example .env            # then fill in values (never commit .env)
uv run python scripts/check_db.py
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000
```

## Env vars
| Name | Purpose |
|---|---|
| DATABASE_URL | Neon pooled connection (app) |
| MIGRATION_DATABASE_URL | Neon direct connection (Alembic) |
| SESSION_SECRET | Signs session cookies |
| SESSION_COOKIE_NAME, SESSION_MAX_AGE_HOURS | Session cookie settings |
| PUBLIC_BASE_URL | Public URL of the deployment |
| GROQ_/GEMINI_/OPENROUTER_ API_KEY, BASE_URL | LLM providers (from L4) |
| LLM_CHAIN, LLM_TEMPERATURE, LLM_MAX_TOOL_STEPS | LLM fallback order and limits |
| HOURS_POLICY, LAST_ORDER_BUFFER_MIN | Opening-hours rules |
| SIM_SPEED | Order-status simulator speed |
| CONFIRMATION_TTL_MIN, HIGH_VALUE_THRESHOLD | Order confirmation rules |
| ETA_SPEED_KMPH, ETA_ROAD_FACTOR, ETA_HANDOVER_MIN | Delivery ETA model |
| EVAL_TOKEN_TTL_HOURS, EVAL_TOKEN_RATE_LIMIT_PER_MIN | `/api/eval/token` limits |
| APP_ENV, LOG_LEVEL | Environment and logging |

## Test logins
Coming.

## How to get an MCP test token
Coming.

## Feature status
| ID | Status | ID | Status | ID | Status |
|---|---|---|---|---|---|
| M1 | planned | G1 | planned | Bonus | planned |
| M2 | planned | G2 | planned | | |
| M3 | planned | G3 | planned | | |
| M4 | planned | | | | |
| M5 | planned | | | | |
| M6 | planned | | | | |

## Evals
Coming.

## AI usage log
- 2026-12-21 (L0): Claude Code scaffolded the FastAPI project, Neon/Alembic setup, health endpoint,
  CI and pre-commit config; I reviewed the code and verified DB connectivity and tests.

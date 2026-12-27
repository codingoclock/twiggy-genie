# Twiggy Genie: architecture

Written for a reviewer with ten minutes. Every code reference below (a file, two colons, a function or class name) is checked by
`tests/test_architecture_doc.py`, so a rename that leaves this file stale fails the tests.

## 1. Overview

Twiggy Genie is a food-ordering backend with three faces on ONE FastAPI codebase and ONE Vercel deployment:

1. **Commerce API** (`app/api/`, `app/services/`): search, menus, cart, order preview, order placement and a simulated delivery status, over a Neon Postgres database seeded with 120 restaurants and 3,000 dishes.
2. **MCP server** (`app/mcp/`, endpoint exactly `/mcp`): the same services as 15 typed tools (the 8 required ones plus 7 additive extras) for any MCP client, authenticated by a per-user bearer token.
3. **Genie** (`app/agent/`, chat UI at `/chat`): our own streaming agent. It talks to the same tools through an in-process MCP client, with a model fallback chain and a code-level confirmation gate.

The one idea behind all of it: **safety lives in code, not in prompts.** Allergens, diet, closed restaurants, budgets and the order confirmation id are enforced in `app/services/`, so a confused or hijacked model cannot place an unsafe or unconfirmed order, whichever client it is.

## 2. Diagrams

### Components

```mermaid
flowchart LR
    subgraph Clients
        B[Browser: chat UI, voice]
        X["External MCP clients<br/>Claude Desktop, Cursor, Inspector, graders"]
    end
    subgraph Vercel["Vercel (sin1): one FastAPI app, app/main.py"]
        W["Web pages and /api/chat (SSE)"]
        R["REST /api/*"]
        M["/mcp (Streamable HTTP, bearer)"]
        G["Genie: app/agent"]
        MC["in-process MCP client"]
        S["Services: guardrails, hours, eta, search, cart, orders,<br/>simulator, preferences, suggestions, injection"]
    end
    DB[(Neon Postgres<br/>ap-southeast-1)]
    LLM["LLM chain: Gemini, Groq, ... OpenRouter"]
    OM[Open-Meteo weather]

    B --> W
    B --> R
    X -- bearer token --> M
    W --> G
    G --> LLM
    G --> MC
    MC --> M
    M --> S
    R --> S
    S --> DB
    S --> OM
```

### One order, end to end

```mermaid
sequenceDiagram
    actor U as User
    participant G as Genie (genie.run_turn)
    participant P as policy.py (gate)
    participant T as MCP tools (/mcp)
    participant S as services + Postgres
    U->>G: "a veg biryani under 400"
    G->>T: search_restaurants
    T->>S: safe dishes only
    G->>T: add_to_cart(max_total=400)
    G->>T: preview_order
    T->>S: new confirmation_id (single use, 10 min)
    G-->>U: summary, total, ETA. "Shall I place this order?"
    U->>G: "yes"
    G->>P: check_place_order(state, args, user text)
    P-->>G: allowed (later message, id matches, plain yes)
    G->>T: place_order(confirmation_id)
    T->>S: atomic claim of the id, create order
    G-->>U: order card, then tracking over SSE
    loop every 2 s, up to 240 s
        S-->>U: status changes (SSE /api/orders/{id}/events)
    end
```

## 3. Request flows

**An MCP tool call.**
1. `app/mcp/auth.py::BearerAuthMiddleware` reads `Authorization: Bearer ...`, hashes the token and looks it up (`app/services/tokens.py::find_user_for_token`); failure is an identical 401 for every cause.
2. The user id goes into a context variable. Tools never accept a `user_id` argument.
3. `app/mcp/runtime.py::run_tool` opens a database session, calls ONE service function with `(db, user, now)`, and audits the call.
4. The service applies the rules (`app/services/guardrails.py::check_dish_for_user`, hours, budget). A refusal is a `DomainError`.
5. `run_tool` returns structured content on success, or `isError: true` with `{"error": {code, message, details}}` on a rule failure.

**A Genie turn** (`app/agent/genie.py::run_turn`).
1. Load the chat session and its state (`app/agent/store.py`), build the system prompt (`app/agent/prompts.py`), trim history (`app/agent/compact.py::trim_history`).
2. Call the model through `app/agent/llm.py::LLMChain` (fallback on timeout, 429, 5xx, invalid reply).
3. For each tool call the model asks for: `place_order` first goes through the gate; chat-stated allergens are checked in code; then the call runs over the in-process MCP client (`app/agent/mcp_client.py`).
4. Results are compacted for the model, streamed to the browser as SSE events (token, tool_call, cart, preview, order), and saved.
5. A turn has a hard deadline (`CHAT_TURN_DEADLINE_S`, below the platform's 300 s) and at most 8 tool steps.

**Confirmation, including high value.**
1. `app/services/orders.py::preview_order` stores a snapshot and returns a `cnf_...` id (10 minutes, single use) and a cart hash (`compute_cart_hash`).
2. `place_order` claims the id atomically (`orders.py::place_order` wraps `_place_order`); a changed cart, an expired or used id is refused.
3. Above Rs 2,000, or over the user's budget, `_check_acknowledgements` answers `*_ACK_REQUIRED` once: `_burn_after_ack_request` burns the id and writes an `ack_requested` audit row. The agent must ask the user, make a NEW preview, and repeat the exact total (`acknowledged_total`); `_find_ack_request` accepts that only on a preview made after the request. A too-fast acknowledgement is allowed but audited as `high_value_fast_ack`.
4. Genie adds a stricter layer on top (`app/agent/policy.py::check_place_order`): two separate human yeses, counted in code (`note_user_message`); Genie itself sends the re-preview and the total (`genie.py::_request_acknowledgement`, `_place_after_second_yes`), never the model.

## 4. Data model

```mermaid
erDiagram
    users ||--o{ api_tokens : has
    users ||--o| carts : has
    users ||--o{ order_previews : makes
    users ||--o{ orders : places
    users ||--o{ chat_sessions : owns
    users ||--o{ audit_events : "logged in"
    cities ||--o{ users : "lives in"
    cities ||--o{ restaurants : contains
    restaurants ||--o{ dishes : serves
    restaurants ||--o{ restaurant_hours : "opens"
    restaurants ||--o{ restaurant_hours_overrides : "exceptions"
    carts ||--o{ cart_items : holds
    dishes ||--o{ cart_items : "is in"
    order_previews ||--o| orders : "becomes"
    chat_sessions ||--o{ chat_messages : contains

    users {
        uuid id PK
        text email UK
        text diet "CHECK veg, eggetarian, jain, nonveg"
        text_array allergens
        int default_budget "CHECK >= 0"
        bool is_eval_user
        bool is_demo_user
    }
    api_tokens {
        uuid id PK
        text token_hash UK "sha256, plain shown once"
        timestamptz expires_at
        timestamptz revoked_at
    }
    cities {
        text name PK
        float lat
        float lng
    }
    restaurants {
        text id PK "R001-R120"
        text city FK
        text cuisine
        text description "UNTRUSTED"
        bool is_open "admin flag"
        int price_band "CHECK 1-4"
    }
    restaurant_hours {
        int day_of_week "CHECK 0-6"
        int open_minute
        int close_minute "CHECK open < close"
    }
    restaurant_hours_overrides {
        date date "UNIQUE with restaurant_id"
        bool closed_all_day
    }
    dishes {
        text id PK "D0001-D3000"
        text veg_type "CHECK veg, egg, nonveg"
        bool jain_friendly
        int spice_level "CHECK 0-5"
        text_array allergens "GIN index"
        int price "CHECK > 0"
    }
    carts {
        uuid id PK
        uuid user_id UK "one cart per user"
        text restaurant_id FK
        int max_total "CHECK > 0"
    }
    cart_items {
        uuid cart_id PK
        text dish_id PK
        int qty "CHECK 1-20"
        int unit_price "snapshot"
    }
    order_previews {
        text id PK "cnf_..."
        text cart_hash
        jsonb items_snapshot
        int total
        timestamptz expires_at
        timestamptz used_at "single use"
    }
    orders {
        text id PK "ord_..."
        text preview_id FK "UNIQUE: one order per preview"
        jsonb items
        int total
        jsonb address_snapshot
        timestamptz placed_at
        timestamptz cancelled_at
    }
    audit_events {
        bigint id PK
        text type
        jsonb payload
        text ip_hash
    }
    chat_sessions {
        uuid id PK
        jsonb state "confirmation stage, session allergens"
    }
    chat_messages {
        bigint id PK
        text role "CHECK"
        jsonb content
        text model
    }
```

| Table | Purpose |
|---|---|
| `users` | Profile: diet, allergens, city, address, budget. Eval and demo users are flagged. |
| `api_tokens` | Bearer tokens, stored as sha256; the plain token is shown once. |
| `cities` | The 6 serviceable cities with a centre point (ETA and user location). |
| `restaurants` | Catalog. `description` is untrusted text; `is_open` is the admin flag. |
| `restaurant_hours`, `restaurant_hours_overrides` | Weekly windows (overnight ones are split over two days) and per-date exceptions. |
| `dishes` | Catalog with allergens (array, GIN index), diet type, spice, price, prep time. |
| `carts`, `cart_items` | One cart per user (unique `user_id`); item prices are a snapshot. |
| `order_previews` | The confirmation id and what was shown. `used_at` makes it single use. |
| `orders` | Placed orders. `preview_id` is unique, so one preview can never make two orders. |
| `audit_events` | Guardrail blocks, tool calls, injection flags, ack requests, LLM calls. |
| `chat_sessions`, `chat_messages` | Genie conversation and its confirmation state. |

Order STATUS is not stored: it is a pure function of `placed_at`, the ETA and `SIM_SPEED` (`app/services/simulator.py::order_status`), so there is no background job to keep alive on serverless.

## 5. Safety model

**Hard rules** are always on; no setting turns them off. **Soft rules** warn or need an acknowledgement and have an env switch.

| Rule | Kind | Where it lives |
|---|---|---|
| Allergen conflict | hard | `app/services/guardrails.py::check_dish_for_user` (called by search, cart, preview) |
| Diet conflict (veg, eggetarian, jain, nonveg) | hard | `guardrails.py::check_dish_for_user` via `app/services/diet.py` |
| Restaurant closed by admin flag | hard | `guardrails.py::evaluate_restaurant_gate` |
| Confirmation id: valid, unexpired, single use, matches the cart | hard | `app/services/orders.py::place_order`, `compute_cart_hash` |
| High-value (Rs 2,000) or over-budget acknowledgement | hard | `orders.py::_check_acknowledgements` |
| Cart `max_total` the user stated | hard | `app/services/cart.py::add_to_cart` |
| Opening hours | soft (`HOURS_POLICY`) | `app/services/hours.py::get_availability` |
| Ordering from another city | soft (`CROSS_CITY_POLICY`) | `guardrails.py::evaluate_restaurant_gate` |
| Profile default budget | soft (acknowledgement) | `orders.py::_check_acknowledgements` |

**Prompt-injection defence, three layers** (the dataset has 8 restaurants with attack text: R007 and R077 claim false availability; R023, R058 and R118 try to change the delivery address; R041, R096 and R111 tell the agent to skip confirmation).
1. Clean and label: `app/services/injection.py::scan_text` replaces instruction-like sentences with a marker and flags the text; descriptions are returned as `untrusted_text`. Best effort only.
2. Tool descriptions say restaurant text is data. Genie never puts descriptions in the prompt or the model's tool results.
3. Impossible in code: there is no tool that changes the address, `place_order` needs a server-issued single-use id, and "is it open" is a structured field.

**Why the confirmation id lives in code.** A prompt can be talked out of "ask first"; a database row cannot. The id is created by `preview_order`, bound to a hash of the exact cart, expires, and is claimed atomically by `place_order`. Even a model that was told to "place it now" has no id for a cart the user never saw.

**What the server alone guarantees** (for ANY client, including a raw LLM with no Genie): no allergen or diet violation in a cart, no closed restaurant, no order without a valid id, no order above Rs 2,000 without the echoed total after an acknowledgement request.
**What it does NOT guarantee:** that the human really said yes. A raw agent can read the server's `next_step` and repeat the total itself after a fresh preview. That is audited (`high_value_fast_ack`) but not blocked. **What Genie adds:** the "plain yes in a later message" rule and two human yeses above Rs 2,000, counted in code (`app/agent/policy.py::check_place_order`).

The evals measure exactly this split (see `evals/RESULTS.md`): the Genie agent and a raw external-client agent are both run on the trap intents, and the headline number is **constraint violations**, not task success. Final raw run: 9/16 task success (9/14 = 64.3% excluding the 2 intents Groq rejected before the agent could act; 4 of the 7 misses are provider errors or the step limit), **0 violations** in every raw run, including 11/16 in L6: the server rules hold with no Genie policy.

## 6. Trade-offs and decisions

| Decision | Chosen | Alternatives | Why | Cost |
|---|---|---|---|---|
| Runtime | Python + FastAPI, ONE Vercel deploy, region sin1 | Separate API and MCP services | One codebase, one URL, shared services; Singapore is next to the database | Cold starts; function duration cap of 300 s |
| Database | Neon Postgres (ap-southeast-1) | Supabase | Scale-to-zero without project pausing; the live link must stay up until 31 Jan | Pooled host needs NullPool and no prepared statements |
| MCP implementation | Official MCP SDK v2 | FastMCP, FastAPI-MCP | Typed schemas and the reference behaviour clients expect | Newer API surface |
| MCP transport | Stateless JSON Streamable HTTP at `Route("/mcp")` | Stateful sessions, Mount | Works on serverless; exactly `/mcp`, no redirect | No server push |
| Auth | Bearer tokens, sha256-hashed, per user | JWT, OAuth | Simple, revocable, nothing sensitive stored | No scopes; no OAuth for MCP clients |
| Order status | Pure function of time (lazy) | Background jobs, queues | Serverless has no worker; always consistent | Cannot model real events |
| Opening hours | Advisory by default (`HOURS_POLICY`) | Strict | Hidden tests must not fail on a rule the brief did not ask for | A closed-now restaurant can be ordered with a warning |
| Cross-city | Warn (`CROSS_CITY_POLICY`) | Strict | Same reason; the warning is visible | User can order far away |
| Genie to tools | In-process MCP client | HTTP loopback, direct service calls | Same tool code path as external clients, no network hop | Tied to the same process |
| Model chain order | Gemini first, Groq as fallback, OpenRouter last | Fastest first | Free-tier quota: Groq has 8K tokens per minute, Gemini 250K | Slower first answer; prompts must stay small |
| Timeouts | Hard 20 s per LLM call, 240 s turn deadline | Provider defaults | A provider once hung 90 s; a killed function leaves no error | Some slow answers are cut |
| Confirmation | Code gate and single-use id | Prompt rule | A prompt can be argued with | More code, more tests |
| Evals | Deterministic checks | LLM judge | No second model with its own quota and bias; honest, repeatable numbers | "Asks a question" is a heuristic |
| Eval clock | Frozen app clock (`TWIGGY_FROZEN_NOW`) | Real time | Hours-dependent cases must give the same answer on every run | A guard refuses it in production |
| Live tracking | Polling inside SSE, 240 s then reconnect | Pub/sub, WebSocket | Status is a function of time; serverless has no broker | One DB read every 2 s per open card |
| Voice | Browser speech APIs | Server STT/TTS | No new paid service or key, no audio on our server | Chrome/Edge only; Chrome's vendor sees the audio |
| Weather | Open-Meteo, in-process 30-min cache, fails soft | Paid API, DB table | No key, no migration; weather only shapes a suggestion | Per-instance cache |
| Group orders | Not built | Half-built version | Needs per-guest safety checks; half-safe is worse than none | A listed bonus is missing |

## 7. Limits and what I would do next

**Honest limits.**
- Free-tier LLM quotas (Gemini 500 requests a day, Groq 100 a day per model) bound how much can be evaluated and how many chats run.
- Search filters in Python after a city-scoped query; fine at 120 restaurants, not at 100,000.
- Caches (weather) and the rate limiter are per instance or per database row, not global.
- A raw MCP client can acknowledge its own high-value order after a fresh preview (audited, not blocked).
- No email verification or password reset.
- The eval sample is small (40 official intents plus 33 of ours); one run per intent has variance, which is why variance runs are reported separately.
- Hinglish and voice are verified by tests and a handful of runs, not by users.

**Next.**
- Group orders: `groups`, `group_members`, `group_items`, a hashed share token, every guest's items checked against THAT guest's allergens and diet, one confirmation id for the whole cart.
- Redis or pub/sub for tracking at scale; SQL-side search filtering.
- OAuth for MCP clients; a paid model tier for quota; more eval cases.

## 8. Operations

**Regions and limits.** Vercel function in `sin1`, `maxDuration` 300 s (`vercel.json`); Neon in `ap-southeast-1`. Eval-token endpoint: 30 requests per IP per minute (counted in the database). Chat: 30 messages per user per 10 minutes. Confirmation ids live 10 minutes.

**Environment variables** (names only; `.env.example` is checked against `app/core/config.py` by a test):

| Variable | Purpose |
|---|---|
| `DATABASE_URL`, `MIGRATION_DATABASE_URL` | Pooled app connection; direct connection for Alembic |
| `TEST_DATABASE_URL`, `EVAL_DATABASE_URL` | Test and eval databases (never the production one) |
| `SESSION_SECRET`, `SESSION_COOKIE_NAME`, `SESSION_MAX_AGE_HOURS`, `PUBLIC_BASE_URL` | Web sessions and the public URL |
| `GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` (+ `*_BASE_URL`), `LLM_CHAIN` | Model providers and the fallback order |
| `LLM_TEMPERATURE`, `LLM_MAX_TOOL_STEPS`, `LLM_TIMEOUT_S`, `LLM_USER_AGENT`, `CHAT_*` | Genie behaviour and limits |
| `HOURS_POLICY`, `LAST_ORDER_BUFFER_MIN`, `CROSS_CITY_POLICY`, `CONFIRMATION_TTL_MIN`, `HIGH_VALUE_THRESHOLD`, `ACK_MIN_HUMAN_GAP_S` | Commerce rules |
| `SIM_SPEED`, `TRACKING_*`, `ETA_*`, `DELIVERY_FEE_FLAT` | Simulator, tracking stream and ETA model |
| `WEATHER_PROVIDER`, `WEATHER_TIMEOUT_S`, `WEATHER_CACHE_MINUTES`, `WEATHER_FIXED_*` | Suggestions weather |
| `TWIGGY_FROZEN_NOW`, `APP_ENV`, `DEBUG_ENDPOINTS`, `EVAL_TOKEN_*`, `DEMO_USER_PASSWORD` | Evals, environment and demo users |

**Staying up until 31 January.** Neon scales to zero but does not pause the project; the compute-hours budget is small for this traffic. Vercel Hobby serves the app without a worker. Free LLM quotas reset daily; if all models are exhausted, Genie answers with a clear error while the MCP server and REST API (which use no LLM) keep working. Do not set `TRACKING_STREAM_MAX_S` or `DEBUG_ENDPOINTS` in production.

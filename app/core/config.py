"""Application settings.

WHY pydantic-settings: every env var is typed and validated once at startup,
so the rest of the code never calls os.environ directly. Variable names mirror
.env.example exactly (case-insensitive match).
"""

from datetime import datetime
from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # extra="ignore": platform env vars (e.g. VERCEL_*) must not break startup.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Database (Neon). Pooled host for the app, direct host for migrations.
    database_url: str = ""
    migration_database_url: str = ""

    # Test database (a Neon branch named 'test'; never the production branch)
    test_database_url: str = ""

    # Auth
    session_secret: str = ""
    session_cookie_name: str = "twiggy_session"
    session_max_age_hours: int = 168

    # Public URL
    public_base_url: str = "http://localhost:8000"

    # LLM providers
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    llm_chain: str = ""
    llm_temperature: float = 0
    llm_max_tool_steps: int = 8
    llm_timeout_s: float = 20  # HARD per-call limit: the probe saw a 90 s hang
    llm_user_agent: str = "twiggy-genie/1.0"  # Groq sits behind Cloudflare, which blocks bare UAs

    # Genie chat
    chat_history_max_messages: int = 12
    chat_rate_limit_per_10min: int = 30
    # App-level turn budget in seconds: finish a turn BEFORE the platform kills the function
    # (Vercel's max duration is 300 s). A killed function leaves no error at all.
    chat_turn_deadline_s: float = 240

    # Debug-only endpoints (stream test). Off unless explicitly enabled; they 404 otherwise.
    debug_endpoints: bool = False

    # Commerce rules
    hours_policy: str = "advisory"  # advisory | strict
    last_order_buffer_min: int = 15
    sim_speed: float = 6  # simulated minutes per real minute
    confirmation_ttl_min: int = 10
    high_value_threshold: int = 2000
    # place_order accepted within this many seconds of an *_ACK_REQUIRED reply is flagged as a
    # probable self-acknowledgement (audited, never blocked: we measure before we block).
    ack_min_human_gap_s: int = 4

    # Weather for suggestions (L7). open_meteo = free API, no key; fixed = a constant (evals,
    # tests); off = never ask. Any failure just means "no weather", never an error.
    weather_provider: str = "open_meteo"  # open_meteo | fixed | off
    weather_timeout_s: float = 3
    weather_cache_minutes: int = 30
    weather_fixed_temp_c: float = 24
    weather_fixed_code: int = 61  # WMO code 61 = slight rain

    # Live order tracking (SSE): how often a stream re-reads the status, and how long one
    # stream lives before it asks the browser to reconnect (serverless functions are capped).
    tracking_poll_s: float = 2
    tracking_stream_max_s: float = 240
    tracking_ping_s: float = 10
    delivery_fee_flat: int = 25
    cross_city_policy: str = "warn"  # warn | strict
    cart_max_qty_per_item: int = 20
    search_default_limit: int = 10

    # ETA model
    eta_speed_kmph: float = 30
    eta_road_factor: float = 1.3
    eta_handover_min: int = 3

    # Eval token endpoint
    eval_token_ttl_hours: int = 24
    eval_token_rate_limit_per_min: int = 30

    # Seeding: password for the 3 demo users (blank = skip them)
    demo_user_password: str = ""
    # Public sandbox password for the demo accounts; shown on the landing and login pages.
    # Must equal DEMO_USER_PASSWORD. Blank = the pages say "see the README" and hide the
    # one-click login buttons.
    public_demo_password: str = ""

    # Misc
    app_env: str = "development"
    log_level: str = "INFO"

    # Evals only: freeze the app clock (ISO time with offset). Refused in production.
    twiggy_frozen_now: str = ""

    # Evals use their OWN database (a Neon branch), never DATABASE_URL.
    eval_database_url: str = ""

    @model_validator(mode="after")
    def _no_frozen_clock_in_production(self) -> "Settings":
        """A frozen clock on a live site would break hours, expiry and order status."""
        if self.twiggy_frozen_now:
            if self.app_env == "production":
                raise ValueError("TWIGGY_FROZEN_NOW is not allowed when APP_ENV=production")
            datetime.fromisoformat(self.twiggy_frozen_now)  # fail at startup on a typo
        return self


@lru_cache
def get_settings() -> Settings:
    """Cached so .env is parsed once per process."""
    return Settings()

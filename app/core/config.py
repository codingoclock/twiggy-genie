"""Application settings.

WHY pydantic-settings: every env var is typed and validated once at startup,
so the rest of the code never calls os.environ directly. Variable names mirror
.env.example exactly (case-insensitive match).
"""

from functools import lru_cache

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

    # Misc
    app_env: str = "development"
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    """Cached so .env is parsed once per process."""
    return Settings()

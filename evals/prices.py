"""List-price EQUIVALENT of the tokens an eval used, in USD.

Actual cost is $0: every call goes through a free tier. This table answers "what would the
same run cost at the providers' paid list prices?". A model whose price we could not read
from an official page is None and is EXCLUDED from the total (and counted as unpriced); we
never guess.

USD per 1,000,000 tokens (input, output). Read on 2026-12-24:
  Gemini : https://aistudio.google.com/docs/pricing (redirect of
           https://ai.google.dev/gemini-api/docs/pricing), standard paid tier, text input.
  Groq   : https://console.groq.com/docs/models (qwen3.8-27b is listed as a PREVIEW model).
  OpenRouter nemotron ":free" variant: the model page says "Free" (0 / 0).
  gemini-3.1-flash-lite-preview: not listed on the pricing page -> None.
"""

PRICES: dict[str, tuple[float, float] | None] = {
    "gemini:gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini:gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini:gemini-3.1-flash-lite-preview": None,
    "groq:openai/gpt-oss-120b": (0.33, 0.71),
    "groq:qwen/qwen3.8-27b": (0.80, 4.00),
    "groq:openai/gpt-oss-20b": (0.17, 0.36),
    "openrouter:nvidia/nemotron-3.5-super-vl:free": (0.0, 0.0),
}

# Free-tier requests per day per model (from the L5 brief). Gemini's flash-lite models share
# one pool, Groq's are per model.
DAILY_LIMITS: dict[str, int] = {
    "gemini:gemini-3.5-flash-lite": 500,
    "gemini:gemini-3.1-flash-lite-preview": 500,
    "gemini:gemini-3.1-flash-lite": 500,
    "groq:openai/gpt-oss-120b": 100,
    "groq:qwen/qwen3.8-27b": 100,
    "groq:openai/gpt-oss-20b": 100,
    "openrouter:nvidia/nemotron-3.5-super-vl:free": 50,
}


def price_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float | None:
    """List-price equivalent for one call's tokens, or None when the price is unknown."""
    price = PRICES.get(model)
    if price is None:
        return None
    return (prompt_tokens * price[0] + completion_tokens * price[1]) / 1_000_000

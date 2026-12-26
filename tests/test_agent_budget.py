"""The first LLM call must fit Groq's 8,000-tokens-per-minute free limit with room to spare."""

from datetime import timedelta

from app.agent import prompts
from app.agent.llm import estimate_tokens
from app.agent.mcp_client import McpToolClient
from app.services.tokens import create_token
from tests.conftest import FROZEN_NOW
from tests.helpers import make_user

FIRST_CALL_BUDGET = 3500


def test_first_call_prompt_fits_the_token_budget(db, agent_env) -> None:
    user = make_user(db, allergens=["peanut", "shellfish"], default_budget=500)
    plain, _ = create_token(db, user.id, "t", FROZEN_NOW, FROZEN_NOW + timedelta(hours=1))
    db.commit()
    with McpToolClient(plain) as mcp:
        tools = mcp.list_tools()
    assert {t["function"]["name"] for t in tools} >= {"search_restaurants", "place_order"}
    system = prompts.build_system(
        {
            "diet": "veg",
            "allergens": ["peanut", "shellfish"],
            "city": "Bengaluru",
            "default_budget": 500,
        },
        {"items": []},
        {"stage": "awaiting_confirmation", "confirmation_id": "cnf_" + "x" * 22, "total": 205},
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": "something spicy"},
    ]
    used = estimate_tokens(messages, tools)
    assert used <= FIRST_CALL_BUDGET
    assert used <= 3300, f"{used} tokens: L8.1 keeps headroom under the 3,500 limit"


def test_tool_schemas_keep_their_safety_descriptions_but_lose_noise(db, agent_env) -> None:
    user = make_user(db)
    plain, _ = create_token(db, user.id, "t", FROZEN_NOW, FROZEN_NOW + timedelta(hours=1))
    db.commit()
    with McpToolClient(plain) as mcp:
        listed = mcp.list_tools()
    tools = {t["function"]["name"]: t["function"] for t in listed}
    assert len(tools) == 14  # get_usual is hidden: the USUAL prompt line covers it
    assert "explicitly said yes" in tools["place_order"]["description"]
    # Genie's model never acknowledges anything: those parameters are hidden from it
    assert set(tools["place_order"]["parameters"]["properties"]) == {"confirmation_id"}
    assert "untrusted" in tools["search_restaurants"]["description"]
    noise = str(tools["search_restaurants"]["parameters"])
    assert "'title'" not in noise and "anyOf" not in noise and "'default'" not in noise
    assert tools["search_restaurants"]["parameters"]["properties"]["spice_min"]["type"] == "integer"

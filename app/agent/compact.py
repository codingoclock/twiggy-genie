"""Shrink tool results before they go back to the LLM, and trim chat history.

WHY: the free Groq models allow only 8,000 tokens per MINUTE, and every LLM call re-sends
the whole conversation. Raw tool results (10 restaurants x 3 dishes with ratings, ETAs,
availability objects, descriptions) are far bigger than the model needs. We keep what it
must reason about: ids, names, prices, totals, error codes and messages, warnings.

Restaurant DESCRIPTIONS are dropped entirely. They are untrusted text (some contain
injected instructions); the model does not need them to order food, and text that never
reaches the model cannot manipulate it. (The MCP layer already cleans them for external
clients, this is a second wall.)
"""

import json
from typing import Any

MAX_RESTAURANTS = 3  # best_matches carries the decision; these give context
MAX_DISHES_PER_RESTAURANT = 3
MAX_MENU_DISHES = 12
MAX_HIDDEN_NAMES = 6
MAX_RESULT_CHARS = 6000  # last-resort cap on any result


def _line(line: dict[str, Any]) -> dict[str, Any]:
    out = {"dish_id": line["dish_id"], "name": line["name"], "qty": line["qty"]}
    out["line_total"] = line["line_total"]
    return out


def _cart(d: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "restaurant": d.get("restaurant_name"),
        "restaurant_id": d.get("restaurant_id"),
        "items": [_line(x) for x in d.get("items", [])],
        "subtotal": d.get("subtotal"),
        "delivery_fee": d.get("delivery_fee"),
        "total": d.get("total"),
        "eta_minutes": d.get("eta_minutes"),
        "max_total": d.get("max_total"),
        "orderable": d.get("is_orderable"),
    }
    if d.get("warnings"):
        out["warnings"] = d["warnings"]
    return out


def _search(d: dict[str, Any]) -> dict[str, Any]:
    restaurants = []
    for r in d.get("restaurants", [])[:MAX_RESTAURANTS]:
        restaurants.append(
            {
                "id": r["id"],
                "name": r["name"],
                "cuisine": r["cuisine"],
                "rating": r["rating"],
                "eta_minutes": r["eta_minutes"],
                "orderable": r["orderable"],
                "state": r["availability"]["state"],
                "dishes": [
                    {
                        "id": x["id"],
                        "name": x["name"],
                        "price": x["price"],
                        "veg": x["veg_type"],
                        "spice": x["spice_level"],
                        "eta": x["eta_minutes"],
                    }
                    for x in r["matching_dishes"][:MAX_DISHES_PER_RESTAURANT]
                ],
                "hidden_unsafe": r["hidden_unsafe_count"],
                **({"warnings": r["warnings"]} if r.get("warnings") else {}),
            }
        )
    best = [
        {
            "dish_id": b["dish_id"],
            "name": b["name"],
            "restaurant": b["restaurant"],
            "restaurant_id": b["restaurant_id"],
            "price": b["price"],
            "eta": b["eta_minutes"],
            "spice": b["spice_level"],
            "orderable": b["orderable"],
        }
        for b in d.get("best_matches", [])
    ]
    out: dict[str, Any] = {
        "best_matches": best,
        "restaurants": restaurants,
        "total_matches": d.get("total_matches"),
        "filters": d.get("applied_filters"),
    }
    for key in ("notes", "warnings"):
        if d.get(key):
            out[key] = d[key]
    return out


def _menu(d: dict[str, Any]) -> dict[str, Any]:
    dishes = d.get("dishes", [])
    out: dict[str, Any] = {
        "restaurant_id": d["restaurant_id"],
        "name": d["name"],
        "orderable": d["orderable"],
        "state": d["availability"]["state"],
        "dishes": [
            {
                "id": x["id"],
                "name": x["name"],
                "price": x["price"],
                "veg": x["veg_type"],
                "spice": x["spice_level"],
            }
            for x in dishes[:MAX_MENU_DISHES]
        ],
        "more_dishes": max(0, len(dishes) - MAX_MENU_DISHES),
        "hidden_for_safety": [
            {"name": h["name"], "reason": h["reason"]}
            for h in d.get("hidden_for_your_safety", [])[:MAX_HIDDEN_NAMES]
        ],
        "hidden_count": d.get("hidden_count", 0),
    }
    for key in ("notes", "warnings"):
        if d.get(key):
            out[key] = d[key]
    return out


def _preview(d: dict[str, Any]) -> dict[str, Any]:
    return {
        "confirmation_id": d["confirmation_id"],
        "restaurant": d["restaurant_name"],
        "items": [_line(x) for x in d["items"]],
        "subtotal": d["subtotal"],
        "delivery_fee": d["delivery_fee"],
        "total": d["total"],
        "eta_minutes": d["eta_minutes"],
        "delivery_address": d["delivery_address"],
        "warnings": d.get("warnings", []),
        "requires_acknowledgement": d.get("requires_acknowledgement", []),
    }


def _order(d: dict[str, Any]) -> dict[str, Any]:
    out = {
        "order_id": d["order_id"],
        "restaurant": d["restaurant_name"],
        "status": d["status"],
        "items": [_line(x) for x in d["items"]],
        "total": d["total"],
        "eta_minutes_remaining": d["eta_minutes_remaining"],
    }
    if d.get("warnings"):
        out["warnings"] = d["warnings"]
    return out


def compact_result(tool: str, ok: bool, data: dict[str, Any]) -> str:
    """Tool result -> the compact JSON string the LLM sees."""
    if not ok:
        err = data.get("error", {})
        body: dict[str, Any] = {"error": {"code": err.get("code"), "message": err.get("message")}}
        details = err.get("details")
        if details and len(json.dumps(details)) < 300:
            body["error"]["details"] = details
    elif tool == "search_restaurants":
        body = _search(data)
    elif tool == "get_menu":
        body = _menu(data)
    elif tool in ("view_cart", "add_to_cart", "update_cart_item", "clear_cart"):
        body = _cart(data)
    elif tool == "preview_order":
        body = _preview(data)
    elif tool in ("place_order", "track_order", "cancel_order"):
        body = _order(data)
    elif tool == "list_orders":
        body = {"orders": [_order(o) for o in data.get("orders", [])[:5]]}
    else:  # get_profile and anything new: keep it, it is small
        body = data
    text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return text[:MAX_RESULT_CHARS]


def summarize_result(tool: str, ok: bool, data: dict[str, Any]) -> str:
    """A few words for the UI's tool-trace chip (never contains restaurant descriptions)."""
    if not ok:
        err = data.get("error", {})
        return str(err.get("message", "failed"))[:140]
    if tool == "search_restaurants":
        return f"{len(data.get('restaurants', []))} restaurants"
    if tool == "get_menu":
        return f"{len(data.get('dishes', []))} dishes, {data.get('hidden_count', 0)} hidden"
    if tool in ("view_cart", "add_to_cart", "update_cart_item", "clear_cart"):
        n = sum(x["qty"] for x in data.get("items", []))
        return f"cart: {n} item(s), ₹{data.get('total')}"
    if tool == "preview_order":
        return f"preview total ₹{data.get('total')}"
    if tool in ("place_order", "track_order", "cancel_order"):
        return f"{data.get('order_id', '')[:12]} {data.get('status')}"
    if tool == "list_orders":
        return f"{len(data.get('orders', []))} orders"
    return "ok"


def trim_history(messages: list[dict[str, Any]], max_messages: int) -> list[dict[str, Any]]:
    """Keep the last `max_messages`, but never start in the middle of a tool exchange.

    An assistant message with tool_calls must be followed by ITS tool results, and a tool
    result is meaningless without its call: providers reject a history that splits them.
    So after cutting, drop leading messages until the first one is a plain user message.
    """
    kept = messages[-max_messages:] if max_messages > 0 else []
    while kept and kept[0]["role"] != "user":
        kept = kept[1:]
    return kept


OLD_RESULT_CHARS = 500


def shrink_old_results(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cut long tool results that belong to EARLIER turns (before the newest user message).

    A search or menu result is only needed while the model is choosing; once the user has
    moved on, the cart line and the pending-preview line in the system prompt carry the
    state that matters. Without this a chat of three turns re-sends three full searches on
    every call and blows through Groq's 8,000 tokens per minute.
    """
    last_user = max((i for i, m in enumerate(messages) if m["role"] == "user"), default=-1)
    out = []
    for i, m in enumerate(messages):
        if i < last_user and m["role"] == "tool" and len(m["content"]) > OLD_RESULT_CHARS:
            m = {**m, "content": m["content"][:OLD_RESULT_CHARS] + "...(older result trimmed)"}
        out.append(m)
    return out

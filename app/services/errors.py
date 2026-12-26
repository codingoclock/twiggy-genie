"""Domain errors. Every message says what happened AND what to do next, in plain
words an LLM can relay to the user. REST turns these into JSON; MCP (L3) will too.

Anything that belongs to ANOTHER user is reported as *_NOT_FOUND (404), never 403,
so callers can't learn that someone else's id exists.
"""

from typing import Any

STATUS = {
    "RESTAURANT_NOT_FOUND": 404,
    "DISH_NOT_FOUND": 404,
    "ORDER_NOT_FOUND": 404,
    "CONFIRMATION_INVALID": 404,
    "RESTAURANT_CLOSED": 409,
    "RESTAURANT_OUTSIDE_HOURS": 409,
    "ALLERGEN_CONFLICT": 422,
    "DIET_CONFLICT": 422,
    "CROSS_CITY_NOT_ALLOWED": 409,
    "CART_RESTAURANT_MISMATCH": 409,
    "CART_EMPTY": 409,
    "QTY_INVALID": 422,
    "OVER_MAX_TOTAL": 409,
    "CONFIRMATION_EXPIRED": 410,
    "CONFIRMATION_USED": 409,
    "CART_CHANGED": 409,
    "HIGH_VALUE_ACK_REQUIRED": 409,
    "OVER_BUDGET_ACK_REQUIRED": 409,
    "ACK_TOTAL_MISMATCH": 409,
    "CONFIRMATION_INVALIDATED": 409,
    "CANCEL_NOT_ALLOWED": 409,
    "UNAUTHENTICATED": 401,
}

# Violations of these are written to audit_events as 'guardrail_block'.
GUARDRAIL_CODES = {"ALLERGEN_CONFLICT", "DIET_CONFLICT", "RESTAURANT_CLOSED"}


class DomainError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = STATUS[code]
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message, "details": self.details}}

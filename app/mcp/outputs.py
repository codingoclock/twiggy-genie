"""Output models for the MCP tools: the REST response models + an error envelope.

THE PROBLEM this solves: a tool failure (allergen conflict, expired confirmation...) is
returned as an `isError: true` result carrying structured data {"error": {code, message,
details}}. But the tool also publishes an outputSchema for its SUCCESS shape (e.g. CartView
with required fields), and some clients (the TypeScript SDK, used by the MCP Inspector and
many hosts) validate structuredContent against that schema even for error results. They
then throw "data must have required property ..." instead of showing the model the error.

THE FIX: each tool's published schema says "either the success fields, or an `error`
object". Python clients skip validation on errors; TypeScript clients now accept it too.
The success models themselves (app/schemas) stay strict and unchanged, REST is untouched:
only these thin MCP subclasses change their JSON schema.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict

from app.schemas.commerce import (
    CartView,
    MenuResponse,
    OrderListOut,
    OrderOut,
    PreviewOut,
    ProfileOut,
    ReorderOut,
    SearchResponse,
    SuggestionsOut,
    UsualOut,
)

ERROR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Present only when the call failed (isError is true): what went wrong and "
    "what to do next.",
    "properties": {
        "code": {"type": "string", "description": "Machine-readable code, e.g. ALLERGEN_CONFLICT"},
        "message": {"type": "string", "description": "Plain-words explanation and next step"},
        "details": {"type": "object"},
    },
    "required": ["code", "message"],
}


def _allow_error_envelope(schema: dict[str, Any]) -> None:
    """Rewrite a model's JSON schema: success fields required OR an `error` object present."""
    success_required = schema.pop("required", [])
    schema["properties"]["error"] = ERROR_SCHEMA
    schema["anyOf"] = [{"required": success_required}, {"required": ["error"]}]


class _ToolOutput(BaseModel):
    model_config = ConfigDict(json_schema_extra=_allow_error_envelope)


class SearchOut(_ToolOutput, SearchResponse):
    pass


class MenuOut(_ToolOutput, MenuResponse):
    pass


class CartOut(_ToolOutput, CartView):
    pass


class PreviewResult(_ToolOutput, PreviewOut):
    pass


class OrderResult(_ToolOutput, OrderOut):
    pass


class OrdersOut(_ToolOutput, OrderListOut):
    pass


class ProfileResult(_ToolOutput, ProfileOut):
    pass


class UsualResult(_ToolOutput, UsualOut):
    pass


class ReorderResult(_ToolOutput, ReorderOut):
    pass


class SuggestionsResult(_ToolOutput, SuggestionsOut):
    pass

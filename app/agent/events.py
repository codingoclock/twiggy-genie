"""The one shape every part of a Genie turn reports in: a named event with a dict payload.

run_turn yields these; the web endpoint turns each into one SSE message, and the L5 evals
will read them headlessly. Names: session, model, token, retract, tool_call, tool_result,
cart, preview, gate, error, done.
"""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Event:
    name: str
    data: dict[str, Any] = field(default_factory=dict)

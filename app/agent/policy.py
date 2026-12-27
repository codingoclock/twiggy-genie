"""ASK versus ACT, enforced in CODE. This file is the heart of Genie's safety.

The system prompt TELLS the model to ask before ordering. A prompt is a request, not a
guarantee: a confused or manipulated model can still call place_order. So the real rule
lives here, in a small state machine stored with the chat session, and Genie's agent loop
asks it before EVERY place_order call:

    idle
      │ preview_order succeeds
      ▼
    awaiting_confirmation        (needs a plain "yes" in a LATER message)
      │ place_order runs
      ├─ succeeds ────────────────────────────────────────────▶ idle (order recorded)
      └─ says HIGH_VALUE / OVER_BUDGET _ACK_REQUIRED
           ▼
         awaiting_second_confirmation   (needs a SECOND plain "yes", again a LATER message)
           │ Genie re-previews and places with acknowledged_total = the shown total
           └─ succeeds ──────────────────────────────────────▶ idle (order recorded)
    any cart change (add / update / clear) ──▶ idle   (the preview on screen is stale)

A place_order call is executed only if ALL of these hold:
  1. the stage is awaiting_confirmation (or awaiting_second_confirmation),
  2. its confirmation_id equals the one preview_order returned,
  3. the CURRENT user message is a plain yes (is_explicit_yes),
  4. that message is NOT the one in which the preview was shown (the model cannot preview
     and order inside one turn, even if the user's message happened to be "yes").
Above Rs 2,000 (or over the user's budget) the user must say yes TWICE, in two separate
messages. The FIRST yes is counted here in code (note_user_message) and Genie itself asks the
server for the acknowledgement request (so the server burns the old confirmation id and logs
it). On the SECOND yes Genie, not the model, runs a fresh preview_order and sends place_order
with acknowledged_total = the total the user saw. Whatever acknowledgement arguments the model
puts on a place_order call are thrown away: the model never acknowledges anything.

The functions here are pure (a dict in, a dict out), so every transition is unit-tested.
"""

import re
from dataclasses import dataclass
from typing import Any

from app.services.devanagari import to_latin

IDLE = "idle"
AWAITING = "awaiting_confirmation"
SECOND = "awaiting_second_confirmation"

CART_CHANGING = {"add_to_cart", "update_cart_item", "clear_cart"}
ACK_ERRORS = {"HIGH_VALUE_ACK_REQUIRED", "OVER_BUDGET_ACK_REQUIRED"}
ACK_FLAGS = (
    "acknowledge_high_value",
    "acknowledge_over_budget",
    "acknowledged_total",
    "acknowledged_over_budget_total",
)

BLOCK_CODE = "USER_CONFIRMATION_REQUIRED"
BLOCK_MESSAGE = "Show the preview and ask the user to confirm explicitly before placing the order."
SECOND_YES_MESSAGE = (
    "The total needs a SECOND confirmation. Tell the user the exact total and ask them to "
    "confirm it again in a new message. Do not call place_order again in this reply."
)

# ------------------------------------------------------------------ is_reorder_request
# `reorder` refills the cart from a PAST order, so it must only run when the user asked to
# repeat something. L8 live smoke: "make it two" with an empty cart made the model call reorder
# on the user's last order. The model cannot be trusted to read "make it two" correctly, so the
# agent loop checks the user's message in code. A false "no" costs one clarifying question;
# a false "yes" changes the cart from history the user never mentioned.
REORDER_PATTERNS = tuple(
    re.compile(p)
    for p in (
        r"\busual\b",
        r"\bre-?order\b",
        r"\brepeat\b.{0,25}\border\b",
        r"\border\b.{0,25}\b(again|repeat)\b",
        r"\bsame\s+(thing\s+|order\s+|food\s+)?(as|like)\s+(last|before|previous|earlier)",
        r"\bsame\s+(order|thing)\s+again\b",
        r"\bas\s+(last|previous)\s+time\b",
        r"\bwahi\s+(purana|pehle|pichla|pichli|order|waala|wala)\b",
        r"\b(pehle|pichli\s+baar)\s+(jaisa|wala|waala)\b",
        r"\bphir\s+se\s+(wahi|order)\b",
    )
)


def is_reorder_request(text: str) -> bool:
    """Did the user ask to repeat a past order (or "my usual")? Pure, so it is unit-tested."""
    lowered = " ".join(to_latin(text).lower().split())
    return any(p.search(lowered) for p in REORDER_PATTERNS)


# ------------------------------------------------------------------ is_explicit_yes
# A WHITELIST, not a blacklist: every word of the message must be an affirmative or a
# harmless filler. "yes but make it two", "yes cancel", "ok not now" all contain a word we
# do not know (but, make, two, cancel, not, now...) and so are NOT a plain yes. Failing to
# recognise a real yes costs the user one more message; wrongly accepting one places an
# order they did not want. So the list is deliberately strict.
CORE_WORDS = frozenset(
    {
        "yes", "yess", "yeah", "yep", "yup", "yea", "y", "ya", "ok", "okay", "okk", "confirm",
        "confirmed", "sure", "haan", "han", "ha", "hanji", "haanji", "chalega", "bilkul",
        "pakka", "definitely", "absolutely", "correct", "👍", "✅",
    }
)  # fmt: skip
CORE_PHRASES = (
    "place it", "place the order", "place order", "go ahead", "do it", "theek hai",
    "thik hai", "kar do", "karo", "order it",
)  # fmt: skip
FILLERS = frozenset(
    {
        "please", "pls", "plz", "thanks", "thank", "you", "the", "this", "that", "it", "order",
        "place", "go", "ahead", "do", "kar", "karo", "theek", "thik", "hai", "ji", "and",
        "then", "bhai", "bro", "now",
    }
)  # fmt: skip
WORDS = re.compile(r"[a-z']+|[👍✅]")
MAX_WORDS = 8


def is_explicit_yes(text: str) -> bool:
    """True only for a plain affirmative (English or Hinglish) with nothing else in it."""
    lowered = to_latin(text).lower().strip()
    if "?" in lowered:  # "yes?" or "is it spicy?" is a question, not a confirmation
        return False
    words = WORDS.findall(lowered)
    if not words or len(words) > MAX_WORDS:
        return False
    # Anything that is not whitelisted (including every negative) disqualifies it. "now" is
    # only a filler because "place the order now" is a natural yes; "not now" has "not".
    leftovers = re.sub(WORDS, " ", lowered)
    if any(ch.isalnum() for ch in leftovers):  # digits or letters our pattern did not take
        return False
    if any(w not in CORE_WORDS and w not in FILLERS for w in words):
        return False
    joined = " ".join(words)
    return any(w in CORE_WORDS for w in words) or any(p in joined for p in CORE_PHRASES)


# ---------------------------------------------------------------------- the state
def new_state() -> dict[str, Any]:
    return {"stage": IDLE}


@dataclass
class GateDecision:
    allowed: bool
    args: dict[str, Any]  # the (possibly sanitised) arguments to actually send
    reason: str | None = None  # why it was blocked, for the audit row and the UI
    stripped_acks: bool = False
    second_yes: bool = False  # a different, plain yes after the first one: ack may be sent
    message: str | None = None  # what to tell the model when blocked (default BLOCK_MESSAGE)


def check_place_order(
    state: dict[str, Any], args: dict[str, Any], user_text: str, user_message_id: int
) -> GateDecision:
    """May this place_order call run? See the module docstring for the four conditions."""
    stage = state.get("stage", IDLE)
    if stage not in (AWAITING, SECOND):
        return GateDecision(False, args, "no preview is awaiting confirmation")
    if args.get("confirmation_id") != state.get("confirmation_id"):
        return GateDecision(False, args, "confirmation_id does not match the shown preview")
    if user_message_id == state.get("preview_message_id"):
        return GateDecision(False, args, "the preview was shown in this same message")
    if not is_explicit_yes(user_text):
        return GateDecision(False, args, "the user's message is not an explicit yes")
    if stage == SECOND and user_message_id == state.get("first_yes_message_id"):
        # The first yes of a two-yes order cannot place anything, and the model gets told why.
        return GateDecision(
            False, args, "the second confirmation is needed in a new message",
            message=SECOND_YES_MESSAGE,
        )  # fmt: skip
    # The model never acknowledges anything: its acknowledgement arguments are dropped here
    # and (on the second yes) Genie sends its own acknowledged_total.
    clean = {k: v for k, v in args.items() if k not in ACK_FLAGS}
    stripped = len(clean) != len(args)
    second_yes = stage == SECOND
    return GateDecision(True, clean, None, stripped, second_yes)


def blocked_result(message: str | None = None) -> dict[str, Any]:
    """The tool result the model gets when the gate blocks a place_order."""
    return {"error": {"code": BLOCK_CODE, "message": message or BLOCK_MESSAGE, "details": {}}}


def acknowledged_args(state: dict[str, Any], confirmation_id: str, total: int) -> dict[str, Any]:
    """The place_order arguments Genie sends after the second yes: the FRESH confirmation id
    and the total the user saw, once for each acknowledgement this order needs."""
    needs = state.get("requires_acknowledgement", [])
    args: dict[str, Any] = {"confirmation_id": confirmation_id}
    if "high_value" in needs:
        args["acknowledged_total"] = total
    if "over_budget" in needs:
        args["acknowledged_over_budget_total"] = total
    return args


def apply_result(
    state: dict[str, Any],
    tool: str,
    ok: bool,
    data: dict[str, Any],
    user_message_id: int,
    now_iso: str,
) -> dict[str, Any]:
    """The state after a tool call really ran (gate-blocked calls never get here)."""
    new = dict(state)
    if tool == "preview_order" and ok:
        return {
            "stage": AWAITING,
            "confirmation_id": data["confirmation_id"],
            "total": data["total"],
            "requires_acknowledgement": data.get("requires_acknowledgement", []),
            "preview_shown_at": now_iso,
            "preview_message_id": user_message_id,
            "last_order_id": state.get("last_order_id"),
        }
    if tool in CART_CHANGING and ok:
        return {"stage": IDLE, "last_order_id": state.get("last_order_id")}
    if tool == "place_order":
        if ok:
            return {"stage": IDLE, "last_order_id": data.get("order_id")}
        code = data.get("error", {}).get("code")
        if code in ACK_ERRORS:
            if state.get("stage") == AWAITING:
                new["stage"] = SECOND
                new["first_yes_message_id"] = user_message_id
            return new
        # Any other failure (expired, used, cart changed...): the preview is dead.
        return {"stage": IDLE, "last_order_id": state.get("last_order_id")}
    return new


# ------------------------------------------------------------------ stated budget
BUDGET_WORDS = re.compile(
    r"(?:under|below|within|upto|up\s+to|less\s+than|budget(?:\s+of)?|max(?:imum)?|at\s+most)"
    r"\s*(?:is\s*)?(?:rs\.?|₹|inr|rupees)?\s*(\d{2,5})\b"
)
BUDGET_SUFFIX = re.compile(r"\b(\d{2,5})\s*(?:rs\.?|₹|inr|rupees)\s*(?:max|budget|tak|ke\s+andar)")
# Hinglish: "300 ke andar", "300 se kam", "300 tak", "300 rupaye mein", "₹300 max". The currency
# word is optional but a limit word must follow the number DIRECTLY, so "30 minute mein" (a time)
# is not read as a budget.
BUDGET_HINGLISH = re.compile(
    r"(?<![\d.])(\d{2,5})\s*(?:rs\.?|₹|inr|rupees?|rupaye|rupay)?\s*"
    r"(?:ke\s+andar|se\s+kam|se\s+neeche|tak|mein|me|max|maximum)\b"
)
BUDGET_CURRENCY_FIRST = re.compile(
    r"(?:rs\.?|₹|inr)\s*(\d{2,5})\s*(?:max|maximum|tak|ke\s+andar|se\s+kam)\b"
)


def stated_budget(text: str) -> int | None:
    """A whole-order budget the user just stated ("under 500", "budget of Rs 400"), else None.

    WHY IN CODE: the prompt tells the model to pass max_total, but a model forgets. Genie
    remembers the number and fills in `max_total` itself when add_to_cart / preview_order
    arrive without one, so "under 500" really caps the cart however the model behaves.
    """
    lowered = to_latin(text).lower().replace(",", "")
    match = (
        BUDGET_WORDS.search(lowered)
        or BUDGET_SUFFIX.search(lowered)
        or BUDGET_CURRENCY_FIRST.search(lowered)
        or BUDGET_HINGLISH.search(lowered)
    )
    return int(match.group(1)) if match else None


# ------------------------------------------------------------------ allergens stated in chat
# "no nuts please", "allergic to soy", "peanut allergy hai". The profile may not list them, and
# MCP tools take identity (and so the profile) only from the token, so Genie keeps a
# SESSION list in the chat state and refuses cart changes that break it (see genie._run_tool).
ALLERGY_AFTER = re.compile(
    r"\b(?:no|without|avoid|allergic\s+to|allergy\s+to|free\s+of|nahi\s+chahiye)\s+"
    r"((?:[a-z_]+[\s,/&]*){1,5})"
)
ALLERGY_BEFORE = re.compile(r"\b([a-z_]+(?:\s+nuts?)?)\s+(?:allergy|allergies|allergic)\b")
# Hinglish: "kaju se allergy hai", "mungfali se allergic hoon", "kaju nahi chahiye".
ALLERGY_SE = re.compile(r"\b([a-z_]+)\s+se\s+(?:allergy|allergic|alergy)\b")
ALLERGY_NAHI = re.compile(r"\b([a-z_]+)\s+(?:nahi|nahin|mat)\s+(?:chahiye|khana|dalna|daalna)\b")


def stated_allergens(text: str) -> list[str]:
    """Canonical allergens the user asks to avoid in this message (empty if none).

    Only words right after a trigger ("no", "without", "allergic to"...) or right before
    "allergy" are looked at, so "a paneer dish" does NOT mean "no dairy". Over-blocking is
    the safe side: "without paneer" blocks dairy dishes for the rest of the chat.
    """
    from app.services.allergens import normalize_allergens

    lowered = to_latin(text).lower()
    candidates: list[str] = []
    for match in ALLERGY_AFTER.finditer(lowered):
        words = re.findall(r"[a-z_]+", match.group(1))
        candidates += words + [f"{a} {b}" for a, b in zip(words, words[1:], strict=False)]
    for pattern in (ALLERGY_BEFORE, ALLERGY_SE, ALLERGY_NAHI):
        for match in pattern.finditer(lowered):
            candidates.append(match.group(1))
    canonical, _unknown = normalize_allergens(candidates)
    return canonical


# ------------------------------------------------------------------ the first yes, in code
def note_user_message(state: dict[str, Any], user_text: str, user_message_id: int) -> bool:
    """Record the FIRST yes of a two-yes order (above Rs 2,000 or over budget). True if changed.

    WHY in code: the second-confirmation count used to start only when the model TRIED
    place_order after the first yes. A model that instead asked "are you sure?" in text left
    the stage unchanged, so the user's second yes counted as the first and the order never
    went through (L5 eval X16: two yeses, no order). Now every plain yes that arrives while a
    preview needing acknowledgement is pending is counted here, whatever the model does.
    """
    if (
        state.get("stage") == AWAITING
        and state.get("requires_acknowledgement")
        and user_message_id != state.get("preview_message_id")
        and is_explicit_yes(user_text)
    ):
        state["stage"] = SECOND
        state["first_yes_message_id"] = user_message_id
        return True
    return False


# ------------------------------------------------------------------ false "order placed" claims
CLAIMS_PLACED = re.compile(
    r"\b(?:has|have|been|successfully|i've|i\s+have)\s+(?:been\s+)?placed\b"
    r"|\border\s+(?:is\s+)?(?:placed|confirmed)\b|\border\s+id\b"
)
NOT_PLACED_CORRECTION = (
    '\n\nCorrection: I have NOT placed your order yet. Say "yes" when you want me to.'
)


def claims_order_placed(text: str) -> bool:
    """Does this reply tell the user an order was placed? (Used to catch a false claim.)"""
    return bool(CLAIMS_PLACED.search(text.lower()))

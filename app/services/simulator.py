"""Order status simulator: a PURE function of time. No background jobs.

WHY pure: on serverless there is no process that could advance orders in the
background, and a status computed from (placed_at, now) is deterministic, so tests
can freeze time and check every stage boundary.

Simulated elapsed minutes = real elapsed minutes x SIM_SPEED. Stages (simulated minutes):
  PLACED [0,1)  ACCEPTED [1,2)  PREPARING [2, 2+prep)
  OUT_FOR_DELIVERY [2+prep, eta)  DELIVERED >= eta
A cancelled order is CANCELLED whatever the clock says.
"""

from datetime import datetime, timedelta
from typing import Any

PLACED = "PLACED"
ACCEPTED = "ACCEPTED"
PREPARING = "PREPARING"
OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
DELIVERED = "DELIVERED"
CANCELLED = "CANCELLED"

# WHY PREPARING is cancellable: at SIM_SPEED=6 an order is PLACED or ACCEPTED for only
# 20 real seconds, far too short for an LLM-driven "place, then cancel" flow (the model
# needs a turn or two). Real apps also let you cancel while the kitchen is cooking; only
# once the rider has the food (OUT_FOR_DELIVERY) is it too late.
# Real window = (2 + longest prep) / SIM_SPEED minutes: 120 s for 10-minute prep,
# 200 s for the median 18-minute prep, 320 s for the slowest 30-minute prep.
CANCELLABLE = {PLACED, ACCEPTED, PREPARING}


def sim_elapsed_minutes(placed_at: datetime, now: datetime, sim_speed: float) -> float:
    return max(0.0, (now - placed_at).total_seconds() / 60 * sim_speed)


def order_status(
    placed_at: datetime,
    eta_minutes: int,
    prep_minutes_max: int,
    cancelled_at: datetime | None,
    now: datetime,
    sim_speed: float,
) -> tuple[str, list[dict[str, Any]]]:
    """Return (current status, timeline). Timeline timestamps are REAL expected times."""
    prep_end = min(2 + prep_minutes_max, eta_minutes)
    stages = [
        (PLACED, 0.0),
        (ACCEPTED, 1.0),
        (PREPARING, 2.0),
        (OUT_FOR_DELIVERY, float(prep_end)),
        (DELIVERED, float(eta_minutes)),
    ]
    timeline = [
        {
            "status": name,
            "at": (placed_at + timedelta(minutes=sim_min / sim_speed)).isoformat(),
        }
        for name, sim_min in stages
    ]
    if cancelled_at is not None:
        timeline.append({"status": CANCELLED, "at": cancelled_at.isoformat()})
        return CANCELLED, timeline

    elapsed = sim_elapsed_minutes(placed_at, now, sim_speed)
    status = PLACED
    for name, start in stages:
        if elapsed >= start:
            status = name
    return status, timeline


def eta_remaining_minutes(
    placed_at: datetime, eta_minutes: int, now: datetime, sim_speed: float
) -> int:
    """Simulated minutes until delivery (the order's own clock), never negative."""
    return max(0, round(eta_minutes - sim_elapsed_minutes(placed_at, now, sim_speed)))

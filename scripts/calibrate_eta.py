"""ETA calibration against the real dataset (read-only, no database).

For each city: restaurant distance stats from the city centroid, and how many
(restaurant, dish) pairs have ETA <= 30 / 45 min. Then intent #1:
open Bengaluru restaurants, veg dishes, no peanut, spice >= 3,
price + delivery fee <= 300, ETA <= 30.
"""

import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.eta import dish_eta  # noqa: E402
from app.services.geo import haversine_km, travel_minutes  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / "data"
FEE = 25
SPEED, FACTOR, HANDOVER = 30.0, 1.3, 3


def main() -> None:
    restaurants = json.loads((DATA / "restaurants.json").read_text())
    dishes = json.loads((DATA / "dishes.json").read_text())
    by_city: dict[str, list[dict]] = {}
    for r in restaurants:
        by_city.setdefault(r["city"], []).append(r)
    centroid = {
        c: (sum(r["lat"] for r in rs) / len(rs), sum(r["lng"] for r in rs) / len(rs))
        for c, rs in by_city.items()
    }
    rest = {r["id"]: r for r in restaurants}
    travel = {}
    for r in restaurants:
        lat, lng = centroid[r["city"]]
        travel[r["id"]] = travel_minutes(
            haversine_km(lat, lng, r["lat"], r["lng"]), SPEED, FACTOR, HANDOVER
        )

    print("city        min km  med km  max km  pairs<=30  pairs<=45")
    for city, rs in sorted(by_city.items()):
        lat, lng = centroid[city]
        kms = [haversine_km(lat, lng, r["lat"], r["lng"]) for r in rs]
        ids = {r["id"] for r in rs}
        etas = [
            dish_eta(d["prep_minutes"], travel[d["restaurant_id"]])
            for d in dishes
            if d["restaurant_id"] in ids
        ]
        print(
            f"{city:<10} {min(kms):7.2f} {statistics.median(kms):7.2f} {max(kms):7.2f} "
            f"{sum(e <= 30 for e in etas):10d} {sum(e <= 45 for e in etas):10d}"
        )

    hits = [
        d
        for d in dishes
        if rest[d["restaurant_id"]]["city"] == "Bengaluru"
        and rest[d["restaurant_id"]]["is_open"]
        and d["veg_type"] == "veg"
        and "peanut" not in d["allergens"]
        and d["spice_level"] >= 3
        and d["price"] + FEE <= 300
        and dish_eta(d["prep_minutes"], travel[d["restaurant_id"]]) <= 30
    ]
    print(
        f"\nintent #1 candidates (Bengaluru, open, veg, no peanut, spice>=3, "
        f"<=Rs300 incl fee, ETA<=30): {len(hits)}"
    )
    print("restaurants:", sorted({d["restaurant_id"] for d in hits})[:10])


if __name__ == "__main__":
    main()

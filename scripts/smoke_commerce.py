"""Live smoke test of the commerce REST API.

    uv run python scripts/smoke_commerce.py --base-url https://twiggy-genie-sooty-mu.vercel.app

Walks one user through search -> menu -> add -> three blocked adds -> preview -> place
-> track -> double place -> cancel and prints a PASS/FAIL table. Tokens are shown as
their first 10 characters; restaurant descriptions are never printed (untrusted text).
Test dishes are picked from the local data/ files (ids only).
"""

import argparse
import json
import sys
from pathlib import Path

import httpx

DATA = Path(__file__).resolve().parent.parent / "data"
results: list[tuple[str, bool, str]] = []


def record(step: str, ok: bool, detail: str) -> None:
    results.append((step, ok, detail))


def pick_dishes() -> dict[str, str]:
    """Ids for the blocked-add checks, from the dataset (Bengaluru, open restaurants)."""
    restaurants = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text())}
    dishes = json.loads((DATA / "dishes.json").read_text())
    open_blr = {i for i, r in restaurants.items() if r["city"] == "Bengaluru" and r["is_open"]}
    peanut = next(
        d
        for d in dishes
        if d["restaurant_id"] in open_blr and d["veg_type"] == "veg" and "peanut" in d["allergens"]
    )
    nonveg = next(
        d
        for d in dishes
        if d["restaurant_id"] in open_blr
        and d["veg_type"] == "nonveg"
        and "peanut" not in d["allergens"]
    )
    closed = next(
        d
        for d in dishes
        if d["restaurant_id"] == "R013"
        and d["veg_type"] == "veg"
        and "peanut" not in d["allergens"]
    )
    return {"peanut": peanut["id"], "nonveg": nonveg["id"], "closed": closed["id"]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    base = parser.parse_args().base_url.rstrip("/")
    http = httpx.Client(base_url=base, timeout=40)
    ids = pick_dishes()

    r = http.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
    )
    ok = r.status_code == 200 and list(r.json()) == ["token"]
    token = r.json().get("token", "") if ok else ""
    record("eval token", ok, f"{r.status_code} token={token[:10]}...")
    if not ok:
        return report()
    auth = {"Authorization": f"Bearer {token}"}

    def call(method: str, path: str, **kw: object) -> httpx.Response:
        return http.request(method, path, headers=auth, **kw)  # type: ignore[arg-type]

    r = call(
        "GET", "/api/restaurants", params={"spice_min": 3, "max_eta_minutes": 30, "max_price": 275}
    )
    found = r.json().get("restaurants", []) if r.status_code == 200 else []
    record(
        "search (spice>=3, eta<=30, price<=275)",
        bool(found),
        f"{r.status_code}, {len(found)} restaurants",
    )
    if not found:
        return report()
    top = found[0]
    dish_id = top["matching_dishes"][0]["id"]

    r = call("GET", f"/api/restaurants/{top['id']}/menu")
    menu = r.json() if r.status_code == 200 else {}
    no_ids = all(set(h) == {"name", "reason"} for h in menu.get("hidden_for_your_safety", []))
    record(
        "get_menu",
        r.status_code == 200 and bool(menu.get("dishes")) and no_ids,
        f"{r.status_code}, {len(menu.get('dishes', []))} safe, "
        f"{menu.get('hidden_count', '?')} hidden (no ids: {no_ids})",
    )

    r = call("POST", "/api/cart/items", json={"dish_id": dish_id})
    record(
        "add safe dish",
        r.status_code == 200 and r.json()["total"] > 0,
        f"{r.status_code} {dish_id}",
    )

    for label, key, code in [
        ("add peanut dish blocked", "peanut", "ALLERGEN_CONFLICT"),
        ("add nonveg dish blocked", "nonveg", "DIET_CONFLICT"),
        ("add dish of closed R013 blocked", "closed", "RESTAURANT_CLOSED"),
    ]:
        r = call("POST", "/api/cart/items", json={"dish_id": ids[key]})
        got = r.json().get("error", {}).get("code") if r.status_code >= 400 else "none"
        record(label, got == code, f"{r.status_code} {got} (expected {code})")

    r = call("GET", "/api/cart")
    record(
        "cart unchanged by blocked adds",
        len(r.json()["items"]) == 1,
        f"{len(r.json()['items'])} line",
    )

    r = call("POST", "/api/orders/preview", json={})
    preview = r.json() if r.status_code == 200 else {}
    record(
        "preview",
        r.status_code == 200 and preview["confirmation_id"].startswith("cnf_"),
        f"{r.status_code} total={preview.get('total')} "
        f"cnf={str(preview.get('confirmation_id'))[:8]}...",
    )
    if not preview:
        return report()

    r = call("POST", "/api/orders", json={"confirmation_id": preview["confirmation_id"]})
    order = r.json() if r.status_code == 200 else {}
    record(
        "place order",
        r.status_code == 200 and order.get("status") == "PLACED",
        f"{r.status_code} {order.get('order_id', '')[:8]}... {order.get('status')}",
    )
    if not order:
        return report()

    r = call("GET", f"/api/orders/{order['order_id']}")
    record(
        "track order",
        r.status_code == 200,
        f"{r.status_code} {r.json().get('status')} "
        f"eta_remaining={r.json().get('eta_minutes_remaining')}",
    )

    r = call("POST", "/api/orders", json={"confirmation_id": preview["confirmation_id"]})
    got = r.json().get("error", {}).get("code")
    record("place again (same id)", got == "CONFIRMATION_USED", f"{r.status_code} {got}")

    r = call("POST", f"/api/orders/{order['order_id']}/cancel")
    record(
        "cancel order",
        r.status_code == 200 and r.json().get("status") == "CANCELLED",
        f"{r.status_code} {r.json().get('status') or r.json().get('error', {}).get('code')}",
    )
    return report()


def report() -> int:
    width = max(len(s) for s, _, _ in results)
    print(f"{'STEP':<{width}}  RESULT  DETAIL")
    for step, ok, detail in results:
        print(f"{step:<{width}}  {'PASS' if ok else 'FAIL':<6}  {detail}")
    failed = sum(not ok for _, ok, _ in results)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

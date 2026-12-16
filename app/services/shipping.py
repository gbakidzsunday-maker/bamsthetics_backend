"""Shipping: which location an address belongs to, and the fee for a given weight.

Matching, in order of strength:
  1. a location whose cities include the address city
  2. a location whose states include the address state
  3. the catch-all location (is_catch_all = true)
Ties are broken by priority (lower wins), then name.

Fee: each location has weight bands in position order. The first band whose
max_weight_grams is at least the order weight sets the fee. The last band has no
maximum, so every weight has a fee.
"""
from __future__ import annotations

from psycopg import Connection

from app.errors import ApiError

MAX_BANDS = 10
MAX_STATES = 37
MAX_CITIES = 100


def norm(value: str | None) -> str:
    return " ".join((value or "").strip().lower().split())


def load_active_locations(conn: Connection) -> list[dict]:
    rows = conn.execute("select * from shipping_locations where active = true").fetchall()
    bands = conn.execute(
        "select * from shipping_rate_bands where location_id in (select id from shipping_locations where active) "
        "order by location_id, position"
    ).fetchall()
    by_loc: dict[str, list[dict]] = {}
    for b in bands:
        by_loc.setdefault(str(b["location_id"]), []).append(b)
    out = []
    for r in rows:
        out.append({**r, "bands": by_loc.get(str(r["id"]), [])})
    return out


def match_location(locations: list[dict], city: str | None, state: str | None) -> dict | None:
    c, s = norm(city), norm(state)
    best = None
    best_rank = None
    for loc in locations:
        if c and c in loc["cities"]:
            rank = 0
        elif s and s in loc["states"]:
            rank = 1
        elif loc["is_catch_all"]:
            rank = 2
        else:
            continue
        key = (rank, loc["priority"], loc["name"])
        if best_rank is None or key < best_rank:
            best, best_rank = loc, key
    return best


def fee_for_weight(location: dict, weight_grams: int) -> int:
    for band in location["bands"]:
        if band["max_weight_grams"] is None or weight_grams <= band["max_weight_grams"]:
            return int(band["fee_naira"])
    raise ApiError(500, f"Shipping fees are not set for {location['name']}.")


def validate_bands(bands: list[dict]) -> list[dict]:
    """Bands arrive as [{maxWeightGrams, feeNaira}]. Returns them ordered and checked."""
    if not bands:
        raise ApiError(400, "Add at least one weight band with a fee.")
    if len(bands) > MAX_BANDS:
        raise ApiError(400, f"Use up to {MAX_BANDS} weight bands per location.")
    limits = [b["max_weight_grams"] for b in bands]
    if limits[-1] is not None:
        raise ApiError(400, "The last weight band must have no upper limit.")
    finite = limits[:-1]
    if any(x is None for x in finite):
        raise ApiError(400, "Only the last weight band can be open-ended.")
    if any(finite[i] >= finite[i + 1] for i in range(len(finite) - 1)):
        raise ApiError(400, "Weight limits must increase from one band to the next.")
    return bands


def require_match_rule(states: list[str], cities: list[str], catch_all: bool) -> None:
    if not catch_all and not states and not cities:
        raise ApiError(400, "Add at least one state or city, or mark this location as the catch-all.")

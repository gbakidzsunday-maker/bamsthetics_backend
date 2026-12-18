"""Shipping locations and weight-based fees.

Public: the list of active locations and their bands (shown at checkout).
Admin:  create, edit, disable and delete locations. Any signed-in admin can manage them.
"""
from fastapi import APIRouter, Depends
from psycopg import Connection

from app.deps import get_admin, get_db
from app.errors import ApiError
from app.schemas import ShippingLocationIn
from app.services.pricing import _parse_uuid
from app.services.shipping import MAX_CITIES, MAX_STATES, norm, require_match_rule, validate_bands

router = APIRouter()
NOT_FOUND = "00000000-0000-0000-0000-000000000000"


def _location_json(row: dict, bands: list[dict]) -> dict:
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "area": row["area"],
        "eta": row["eta"],
        "states": list(row["states"]),
        "cities": list(row["cities"]),
        "isCatchAll": bool(row["is_catch_all"]),
        "priority": row["priority"],
        "active": bool(row["active"]),
        "bands": [
            {"position": b["position"], "maxWeightGrams": b["max_weight_grams"], "feeNaira": b["fee_naira"]}
            for b in bands
        ],
    }


def _bands_for(conn: Connection, location_id) -> list[dict]:
    return conn.execute(
        "select * from shipping_rate_bands where location_id = %s order by position", (location_id,)
    ).fetchall()


def _list(conn: Connection, only_active: bool) -> list[dict]:
    sql = "select * from shipping_locations" + (" where active = true" if only_active else "") + " order by priority, name"
    rows = conn.execute(sql).fetchall()
    return [_location_json(r, _bands_for(conn, r["id"])) for r in rows]


def _save(conn: Connection, location_id, body: ShippingLocationIn) -> str:
    states = list(dict.fromkeys(norm(s) for s in body.states if norm(s)))
    cities = list(dict.fromkeys(norm(c) for c in body.cities if norm(c)))
    if len(states) > MAX_STATES or len(cities) > MAX_CITIES:
        raise ApiError(400, "Too many states or cities on one location.")
    require_match_rule(states, cities, body.is_catch_all)
    bands = validate_bands([b.model_dump(by_alias=False) for b in body.bands])

    if location_id is None:
        row = conn.execute(
            """insert into shipping_locations (name, area, eta, states, cities, is_catch_all, priority, active)
               values (%s, %s, %s, %s, %s, %s, %s, %s) returning id""",
            (body.name.strip(), body.area, body.eta, states, cities, body.is_catch_all, body.priority, body.active),
        ).fetchone()
        location_id = row["id"]
    else:
        cur = conn.execute(
            """update shipping_locations set name=%s, area=%s, eta=%s, states=%s, cities=%s, is_catch_all=%s,
                 priority=%s, active=%s, updated_at=now() where id=%s""",
            (body.name.strip(), body.area, body.eta, states, cities, body.is_catch_all, body.priority,
             body.active, location_id),
        )
        if cur.rowcount != 1:
            raise ApiError(404, "Shipping location not found.")
        conn.execute("delete from shipping_rate_bands where location_id = %s", (location_id,))

    for position, band in enumerate(bands):
        conn.execute(
            "insert into shipping_rate_bands (location_id, position, max_weight_grams, fee_naira) values (%s,%s,%s,%s)",
            (location_id, position, band["max_weight_grams"], band["fee_naira"]),
        )
    return str(location_id)


def _response(conn: Connection, location_id: str) -> dict:
    row = conn.execute("select * from shipping_locations where id = %s", (location_id,)).fetchone()
    return _location_json(row, _bands_for(conn, row["id"]))


@router.get("/shipping-locations")
def public_locations(conn: Connection = Depends(get_db)):
    pickup = conn.execute("select * from delivery_zones where id = 'abeokuta-pickup'").fetchone()
    return {
        "locations": _list(conn, only_active=True),
        "pickup": {
            "name": pickup["name"] if pickup else "Pickup",
            "area": pickup["area"] if pickup else "",
            "eta": pickup["eta"] if pickup else "",
            "feeNaira": 0,
        },
    }


@router.get("/admin/shipping-locations")
def admin_list(admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    return {"locations": _list(conn, only_active=False)}


@router.post("/admin/shipping-locations", status_code=201)
def admin_create(body: ShippingLocationIn, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    lid = _save(conn, None, body)
    conn.execute("insert into activity_log (actor, action, detail) values (%s, 'shipping_location_created', %s)",
                 (admin["email"], body.name))
    return {"location": _response(conn, lid)}


@router.put("/admin/shipping-locations/{location_id}")
def admin_update(location_id: str, body: ShippingLocationIn, admin: dict = Depends(get_admin),
                 conn: Connection = Depends(get_db)):
    lid = _save(conn, _parse_uuid(location_id) or NOT_FOUND, body)
    conn.execute("insert into activity_log (actor, action, detail) values (%s, 'shipping_location_updated', %s)",
                 (admin["email"], body.name))
    return {"location": _response(conn, lid)}


@router.delete("/admin/shipping-locations/{location_id}")
def admin_delete(location_id: str, admin: dict = Depends(get_admin), conn: Connection = Depends(get_db)):
    """Removes a location. Past orders keep the location name and fee they were charged."""
    cur = conn.execute("delete from shipping_locations where id = %s", (_parse_uuid(location_id) or NOT_FOUND,))
    if cur.rowcount != 1:
        raise ApiError(404, "Shipping location not found.")
    conn.execute("insert into activity_log (actor, action, detail) values (%s, 'shipping_location_deleted', %s)",
                 (admin["email"], location_id))
    return {"ok": True}

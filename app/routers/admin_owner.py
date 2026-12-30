"""Owner-only admin: refunds, staff accounts, store settings."""
import json

from fastapi import APIRouter, Depends
from psycopg import Connection
from psycopg import errors as pg_errors

from app.deps import get_db, get_flutterwave, get_mailer, get_owner
from app.emails import deliver
from app.errors import ApiError
from app.flutterwave import Flutterwave
from app.schemas import RefundIn, SettingsIn, StaffCreateIn, StaffUpdateIn
from app.security import hash_password
from app.services.checkout import transaction_json
from app.services.pricing import _parse_uuid, load_settings

router = APIRouter()

NOT_FOUND = "00000000-0000-0000-0000-000000000000"


def _audit(conn: Connection, admin: dict, action: str, detail: str = "") -> None:
    conn.execute("insert into activity_log (actor, action, detail) values (%s, %s, %s)",
                 (admin["email"], action, detail[:500]))


# ---------- store settings ----------

@router.get("/admin/settings")
def get_settings_admin(admin: dict = Depends(get_owner), conn: Connection = Depends(get_db)):
    return {"settings": load_settings(conn)}


@router.put("/admin/settings")
def update_settings(body: SettingsIn, admin: dict = Depends(get_owner), conn: Connection = Depends(get_db)):
    changes = body.model_dump(by_alias=True, exclude_unset=True, exclude_none=True)
    if not changes:
        return {"settings": load_settings(conn)}
    conn.execute(
        "update store_settings set data = data || %s::jsonb, updated_at = now() where id = 1",
        (json.dumps(changes),),
    )
    _audit(conn, admin, "settings_updated", ", ".join(sorted(changes)))
    return {"settings": load_settings(conn)}


# ---------- staff accounts ----------

def _staff_json(a: dict) -> dict:
    return {"id": str(a["id"]), "name": a["name"], "email": a["email"], "role": a["role"],
            "active": bool(a["active"]),
            "lastLoginAt": a["last_login_at"].isoformat() if a["last_login_at"] else None}


@router.get("/admin/staff")
def list_staff(admin: dict = Depends(get_owner), conn: Connection = Depends(get_db)):
    rows = conn.execute("select * from admins order by created_at").fetchall()
    return {"staff": [_staff_json(r) for r in rows]}


@router.post("/admin/staff", status_code=201)
def create_staff(body: StaffCreateIn, admin: dict = Depends(get_owner), conn: Connection = Depends(get_db)):
    try:
        row = conn.execute(
            "insert into admins (name, email, password_hash, role) values (%s, %s, %s, %s) returning *",
            (body.name.strip(), body.email, hash_password(body.password), body.role),
        ).fetchone()
    except pg_errors.UniqueViolation as exc:
        raise ApiError(409, "A staff account with this email already exists.") from exc
    _audit(conn, admin, "staff_created", f"{body.email} as {body.role}")
    return {"staff": _staff_json(row)}


@router.put("/admin/staff/{staff_id}")
def update_staff(staff_id: str, body: StaffUpdateIn, admin: dict = Depends(get_owner), conn: Connection = Depends(get_db)):
    sid = _parse_uuid(staff_id) or NOT_FOUND
    target = conn.execute("select * from admins where id = %s", (sid,)).fetchone()
    if not target:
        raise ApiError(404, "Staff account not found.")
    is_self = str(target["id"]) == str(admin["id"])
    losing_owner = target["role"] == "owner" and target["active"] and (
        (body.role is not None and body.role != "owner") or body.active is False)
    if is_self and (losing_owner or body.active is False):
        raise ApiError(400, "You cannot demote or disable your own account.")
    if losing_owner:
        others = conn.execute(
            "select count(*) as n from admins where role = 'owner' and active and id <> %s", (sid,)
        ).fetchone()["n"]
        if others == 0:
            raise ApiError(400, "At least one active owner is required.")

    conn.execute(
        """update admins set name = %s, role = %s, active = %s where id = %s""",
        (body.name.strip() if body.name else target["name"], body.role or target["role"],
         target["active"] if body.active is None else body.active, sid),
    )
    if body.password:
        conn.execute("update admins set password_hash = %s where id = %s", (hash_password(body.password), sid))
    if losing_owner or body.active is False or body.password:
        conn.execute("delete from sessions where admin_id = %s", (sid,))  # sign out everywhere
    _audit(conn, admin, "staff_updated", target["email"])
    row = conn.execute("select * from admins where id = %s", (sid,)).fetchone()
    return {"staff": _staff_json(row)}


# ---------- transactions and refunds ----------

@router.get("/admin/transactions")
def list_transactions(admin: dict = Depends(get_owner), conn: Connection = Depends(get_db)):
    rows = conn.execute(
        """select t.*, o.order_number from transactions t left join orders o on o.id = t.order_id
           order by t.created_at desc limit 300"""
    ).fetchall()
    return {"transactions": [transaction_json(r, r["order_number"]) for r in rows]}


@router.post("/admin/transactions/{txn_id}/refund")
def refund(txn_id: str, body: RefundIn, admin: dict = Depends(get_owner), conn: Connection = Depends(get_db),
           flutterwave: Flutterwave = Depends(get_flutterwave), mailer=Depends(get_mailer)):
    tid = _parse_uuid(txn_id) or NOT_FOUND
    txn = conn.execute("select * from transactions where id = %s", (tid,)).fetchone()
    if not txn:
        raise ApiError(404, "Transaction not found.")
    if txn["provider"] != "flutterwave":
        raise ApiError(409, "This payment was taken through Paystack. Refund it from the Paystack dashboard.")
    if txn["status"] not in ("Successful", "Refunded"):
        raise ApiError(409, "Only successful payments can be refunded.")
    remaining = txn["amount_naira"] - txn["refunded_naira"]
    if remaining <= 0:
        raise ApiError(409, "This payment has already been fully refunded.")
    amount = body.amount_naira or remaining
    if amount > remaining:
        raise ApiError(400, f"Only NGN {remaining:,} can still be refunded on this payment.")

    data = flutterwave.refund(txn["provider_id"], amount)  # raises ApiError if Flutterwave refuses
    refund_ref = str(data.get("id") or data.get("transaction") or "")
    full = txn["refunded_naira"] + amount >= txn["amount_naira"]
    conn.execute(
        """update transactions set refunded_naira = refunded_naira + %s,
             status = case when %s then 'Refunded' else status end,
             refund_reference = %s where id = %s""",
        (amount, full, refund_ref or None, tid),
    )
    if txn["order_id"]:
        conn.execute("update orders set refunded_naira = refunded_naira + %s, updated_at = now() where id = %s",
                     (amount, txn["order_id"]))
        if full:
            order = conn.execute("select * from orders where id = %s", (txn["order_id"],)).fetchone()
            conn.execute("update orders set status = 'Refunded' where id = %s", (txn["order_id"],))
            conn.execute(
                """insert into order_status_history (order_id, from_status, to_status, changed_by, reason)
                   values (%s, %s, 'Refunded', %s, %s)""",
                (txn["order_id"], order["status"], admin["email"], body.reason or "Refund issued"),
            )
    deliver(conn, mailer, to=txn["customer_email"], kind="refund_issued", critical=False,
            subject="Your refund is on its way",
            text=f"We have issued a refund of NGN {amount:,} for your payment {txn['reference']}. "
                 "It usually reaches your card or bank within 3 to 10 working days.",
            order_id=txn["order_id"])
    _audit(conn, admin, "refund_issued", f"{txn['reference']} NGN {amount}")
    updated = conn.execute(
        "select t.*, o.order_number from transactions t left join orders o on o.id = t.order_id where t.id = %s",
        (tid,),
    ).fetchone()
    return {"transaction": transaction_json(updated, updated["order_number"])}

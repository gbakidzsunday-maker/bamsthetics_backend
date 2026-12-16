"""Complaints and photo uploads (customer side)."""
import base64
import binascii
import secrets
import string
import uuid

from fastapi import APIRouter, Depends
from psycopg import Connection

from app.config import get_settings
from app.deps import get_db, get_mailer, get_optional_customer, get_storage
from app.emails import admin_notice, deliver
from app.errors import ApiError
from app.images import inspect_image
from app.ratelimit import limit
from app.schemas import ComplaintIn, UploadIn
from app.storage import Storage

router = APIRouter()
_ALPHABET = string.ascii_uppercase + string.digits


def complaint_json(conn: Connection, row: dict) -> dict:
    messages = conn.execute(
        "select * from complaint_messages where complaint_id = %s order by created_at", (row["id"],)
    ).fetchall()
    return {
        "id": str(row["id"]),
        "reference": row["reference"],
        "problemType": row["problem_type"],
        "orderNumber": row["order_number"] or "",
        "email": row["email"],
        "phone": row["phone"],
        "description": row["description"],
        "photos": list(row["photos"] or []),
        "status": row["status"],
        "createdAt": row["created_at"].isoformat(),
        "updatedAt": row["updated_at"].isoformat(),
        "messages": [
            {
                "author": m["author_type"],
                "text": m["text"],
                "photos": list(m["photos"] or []),
                "createdAt": m["created_at"].isoformat(),
            }
            for m in messages
        ],
    }


def _reference(conn: Connection) -> str:
    for _ in range(5):
        ref = "CMP-" + "".join(secrets.choice(_ALPHABET) for _ in range(6))
        if not conn.execute("select 1 from complaints where reference = %s", (ref,)).fetchone():
            return ref
    raise ApiError(500, "Could not create a complaint reference. Please try again.")


@router.post("/complaints", dependencies=[Depends(limit("complaints", 10, 3600))], status_code=201)
def create_complaint(body: ComplaintIn, customer: dict | None = Depends(get_optional_customer),
                     conn: Connection = Depends(get_db), mailer=Depends(get_mailer)):
    ref = _reference(conn)
    row = conn.execute(
        """insert into complaints (reference, customer_id, problem_type, order_number, email, phone,
             description, photos)
           values (%s, %s, %s, %s, %s, %s, %s, %s) returning *""",
        (ref, customer["id"] if customer else None, body.problem_type, body.order_number.strip() or None,
         body.email, body.phone.strip(), body.description.strip(), body.photos),
    ).fetchone()
    deliver(conn, mailer, to=body.email, subject=f"We received your complaint {ref}",
            text=f"Thank you. Your reference is {ref}. We will reply by email.",
            kind="complaint_received", critical=False)
    store_email = get_settings().store_notify_email
    if store_email:
        subject, text, html = admin_notice(
            f"New complaint {ref}",
            f"{body.problem_type} from {body.email} (order {body.order_number or 'n/a'}).\n\n{body.description}",
        )
        deliver(conn, mailer, to=store_email, subject=subject, text=text, html=html, kind="admin_complaint")
    return {"complaint": complaint_json(conn, row)}


@router.post("/uploads", dependencies=[Depends(limit("uploads", 20, 3600))])
def upload_complaint_photo(body: UploadIn, conn: Connection = Depends(get_db), storage: Storage = Depends(get_storage)):
    try:
        raw = base64.b64decode(body.data_base64.split(",", 1)[-1], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ApiError(400, "The photo could not be read. Please try a different file.") from exc
    if len(raw) > get_settings().max_upload_bytes:
        raise ApiError(413, f"Each photo must be {get_settings().max_upload_mb} MB or smaller.")
    clean, ext, mime = inspect_image(raw)
    path = f"complaints/{uuid.uuid4().hex}.{ext}"
    url = storage.upload(get_settings().supabase_bucket_complaints, path, clean, mime)
    return {"url": url}

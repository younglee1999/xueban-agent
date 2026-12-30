"""查看次数、线下发码和一次性兑换。"""

import hashlib
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import quota
from app.db.models import User
from app.deps import current_user, get_db, issuer_user
from app.quota import Invite, lock_account

router = APIRouter(prefix="/api/quota")
UNAVAILABLE = "邀请码无效、已使用或已撤销"


class NewInvite(BaseModel):
    kind: Literal["count", "week", "month", "quarter", "year"]
    amount: int = Field(strict=True, ge=1, le=100_000)


class Redemption(BaseModel):
    code: str = Field(min_length=1, max_length=100)


def digest(code: str) -> str:
    normalized = "".join(code.upper().split()).replace("-", "")
    return hashlib.sha256(normalized.encode()).hexdigest()


def available():
    return (Invite.redeemed_by.is_(None), Invite.revoked.is_(False))


@router.get("")
def view(db: Session = Depends(get_db), user: User = Depends(current_user)):
    return quota.summary(db, user.id, quota.utcnow())


@router.post("/codes")
def issue(body: NewInvite, db: Session = Depends(get_db), user: User = Depends(issuer_user)):
    lock_account(db, user.id, issuer=True)
    raw = secrets.token_hex(16).upper()
    code = "-".join(raw[i:i+4] for i in range(0, len(raw), 4))
    row = Invite(issuer_id=user.id, digest=digest(code), kind=body.kind, amount=body.amount)
    db.add(row)
    db.commit()
    return dict(id=row.id, code=code, kind=row.kind, amount=row.amount)


@router.get("/codes")
def issued(db: Session = Depends(get_db), user: User = Depends(issuer_user)):
    return [
        dict(id=row.id, kind=row.kind, amount=row.amount, created_at=quota.local_time(row.created_at),
             status="revoked" if row.revoked else "redeemed" if row.redeemed_by else "unused")
        for row in db.scalars(select(Invite).where(Invite.issuer_id == user.id).order_by(Invite.id.desc()))
    ]


@router.post("/codes/{code_id}/revoke")
def revoke(code_id: int, db: Session = Depends(get_db), user: User = Depends(issuer_user)):
    lock_account(db, user.id, issuer=True)
    revoked = db.execute(update(Invite).where(
        Invite.id == code_id, Invite.issuer_id == user.id, *available()
    ).values(revoked=True))
    if revoked.rowcount != 1:
        raise HTTPException(409, UNAVAILABLE)
    db.commit()
    return {"ok": True}


@router.post("/preview")
def preview(body: Redemption, db: Session = Depends(get_db), user: User = Depends(current_user)):
    row = db.scalar(select(Invite).where(Invite.digest == digest(body.code), *available()))
    if row is None:
        raise HTTPException(409, UNAVAILABLE)
    return dict(kind=row.kind, amount=row.amount)


@router.post("/redeem")
def redeem(body: Redemption, db: Session = Depends(get_db), user: User = Depends(current_user)):
    lock_account(db, user.id)
    now = quota.utcnow()
    row = db.scalar(update(Invite).where(
        Invite.digest == digest(body.code), *available()
    ).values(redeemed_by=user.id, redeemed_at=now).returning(Invite))
    if row is None:
        raise HTTPException(409, UNAVAILABLE)
    if row.kind != "count":
        latest = db.scalar(select(func.max(Invite.ends_at)).where(Invite.redeemed_by == user.id))
        row.starts_at = max(now, latest or now)
        row.ends_at = quota.end_date(row.starts_at, row.kind)
    result = quota.summary(db, user.id, now)
    db.commit()
    return result

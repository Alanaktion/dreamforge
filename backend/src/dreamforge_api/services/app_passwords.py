"""App passwords: random secrets for WebDAV clients, which only know HTTP Basic sign-in.

A client stores its password, so it gets one that can be revoked alone and that opens project
files only, never the API. The secret is 160 random bits, so a plain SHA-256 is enough to
store it and guessing needs no throttle.
"""

import hashlib
import logging
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import OperationalError
from sqlmodel import Session, col, select

from ..db import get_engine
from ..models import AppPassword, User
from ..utils import generate_id, iso_now

log = logging.getLogger(__name__)
ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"
USED_PRECISION = timedelta(hours=1)  # so a busy client does not write on every request


def _hash(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()


def list_for(db: Session, user_id: str) -> list[AppPassword]:
    return list(
        db.exec(
            select(AppPassword)
            .where(AppPassword.user_id == user_id)
            .order_by(col(AppPassword.created_at))
        ).all()
    )


def create(db: Session, user_id: str, name: str) -> tuple[AppPassword, str]:
    password = "-".join("".join(secrets.choice(ALPHABET) for _ in range(8)) for _ in range(4))
    row = AppPassword(
        id=generate_id(),
        user_id=user_id,
        name=name,
        token_hash=_hash(password),
        created_at=iso_now(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, password


def revoke(db: Session, user_id: str, password_id: str) -> bool:
    row = db.get(AppPassword, password_id)
    if row is None or row.user_id != user_id:
        return False
    db.delete(row)
    db.commit()
    return True


def authenticate(username: str, password: str) -> str | None:
    """The id of the user these credentials sign in, or None. ``username`` is the account's
    username or email."""
    with Session(get_engine()) as db:
        row = db.exec(
            select(AppPassword).where(AppPassword.token_hash == _hash(password.strip()))
        ).first()
        user = db.get(User, row.user_id) if row else None
        if row is None or user is None or user.disabled or user.must_change_password:
            return None
        username = username.strip()
        if username != user.username and username.lower() != user.email.lower():
            return None
        user_id, password_id, last_used = user.id, row.id, row.last_used_at
    stale = iso_now(datetime.now(UTC) - USED_PRECISION)
    if last_used is None or last_used < stale:
        _mark_used(password_id)
    return user_id


def _mark_used(password_id: str) -> None:
    try:
        with Session(get_engine(write=True)) as db:
            row = db.get(AppPassword, password_id)
            if row is not None:
                row.last_used_at = iso_now()
                db.add(row)
                db.commit()
    except OperationalError:  # the database is busy: the next request records it
        log.debug("Could not record app password use", exc_info=True)

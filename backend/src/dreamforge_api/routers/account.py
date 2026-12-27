from fastapi import APIRouter, HTTPException, Response

from ..config import get_settings
from ..db import Db
from ..deps import CurrentAuth, PendingAuth
from ..passwords import verify_password
from ..schemas import (
    AccountDelete,
    AccountInfo,
    AccountUpdate,
    AppPasswordCreate,
    AppPasswordCreated,
    AppPasswordList,
    Ok,
)
from ..services import app_passwords
from ..services.accounts import AccountError, delete_account, owned_project_names, update_profile
from ..services.sessions import COOKIE_NAME
from ..throttle import allow_attempt

router = APIRouter(prefix="/account", tags=["account"])


def _throttle(user_id: str) -> None:
    if not allow_attempt(f"account:{user_id}"):
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")


@router.get("", response_model=AccountInfo)
def account(auth: PendingAuth, db: Db):
    return {"user": auth.user, "owned_projects": owned_project_names(db, auth.user.id)}


@router.patch("", response_model=AccountInfo)
def update_account(body: AccountUpdate, auth: PendingAuth, db: Db):
    _throttle(auth.user.id)
    if not verify_password(body.current_password, auth.user.password_hash):
        raise HTTPException(400, "Current password is incorrect")
    try:
        user = update_profile(
            db,
            auth.user,
            auth.session.id,
            email=body.email,
            username=body.username,
            new_password=body.password,
            logout_others=body.logout_others,
        )
    except AccountError as err:
        raise HTTPException(400, str(err)) from err
    return {"user": user, "owned_projects": owned_project_names(db, user.id)}


@router.delete("", response_model=Ok)
def remove_account(body: AccountDelete, auth: PendingAuth, response: Response, db: Db):
    _throttle(auth.user.id)
    if not verify_password(body.password, auth.user.password_hash):
        raise HTTPException(400, "Password is incorrect")
    if body.confirm != "DELETE":
        raise HTTPException(400, "Type DELETE to confirm")
    try:
        delete_account(db, auth.user.id)
    except AccountError as err:
        raise HTTPException(400, str(err)) from err
    response.delete_cookie(COOKIE_NAME, path="/")
    return {}


@router.get("/app-passwords", response_model=AppPasswordList)
def list_app_passwords(auth: CurrentAuth, db: Db):
    return {
        "available": get_settings().webdav,
        "passwords": app_passwords.list_for(db, auth.user.id),
    }


@router.post("/app-passwords", response_model=AppPasswordCreated, status_code=201)
def create_app_password(body: AppPasswordCreate, auth: CurrentAuth, db: Db):
    """The only response that holds the password itself: just its hash is stored."""
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Name the app password, for example after the device")
    _throttle(auth.user.id)
    if not verify_password(body.current_password, auth.user.password_hash):
        raise HTTPException(400, "Current password is incorrect")
    row, password = app_passwords.create(db, auth.user.id, name)
    return {**row.model_dump(), "password": password}


@router.delete("/app-passwords/{password_id}", response_model=Ok)
def revoke_app_password(password_id: str, auth: CurrentAuth, db: Db):
    if not app_passwords.revoke(db, auth.user.id, password_id):
        raise HTTPException(404, "App password not found")
    return {}

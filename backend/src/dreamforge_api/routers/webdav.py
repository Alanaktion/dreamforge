"""Turning WebDAV access to a project's files on or off. Serving them is in dav.py."""

from fastapi import APIRouter, HTTPException

from ..config import get_settings
from ..db import Db
from ..deps import CurrentAuth
from ..schemas import Ok, WebdavSettings, WebdavStatus
from ..services import webdav
from .projects import _owner

router = APIRouter(prefix="/projects", tags=["webdav"])

_OWNER_ONLY = "Only the owner can manage WebDAV access"


@router.get("/{project_id}/webdav", response_model=WebdavStatus)
def status(project_id: str, auth: CurrentAuth, db: Db):
    project = _owner(db, project_id, auth, _OWNER_ONLY)
    folder = next(
        (name for name, p in webdav.open_projects(db, auth.user.id).items() if p.id == project.id),
        webdav.folder_name(project.name),
    )
    return {"available": get_settings().webdav, "enabled": project.webdav, "folder": folder}


@router.put("/{project_id}/webdav", response_model=Ok)
def configure(project_id: str, body: WebdavSettings, auth: CurrentAuth, db: Db):
    project = _owner(db, project_id, auth, _OWNER_ONLY)
    if body.enabled and not get_settings().webdav:
        raise HTTPException(404, "WebDAV is not available on this server")
    project.webdav = body.enabled
    db.add(project)
    db.commit()
    return {}

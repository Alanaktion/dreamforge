"""Git sync for a project: settings, status, commit and sync. Owner only, like backups."""

from fastapi import APIRouter, HTTPException

from ..db import Db
from ..deps import CurrentAuth
from ..models import Project, ProjectGit
from ..schemas import (
    GitCommitRequest,
    GitCommitResult,
    GitSettings,
    GitStatus,
    GitSyncRequest,
    GitSyncResult,
    Ok,
)
from ..services import git_sync
from ..utils import iso_now
from .projects import _owner

router = APIRouter(prefix="/projects", tags=["git"])

_OWNER_ONLY = "Only the owner can manage git sync"


def _project(db: Db, project_id: str, auth: CurrentAuth) -> Project:
    project = _owner(db, project_id, auth, _OWNER_ONLY)
    if not git_sync.available():
        raise HTTPException(404, "Git sync is not available on this server")
    return project


def _identity(value: str, fallback: str) -> str:
    value = value.strip()
    if any(c in value for c in "<>\n\r\0"):
        raise HTTPException(400, "Names and emails cannot contain <, > or line breaks")
    return value or fallback


@router.get("/{project_id}/git", response_model=GitStatus)
def status(project_id: str, auth: CurrentAuth, db: Db):
    _owner(db, project_id, auth, _OWNER_ONLY)
    if not git_sync.available():
        return {"available": False, "configured": False}
    lfs_available = git_sync.lfs_available()
    row = db.get(ProjectGit, project_id)
    if row is None:
        return {"available": True, "configured": False, "lfs_available": lfs_available}
    config = git_sync.load_config(project_id)
    return {
        "available": True,
        "configured": True,
        "running": git_sync.is_running(project_id),
        "remote_url": row.remote_url,
        "branch": row.branch,
        "username": row.username,
        "has_token": bool(row.token),
        "auto_commit_minutes": row.auto_commit_minutes,
        "auto_sync": row.auto_sync,
        "lfs": row.lfs,
        "lfs_available": lfs_available,
        "author_name": row.author_name,
        "author_email": row.author_email,
        "last_commit_at": row.last_commit_at,
        "last_sync_at": row.last_sync_at,
        "last_status": row.last_status,
        "last_error": row.last_error,
        "pending_changes": git_sync.pending_changes(config) if config else 0,
        "history": git_sync.history(config) if config else [],
        "recovered_refs": git_sync.recovered_refs(config) if config else [],
    }


@router.put("/{project_id}/git", response_model=Ok)
def configure(project_id: str, body: GitSettings, auth: CurrentAuth, db: Db):
    _project(db, project_id, auth)
    try:
        remote = git_sync.validate_remote(body.remote_url) if body.remote_url.strip() else None
        branch = git_sync.validate_branch(body.branch or "main")
    except ValueError as cause:
        raise HTTPException(400, str(cause)) from cause
    if body.lfs and not git_sync.lfs_available():
        raise HTTPException(400, "Git LFS is not installed on this server")
    try:
        with git_sync.running(project_id):
            now = iso_now()
            row = db.get(ProjectGit, project_id) or ProjectGit(
                project_id=project_id, created_at=now, updated_at=now
            )
            row.remote_url = remote
            row.branch = branch
            row.username = body.username.strip() or None
            if body.token is not None:
                row.token = body.token.strip() or None
            row.auto_commit_minutes = body.auto_commit_minutes
            row.auto_sync = body.auto_sync
            row.lfs = body.lfs
            row.author_name = _identity(body.author_name, "DreamForge")
            row.author_email = _identity(body.author_email, "dreamforge@localhost")
            row.updated_at = now
            db.add(row)
            db.commit()
            config = git_sync.load_config(project_id)
            if config is not None:
                try:
                    git_sync.ensure_repo(config)
                except git_sync.GitSyncError as cause:
                    raise HTTPException(500, str(cause)) from cause
    except git_sync.GitBusy as cause:
        raise HTTPException(409, str(cause)) from cause
    return {}


@router.delete("/{project_id}/git", response_model=Ok)
def disconnect(project_id: str, auth: CurrentAuth, db: Db):
    """Turn git sync off. The project keeps its .git folder, so the history stays."""
    _owner(db, project_id, auth, _OWNER_ONLY)
    row = db.get(ProjectGit, project_id)
    if row is not None:
        db.delete(row)
        db.commit()
    return {}


@router.post("/{project_id}/git/commit", response_model=GitCommitResult)
def commit(project_id: str, body: GitCommitRequest, auth: CurrentAuth, db: Db):
    _project(db, project_id, auth)
    db.rollback()  # the commit refreshes metadata.json in a session of its own
    try:
        return {"committed": git_sync.commit(project_id, body.message)}
    except git_sync.GitSyncError as cause:
        raise HTTPException(409, str(cause)) from cause


@router.post("/{project_id}/git/sync", response_model=GitSyncResult)
def sync(project_id: str, body: GitSyncRequest, auth: CurrentAuth, db: Db):
    _project(db, project_id, auth)
    db.rollback()  # never hold the write lock through network steps
    try:
        return git_sync.sync(project_id, body.prefer)
    except git_sync.GitSyncError as cause:
        raise HTTPException(409, str(cause)) from cause

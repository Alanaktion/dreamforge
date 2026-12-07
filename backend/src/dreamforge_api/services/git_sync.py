"""Sync a project folder with a git repository, the way SilverBullet's git plugin syncs a space.

A project with git sync turned on is a git working tree (``<project>/.git``). A commit stages
every file and commits it ("Snapshot" unless the owner wrote a message). A sync commits,
fetches the remote branch, merges it and pushes. Automatic runs repeat that every
``auto_commit_minutes``; they only commit when ``auto_sync`` is off or there is no remote.

Locks: the network steps (ls-remote, fetch, push) hold no lock. Staging and merging read or
change the working tree, so they hold the project lock, and both are quick. Callers must not
hold the database write lock (refresh_metadata and the status updates open their own).

A merge that conflicts is aborted, so the project is left as it was, and the sync reports
the conflicting files. The owner can then sync again preferring this server's version or
the remote's (``git merge -X ours|theirs``).

With LFS turned on, images (and future attachments) are stored in Git LFS: a managed block
in .gitattributes routes them, objects are fetched before the merge and pushed before the
branch, so neither network step happens under the project lock.
"""

import logging
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from sqlmodel import Session, select

from ..config import get_settings
from ..db import get_engine
from ..models import Project, ProjectGit
from ..storage import project_lock
from ..utils import iso_now
from .archives import refresh_metadata
from .entities import scan_project
from .members import project_path

log = logging.getLogger("dreamforge")

Prefer = Literal["ours", "theirs"]
SNAPSHOT_MESSAGE = "Snapshot"
MERGE_MESSAGE = "Merge remote changes"
HISTORY_LENGTH = 20
RESTORE_MARKER = "dreamforge-restore"
EXCLUDE = "*.tmp\n.*.tmp\n*.corrupt-*\nbackup-settings.json\n.DS_Store\n"
_CREDENTIAL_HELPER = (
    '!f() { test "$1" = get || exit 0; '
    'echo "username=${DREAMFORGE_GIT_USERNAME}"; echo "password=${DREAMFORGE_GIT_TOKEN}"; }; f'
)
LFS_PATTERNS = ("images/**", ".trash/images/**", "attachments/**")
_LFS_BEGIN = "# DreamForge: large files in Git LFS (managed by DreamForge)"
_LFS_END = "# End of DreamForge LFS"
_LFS_FILTER = {
    "filter.lfs.clean": "git-lfs clean -- %f",
    "filter.lfs.smudge": "git-lfs smudge -- %f",
    "filter.lfs.process": "git-lfs filter-process",
    "filter.lfs.required": "true",
}
_SCP_LIKE = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[^\s]+$")
_BRANCH = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")

_running: set[str] = set()
_running_guard = threading.Lock()
_last_auto: dict[str, float] = {}


class GitSyncError(Exception):
    """A sync or commit that failed. The message is for users."""


class GitBusy(GitSyncError):
    pass


class GitTimeout(GitSyncError):
    pass


class GitConflict(GitSyncError):
    def __init__(self, files: list[str]):
        shown = ", ".join(files[:10]) + (f" and {len(files) - 10} more" if len(files) > 10 else "")
        super().__init__(
            "The remote has changes that conflict with this project"
            + (f" ({shown})" if shown else "")
            + ". Nothing was merged. Sync again keeping one side's version of the conflicts."
        )
        self.files = files


@dataclass(frozen=True)
class GitConfig:
    project_id: str
    base: Path
    remote_url: str | None
    branch: str
    username: str | None
    token: str | None
    author_name: str
    author_email: str
    auto_commit_minutes: int
    auto_sync: bool
    lfs: bool = False


def available() -> bool:
    return get_settings().git_sync and shutil.which("git") is not None


def lfs_available() -> bool:
    return shutil.which("git-lfs") is not None


# --- Validation -----------------------------------------------------------------------------


def remote_protocol(url: str) -> str | None:
    if _SCP_LIKE.match(url) and "://" not in url:
        return "ssh"
    scheme = urlsplit(url).scheme.lower()
    return scheme or None


def validate_remote(url: str) -> str:
    """The remote URL, or ValueError with a message for users. Only the protocols in
    GIT_SYNC_PROTOCOLS are accepted (https and ssh unless the server says otherwise), and
    credentials go in the token field, never in the URL."""
    url = url.strip()
    if any(c.isspace() for c in url):
        raise ValueError("A repository URL cannot contain spaces")
    if not url or len(url) > 2000 or url.startswith("-"):
        raise ValueError("Enter the repository's URL")
    protocol = remote_protocol(url)
    allowed = get_settings().git_protocols
    if protocol is None or protocol not in allowed:
        names = " or ".join(sorted(allowed)) or "nothing (git sync is limited by the server)"
        raise ValueError(f"Use a {names} URL for the repository")
    if "://" in url:
        parts = urlsplit(url)
        if protocol != "file" and not parts.hostname:
            raise ValueError("Enter the repository's URL")
        if parts.password is not None or (protocol in ("http", "https") and "@" in parts.netloc):
            raise ValueError("Put the username and token in their own fields, not in the URL")
    return url


def validate_branch(branch: str) -> str:
    branch = branch.strip()
    if (
        not _BRANCH.match(branch)
        or branch.startswith(("-", "/", "."))
        or branch.endswith(("/", ".", ".lock"))
        or ".." in branch
        or "//" in branch
        or "/." in branch
    ):
        raise ValueError("Enter a valid branch name, like main")
    try:
        valid = subprocess.run(
            ["git", "check-ref-format", f"refs/heads/{branch}"],
            capture_output=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as cause:
        raise ValueError("Cannot check the branch name: git is not working") from cause
    if valid.returncode != 0:
        raise ValueError("Enter a valid branch name, like main")
    return branch


# --- Running git ----------------------------------------------------------------------------


def _env(config: GitConfig) -> dict[str, str]:
    settings = get_settings()
    env = dict(os.environ)
    env.update(
        {
            "LC_ALL": "C",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_ALLOW_PROTOCOL": ":".join(sorted(settings.git_protocols)),
            "GIT_HTTP_LOW_SPEED_LIMIT": "1000",
            "GIT_HTTP_LOW_SPEED_TIME": "60",
            "GIT_AUTHOR_NAME": config.author_name,
            "GIT_AUTHOR_EMAIL": config.author_email,
            "GIT_COMMITTER_NAME": config.author_name,
            "GIT_COMMITTER_EMAIL": config.author_email,
        }
    )
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_PARAMETERS"):
        env.pop(name, None)
    overrides = [
        ("core.hooksPath", os.devnull),
        ("core.symlinks", "false"),
        ("core.autocrlf", "false"),
        ("core.fsmonitor", "false"),
        ("commit.gpgSign", "false"),
        ("credential.helper", ""),
    ]
    if config.token:
        env["DREAMFORGE_GIT_USERNAME"] = config.username or "git"
        env["DREAMFORGE_GIT_TOKEN"] = config.token
        overrides.append(("credential.helper", _CREDENTIAL_HELPER))
    env["GIT_CONFIG_COUNT"] = str(len(overrides))
    for i, (key, value) in enumerate(overrides):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = value
    return env


def _git(
    config: GitConfig, *args: str, check: bool = True, network: bool = False
) -> subprocess.CompletedProcess[str]:
    timeout = get_settings().git_timeout if network else 120
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=config.base,
            env=_env(config),
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as cause:
        raise GitTimeout(f"git {args[0]} took longer than {timeout} seconds") from cause
    except FileNotFoundError as cause:
        raise GitSyncError("git is not installed on the server") from cause
    if check and result.returncode != 0:
        raise GitSyncError(_describe(args[0], result))
    return result


def _describe(command: str, result: subprocess.CompletedProcess[str]) -> str:
    lines = [
        line.strip()
        for line in (result.stderr or result.stdout or "").splitlines()
        if line.strip() and not line.startswith("hint:")
    ]
    detail = " ".join(lines)[:500] or f"exit code {result.returncode}"
    return f"git {command} failed: {detail}"


def ensure_repo(config: GitConfig) -> None:
    """Make the project folder a repository (once) and point origin at the remote."""
    if not (config.base / ".git").exists():
        _git(config, "init", "--quiet", "--initial-branch", config.branch)
    exclude = config.base / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    if not exclude.exists() or exclude.read_text() != EXCLUDE:
        exclude.write_text(EXCLUDE)
    if config.remote_url:
        _git(config, "config", "remote.origin.url", config.remote_url)
    else:
        _git(config, "config", "--unset", "remote.origin.url", check=False)
    _set_up_lfs(config)
    current = _git(config, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    if current.returncode == 0 and current.stdout.strip() != config.branch:
        if _head(config) is None:
            _git(config, "symbolic-ref", "HEAD", f"refs/heads/{config.branch}")
        else:
            _git(config, "branch", "--move", "--force", config.branch)


def _set_up_lfs(config: GitConfig) -> None:
    """Images (and future attachments) go to Git LFS when the owner turns it on. The rules
    live in a marked block of .gitattributes, so clones of the repository use LFS too; the
    rest of that file is left alone."""
    if config.lfs and not lfs_available():
        raise GitSyncError("Git LFS is not installed on the server")
    if lfs_available():  # also for a remote that already keeps files in LFS
        for key, value in _LFS_FILTER.items():
            _git(config, "config", key, value)
    path = config.base / ".gitattributes"
    text = path.read_text() if path.exists() else ""
    lines = text.splitlines()
    if _LFS_BEGIN in lines and _LFS_END in lines[lines.index(_LFS_BEGIN) :]:
        start = lines.index(_LFS_BEGIN)
        end = lines.index(_LFS_END, start)
        lines = lines[:start] + lines[end + 1 :]
    if config.lfs:
        lines += [_LFS_BEGIN]
        lines += [f"{pattern} filter=lfs diff=lfs merge=lfs -text" for pattern in LFS_PATTERNS]
        lines += [_LFS_END]
    updated = "\n".join(lines) + "\n" if lines else ""
    if updated == text:
        return
    with project_lock(config.project_id):
        if updated:
            path.write_text(updated)
        else:
            path.unlink(missing_ok=True)


def _head(config: GitConfig) -> str | None:
    result = _git(config, "rev-parse", "--verify", "--quiet", "HEAD", check=False)
    return result.stdout.strip() or None


def _remote_ref(config: GitConfig) -> str:
    return f"refs/remotes/origin/{config.branch}"


# --- Commit and sync ------------------------------------------------------------------------


def _stage_and_commit(config: GitConfig, message: str) -> bool:
    """Stage every file and commit. Holds the project lock for both, so the commit is one
    consistent picture of the project. Returns whether there was anything to commit."""
    with project_lock(config.project_id):
        _git(config, "add", "--all")
        if (
            _head(config) is not None
            and (
                _git(
                    config,
                    "diff",
                    "--cached",
                    "--quiet",
                    "HEAD",
                    "--",
                    ".gitattributes",
                    check=False,
                )
            ).returncode
            != 0
        ):
            _git(config, "add", "--renormalize", ".")  # store already-tracked files the new way
        staged = _git(config, "diff", "--cached", "--quiet", check=False)
        if staged.returncode == 0 and _head(config) is not None:
            return False
        _git(config, "commit", "--quiet", "--allow-empty", "--no-verify", "-m", message)
        return True


def _commit(config: GitConfig, message: str) -> bool:
    refresh_metadata(config.project_id)
    ensure_repo(config)
    return _stage_and_commit(config, message)


def _merge(config: GitConfig, prefer: Prefer | None) -> tuple[bool, bool]:
    """Merge the fetched remote branch. Returns whether the project's files changed, and
    whether it committed edits made since the sync's first commit."""
    remote = _remote_ref(config)
    with project_lock(config.project_id):
        committed = _stage_and_commit(config, SNAPSHOT_MESSAGE)  # writes since the commit
        before = _head(config)
        if before is None:
            raise GitSyncError("Nothing has been committed yet")
        if _git(config, "merge-base", "--is-ancestor", remote, "HEAD", check=False).returncode == 0:
            return False, committed
        if _git(config, "merge-base", "HEAD", remote, check=False).returncode != 0:
            raise GitSyncError(
                "The remote branch has a history of its own, unrelated to this project. "
                "Connect the project to an empty repository, or to one it was synced with "
                "before."
            )
        args = ["merge", "--no-edit", "--no-verify", "-m", MERGE_MESSAGE]
        if prefer:
            args += ["-X", prefer]
        try:
            result = _git(config, *args, remote, check=False)
        except GitTimeout as cause:
            try:
                _restore(config, before)
            except GitSyncError as failure:
                raise failure from cause
            raise
        if result.returncode != 0:
            conflicted = _git(config, "diff", "--name-only", "--diff-filter=U", check=False)
            files = [f for f in conflicted.stdout.splitlines() if f]
            _git(config, "merge", "--abort", check=False)
            if files:
                raise GitConflict(files)
            raise GitSyncError(_describe("merge", result))
        return _head(config) != before, committed


def _remove_stale_lock(config: GitConfig) -> None:
    """A git process killed on timeout (or a server crash) leaves index.lock behind. Every
    git command that takes that lock runs inside _Running (status and history run with
    GIT_OPTIONAL_LOCKS=0), so inside _Running a lock that exists is a stale one."""
    (config.base / ".git" / "index.lock").unlink(missing_ok=True)


def _restore(config: GitConfig, head: str) -> list[str]:
    """Undo a merge that was killed part way. Everything was committed just before it, under
    the same project lock, so resetting to that commit (and removing files the merge added)
    loses nothing; ignored files are kept. Until the undo succeeds a marker holds the commit
    (first line) and any refs where edits were saved meanwhile (later lines), and every sync
    or commit repairs first rather than commit a half-merged tree. Returns those refs."""
    marker = config.base / ".git" / RESTORE_MARKER
    if not marker.exists():
        marker.write_text(head + "\n")
    _remove_stale_lock(config)
    (config.base / ".git" / "MERGE_HEAD").unlink(missing_ok=True)
    try:
        reset = _git(config, "reset", "--quiet", "--hard", head, check=False)
        if reset.returncode != 0:
            raise GitSyncError(_describe("reset", reset))
        _git(config, "clean", "--quiet", "--force", "-d")
    except GitSyncError as cause:
        raise GitSyncError(
            "An interrupted merge could not be undone, so syncing and committing are paused "
            f"until it is. Each sync tries the repair again. ({cause})"
        ) from cause
    saved = marker.read_text().split()[1:]
    marker.unlink()
    return saved


def _repair_interrupted_merge(config: GitConfig) -> None:
    """Retry an undo that failed. The project may have been edited since, and the reset would
    discard those edits, so first save the whole working tree (tracked and new files) as a
    commit under refs/dreamforge/recovered/, noted in the marker so a later attempt still
    reports it. Once the undo succeeds, stop with a message naming every saved ref."""
    marker = config.base / ".git" / RESTORE_MARKER
    if not marker.exists():
        return
    with project_lock(config.project_id):
        head = marker.read_text().split()[0]
        ref = _save_working_tree(config, head)
        if ref:
            with marker.open("a") as file:
                file.write(ref + "\n")
        saved = _restore(config, head)
    if saved:
        refs = ", ".join(saved)
        raise GitSyncError(
            "An interrupted merge was undone. Edits made while it was pending were saved in "
            f"git as {refs} (see `git show <ref>`); they are no longer in the project."
        )


def _save_working_tree(config: GitConfig, head: str) -> str | None:
    _remove_stale_lock(config)
    _git(config, "add", "--all")
    tree = _git(config, "write-tree").stdout.strip()
    if tree == _git(config, "rev-parse", f"{head}^{{tree}}").stdout.strip():
        return None
    message = "Edits saved while repairing an interrupted merge"
    commit = _git(config, "commit-tree", tree, "-p", head, "-m", message).stdout.strip()
    ref = f"refs/dreamforge/recovered/{commit[:12]}"
    _git(config, "update-ref", ref, commit)
    return ref


def _fetch(config: GitConfig) -> bool:
    """Fetch the remote branch. False when the remote does not have the branch yet."""
    found = _git(
        config,
        "ls-remote",
        "--exit-code",
        "--heads",
        "origin",
        f"refs/heads/{config.branch}",
        check=False,
        network=True,
    )
    if found.returncode == 2:
        _git(config, "update-ref", "-d", _remote_ref(config), check=False)
        return False
    if found.returncode != 0:
        raise GitSyncError(_describe("ls-remote", found))
    _git(
        config,
        "fetch",
        "--quiet",
        "--no-tags",
        "--no-write-fetch-head",
        "origin",
        f"+refs/heads/{config.branch}:{_remote_ref(config)}",
        network=True,
    )
    if _lfs_in_use(config):
        # Download the large files now, with no lock held, so the merge finds them locally.
        _git(config, "lfs", "fetch", "origin", _remote_ref(config), network=True)
    return True


def _lfs_in_use(config: GitConfig) -> bool:
    attributes = config.base / ".gitattributes"
    return lfs_available() and attributes.exists() and "filter=lfs" in attributes.read_text()


def _push(config: GitConfig, remote_exists: bool) -> bool:
    if remote_exists:
        ahead = _git(config, "rev-list", "--count", f"{_remote_ref(config)}..HEAD")
        if ahead.stdout.strip() == "0":
            return False
    elif _head(config) is None:
        return False
    if _lfs_in_use(config):
        _git(config, "lfs", "push", "origin", "HEAD", network=True)
    result = _git(
        config,
        "push",
        "--quiet",
        "--no-verify",
        "origin",
        f"HEAD:refs/heads/{config.branch}",
        check=False,
        network=True,
    )
    if result.returncode != 0:
        if "rejected" in result.stderr or "fetch first" in result.stderr:
            raise GitSyncError(
                "The remote changed while syncing. Sync again to merge those changes."
            )
        raise GitSyncError(_describe("push", result))
    _git(config, "update-ref", _remote_ref(config), "HEAD")
    return True


def _reindex(project_id: str) -> None:
    with Session(get_engine(write=True)) as writer:
        writer.connection()  # BEGIN IMMEDIATE before scan_project takes the project lock
        project = writer.get(Project, project_id)
        if project is not None:
            scan_project(writer, project)


# --- Entry points ---------------------------------------------------------------------------


def load_config(project_id: str) -> GitConfig | None:
    with Session(get_engine()) as db:
        row = db.get(ProjectGit, project_id)
        project = db.get(Project, project_id)
        if row is None or project is None:
            return None
        return GitConfig(
            project_id=project_id,
            base=project_path(project),
            remote_url=row.remote_url,
            branch=row.branch,
            username=row.username,
            token=row.token,
            author_name=row.author_name,
            author_email=row.author_email,
            auto_commit_minutes=row.auto_commit_minutes,
            auto_sync=row.auto_sync,
            lfs=row.lfs,
        )


def _record(project_id: str, **values: str | None) -> None:
    try:
        with Session(get_engine(write=True)) as db:
            row = db.get(ProjectGit, project_id)
            if row is None:
                return
            for key, value in values.items():
                setattr(row, key, value)
            db.add(row)
            db.commit()
    except Exception:  # the status line is not worth failing the sync for
        log.exception("Could not record git sync status for project %s", project_id)


class _Running:
    def __init__(self, project_id: str):
        self.project_id = project_id

    def __enter__(self) -> None:
        with _running_guard:
            if self.project_id in _running:
                raise GitBusy("A git sync is already running for this project")
            _running.add(self.project_id)

    def __exit__(self, *_exc: object) -> None:
        with _running_guard:
            _running.discard(self.project_id)


def running(project_id: str) -> "_Running":
    """Hold while changing a project's git settings, so no sync runs with the old ones."""
    return _Running(project_id)


def _guarded_config(project_id: str) -> GitConfig:
    config = load_config(project_id)
    if config is None:
        raise GitSyncError("Git sync is not set up for this project")
    if (config.base / ".git").exists():
        _remove_stale_lock(config)
        try:
            _repair_interrupted_merge(config)
        except GitSyncError as error:
            _record(project_id, last_status="error", last_error=str(error))
            raise
    return config


def is_running(project_id: str) -> bool:
    with _running_guard:
        return project_id in _running


def commit(project_id: str, message: str | None = None) -> bool:
    """Commit the project as it is now. Returns whether there was anything to commit."""
    with _Running(project_id):
        config = _guarded_config(project_id)
        try:
            committed = _commit(config, (message or "").strip() or SNAPSHOT_MESSAGE)
        except GitSyncError as error:
            _record(project_id, last_status="error", last_error=str(error))
            raise
        if committed:
            _record(project_id, last_commit_at=iso_now())
        return committed


def sync(project_id: str, prefer: Prefer | None = None) -> dict[str, bool]:
    """Commit, pull (fetch and merge) and push, as SilverBullet's "Git: Sync"."""
    with _Running(project_id):
        config = _guarded_config(project_id)
        if not config.remote_url:
            raise GitSyncError("Add a remote repository to sync with")
        try:
            committed = _commit(config, SNAPSHOT_MESSAGE)
            if committed:
                _record(project_id, last_commit_at=iso_now())
            remote_exists = _fetch(config)
            pulled, merge_committed = _merge(config, prefer) if remote_exists else (False, False)
            committed = committed or merge_committed
            if pulled:
                _reindex(project_id)
            pushed = _push(config, remote_exists)
        except GitConflict as error:
            _record(project_id, last_status="conflict", last_error=str(error))
            raise
        except GitSyncError as error:
            _record(project_id, last_status="error", last_error=str(error))
            raise
        now = iso_now()
        _record(
            project_id,
            last_status="ok",
            last_error=None,
            last_sync_at=now,
            **({"last_commit_at": now} if merge_committed else {}),
        )
        return {"committed": committed, "pulled": pulled, "pushed": pushed}


def history(config: GitConfig) -> list[dict[str, str]]:
    if not (config.base / ".git").exists():
        return []
    result = _git(
        config,
        "log",
        f"--max-count={HISTORY_LENGTH}",
        "--format=%H%x1f%an%x1f%aI%x1f%s",
        check=False,
    )
    if result.returncode != 0:
        return []
    entries = []
    for line in result.stdout.splitlines():
        parts = line.split("\x1f")
        if len(parts) == 4:
            entries.append(
                {"hash": parts[0], "author": parts[1], "date": parts[2], "message": parts[3]}
            )
    return entries


def recovered_refs(config: GitConfig) -> list[str]:
    """Edits saved while repairing an interrupted merge. They stay listed (and in git) until
    the owner deletes the refs."""
    if not (config.base / ".git").exists():
        return []
    result = _git(
        config, "for-each-ref", "--format=%(refname)", "refs/dreamforge/recovered/", check=False
    )
    return [line for line in result.stdout.splitlines() if line]


def pending_changes(config: GitConfig) -> int:
    if not (config.base / ".git").exists():
        return 0
    result = _git(config, "status", "--porcelain", "--untracked-files=all", check=False)
    return len([line for line in result.stdout.splitlines() if line.strip()])


def run_due() -> None:
    """One scheduler pass: commit (and sync, when auto_sync is on and there is a remote)
    every project whose interval has passed since its last automatic run. The first pass
    after startup only starts each project's clock."""
    if not available():
        return
    with Session(get_engine()) as db:
        rows = db.exec(select(ProjectGit).where(ProjectGit.auto_commit_minutes > 0)).all()
        due = [
            (r.project_id, r.auto_commit_minutes, r.auto_sync and bool(r.remote_url)) for r in rows
        ]
    now = time.monotonic()
    for project_id, minutes, full in due:
        last = _last_auto.get(project_id)
        if last is None:
            _last_auto[project_id] = now
            continue
        if now - last < minutes * 60 or is_running(project_id):
            continue
        _last_auto[project_id] = now
        try:
            if full:
                sync(project_id)
            else:
                commit(project_id)
        except GitSyncError as error:
            log.warning("Automatic git sync failed for project %s: %s", project_id, error)
        except Exception:  # one project's failure must not stop the others
            log.exception("Automatic git sync failed for project %s", project_id)

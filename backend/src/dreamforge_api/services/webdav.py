"""Project files as WebDAV clients see and change them (the protocol itself is in dav.py).

Clients get the project folder as it is on disk, with these differences:

- ``.git`` and ``.trash`` are hidden, and DreamForge's own JSON files are read-only;
- entity, chapter and scene files keep the frontmatter the app relies on (above all ``id``),
  whatever an editor writes over them;
- deleting an entity, scene, chapter, story or image moves it to the project's trash;
- temporary files (``.DS_Store``, ``._name``, ``name~``, editors' save files) live in a scratch
  folder beside the projects, so git sync, backups and the app never see them. The name alone
  decides where a file lives, so clients cannot tell. Scratch files are purged after a day.

Editors often save by moving the old file aside and the new one into place. The first step
sends an entity to the trash, so writing a file back with a trashed item's id takes that item
out of the trash first, with its relations, bookmarks and image links.

Each step that touches the database is one ``_writing`` block, which takes the locks in the
order storage.py asks for and commits once.
"""

import logging
import os
import re
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from sqlmodel import Session, col, or_, select

from ..config import get_settings
from ..db import get_engine
from ..markdown import (
    MarkdownError,
    markdown_file_id,
    parse_markdown,
    read_markdown_file,
    serialize_markdown,
)
from ..models import Project, ProjectImage, ProjectMember, TrashItem
from ..storage import StorageError, project_lock, write_file_atomic
from ..utils import generate_id, is_safe_path_segment, iso_now
from . import images, stories, trash, writing
from .entities import (
    ENTITY_DIRS,
    ROUTE_TO_TYPE,
    resolve_entity_path,
    sync_entity_to_db,
)
from .members import get_project_access, project_path, scratch_dir
from .metadata import with_project_metadata

log = logging.getLogger(__name__)

SCRATCH_SECONDS = 86400
# How long after a delete the same path counts as an editor replacing the file.
REPLACE_WINDOW = timedelta(minutes=10)

Parts = tuple[str, ...]
FileKind = Literal["scratch", "entity", "scene", "chapter", "image", "locked", "other"]
FolderKind = Literal["scratch", "root", "fixed", "story", "chapter", "other"]


class Refused(Exception):
    """The request cannot be done; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class OpenProject:
    """A project the user can reach over WebDAV."""

    id: str
    name: str
    base: Path
    user_id: str
    can_write: bool


@dataclass(frozen=True)
class Place:
    project: OpenProject
    parts: Parts

    @property
    def path(self) -> Path:
        root = scratch_dir(self.project.id) if is_scratch(self.parts) else self.project.base
        return root.joinpath(*self.parts)

    @property
    def stem(self) -> str:
        return self.parts[-1].removesuffix(".md")


# --- Projects -------------------------------------------------------------------------------


def folder_name(name: str) -> str:
    """A project's name as a folder name that every client's system accepts."""
    cleaned = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', "-", name).strip().lstrip(".").rstrip(". ")
    return cleaned or "Project"


def open_projects(db: Session, user_id: str) -> dict[str, OpenProject]:
    """The user's projects with WebDAV on, by folder name. Projects whose names clash get
    part of their id added."""
    rows = db.exec(
        select(Project, ProjectMember.role)
        .outerjoin(
            ProjectMember,
            (col(ProjectMember.project_id) == col(Project.id))
            & (col(ProjectMember.user_id) == user_id),
        )
        .where(
            col(Project.webdav).is_(True),
            or_(col(Project.user_id) == user_id, col(ProjectMember.id).is_not(None)),
        )
        .order_by(col(Project.created_at))
    ).all()
    names = [folder_name(project.name) for project, _ in rows]
    folded = [name.casefold() for name in names]
    result = {}
    for (project, role), name in zip(rows, names, strict=True):
        if folded.count(name.casefold()) > 1:
            name = f"{name} ({project.id[:8]})"
        can_write = project.user_id == user_id or role == "editor"
        result[name] = OpenProject(
            project.id, project.name, project_path(project), user_id, can_write
        )
    return result


# --- What a path is -------------------------------------------------------------------------

_SCRATCH = re.compile(
    r"^\.|^~\$|~$|^(?:Thumbs\.db|desktop\.ini|4913)$|\.(?:tmp|swp|swx|part|crswap)$"
    r"|\.sb-[0-9a-f]+-\w+$",
    re.I,
)


def is_hidden(parts: Parts) -> bool:
    """Git's files and the trash, which clients can neither see nor create."""
    return any(p.lower().startswith(".git") for p in parts) or parts[:1] == (trash.TRASH_DIR,)


def is_scratch(parts: Parts) -> bool:
    return any(_SCRATCH.search(p) for p in parts)


def file_kind(parts: Parts) -> FileKind:
    if is_scratch(parts):
        return "scratch"
    name, top, depth = parts[-1], parts[0], len(parts)
    app_json = depth == 1 or top in ("stories", "plotlines")
    if app_json and (name.endswith(".json") or ".json.corrupt-" in name):
        return "locked"
    if name.endswith(".md") and _entity_type(parts) is not None:
        return "entity"
    if top == "stories" and depth == 5 and parts[2] == "chapters" and name == "chapter.md":
        return "chapter"
    if (
        top == "stories"
        and depth == 6
        and (parts[2], parts[4]) == ("chapters", "scenes")
        and name.endswith(".md")
    ):
        return "scene"
    if top == "images" and depth == 2 and images.extension(name):
        return "image"
    return "other"


def folder_kind(parts: Parts) -> FolderKind:
    if not parts:
        return "root"
    if is_scratch(parts):
        return "scratch"
    top, depth = parts[0], len(parts)
    if top == "stories":
        return {2: "story", 4: "chapter"}.get(depth, "fixed")  # type: ignore[return-value]
    if depth == 1 and (top in ROUTE_TO_TYPE or top in ("images", "plotlines", "templates")):
        return "fixed"
    if top == "notes" and depth == 2 and parts[1] in ("_project", "_story"):
        return "fixed"
    return "other"


def _entity_type(parts: Parts) -> str | None:
    if len(parts) == 3 and parts[:2] == ("notes", "_project"):
        return "note"
    if len(parts) == 2 and parts[0] != "notes":
        return ROUTE_TO_TYPE.get(parts[0])
    return None


def find(place: Place) -> Path | None:
    """The file or folder at ``place``, or None. Symlinks do not exist for clients: a synced
    repository could hold one that points out of the project."""
    if is_hidden(place.parts) or not all(is_safe_path_segment(p) for p in place.parts):
        return None
    path = place.path
    for step in (path, *path.parents[: max(len(place.parts) - 1, 0)]):
        if step.is_symlink():
            return None
    return path if path.is_file() or path.is_dir() else None


def names_in(place: Place) -> list[str]:
    """The names in a folder: its real files, and any scratch files that belong beside them."""
    inside_scratch = is_scratch(place.parts)
    names = set()
    if not inside_scratch and place.path.is_dir():
        for entry in os.scandir(place.path):
            if not entry.is_symlink() and not is_scratch((entry.name,)):
                names.add(entry.name)
    beside = scratch_dir(place.project.id).joinpath(*place.parts)
    if beside.is_dir():
        for entry in os.scandir(beside):
            if inside_scratch or is_scratch((entry.name,)):
                names.add(entry.name)
    return sorted(n for n in names if not is_hidden((*place.parts, n)))


# --- Checks ---------------------------------------------------------------------------------

_LOCKED = "DreamForge manages this file. Change it in the app."
_FIXED = "DreamForge manages this folder. Change stories and chapters in the app."


def check_writable(place: Place) -> None:
    """Refuse a write to a file before any content is read."""
    if not place.project.can_write:
        raise Refused(403, "You can view this project's files but not change them")
    if not place.parts or is_hidden(place.parts):
        raise Refused(403, "Nothing can be created here")
    if not all(is_safe_path_segment(p) for p in place.parts):
        raise Refused(400, "That name cannot be used")
    kind = file_kind(place.parts)
    if kind == "locked" or (kind == "chapter" and not place.path.is_file()):
        raise Refused(403, _LOCKED)


def is_read_only(place: Place) -> bool:
    if not place.project.can_write or not place.parts:
        return True
    return file_kind(place.parts) == "locked"


def _check_removable_file(place: Place) -> None:
    check_writable(place)
    if file_kind(place.parts) == "chapter":
        raise Refused(403, "Delete the chapter in the app, or delete its whole folder")


@contextmanager
def _writing(project: OpenProject) -> Iterator[tuple[Session, Project, Path]]:
    """The database write lock, then the project lock, with access checked again."""
    with Session(get_engine(write=True)) as db:
        access = get_project_access(db, project.id, project.user_id)
        if access is None or not access[0].webdav:
            raise Refused(404, "Project not found")
        if access[1] not in ("owner", "editor"):
            raise Refused(403, "You can view this project's files but not change them")
        with project_lock(project.id):
            yield db, access[0], project_path(access[0])


# --- Writing files --------------------------------------------------------------------------


@dataclass
class _Content:
    """What a client wrote to a Markdown file. ``frontmatter`` is None when it wrote only a
    body; ``broken`` means the app could not read the file, which is stored as it came: a
    writer's save is never refused over a typo, and the app reports the file."""

    data: bytes
    frontmatter: dict[str, Any] | None = None
    body: str = ""
    broken: bool = False

    @property
    def id(self) -> str | None:
        value = (self.frontmatter or {}).get("id")
        return value if is_safe_path_segment(value) else None

    @classmethod
    def parse(cls, data: bytes) -> "_Content":
        try:
            text = data.decode("utf-8").removeprefix("\ufeff")
            text = text.replace("\r\n", "\n").replace("\r", "\n")
            if not text.startswith("---\n"):
                return cls(data, None, text)
            frontmatter, body = parse_markdown(text)
        except (UnicodeDecodeError, MarkdownError):
            return cls(data, broken=True)
        return cls(data, frontmatter, body)

    def with_keys(self, base: dict[str, Any], required: dict[str, Any]) -> tuple[dict, bytes]:
        """The frontmatter and bytes to store. ``base`` fills in what is missing (or all of
        it, for a bare body) and ``required`` always wins. A file that needs neither is
        stored exactly as written."""
        given = self.frontmatter
        merged = {**base, **(given or {}), **required}
        if given is not None and given == merged:
            return merged, self.data
        return merged, serialize_markdown(merged, self.body).encode()


def store(place: Place, data: bytes) -> bool:
    """Create or replace a file. True when what was stored differs from ``data``."""
    check_writable(place)
    kind = file_kind(place.parts)
    if place.path.is_dir():
        raise Refused(405, "A folder has that name")
    if kind == "scratch":
        write_file_atomic(place.path, data)
        return False
    if kind == "entity":
        return _store_entity(place, _Content.parse(data))
    if kind == "scene":
        return _store_scene(place, _Content.parse(data))
    if kind == "chapter":
        return _store_chapter(place, _Content.parse(data))
    if kind == "image":
        _store_image(place, data)
        return False
    with _writing(place.project) as (_, _, base):
        write_file_atomic(base.joinpath(*place.parts), data)
    return False


def _store_entity(place: Place, content: _Content) -> bool:
    entity_type = _entity_type(place.parts)
    assert entity_type is not None
    if content.id:
        _revive_entity(place, entity_type, content.id)
    with _writing(place.project) as (db, project, base):
        target = base.joinpath(*place.parts)
        existing = read_markdown_file(target) if target.is_file() else None
        # A new, empty file stays empty: clients create one before they send the content,
        # and only the content says which entity it is.
        if content.broken or (existing is None and not content.data):
            write_file_atomic(target, content.data)
            return False
        now = iso_now()
        if existing is not None:
            old = existing[0]
            entity_id = old["id"]
            keep = ("name", "slug", "type", "created")
            defaults = old if content.frontmatter is None else {k: old[k] for k in keep if k in old}
        else:
            entity_id = content.id
            if entity_id is None or _id_taken(db, project, base, entity_id, target):
                entity_id = generate_id()
            defaults = {"id": entity_id, "name": place.stem, "slug": place.stem}
            defaults |= {"type": entity_type, "tags": [], "status": "draft", "imagePath": None}
            defaults |= {"created": now, "modified": now}
        required = {"id": entity_id, "type": entity_type}
        frontmatter, stored = content.with_keys(defaults, required)
        write_file_atomic(target, stored)
        sync_entity_to_db(db, project.id, entity_type, entity_id, frontmatter)
        db.commit()
        return stored != content.data


def _id_taken(db: Session, project: Project, base: Path, entity_id: str, target: Path) -> bool:
    for entity_type in ENTITY_DIRS:
        found = resolve_entity_path(base, entity_type, entity_id)
        if found is not None and found != target and markdown_file_id(found) == entity_id:
            return True
    return _trashed(db, project.id, "entity", entity_id) is not None


def _store_scene(place: Place, content: _Content) -> bool:
    _, story_id, _, chapter_id, _, name = place.parts
    scene_id = place.stem  # the app finds a scene by its file name, so that is its id
    _revive_scene(place, content.id == scene_id)
    with _writing(place.project) as (_, project, base):
        if stories.get_chapter(base, story_id, chapter_id) is None:
            raise Refused(409, "There is no such chapter")
        target = base.joinpath(*place.parts)
        if any(p != target for p in base.glob(f"stories/*/chapters/*/scenes/{_literal(name)}")):
            raise Refused(409, "Another chapter has a scene file with this name")
        if content.broken:
            write_file_atomic(target, content.data)
            return False
        existing = read_markdown_file(target) if target.is_file() else None
        required = {"id": scene_id, "chapterId": chapter_id}
        if existing is not None:
            old = existing[0]
            keep = ("title", "sortOrder", "createdAt")
            defaults = old if content.frontmatter is None else {k: old[k] for k in keep if k in old}
        else:
            scenes = stories.list_scenes(base, story_id, chapter_id)
            last = int(max((s["sort_order"] for s in scenes), default=-1)) + 1
            now = iso_now()
            defaults = {"id": scene_id, "chapterId": chapter_id, "title": scene_id}
            defaults |= {"status": "draft", "sortOrder": last, "createdAt": now, "modifiedAt": now}
            if content.id != scene_id:  # new, or a copy of another scene: it goes last
                required["sortOrder"] = last
        _, stored = content.with_keys(defaults, required)
        write_file_atomic(target, stored)
        words = writing.count_words(content.body)
        words -= writing.count_words(existing[1]) if existing else 0
        try:
            writing.record_words(base, project.id, words)
        except StorageError:
            log.warning("Writing progress of %s could not be updated", project.id, exc_info=True)
        return stored != content.data


def _literal(name: str) -> str:
    return re.sub(r"([*?[])", r"[\1]", name)


def _store_chapter(place: Place, content: _Content) -> bool:
    with _writing(place.project) as (_, _, base):
        target = base.joinpath(*place.parts)
        existing = read_markdown_file(target)
        if content.broken or existing is None:
            write_file_atomic(target, content.data)
            return False
        old = existing[0] if content.frontmatter is None else {}
        _, stored = content.with_keys(old, {"id": place.parts[3]})
        write_file_atomic(target, stored)
        return stored != content.data


def _store_image(place: Place, data: bytes) -> None:
    name = place.parts[-1]
    ext = images.extension(name)
    if data and not images.valid_signature(ext, data):
        raise Refused(415, "That file is not a valid image of its type")
    if data:
        _revive_image(place)
    with _writing(place.project) as (db, project, base):
        target = base.joinpath(*place.parts)
        if not data:
            write_file_atomic(target, data)
            return
        is_new = not target.exists()

        def change() -> None:
            write_file_atomic(target, data)
            row = _image_row(db, project.id, name) or ProjectImage(
                id=generate_id(),
                project_id=project.id,
                filename=name,
                original_name=name,
                mime_type=images.MIME[ext],
                size=0,
                created_at=iso_now(),
            )
            row.size = len(data)
            db.add(row)

        try:
            with_project_metadata(db, project, change)
        except Exception:
            if is_new:
                target.unlink(missing_ok=True)
            raise


def _image_row(db: Session, project_id: str, filename: str) -> ProjectImage | None:
    return db.exec(
        select(ProjectImage).where(
            ProjectImage.project_id == project_id, ProjectImage.filename == filename
        )
    ).first()


# --- Back from the trash --------------------------------------------------------------------


def _trashed(db: Session, project_id: str, kind: str, item_id: str) -> TrashItem | None:
    return db.exec(
        select(TrashItem)
        .where(
            TrashItem.project_id == project_id,
            TrashItem.kind == kind,
            TrashItem.entity_id == item_id,
        )
        .order_by(col(TrashItem.deleted_at).desc())
    ).first()


def _just_deleted(item: TrashItem) -> bool:
    return item.deleted_at >= iso_now(datetime.now(UTC) - REPLACE_WINDOW)


def _revive_entity(place: Place, entity_type: str, entity_id: str) -> None:
    with _writing(place.project) as (db, project, base):
        item = _trashed(db, project.id, "entity", entity_id)
        target = base.joinpath(*place.parts)
        if item is None or item.entity_type != entity_type:
            return
        if target.is_file():
            if markdown_file_id(target) is not None:
                return  # another entity's file, which keeps its own id
            target.unlink()  # the empty file a client creates before it sends the content
        if not trash.restore(db, project, item.id):
            return
        restored = resolve_entity_path(base, entity_type, entity_id)
        if restored is not None and restored != target:
            os.rename(restored, target)


def _revive_scene(place: Place, same_id: bool) -> None:
    with _writing(place.project) as (db, project, base):
        if base.joinpath(*place.parts).is_file():
            return
        item = _trashed(db, project.id, "scene", place.stem)
        if item is None:
            return
        same_path = item.original_path == "/".join(place.parts)
        if not same_path or not (same_id or _just_deleted(item)):
            raise Refused(409, "A scene with this file name is in the trash. Choose another name.")
        trash.restore(db, project, item.id)


def _revive_image(place: Place) -> None:
    with _writing(place.project) as (db, project, base):
        item = db.exec(
            select(TrashItem)
            .where(
                TrashItem.project_id == project.id,
                TrashItem.kind == "image",
                TrashItem.original_path == "/".join(place.parts),
            )
            .order_by(col(TrashItem.deleted_at).desc())
        ).first()
        target = base.joinpath(*place.parts)
        if item is None or not _just_deleted(item):
            return
        if target.is_file():
            if target.stat().st_size:
                return
            target.unlink()
        trash.restore(db, project, item.id)


# --- Folders, deleting, moving and copying --------------------------------------------------


def make_folder(place: Place) -> None:
    check_folder(place)
    if is_scratch(place.parts):
        place.path.mkdir(parents=True, exist_ok=True)
        return
    with _writing(place.project) as (_, _, base):
        base.joinpath(*place.parts).mkdir()


def check_folder(place: Place) -> None:
    if not place.project.can_write:
        raise Refused(403, "You can view this project's files but not change them")
    if not place.parts or is_hidden(place.parts):
        raise Refused(403, "Nothing can be created here")
    if not all(is_safe_path_segment(p) for p in place.parts):
        raise Refused(400, "That name cannot be used")
    kind = folder_kind(place.parts)
    known = place.parts[0] != "stories" or place.parts[-1] in ("stories", "chapters", "scenes")
    if kind in ("story", "chapter") or not known:
        raise Refused(403, "Create stories and chapters in the app")


def delete(place: Place) -> None:
    if place.path.is_dir():
        _delete_folder(place)
    else:
        _delete_file(place)


def _delete_file(place: Place) -> None:
    _check_removable_file(place)
    kind = file_kind(place.parts)
    if kind == "scratch":
        place.path.unlink(missing_ok=True)
        return
    if kind == "image":
        images.scan_existing(place.project.id)  # so a file copied in by hand has a row to trash
    with _writing(place.project) as (db, project, base):
        target = base.joinpath(*place.parts)
        if kind == "entity":
            entity_type = _entity_type(place.parts)
            entity_id = markdown_file_id(target)
            if (
                entity_type
                and entity_id
                and resolve_entity_path(base, entity_type, entity_id) == target
                and trash.soft_delete_entity(db, project, entity_type, entity_id)
            ):
                return
        elif kind == "scene":
            _, story_id, _, chapter_id, _, _ = place.parts
            if trash.soft_delete_scene(db, project, story_id, chapter_id, place.stem):
                return
        elif kind == "image":
            row = _image_row(db, project.id, place.parts[-1])
            if row is not None and trash.soft_delete_image(db, project, row.id):
                return
        target.unlink(missing_ok=True)


def _delete_folder(place: Place) -> None:
    if not place.project.can_write:
        raise Refused(403, "You can view this project's files but not change them")
    kind = folder_kind(place.parts)
    if kind in ("root", "fixed"):
        raise Refused(403, _FIXED)
    if kind != "scratch":
        with _writing(place.project) as (db, project, base):
            if kind == "story":
                trash.soft_delete_story(db, project, place.parts[1])
            elif kind == "chapter":
                trash.soft_delete_chapter(db, project, place.parts[1], place.parts[3])
            else:
                shutil.rmtree(base.joinpath(*place.parts))
    shutil.rmtree(scratch_dir(place.project.id).joinpath(*place.parts), ignore_errors=True)


def _check_apart(source: Place, target: Place) -> None:
    """Refuse a target that is the source, or is inside or around it: replacing the target
    would delete the source. The paths in the request do not show this, because a project
    opens by its name and by its id."""
    if source.project.id == target.project.id and all(
        a == b for a, b in zip(source.parts, target.parts, strict=False)
    ):
        raise Refused(403, "A file or folder cannot replace itself or a folder it is in")


def move(source: Place, target: Place) -> None:
    _check_apart(source, target)
    if source.path.is_dir():
        _move_folder(source, target)
        return
    _check_removable_file(source)
    check_writable(target)
    kinds = file_kind(source.parts), file_kind(target.parts)
    same_project = source.project.id == target.project.id
    if same_project and kinds == ("image", "image") and source.path.stat().st_size:
        raise Refused(403, "Images are linked by file name, so they cannot be renamed here")
    _clear_empty_folder(target)
    if kinds == ("scratch", "scratch"):
        target.path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source.path, target.path)
    elif same_project and kinds == ("other", "other"):
        with _writing(source.project) as (_, _, base):
            os.replace(base.joinpath(*source.parts), base.joinpath(*target.parts))
    elif same_project and kinds == ("entity", "entity"):
        _move_entity(source, target)
    elif same_project and kinds == ("scene", "scene"):
        _move_scene(source, target)
    else:
        store(target, source.path.read_bytes())
        _delete_file(source)


def _move_entity(source: Place, target: Place) -> None:
    source_type, entity_type = _entity_type(source.parts), _entity_type(target.parts)
    assert source_type is not None and entity_type is not None
    if target.path.is_file() and markdown_file_id(target.path) is not None:
        _delete_file(target)
    with _writing(source.project) as (db, project, base):
        old, new = base.joinpath(*source.parts), base.joinpath(*target.parts)
        content = read_markdown_file(old)
        new.parent.mkdir(parents=True, exist_ok=True)
        os.replace(old, new)
        if content is None:
            return
        frontmatter, body = content
        changed = {**frontmatter, "slug": target.stem, "type": entity_type}
        if frontmatter.get("name") == source.stem:  # named after its file, so it follows it
            changed["name"] = target.stem
        if changed != frontmatter:
            write_file_atomic(new, serialize_markdown(changed, body))
        sync_entity_to_db(db, project.id, entity_type, changed["id"], changed)
        db.commit()


def _move_scene(source: Place, target: Place) -> None:
    if source.parts[-1] != target.parts[-1]:
        raise Refused(403, "Scene files are named by their id. Rename the scene in the app.")
    if target.path.exists():
        raise Refused(409, "That chapter already has this scene")
    with _writing(source.project) as (_, _, base):
        if stories.get_chapter(base, target.parts[1], target.parts[3]) is None:
            raise Refused(409, "There is no such chapter")
        new = base.joinpath(*target.parts)
        stories.rename_into_place(base.joinpath(*source.parts), new)
        content = read_markdown_file(new)
        if content is not None:
            changed = {**content[0], "chapterId": target.parts[3]}
            write_file_atomic(new, serialize_markdown(changed, content[1]))


def _clear_empty_folder(target: Place) -> None:
    """Make way for a file. A folder with anything in it stays: its files would be deleted for
    good, and the file could still be refused after that."""
    if target.path.is_dir():
        if folder_kind(target.parts) not in ("scratch", "other"):
            raise Refused(403, _FIXED)
        if any(target.path.iterdir()):
            raise Refused(409, "A folder with files in it has this name")
        _delete_folder(target)


def _check_plain_target(target: Place) -> None:
    check_folder(target)
    if folder_kind(target.parts) not in ("scratch", "other"):
        raise Refused(403, _FIXED)


def _move_folder(source: Place, target: Place) -> None:
    if not source.project.can_write or folder_kind(source.parts) not in ("scratch", "other"):
        raise Refused(403, _FIXED)
    _check_plain_target(target)
    if is_scratch(source.parts) != is_scratch(target.parts):
        # Temporary files are kept elsewhere and purged, so neither may take in the other.
        raise Refused(403, "A folder cannot change between a temporary and a normal name")
    _replace_with_folder(target)
    target.path.parent.mkdir(parents=True, exist_ok=True)
    with _writing(source.project):
        shutil.move(source.path, target.path)


def _replace_with_folder(target: Place) -> None:
    if target.path.is_file():
        _delete_file(target)
    elif target.path.is_dir():
        _delete_folder(target)


def copy(source: Place, target: Place, *, recursive: bool = True) -> None:
    _check_apart(source, target)
    if source.path.is_file():
        check_writable(target)
        _clear_empty_folder(target)
        store(target, source.path.read_bytes())
        return
    _check_plain_target(target)
    _replace_with_folder(target)
    make_folder(target)
    for name in names_in(source) if recursive else []:
        child = Place(source.project, (*source.parts, name))
        if find(child) is not None and not is_scratch((name,)):
            copy(child, Place(target.project, (*target.parts, name)))


# --- Housekeeping ---------------------------------------------------------------------------


def purge_scratch(now: float | None = None) -> None:
    """Remove temporary files that clients left behind more than a day ago."""
    root = get_settings().data_dir / ".webdav"
    limit = (now or time.time()) - SCRATCH_SECONDS
    for folder, _, files in os.walk(root, topdown=False):
        for name in files:
            path = Path(folder) / name
            try:
                if path.lstat().st_mtime < limit:
                    path.unlink()
            except OSError:
                log.debug("Could not purge %s", path, exc_info=True)
        try:
            if Path(folder).stat().st_mtime < limit:
                os.rmdir(folder)
        except OSError:
            pass  # not empty

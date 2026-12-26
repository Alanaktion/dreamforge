"""The WebDAV server at /dav/, so project files can be mounted or edited by other programs.

WsgiDAV speaks the protocol (properties, locks, conditional requests); services/webdav.py
decides what each file operation does to a project. ``WebDav`` is the ASGI middleware in
front: it signs the user in with an app password, never the session cookie, and receives the
whole body before anything else runs, so a slow, oversized or interrupted upload holds no
thread or lock and never replaces a file.

Locks are held in memory. Like the project locks, they need a single server process.
"""

import base64
import binascii
import tempfile
from io import BytesIO
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from a2wsgi import WSGIMiddleware
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from wsgidav.dav_error import (
    HTTP_BAD_REQUEST,
    HTTP_FORBIDDEN,
    HTTP_METHOD_NOT_ALLOWED,
    HTTP_NOT_FOUND,
    DAVError,
    PRECONDITION_CODE_PropfindFiniteDepth,
)
from wsgidav.dav_provider import DAVCollection, DAVNonCollection, DAVProvider
from wsgidav.error_printer import ErrorPrinter
from wsgidav.request_resolver import RequestResolver
from wsgidav.util import guess_mime_type, join_uri
from wsgidav.wsgidav_app import WsgiDAVApp

from .config import get_settings
from .db import get_engine
from .services import webdav
from .services.app_passwords import authenticate
from .services.webdav import OpenProject, Place, Refused

MOUNT = "/dav"
USER_KEY = "dreamforge.user_id"
_PROJECTS_KEY = "dreamforge.webdav_projects"
_CREATED_KEY = "dreamforge.webdav_created"
# WsgiDAV 4.4.1 decodes a Destination before splitting it, so a "?" or ";" in a file name cut
# the name short and the move replaced another file. These stand in for them until _place.
_STAND_INS = str.maketrans({"?": "\ue03f", ";": "\ue03b", "#": "\ue023"})
_ORIGINALS = {ord(value): chr(key) for key, value in _STAND_INS.items()}


def _refuse(cause: Refused) -> DAVError:
    return DAVError(cause.status, str(cause))


def _projects(environ: dict) -> dict[str, OpenProject]:
    if _PROJECTS_KEY not in environ:
        with Session(get_engine()) as db:
            environ[_PROJECTS_KEY] = webdav.open_projects(db, environ[USER_KEY])
    return environ[_PROJECTS_KEY]


def _place(path: str, environ: dict) -> Place | None:
    """``/<project folder or id>/<path>``. None outside the user's projects."""
    folder, *parts = path.translate(_ORIGINALS).strip("/").split("/")
    projects = _projects(environ)
    project = projects.get(folder) or next((p for p in projects.values() if p.id == folder), None)
    return Place(project, tuple(parts)) if project else None


class _InProject:
    """What files and folders share. Locks are keyed by project id, because the folder name
    can differ between members."""

    place: Place
    path: str
    environ: dict

    def get_ref_url(self) -> str:
        url = "/" + "/".join((self.place.project.id, *self.place.parts))
        return quote(url + "/" if self.is_collection else url)

    def get_property_value(self, name: str) -> Any:
        if name.startswith("{DAV:}quota"):
            # Unknown is a better answer than empty: macOS waits a long time over an empty one.
            raise DAVError(HTTP_NOT_FOUND)
        return super().get_property_value(name)

    def set_property_value(self, name: str, value: Any, *, dry_run: bool = False) -> Any:
        if name.startswith("{urn:schemas-microsoft-com:}"):
            return True  # Windows sets file times and attributes after an upload; not kept
        return super().set_property_value(name, value, dry_run=dry_run)

    def _check_locks(self) -> None:
        """WsgiDAV checks just the parent folder before it hands over a whole delete."""
        self.provider.lock_manager.check_write_permission(
            url=self.get_ref_url(),
            depth="infinity",
            token_list=self.environ["wsgidav.ifLockTokenList"],
            principal=self.environ["wsgidav.user_name"],
        )

    def _target(self, dest_path: str) -> Place:
        target = _place(dest_path, self.environ)
        if target is None or not target.parts:
            raise DAVError(HTTP_FORBIDDEN, "Create and rename projects in the app")
        self.environ[_CREATED_KEY] = webdav.find(target) is None
        return target

    def handle_delete(self) -> bool:
        self._check_locks()
        try:
            if not self.place.parts:
                raise Refused(403, "Delete projects in the app")
            webdav.delete(self.place)
        except Refused as cause:
            raise _refuse(cause) from cause
        self.remove_all_locks(recursive=True)
        return True

    def handle_move(self, dest_path: str) -> bool:
        target = self._target(dest_path)
        try:
            if not self.place.parts:
                raise Refused(403, "Create and rename projects in the app")
            webdav.move(self.place, target)
        except Refused as cause:
            raise _refuse(cause) from cause
        self.remove_all_locks(recursive=True)
        return True

    def handle_copy(self, dest_path: str, *, depth_infinity: bool) -> bool:
        target = self._target(dest_path)
        try:
            webdav.copy(self.place, target, recursive=depth_infinity)
        except Refused as cause:
            raise _refuse(cause) from cause
        return True


class _Upload(BytesIO):
    """Keeps what was written after WsgiDAV closes the file."""

    data = b""

    def close(self) -> None:
        if not self.closed:
            self.data = self.getvalue()
        super().close()


class FileResource(_InProject, DAVNonCollection):
    def __init__(self, path: str, environ: dict, place: Place):
        super().__init__(path, environ)
        self.place = place
        self._upload: _Upload | None = None
        self._altered = False
        self._load()

    def _load(self) -> None:
        found = webdav.find(self.place)
        self._stat = found.stat() if found else None

    def get_content_length(self) -> int | None:
        return self._stat.st_size if self._stat else None

    def get_content_type(self) -> str:
        return guess_mime_type(self.path, self.environ["wsgidav.config"])

    def get_creation_date(self) -> float | None:
        return self._stat.st_ctime if self._stat else None

    def get_last_modified(self) -> float | None:
        return self._stat.st_mtime if self._stat else None

    def get_etag(self) -> str | None:
        st = self._stat
        return f"{st.st_ino:x}-{st.st_mtime_ns:x}-{st.st_size:x}" if st else None

    def support_etag(self) -> bool:
        # An ETag in the answer to a PUT says the file was stored as sent.
        return not self._altered

    def support_ranges(self) -> bool:
        return True

    def get_content(self):
        return open(self.place.path, "rb")

    def finalize_headers(self, environ: dict, response_headers: list[tuple[str, str]]) -> None:
        # Members can store any file here, on the app's own origin: never run it as a page.
        response_headers += [
            ("X-Content-Type-Options", "nosniff"),
            ("Content-Security-Policy", "sandbox; default-src 'none'"),
            ("Cache-Control", "private, no-cache"),
        ]

    def prevent_locking(self) -> bool:
        return webdav.is_read_only(self.place)

    def begin_write(self, *, content_type: str | None = None) -> _Upload:
        self._upload = _Upload()
        return self._upload

    def end_write(self, *, with_errors: bool) -> None:
        if with_errors or self._upload is None:
            return
        try:
            self._altered = webdav.store(self.place, self._upload.data)
        except Refused as cause:
            raise _refuse(cause) from cause
        self._load()


class FolderResource(_InProject, DAVCollection):
    def __init__(self, path: str, environ: dict, place: Place):
        super().__init__(path, environ)
        self.place = place
        self._stat = place.path.stat()

    def get_creation_date(self) -> float:
        return self._stat.st_ctime

    def get_last_modified(self) -> float:
        return self._stat.st_mtime

    def get_member_names(self) -> list[str]:
        return webdav.names_in(self.place)

    def prevent_locking(self) -> bool:
        return not self.place.project.can_write

    def create_empty_resource(self, name: str) -> FileResource:
        place = Place(self.place.project, (*self.place.parts, name))
        try:
            webdav.check_writable(place)
            if self.environ["REQUEST_METHOD"] == "LOCK":
                webdav.store(place, b"")
        except Refused as cause:
            raise _refuse(cause) from cause
        return FileResource(join_uri(self.path, name), self.environ, place)

    def create_collection(self, name: str) -> None:
        try:
            webdav.make_folder(Place(self.place.project, (*self.place.parts, name)))
        except Refused as cause:
            raise _refuse(cause) from cause


class ProjectsResource(DAVCollection):
    """/dav/ itself: a folder per project."""

    def get_member_names(self) -> list[str]:
        return list(_projects(self.environ))

    def prevent_locking(self) -> bool:
        return True

    def create_empty_resource(self, name: str):
        raise DAVError(HTTP_FORBIDDEN, "Open a project's folder to add files")

    def create_collection(self, name: str) -> None:
        raise DAVError(HTTP_FORBIDDEN, "Create projects in the app")

    def handle_delete(self) -> bool:
        raise DAVError(HTTP_FORBIDDEN, "Delete projects in the app")

    def handle_move(self, dest_path: str) -> bool:
        raise DAVError(HTTP_FORBIDDEN)

    def handle_copy(self, dest_path: str, *, depth_infinity: bool) -> bool:
        raise DAVError(HTTP_FORBIDDEN)


class ProjectsProvider(DAVProvider):
    def get_resource_inst(self, path: str | None, environ: dict):
        if path is None:  # the parent of /dav/ itself
            return None
        if not path.strip("/"):
            return ProjectsResource("/", environ)
        place = _place(path, environ)
        found = webdav.find(place) if place else None
        if place is None or found is None:
            return None
        resource = FolderResource if found.is_dir() else FileResource
        return resource(path.rstrip("/"), environ, place)

    def custom_request_handler(self, environ: dict, start_response: Any, default_handler: Any):
        method = environ["REQUEST_METHOD"]
        if method in ("COPY", "MOVE"):
            environ["HTTP_DESTINATION"] = _destination(environ.get("HTTP_DESTINATION", ""))
        if method == "PROPFIND" and environ.get("HTTP_DEPTH", "infinity") == "infinity":
            raise DAVError(HTTP_FORBIDDEN, err_condition=PRECONDITION_CODE_PropfindFiniteDepth)
        if method in ("GET", "HEAD") and self.is_collection(environ["PATH_INFO"], environ):
            raise DAVError(
                HTTP_METHOD_NOT_ALLOWED,
                "This is a WebDAV folder. Connect to its address from a file manager or editor.",
            )
        return default_handler(environ, start_response)


def _destination(value: str) -> str:
    try:
        url = urlsplit(value)
    except ValueError:
        url = urlsplit("")
    path = unquote(url.path)
    if not path.startswith("/") or "\0" in path:
        raise DAVError(HTTP_BAD_REQUEST, "Missing or invalid Destination header")
    return urlunsplit((url.scheme, url.netloc, quote(path.translate(_STAND_INS)), "", ""))


def _wsgi_app():
    server = WsgiDAVApp(
        {
            "provider_mapping": {"/": ProjectsProvider()},
            "mount_path": MOUNT,
            "middleware_stack": [ErrorPrinter, RequestResolver],
            "http_authenticator": {"accept_basic": False, "accept_digest": False},
            "logging": {"enable": False},
            "verbose": 1,
            "suppress_version_info": True,
        }
    )

    def app(environ: dict, start_response: Any):
        user_id = environ["asgi.scope"][USER_KEY]
        environ[USER_KEY] = user_id
        environ["wsgidav.auth.user_name"] = user_id

        def start(status: str, headers: list, exc_info: Any = None):
            if status.startswith("204") and environ.get(_CREATED_KEY):
                status = "201 Created"  # WsgiDAV answers 204 for every move a provider handles
            return start_response(status, headers, exc_info)

        return server(environ, start)

    return app


class WebDav:
    """ASGI middleware: answers /dav itself and passes everything else on."""

    def __init__(self, app: ASGIApp):
        self.app = app
        self.server = WSGIMiddleware(_wsgi_app())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path == MOUNT or path.startswith(MOUNT + "/")):
            await self.app(scope, receive, send)
            return
        settings = get_settings()
        if not settings.webdav:
            await PlainTextResponse("Not found", 404)(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        user_id = await _sign_in(headers.get("authorization", ""))
        if user_id is None:
            await _unauthorized()(scope, receive, send)
            return
        with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as body:
            try:
                size = await _receive_body(receive, body, headers, settings.body_size_limit)
            except ClientDisconnect:
                return
            if size is None:
                await PlainTextResponse("The file is too large", 413)(scope, receive, send)
                return
            # The body is complete now, so chunked uploads get the length they came without.
            kept = [
                (k, v)
                for k, v in scope["headers"]
                if k.lower() not in (b"content-length", b"transfer-encoding", b"authorization")
            ]
            inner = {
                **scope,
                "root_path": MOUNT,
                "path": path if path != MOUNT else MOUNT + "/",
                "headers": [*kept, (b"content-length", str(size).encode())],
                USER_KEY: user_id,
            }

            async def replay() -> Message:
                chunk = body.read(64 * 1024)
                more = body.tell() < size
                return {"type": "http.request", "body": chunk, "more_body": more}

            await self.server(inner, replay, send)


async def _sign_in(authorization: str) -> str | None:
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        username, colon, password = base64.b64decode(value).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return None
    return await run_in_threadpool(authenticate, username, password) if colon else None


def _unauthorized() -> Response:
    return PlainTextResponse(
        "Sign in with your username and an app password from your Account page.",
        401,
        {"WWW-Authenticate": 'Basic realm="DreamForge", charset="UTF-8"'},
    )


async def _receive_body(receive: Receive, body: Any, headers: dict, limit: int) -> int | None:
    """Collect the body and rewind it. Returns its size, or None when it is over the limit."""
    declared = headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        return None
    size, more = 0, True
    while more:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise ClientDisconnect
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > limit:
            return None
        body.write(chunk)
        more = message.get("more_body", False)
    body.seek(0)
    return size

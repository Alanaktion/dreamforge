"""WebDAV: signing in with app passwords, and what file operations do to a project."""

import asyncio
import base64
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote, unquote

import pytest
from conftest import NEW_ADMIN_PASSWORD, add_user

from dreamforge_api.dav import WebDav
from dreamforge_api.markdown import read_markdown_file
from dreamforge_api.services.members import scratch_dir
from dreamforge_api.services.webdav import SCRATCH_SECONDS, folder_name, purge_scratch

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00\x00\x00\x01" * 2 + b"rest"
LOCK_BODY = (
    '<?xml version="1.0"?><D:lockinfo xmlns:D="DAV:"><D:lockscope><D:exclusive/></D:lockscope>'
    "<D:locktype><D:write/></D:locktype></D:lockinfo>"
)


def app_password(client, current=NEW_ADMIN_PASSWORD, name="Laptop"):
    res = client.post("/api/account/app-passwords", json={"name": name, "currentPassword": current})
    assert res.status_code == 201, res.text
    return res.json()


class Dav:
    """A WebDAV client for one user and one project folder."""

    def __init__(self, client, username, password, folder="World"):
        self.client, self.auth, self.root = client, (username, password), f"/dav/{folder}/"

    def __call__(self, method, path="", content=None, **headers):
        headers = {k.replace("_", "-"): v for k, v in headers.items()}
        if "Destination" in headers:
            headers["Destination"] = "http://testserver" + quote(self.root + headers["Destination"])
        url = path if path.startswith("/") else self.root + path
        return self.client.request(
            method, quote(url), content=content, headers=headers, auth=self.auth
        )

    def names(self, path=""):
        res = self("PROPFIND", path, Depth="1")
        assert res.status_code == 207, res.text
        hrefs = [unquote(e.text) for e in ET.fromstring(res.content).iter("{DAV:}href")]
        return [h.rstrip("/").rsplit("/", 1)[-1] for h in hrefs[1:]]


@pytest.fixture
def project(admin):
    pid = admin.post("/api/projects", json={"name": "World", "preset": "blank"}).json()["id"]
    assert admin.put(f"/api/projects/{pid}/webdav", json={"enabled": True}).status_code == 200
    return pid


@pytest.fixture
def base(env, project):
    return env / "projects" / project


@pytest.fixture
def dav(admin, project):
    return Dav(admin, "admin", app_password(admin)["password"])


def create(client, pid, name, route="characters", **extra):
    res = client.post(f"/api/projects/{pid}/entities/{route}", json={"name": name, **extra})
    assert res.status_code == 201, res.text
    return res.json()


def trash_names(client, pid):
    return [i["name"] for i in client.get(f"/api/projects/{pid}/trash").json()["items"]]


@pytest.fixture
def scene(admin, project):
    api = f"/api/projects/{project}/stories"
    story = admin.post(api, json={"title": "Novel"}).json()["storyId"]
    chapter = admin.post(f"{api}/{story}/chapters", json={"title": "One"}).json()["id"]
    created = admin.post(f"{api}/{story}/chapters/{chapter}/scenes").json()
    res = admin.patch(
        f"{api}/{story}/chapters/{chapter}/scenes/{created['id']}",
        json={"title": "Gate", "body": "", "revision": created["revision"]},
    )
    assert res.status_code == 200, res.text
    return f"stories/{story}/chapters/{chapter}/scenes/{created['id']}.md"


# --- Signing in -----------------------------------------------------------------------------


def test_only_app_passwords_sign_in(admin, project):
    created = app_password(admin)
    ok = Dav(admin, "admin", created["password"])
    assert ok.names("/dav/") == ["World"]
    assert Dav(admin, "ADMIN@example.test", created["password"]).names("/dav") == ["World"]

    # The session cookie the client still holds, and the account's password, are not enough.
    res = admin.request("PROPFIND", "/dav/", headers={"Depth": "0"})
    assert res.status_code == 401
    assert res.headers["www-authenticate"].startswith("Basic")
    assert Dav(admin, "admin", NEW_ADMIN_PASSWORD)("GET", "project.json").status_code == 401
    assert Dav(admin, "someone", created["password"])("GET", "project.json").status_code == 401
    junk = admin.request("GET", "/dav/", headers={"Authorization": "Basic %%%"})
    assert junk.status_code == 401

    listed = admin.get("/api/account/app-passwords").json()["passwords"]
    assert [p["name"] for p in listed] == ["Laptop"]
    assert listed[0]["lastUsedAt"] and "password" not in listed[0]
    # It opens files only, not the API.
    admin.cookies.clear()
    bearer = {"Authorization": f"Bearer {created['password']}"}
    assert admin.get("/api/projects", headers=bearer).status_code == 401


def test_revoking_app_passwords(admin, project):
    first, second = app_password(admin), app_password(admin, name="Phone")
    assert admin.delete(f"/api/account/app-passwords/{first['id']}").status_code == 200
    assert Dav(admin, "admin", first["password"])("GET", "project.json").status_code == 401
    assert Dav(admin, "admin", second["password"])("GET", "project.json").status_code == 200
    wrong = admin.post("/api/account/app-passwords", json={"name": "x", "currentPassword": "no"})
    assert wrong.status_code == 400

    bob = add_user(admin, "bob@example.test", "bob")
    bobs = app_password(bob, "user-password-1")
    assert admin.delete(f"/api/account/app-passwords/{bobs['id']}").status_code == 404
    client = Dav(admin, "bob", bobs["password"])
    assert client("PROPFIND", "/dav/", Depth="0").status_code == 207
    bob_id = next(
        u["id"] for u in admin.get("/api/admin").json()["users"] if u["username"] == "bob"
    )
    from sqlmodel import Session

    from dreamforge_api.db import get_engine
    from dreamforge_api.services import accounts

    with Session(get_engine(write=True)) as db:
        accounts.set_disabled(db, "someone-else", bob_id, True)
    assert client("PROPFIND", "/dav/", Depth="0").status_code == 401
    with Session(get_engine(write=True)) as db:
        accounts.set_disabled(db, "someone-else", bob_id, False)
        accounts.reset_password(db, bob_id)
    assert bob_id and client("PROPFIND", "/dav/", Depth="0").status_code == 401


def test_only_members_of_open_projects(admin, project, dav):
    admin.post("/api/projects", json={"name": "Closed", "preset": "blank"})
    assert dav.names("/dav/") == ["World"]
    bob = add_user(admin, "bob@example.test", "bob")
    client = Dav(bob, "bob", app_password(bob, "user-password-1")["password"])
    assert client.names("/dav/") == []
    assert client("GET", "project.json").status_code == 404
    assert client("PUT", "characters/a.md", b"x").status_code in (404, 409)

    members = f"/api/projects/{project}/members"
    admin.post(members, json={"query": "bob", "role": "commenter"})
    assert client("GET", "project.json").status_code == 200
    for refused in (
        client("PUT", "characters/a.md", b"x"),
        client("PUT", "characters/.tmp", b"x"),
        client("MKCOL", "research"),
        client("DELETE", "project.json"),
        client("LOCK", "project.json", LOCK_BODY),
        client("LOCK", "characters/new.md", LOCK_BODY),
    ):
        assert refused.status_code == 403
    assert bob.put(f"/api/projects/{project}/webdav", json={"enabled": True}).status_code == 403
    bob_id = next(m["userId"] for m in admin.get(members).json())
    admin.patch(f"{members}/{bob_id}", json={"role": "editor"})
    assert client("PUT", "characters/a.md", b"x").status_code == 201

    admin.put(f"/api/projects/{project}/webdav", json={"enabled": False})
    assert client("GET", "project.json").status_code == 404
    assert dav.names("/dav/") == []


def test_turned_off_for_the_server(admin, project, dav, monkeypatch):
    monkeypatch.setenv("WEBDAV", "false")
    assert dav("GET", "project.json").status_code == 404
    assert admin.get(f"/api/projects/{project}/webdav").json()["available"] is False


def test_folder_names(admin, project, dav):
    assert folder_name("A/B: C?") == "A-B- C-"
    assert folder_name("..") == "Project"
    other = admin.post("/api/projects", json={"name": "world", "preset": "blank"}).json()["id"]
    admin.put(f"/api/projects/{other}/webdav", json={"enabled": True})
    names = [f"World ({project[:8]})", f"world ({other[:8]})"]
    assert sorted(dav.names("/dav/")) == sorted(names)
    status = admin.get(f"/api/projects/{project}/webdav").json()
    assert status == {"available": True, "enabled": True, "folder": names[0]}
    assert dav("GET", f"/dav/{project}/project.json").status_code == 200


# --- Reading --------------------------------------------------------------------------------


def test_browse_and_read(admin, project, base, dav):
    ayla = create(admin, project, "Ayla")
    assert "characters" in dav.names()
    assert dav.names("characters") == ["ayla.md"]
    res = dav("GET", "characters/ayla.md")
    assert res.content == (base / "characters/ayla.md").read_bytes()
    assert ayla["id"] in res.text
    assert "sandbox" in res.headers["content-security-policy"]
    again = dav("GET", "characters/ayla.md", If_None_Match=res.headers["etag"])
    assert again.status_code == 304
    assert dav("GET", "characters/ayla.md", Range="bytes=0-2").content == b"---"
    options = dav("OPTIONS")
    assert options.headers["dav"].startswith("1,2")
    assert dav("PROPFIND", "", Depth="infinity").status_code == 403
    assert dav("GET", "characters").status_code == 405
    assert dav("GET", "missing.md").status_code == 404


def test_hidden_and_linked_files(base, dav, env):
    (base / ".git").mkdir()
    (base / ".git/config").write_text("secret")
    (base / ".trash").mkdir(exist_ok=True)
    (env / "outside.txt").write_text("secret")
    (base / "link.txt").symlink_to(env / "outside.txt")
    (base / "linkdir").symlink_to(env)
    assert not {".git", ".trash", "link.txt", "linkdir"} & set(dav.names())
    for path in (".git/config", ".trash", "link.txt", "linkdir/outside.txt"):
        assert dav("GET", path).status_code == 404, path
    for path in (".git/hooks", ".gitattributes", "characters/.git"):
        assert dav("PUT", path, b"x").status_code in (403, 409), path
    raw = dav.client.build_request("GET", "http://testserver/dav/World/%2e%2e/%2e%2e/outside.txt")
    raw.headers["Authorization"] = "Basic " + base64.b64encode(":".join(dav.auth).encode()).decode()
    assert dav.client.send(raw).status_code in (400, 404)


# --- Entities -------------------------------------------------------------------------------


def test_new_file_becomes_an_entity(admin, project, base, dav):
    res = dav("PUT", "characters/Bren Oak.md", "Tall.\n")
    assert res.status_code == 201
    assert "etag" not in res.headers  # the stored file has frontmatter the client didn't send
    frontmatter, body = read_markdown_file(base / "characters/Bren Oak.md")
    assert (frontmatter["name"], frontmatter["type"], body) == ("Bren Oak", "character", "Tall.\n")
    shown = admin.get(f"/api/projects/{project}/entities/characters/{frontmatter['id']}")
    assert shown.json()["entity"]["name"] == "Bren Oak"
    # Obsidian-style frontmatter without an id is completed, not replaced.
    dav("PUT", "notes/_project/idea.md", "---\ntags: [x]\nmood: dark\n---\n\nHi\n")
    frontmatter, _ = read_markdown_file(base / "notes/_project/idea.md")
    assert (frontmatter["tags"], frontmatter["mood"], frontmatter["type"]) == (
        ["x"],
        "dark",
        "note",
    )


def test_overwriting_keeps_the_entity(admin, project, base, dav):
    ayla = create(admin, project, "Ayla", fields={"tags": ["hero"]})
    file = base / "characters/ayla.md"
    # An edit that keeps the frontmatter is stored byte for byte.
    edited = file.read_bytes().replace(b"name: Ayla", b"name:   Ayla the Bold") + b"More.\r\n"
    res = dav("PUT", "characters/ayla.md", edited)
    assert res.status_code == 204 and "etag" in res.headers
    assert file.read_bytes() == edited
    # A bare body keeps all of it, an empty file too, and another file's id is not taken over.
    dav("PUT", "characters/ayla.md", "Just text")
    frontmatter, body = read_markdown_file(file)
    assert (frontmatter["id"], frontmatter["name"], body) == (
        ayla["id"],
        "Ayla the Bold",
        "Just text",
    )
    dav("PUT", "characters/ayla.md", b"")
    assert read_markdown_file(file)[0]["id"] == ayla["id"]
    dav("PUT", "characters/ayla.md", "---\nid: someone-else\nname: X\n---\n\nHi")
    frontmatter, _ = read_markdown_file(file)
    assert (frontmatter["id"], frontmatter["name"]) == (ayla["id"], "X")
    # A typo in the frontmatter never costs the writer their text.
    assert dav("PUT", "characters/ayla.md", "---\nname: [\n---\nText").status_code == 204
    assert file.read_text().endswith("Text")


def test_web_editor_sees_the_conflict(admin, project, dav):
    ayla = create(admin, project, "Ayla")
    dav("PUT", "characters/ayla.md", "From outside")
    res = admin.patch(
        f"/api/projects/{project}/entities/characters/{ayla['id']}",
        json={"fields": {}, "body": "From the web", "revision": ayla["revision"]},
    )
    assert res.status_code == 409


def test_if_match_protects_a_newer_edit(admin, project, base, dav):
    create(admin, project, "Ayla")
    etag = dav("GET", "characters/ayla.md").headers["etag"]
    dav("PUT", "characters/ayla.md", "First")
    assert dav("PUT", "characters/ayla.md", "Second", If_Match=etag).status_code == 412
    assert read_markdown_file(base / "characters/ayla.md")[1] == "First"


def test_delete_goes_to_the_trash(admin, project, base, dav):
    create(admin, project, "Ayla")
    assert dav("DELETE", "characters/ayla.md").status_code == 204
    assert not (base / "characters/ayla.md").exists()
    assert trash_names(admin, project) == ["Ayla"]


def test_copies_get_their_own_id(admin, project, base, dav):
    ayla = create(admin, project, "Ayla")
    assert dav("COPY", "characters/ayla.md", Destination="characters/ayla 2.md").status_code < 300
    data = dav("GET", "characters/ayla.md").content
    dav("PUT", "locations/ayla.md", data)
    ids = {
        read_markdown_file(base / p)[0]["id"]
        for p in ("characters/ayla.md", "characters/ayla 2.md", "locations/ayla.md")
    }
    assert len(ids) == 3 and ayla["id"] in ids
    assert read_markdown_file(base / "locations/ayla.md")[0]["type"] == "location"


def test_rename_and_change_type(admin, project, base, dav):
    ayla = create(admin, project, "Ayla")
    assert dav("MOVE", "characters/ayla.md", Destination="items/sword.md").status_code < 300
    frontmatter, _ = read_markdown_file(base / "items/sword.md")
    assert frontmatter["id"] == ayla["id"]
    assert (frontmatter["type"], frontmatter["slug"], frontmatter["name"]) == (
        "item",
        "sword",
        "Ayla",
    )
    # Windows: a new empty file, renamed, then written.
    dav("PUT", "characters/New Text Document.md", b"")
    dav("MOVE", "characters/New Text Document.md", Destination="characters/Cato.md")
    dav("PUT", "characters/Cato.md", "Old")
    assert read_markdown_file(base / "characters/Cato.md")[0]["name"] == "Cato"
    # Named after its file, so renaming the file renames it.
    dav("MOVE", "characters/Cato.md", Destination="characters/Cato the Elder.md")
    assert read_markdown_file(base / "characters/Cato the Elder.md")[0]["name"] == "Cato the Elder"
    # Moving over another entity trashes that one.
    dav("PUT", "characters/Dov.md", "Dov")
    dav("MOVE", "characters/Dov.md", Destination="characters/Cato the Elder.md")
    assert trash_names(admin, project) == ["Cato the Elder"]
    assert (
        dav(
            "MOVE", "items/sword.md", Destination="characters/Cato the Elder.md", Overwrite="F"
        ).status_code
        == 412
    )


@pytest.fixture
def linked(admin, project):
    """Ayla, related to Bren and bookmarked."""
    ayla, bren = create(admin, project, "Ayla"), create(admin, project, "Bren")
    api = f"/api/projects/{project}"
    res = admin.post(
        f"{api}/relations",
        json={"sourceId": ayla["id"], "targetId": bren["id"], "relationType": "ally"},
    )
    assert res.status_code in (200, 201), res.text
    return ayla


def _relations(base):
    return json.loads((base / "relations.json").read_text())


@pytest.mark.parametrize("style", ["backup", "delete", "finder"])
def test_editors_that_replace_the_file(admin, project, base, dav, linked, style):
    """Saving by swapping files keeps the entity's id and relations, and leaves no trash."""
    path = "characters/ayla.md"
    new = dav("GET", path).content + b"Edited."
    if style == "backup":  # vim
        dav("PUT", "characters/4913", b"")
        dav("DELETE", "characters/4913")
        assert dav("MOVE", path, Destination="characters/ayla.md~").status_code < 300
        assert dav("PUT", path, new).status_code == 201
        assert dav("DELETE", "characters/ayla.md~").status_code == 204
    elif style == "delete":  # write a temporary file, remove the old one, rename
        dav("PUT", "characters/ayla.md.tmp", new)
        dav("DELETE", path)
        assert dav("MOVE", "characters/ayla.md.tmp", Destination=path).status_code < 300
    else:  # delete, create empty, lock, write
        dav("DELETE", path)
        assert dav("PUT", path, b"").status_code == 201
        token = dav("LOCK", path, LOCK_BODY).headers["lock-token"]
        assert dav("PUT", path, new, If=f"({token})").status_code == 204
        assert dav("UNLOCK", path, Lock_Token=token).status_code == 204
    assert (base / path).read_bytes() == new
    assert len(_relations(base)) == 1
    assert trash_names(admin, project) == []
    assert sorted(p.name for p in (base / "characters").iterdir()) == ["ayla.md", "bren.md"]


# --- Temporary and other files --------------------------------------------------------------


def test_temporary_files_stay_out_of_the_project(admin, project, base, dav):
    before = sorted(p.relative_to(base) for p in base.rglob("*"))
    for path in (".DS_Store", "characters/._ayla.md", "characters/ayla.md.sb-1a2b3c4d-Xyz123"):
        assert dav("PUT", path, b"junk").status_code == 201, path
        assert dav("GET", path).content == b"junk"
    assert dav("MKCOL", ".TemporaryItems").status_code == 201
    assert dav("PUT", ".TemporaryItems/x", b"y").status_code == 201
    assert "._ayla.md" in dav.names("characters")
    assert sorted(p.relative_to(base) for p in base.rglob("*")) == before
    scratch = scratch_dir(project)
    purge_scratch()
    assert (scratch / ".DS_Store").exists()
    purge_scratch(time.time() + SCRATCH_SECONDS + 60)
    assert not (scratch / ".DS_Store").exists()
    dav("PUT", ".DS_Store", b"junk")
    admin.request("DELETE", f"/api/projects/{project}", json={"confirmName": "World"})
    assert not scratch.exists()


def test_plain_files_and_folders(base, dav):
    assert dav("MKCOL", "research").status_code == 201
    assert dav("MKCOL", "research").status_code == 405
    assert dav("PUT", "research/map.txt", b"here").status_code == 201
    assert dav("PUT", "research/plain.md", b"no frontmatter").status_code == 201
    assert (base / "research/plain.md").read_bytes() == b"no frontmatter"
    assert dav("MOVE", "research", Destination="sources").status_code < 300
    assert dav("COPY", "sources", Destination="copy").status_code < 300
    assert dav.names("copy") == ["map.txt", "plain.md"]
    assert dav("DELETE", "sources").status_code == 204
    assert not (base / "sources").exists() and (base / "copy/map.txt").read_bytes() == b"here"


def test_managed_files_are_protected(base, dav, scene):
    before = (base / "project.json").read_bytes()
    story = "/".join(scene.split("/")[:2])
    chapter = "/".join(scene.split("/")[:4])
    refused = [
        dav("PUT", "project.json", b"{}"),
        dav("DELETE", "project.json"),
        dav("PUT", f"{story}/story.json", b"{}"),
        dav("PUT", "new.json", b"{}"),
        dav("COPY", "project.json", Destination="metadata.json"),
        dav("DELETE", "characters"),
        dav("DELETE", "stories"),
        dav("MOVE", "characters", Destination="people"),
        dav("DELETE", ""),
        dav("DELETE", "/dav/"),
        dav("MKCOL", "/dav/New project"),
        dav("MOVE", "", Destination="../Other"),
        dav("MKCOL", "stories/new"),
        dav("DELETE", f"{chapter}/chapter.md"),
        dav("PUT", "../loose.txt", b"x"),
    ]
    assert [r.status_code for r in refused] == [403] * len(refused)
    assert (base / "project.json").read_bytes() == before


# --- Stories and images ---------------------------------------------------------------------


def test_scenes(admin, project, base, dav, scene):
    folder, name = scene.rsplit("/", 1)
    assert dav("PUT", scene, "One two three").status_code == 204
    frontmatter, body = read_markdown_file(base / scene)
    assert (frontmatter["title"], body) == ("Gate", "One two three")
    log = json.loads((base / "writing-log.json").read_text())
    assert list(log["days"].values()) == [3]
    assert dav("PUT", f"{folder}/second.md", "Two").status_code == 201
    frontmatter, _ = read_markdown_file(base / folder / "second.md")
    assert (frontmatter["id"], frontmatter["title"], frontmatter["sortOrder"]) == (
        "second",
        "second",
        1,
    )
    assert dav("MOVE", scene, Destination=f"{folder}/renamed.md").status_code == 403
    # Replacing the file the way editors do brings the same scene back.
    data = (base / scene).read_bytes()
    dav("MOVE", scene, Destination=f"{scene}~")
    assert trash_names(admin, project) == ["Gate"]
    assert dav("PUT", scene, data).status_code == 201
    assert (base / scene).read_bytes() == data and trash_names(admin, project) == []

    story, chapter = scene.split("/")[1], scene.split("/")[3]
    api = f"/api/projects/{project}/stories/{story}/chapters"
    other = admin.post(api, json={"title": "Two"}).json()["id"]
    scenes = f"stories/{story}/chapters/{other}/scenes"
    dav("MKCOL", scenes)
    assert dav("PUT", f"{scenes}/second.md", "Clash").status_code == 409
    assert dav("MOVE", f"{folder}/second.md", Destination=f"{scenes}/second.md").status_code < 300
    assert read_markdown_file(base / scenes / "second.md")[0]["chapterId"] == other
    chapter_file = f"stories/{story}/chapters/{chapter}/chapter.md"
    dav("PUT", chapter_file, "---\nid: other\ntitle: Renamed\n---\n\n")
    assert read_markdown_file(base / chapter_file)[0] == {"id": chapter, "title": "Renamed"}
    assert dav("DELETE", f"stories/{story}/chapters/{chapter}").status_code == 204
    assert dav("DELETE", f"stories/{story}").status_code == 204
    assert "Renamed" in trash_names(admin, project) and "Novel" in trash_names(admin, project)


def test_images(admin, project, base, dav):
    api = f"/api/projects/{project}/images"
    assert dav("PUT", "images/map.png", b"").status_code == 201
    assert dav("PUT", "images/map.png", b"not a png").status_code == 415
    assert dav("PUT", "images/map.png", PNG).status_code == 204
    (row,) = admin.get(api).json()["images"]
    assert (row["filename"], row["size"]) == ("map.png", len(PNG))
    assert dav("MOVE", "images/map.png", Destination="images/x.png").status_code == 403
    dav("DELETE", "images/map.png")
    assert admin.get(api).json()["images"] == []
    assert dav("PUT", "images/map.png", PNG + b"2").status_code == 201
    (again,) = admin.get(api).json()["images"]
    assert (again["id"], again["size"]) == (row["id"], len(PNG) + 1)


# --- Protocol -------------------------------------------------------------------------------


def test_locks_are_shared_between_members(admin, project, dav):
    create(admin, project, "Ayla")
    bob = add_user(admin, "bob@example.test", "bob")
    admin.post(f"/api/projects/{project}/members", json={"query": "bob", "role": "editor"})
    # Bob has a project of the same name, so his folder for this one is named differently.
    own = bob.post("/api/projects", json={"name": "World", "preset": "blank"}).json()["id"]
    bob.put(f"/api/projects/{own}/webdav", json={"enabled": True})
    client = Dav(bob, "bob", app_password(bob, "user-password-1")["password"])
    client.root = f"/dav/World ({project[:8]})/"
    # Each test client has its own app (and so its own locks): sign Bob in through admin's.
    client.client = admin

    res = dav("LOCK", "characters/ayla.md", LOCK_BODY, Timeout="Second-600")
    assert res.status_code == 200
    token = res.headers["lock-token"]
    assert client("PUT", "characters/ayla.md", "Bob").status_code == 423
    assert dav("PUT", "characters/ayla.md", "Me", If=f"({token})").status_code == 204
    refreshed = dav("LOCK", "characters/ayla.md", If=f"({token})", Timeout="Second-600")
    assert refreshed.status_code == 200
    assert dav("UNLOCK", "characters/ayla.md", Lock_Token=token).status_code == 204
    assert client("PUT", "characters/ayla.md", "Bob").status_code == 204


def test_moves_behind_a_tls_proxy(admin, project, base, dav):
    create(admin, project, "Ayla")
    res = admin.request(
        "MOVE",
        "/dav/World/characters/ayla.md",
        headers={
            "Destination": "https://testserver/dav/World/characters/bren.md",
            "X-Forwarded-Proto": "https",
        },
        auth=dav.auth,
    )
    assert res.status_code < 300
    assert (base / "characters/bren.md").exists()


def test_body_limit_counts_chunked_uploads(base, dav, monkeypatch):
    monkeypatch.setenv("BODY_SIZE_LIMIT", "1000")

    def chunks():
        for _ in range(20):
            yield b"x" * 100

    assert dav("PUT", "big.txt", b"x" * 1001).status_code == 413
    assert dav("PUT", "big.txt", chunks()).status_code == 413
    assert not (base / "big.txt").exists()
    assert dav("PUT", "ok.txt", (c for c in (b"a", b"b"))).status_code == 201
    assert (base / "ok.txt").read_bytes() == b"ab"


def test_interrupted_upload_changes_nothing(admin, project, base, dav):
    create(admin, project, "Ayla")
    before = (base / "characters/ayla.md").read_bytes()
    credentials = base64.b64encode(":".join(dav.auth).encode())
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "PUT",
        "path": "/dav/World/characters/ayla.md",
        "query_string": b"",
        "scheme": "http",
        "headers": [(b"host", b"testserver"), (b"authorization", b"Basic " + credentials)],
    }
    messages = [
        {"type": "http.request", "body": b"Half a", "more_body": True},
        {"type": "http.disconnect"},
    ]
    sent = []

    async def receive():
        return messages.pop(0)

    async def send(message):
        sent.append(message)

    asyncio.run(WebDav(None)(scope, receive, send))
    assert sent == []
    assert (base / "characters/ayla.md").read_bytes() == before


def test_unicode_names(base, dav):
    assert dav("PUT", "characters/Zoë & Ünal #1.md", "Hi").status_code == 201
    assert dav.names("characters") == ["Zoë & Ünal #1.md"]
    assert (base / "characters" / "Zoë & Ünal #1.md").is_file()


def test_moving_to_a_name_with_url_characters(base, dav):
    dav("PUT", "characters/Who.md", "First")
    dav("PUT", "characters/x.md", "Second")
    for name in ("Who?.md", "Who;.md", "Who#.md", "100%25.md"):
        assert dav("COPY", "characters/x.md", Destination=f"characters/{name}").status_code == 201
        assert (base / "characters" / name).is_file(), name
    assert read_markdown_file(base / "characters/Who.md")[1] == "First"
    url, bad = "/dav/World/characters/x.md", ("", "nowhere", "http://[", "/dav/World/%00")
    for destination in bad:
        res = dav.client.request("MOVE", url, headers={"Destination": destination}, auth=dav.auth)
        assert res.status_code == 400, destination
    elsewhere = {"Destination": "http://elsewhere.test/dav/World/characters/y.md"}
    assert dav.client.request("MOVE", url, headers=elsewhere, auth=dav.auth).status_code == 502


def test_locked_files_cannot_be_deleted_without_the_token(base, dav):
    dav("PUT", "characters/a.md", "A")
    token = dav("LOCK", "characters/a.md", LOCK_BODY).headers["lock-token"]
    assert dav("DELETE", "characters/a.md").status_code == 423
    assert dav("MOVE", "characters/a.md", Destination="characters/b.md").status_code == 423
    assert dav("DELETE", "characters/a.md", If=f"({token})").status_code == 204
    dav("MKCOL", "research")
    dav("PUT", "research/a.txt", "A")
    dav("LOCK", "research/a.txt", LOCK_BODY)
    assert dav("DELETE", "research").status_code == 423
    assert (base / "research/a.txt").exists()


def test_property_quirks_of_system_clients(dav):
    dav("PUT", "characters/a.md", "A")
    patch = (
        '<?xml version="1.0"?><D:propertyupdate xmlns:D="DAV:" '
        'xmlns:Z="urn:schemas-microsoft-com:"><D:set><D:prop><Z:Win32FileAttributes>00000020'
        "</Z:Win32FileAttributes></D:prop></D:set></D:propertyupdate>"
    )
    res = dav("PROPPATCH", "characters/a.md", patch)
    assert res.status_code == 207 and "200 OK" in res.text
    find = (
        '<?xml version="1.0"?><D:propfind xmlns:D="DAV:"><D:prop><D:quota-used-bytes/>'
        "<D:getetag/></D:prop></D:propfind>"
    )
    res = dav("PROPFIND", "", find, Depth="0")
    assert "404 Not Found" in res.text


def test_git_and_backups_ignore_scratch(base, project):
    assert Path(os.path.commonpath([base, scratch_dir(project)])) == base.parent
    assert re.match(r"\.", scratch_dir(project).parent.name)


@pytest.mark.parametrize("method", ["COPY", "MOVE"])
@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("research", "research"),
        ("research", "research/sub/deeper"),
        ("research/sub", "research"),
        ("research/a.txt", "research/a.txt"),
        ("research/sub/b.txt", "research"),
        ("characters/Ana.md", "characters/Ana.md"),
    ],
)
def test_nothing_replaces_itself_or_its_parent(project, base, dav, method, source, target):
    dav("MKCOL", "research")
    dav("MKCOL", "research/sub")
    dav("PUT", "research/a.txt", b"a")
    dav("PUT", "research/sub/b.txt", b"b")
    dav("PUT", "characters/Ana.md", b"Hello")
    before = {p: p.read_bytes() for p in base.rglob("*.*") if p.is_file()}
    # The project's id opens the same folder as its name.
    for root in (dav.root, f"/dav/{project}/"):
        res = dav.client.request(
            method,
            dav.root + source,
            headers={"Destination": f"http://testserver{root}{target}", "Overwrite": "T"},
            auth=dav.auth,
        )
        assert res.status_code in (403, 409), res.text
        assert {p: p.read_bytes() for p in base.rglob("*.*") if p.is_file()} == before


def test_a_file_does_not_replace_a_folder_with_files(base, dav):
    dav("PUT", "images/map.png", PNG)
    dav("PUT", "plain.txt", b"plain")
    dav("MKCOL", "images/x.png")
    dav("PUT", "images/x.png/a.txt", b"a")
    for method in ("COPY", "MOVE"):
        for source in ("images/map.png", "plain.txt"):
            res = dav(method, source, Destination="images/x.png", Overwrite="T")
            assert res.status_code in (403, 409)
            assert (base / "images/x.png/a.txt").read_bytes() == b"a"
            assert (base / source).is_file()
    # A refused rename leaves an empty folder too.
    dav("MKCOL", "images/empty.png")
    assert dav("MOVE", "images/map.png", Destination="images/empty.png").status_code == 403
    assert (base / "images/empty.png").is_dir()


def test_folders_do_not_move_in_or_out_of_temporary_storage(base, dav, project):
    dav("MKCOL", ".staging")
    dav("PUT", ".staging/draft.md~", b"draft")
    assert dav("MOVE", ".staging", Destination="research").status_code == 403
    assert not (base / "research").exists()
    assert dav("GET", ".staging/draft.md~").content == b"draft"
    dav("MKCOL", "research")
    dav("PUT", "research/a.txt", b"a")
    # Temporary files are purged after a day, so a rename must not put real ones there.
    assert dav("MOVE", "research", Destination=".research").status_code == 403
    assert (base / "research/a.txt").read_bytes() == b"a"


def test_locked_targets_are_not_replaced(base, dav):
    dav("PUT", "a.txt", b"a")
    dav("PUT", "b.txt", b"b")
    dav("MKCOL", "one")
    dav("MKCOL", "two")
    dav("PUT", "two/c.txt", b"c")
    for path in ("b.txt", "two/c.txt"):
        assert dav("LOCK", path, LOCK_BODY, Depth="0").status_code == 200
    for method in ("COPY", "MOVE"):
        assert dav(method, "a.txt", Destination="b.txt", Overwrite="T").status_code == 423
        assert dav(method, "one", Destination="two", Overwrite="T").status_code in (207, 423)
        assert (base / "b.txt").read_bytes() == b"b"
        assert (base / "two/c.txt").read_bytes() == b"c"

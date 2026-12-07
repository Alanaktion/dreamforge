import subprocess
from pathlib import Path

import pytest
from conftest import add_user
from test_entities import folder, new_entity
from test_projects import create

from dreamforge_api.services import git_sync


def git(cwd, *args, **extra_env):
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "GIT_AUTHOR_NAME": "Other",
            "GIT_AUTHOR_EMAIL": "other@example.test",
            "GIT_COMMITTER_NAME": "Other",
            "GIT_COMMITTER_EMAIL": "other@example.test",
            "GIT_ALLOW_PROTOCOL": "file",
            **extra_env,
        },
    ).stdout


@pytest.fixture(autouse=True)
def file_remotes(monkeypatch):
    monkeypatch.setenv("GIT_SYNC_PROTOCOLS", "file")
    git_sync._last_auto.clear()


@pytest.fixture
def remote(env):
    bare = Path(env) / "remote.git"
    git(env, "init", "--quiet", "--bare", "--initial-branch", "main", str(bare))
    return bare


def setup(client, project_id, remote_url, **extra):
    res = client.put(f"/api/projects/{project_id}/git", json={"remoteUrl": remote_url, **extra})
    assert res.status_code == 200, res.text


def status(client, project_id):
    return client.get(f"/api/projects/{project_id}/git").json()


def sync(client, project_id, **body):
    return client.post(f"/api/projects/{project_id}/git/sync", json=body)


def clone(env, remote, name="clone"):
    target = Path(env) / name
    git(env, "clone", "--quiet", remote.as_uri(), str(target))
    return target


def edit_body(client, project_id, entity_id, body):
    url = f"/api/projects/{project_id}/entities/characters/{entity_id}"
    res = client.patch(url, json={"body": body, "overwrite": True})
    assert res.status_code == 200, res.text


def body_of(client, project_id, entity_id):
    return client.get(f"/api/projects/{project_id}/entities/characters/{entity_id}").json()[
        "entity"
    ]["body"]


def test_unconfigured_status_and_validation(admin, env, monkeypatch):
    project_id = create(admin)
    assert status(admin, project_id) == {**status(admin, project_id), "configured": False}
    url = f"/api/projects/{project_id}/git"
    monkeypatch.setenv("GIT_SYNC_PROTOCOLS", "https,ssh")
    for bad in (
        "ext::sh -c touch% /tmp/pwned",
        "file:///etc",
        "http://example.test/repo.git",
        "https://user:secret@example.test/repo.git",
        "-uhoh",
    ):
        res = admin.put(url, json={"remoteUrl": bad})
        assert res.status_code == 400, bad
    for good in ("https://example.test/me/world.git", "git@example.test:me/world.git"):
        assert admin.put(url, json={"remoteUrl": good}).status_code == 200, good
    assert admin.put(url, json={"remoteUrl": "", "branch": "../x"}).status_code == 400
    assert admin.put(url, json={"authorName": "Me <x>"}).status_code == 400


def test_sync_pushes_then_pulls_remote_edits(admin, env, remote):
    project_id = create(admin)
    ana = new_entity(admin, project_id, body="Original\n")
    setup(admin, project_id, remote.as_uri(), token="s3cret", username="me")
    current = status(admin, project_id)
    assert current["hasToken"] is True and "token" not in current
    assert current["pendingChanges"] > 0

    res = sync(admin, project_id)
    assert res.json() == {"committed": True, "pulled": False, "pushed": True}
    other = clone(env, remote)
    assert (other / "project.json").is_file() and (other / "characters" / "ana.md").is_file()
    assert not (other / "backup-settings.json").exists()

    text = (other / "characters" / "ana.md").read_text().replace("Original", "From elsewhere")
    (other / "characters" / "ana.md").write_text(text)
    git(other, "commit", "--quiet", "-am", "Edit Ana")
    git(other, "push", "--quiet", "origin", "main")

    res = sync(admin, project_id)
    assert res.status_code == 200, res.text
    assert res.json()["pulled"] is True
    assert body_of(admin, project_id, ana["id"]).strip() == "From elsewhere"

    current = status(admin, project_id)
    assert current["lastStatus"] == "ok" and current["lastError"] is None
    assert current["pendingChanges"] == 0
    assert [c["message"] for c in current["history"]] == ["Edit Ana", "Snapshot"]


def test_conflict_is_aborted_then_resolved_by_preference(admin, env, remote):
    project_id = create(admin)
    ana = new_entity(admin, project_id, body="Line\n")
    setup(admin, project_id, remote.as_uri())
    assert sync(admin, project_id).status_code == 200

    other = clone(env, remote)
    file = other / "characters" / "ana.md"
    file.write_text(file.read_text().replace("Line", "Remote line"))
    git(other, "commit", "--quiet", "-am", "Remote edit")
    git(other, "push", "--quiet", "origin", "main")
    edit_body(admin, project_id, ana["id"], "Local line\n")

    res = sync(admin, project_id)
    assert res.status_code == 409
    assert "characters/ana.md" in res.json()["detail"]
    assert status(admin, project_id)["lastStatus"] == "conflict"
    assert body_of(admin, project_id, ana["id"]).strip() == "Local line"
    base = folder(env, project_id)
    assert not (base / ".git" / "MERGE_HEAD").exists()

    res = sync(admin, project_id, prefer="theirs")
    assert res.status_code == 200, res.text
    assert body_of(admin, project_id, ana["id"]).strip() == "Remote line"
    git(other, "pull", "--quiet", "origin", "main")
    assert "Remote line" in file.read_text()
    assert status(admin, project_id)["lastStatus"] == "ok"


def test_prefer_ours_keeps_local_version(admin, env, remote):
    project_id = create(admin)
    ana = new_entity(admin, project_id, body="Line\n")
    setup(admin, project_id, remote.as_uri())
    sync(admin, project_id)
    other = clone(env, remote)
    file = other / "characters" / "ana.md"
    file.write_text(file.read_text().replace("Line", "Remote line"))
    git(other, "commit", "--quiet", "-am", "Remote edit")
    git(other, "push", "--quiet", "origin", "main")
    edit_body(admin, project_id, ana["id"], "Local line\n")
    assert sync(admin, project_id, prefer="ours").status_code == 200
    git(other, "pull", "--quiet", "origin", "main")
    assert "Local line" in file.read_text()


def test_unrelated_remote_history_is_refused(admin, env, remote):
    other = Path(env) / "elsewhere"
    other.mkdir()
    git(other, "init", "--quiet", "--initial-branch", "main")
    (other / "README.md").write_text("Someone else's repo\n")
    git(other, "add", ".")
    git(other, "commit", "--quiet", "-m", "Init")
    git(other, "push", "--quiet", remote.as_uri(), "main")
    project_id = create(admin)
    setup(admin, project_id, remote.as_uri())
    res = sync(admin, project_id)
    assert res.status_code == 409 and "unrelated" in res.json()["detail"]
    assert not (folder(env, project_id) / "README.md").exists()


def test_local_only_commits_and_messages(admin, env):
    project_id = create(admin)
    setup(admin, project_id, "")
    url = f"/api/projects/{project_id}/git"
    assert admin.post(f"{url}/sync", json={}).status_code == 409
    assert admin.post(f"{url}/commit", json={"message": "First draft"}).json() == {
        "committed": True
    }
    assert admin.post(f"{url}/commit", json={}).json() == {"committed": False}
    new_entity(admin, project_id)
    assert admin.post(f"{url}/commit", json={}).json() == {"committed": True}
    history = status(admin, project_id)["history"]
    assert [c["message"] for c in history] == ["Snapshot", "First draft"]
    assert history[0]["author"] == "DreamForge"


def test_automatic_runs_follow_the_interval(admin, env, remote):
    project_id = create(admin)
    setup(admin, project_id, remote.as_uri(), autoCommitMinutes=5)
    git_sync.run_due()
    assert status(admin, project_id)["history"] == []
    git_sync._last_auto[project_id] -= 301
    git_sync.run_due()
    assert status(admin, project_id)["lastStatus"] == "ok"
    assert git(env, "--git-dir", str(remote), "log", "--format=%s").split() == ["Snapshot"]


def test_owner_only_disconnect_and_delete(admin, env, remote):
    project_id = create(admin)
    setup(admin, project_id, remote.as_uri())
    invite = admin.post(f"/api/projects/{project_id}/invites", json={"role": "editor"}).json()
    editor = add_user(admin, "e@example.test", "editor")
    editor.post(f"/api/invites/{invite['token']}/accept", json={})
    assert editor.get(f"/api/projects/{project_id}/git").status_code == 403
    assert sync(editor, project_id).status_code == 403
    assert admin.delete(f"/api/projects/{project_id}/git").status_code == 200
    assert status(admin, project_id)["configured"] is False
    assert (folder(env, project_id) / ".git").is_dir()
    setup(admin, project_id, remote.as_uri())
    name = admin.get(f"/api/projects/{project_id}").json()["project"]["name"]
    res = admin.request("DELETE", f"/api/projects/{project_id}", json={"confirmName": name})
    assert res.status_code == 200, res.text


def test_git_off_on_this_server(admin, monkeypatch):
    project_id = create(admin)
    monkeypatch.setenv("GIT_SYNC", "false")
    assert status(admin, project_id) == {**status(admin, project_id), "available": False}
    assert admin.put(f"/api/projects/{project_id}/git", json={}).status_code == 404


def test_credentials_stay_out_of_arguments_and_config(tmp_path):
    config = git_sync.GitConfig(
        project_id="p",
        base=tmp_path,
        remote_url=None,
        branch="main",
        username=None,
        token="tok",
        author_name="A",
        author_email="a@b",
        auto_commit_minutes=0,
        auto_sync=True,
    )
    env = git_sync._env(config)
    assert env["DREAMFORGE_GIT_TOKEN"] == "tok" and env["DREAMFORGE_GIT_USERNAME"] == "git"
    values = [env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))]
    assert all("tok" not in v for v in values)
    plain = git_sync._env(git_sync.GitConfig(**{**config.__dict__, "token": None}))
    assert "DREAMFORGE_GIT_TOKEN" not in plain


def test_review_validation_cases(admin, env, monkeypatch):
    project_id = create(admin)
    url = f"/api/projects/{project_id}/git"
    monkeypatch.setenv("GIT_SYNC_PROTOCOLS", "https,ssh")
    for bad in (
        "ssh://git:secret@example.test/repo.git",
        "https://token@example.test/repo.git",
    ):
        assert admin.put(url, json={"remoteUrl": bad}).status_code == 400, bad
    assert admin.put(url, json={"remoteUrl": "ssh://git@example.test/repo.git"}).status_code == 200
    res = admin.put(url, json={"branch": "feature.lock/topic"})
    assert res.status_code == 400
    assert status(admin, project_id)["branch"] == "main"


def test_settings_wait_for_a_running_sync(admin, env, remote):
    project_id = create(admin)
    setup(admin, project_id, remote.as_uri())
    with git_sync.running(project_id):
        res = admin.put(f"/api/projects/{project_id}/git", json={"remoteUrl": ""})
        assert res.status_code == 409
        assert sync(admin, project_id).status_code == 409
    assert status(admin, project_id)["remoteUrl"] == remote.as_uri()


def test_timed_out_merge_is_undone(admin, env, remote, monkeypatch):
    project_id = create(admin)
    ana = new_entity(admin, project_id, body="Line\n")
    setup(admin, project_id, remote.as_uri())
    sync(admin, project_id)
    other = clone(env, remote)
    (other / "extra.txt").write_text("remote\n")
    git(other, "add", ".")
    git(other, "commit", "--quiet", "-m", "Remote file")
    git(other, "push", "--quiet", "origin", "main")
    edit_body(admin, project_id, ana["id"], "Local\n")

    base = folder(env, project_id)
    real = git_sync._git

    def slow_merge(config, *args, **kwargs):
        if args[:2] == ("merge", "--no-edit"):
            (base / ".git" / "index.lock").write_text("")
            (base / "extra.txt").write_text("half merged\n")
            raise git_sync.GitTimeout("git merge took longer than 120 seconds")
        return real(config, *args, **kwargs)

    monkeypatch.setattr(git_sync, "_git", slow_merge)
    res = sync(admin, project_id)
    assert res.status_code == 409 and "longer than" in res.json()["detail"]
    assert not (base / ".git" / "index.lock").exists()
    assert not (base / "extra.txt").exists()
    assert body_of(admin, project_id, ana["id"]).strip() == "Local"
    monkeypatch.setattr(git_sync, "_git", real)
    assert sync(admin, project_id).status_code == 200
    assert (base / "extra.txt").read_text() == "remote\n"


def test_failed_undo_pauses_until_repaired(admin, env, remote, monkeypatch):
    project_id = create(admin)
    setup(admin, project_id, remote.as_uri())
    sync(admin, project_id)
    other = clone(env, remote)
    (other / "extra.txt").write_text("remote\n")
    git(other, "add", ".")
    git(other, "commit", "--quiet", "-m", "Remote file")
    git(other, "push", "--quiet", "origin", "main")
    new_entity(admin, project_id)

    base = folder(env, project_id)
    real = git_sync._git

    def broken(config, *args, **kwargs):
        if args[:2] == ("merge", "--no-edit"):
            (base / "extra.txt").write_text("half merged\n")
            raise git_sync.GitTimeout("git merge took longer than 120 seconds")
        if args[0] == "reset":
            return subprocess.CompletedProcess(args, 128, "", "fatal: disk trouble")
        return real(config, *args, **kwargs)

    monkeypatch.setattr(git_sync, "_git", broken)
    res = sync(admin, project_id)
    assert res.status_code == 409 and "paused" in res.json()["detail"]
    assert (base / ".git" / git_sync.RESTORE_MARKER).exists()
    commit_url = f"/api/projects/{project_id}/git/commit"
    assert admin.post(commit_url, json={}).status_code == 409
    log = git(base, "log", "--format=%s")
    assert "half merged" not in git(base, "show", "HEAD", "--stat") and "Remote file" not in log

    (base / "notes" / "while-paused.md").write_text("new file\n")
    tracked = next((base / "characters").iterdir())
    tracked.write_text(tracked.read_text() + "edited while paused\n")

    def clean_fails(config, *args, **kwargs):
        if args[0] == "clean":
            raise git_sync.GitSyncError("git clean failed: disk trouble")
        return real(config, *args, **kwargs)

    monkeypatch.setattr(git_sync, "_git", clean_fails)
    res = admin.post(commit_url, json={})
    assert res.status_code == 409 and "paused" in res.json()["detail"]

    monkeypatch.setattr(git_sync, "_git", real)
    res = admin.post(commit_url, json={})
    assert res.status_code == 409
    refs = res.json()["detail"].split("saved in git as ")[1].split(" (see")[0].split(", ")
    # Every attempt's ref is named, including one whose undo failed afterwards (clean).
    assert len(refs) == 2
    [ref] = [
        r
        for r in refs
        if "edited while paused" in git(base, "show", f"{r}:characters/{tracked.name}")
    ]
    assert git(base, "show", f"{ref}:notes/while-paused.md") == "new file\n"
    assert "edited while paused" in git(base, "show", f"{ref}:characters/{tracked.name}")
    assert not (base / "extra.txt").exists() and not (base / "notes" / "while-paused.md").exists()
    assert not (base / ".git" / git_sync.RESTORE_MARKER).exists()
    assert set(refs) <= set(status(admin, project_id)["recoveredRefs"])
    assert ref in status(admin, project_id)["lastError"]
    assert admin.post(commit_url, json={}).json() == {"committed": False}
    assert set(refs) <= set(status(admin, project_id)["recoveredRefs"])
    assert sync(admin, project_id).status_code == 200
    assert (base / "extra.txt").read_text() == "remote\n"


def test_stale_index_lock_is_cleared(admin, env):
    project_id = create(admin)
    setup(admin, project_id, "")
    (folder(env, project_id) / ".git" / "index.lock").write_text("")
    res = admin.post(f"/api/projects/{project_id}/git/commit", json={})
    assert res.json() == {"committed": True}


def test_sync_counts_commits_made_during_fetch(admin, env, remote, monkeypatch):
    project_id = create(admin)
    setup(admin, project_id, remote.as_uri())
    sync(admin, project_id)
    real = git_sync._fetch

    def fetch_with_edit(config):
        (folder(env, project_id) / "notes" / "late.md").write_text("late\n")
        return real(config)

    monkeypatch.setattr(git_sync, "_fetch", fetch_with_edit)
    res = sync(admin, project_id)
    assert res.json() == {"committed": True, "pulled": False, "pushed": True}


@pytest.mark.skipif(not git_sync.lfs_available(), reason="git-lfs is not installed")
def test_images_go_to_lfs(admin, env, remote):
    from test_images_search import PNG, upload

    project_id = create(admin)
    assert upload(admin, project_id, "before.png").status_code in (200, 201)
    setup(admin, project_id, remote.as_uri())
    sync(admin, project_id)
    assert status(admin, project_id)["lfsAvailable"] is True

    setup(admin, project_id, remote.as_uri(), lfs=True)
    assert upload(admin, project_id, "map.png", PNG + b"x").status_code in (200, 201)
    res = sync(admin, project_id)
    assert res.status_code == 200, res.text
    base = folder(env, project_id)
    attributes = (base / ".gitattributes").read_text()
    assert "images/** filter=lfs" in attributes
    assert list((remote / "lfs" / "objects").rglob("*")), "objects were pushed to the remote"
    tracked = git(base, "lfs", "ls-files", "--name-only").split()
    assert len(tracked) == 2 and all(name.startswith("images/") for name in tracked)

    other = Path(env) / "lfs-clone"
    # Where git-lfs is installed system-wide (as on CI runners) a clone would download the
    # files; skip that to see what the repository itself stores.
    git(env, "clone", "--quiet", remote.as_uri(), str(other), GIT_LFS_SKIP_SMUDGE="1")
    pointer = next((other / "images").iterdir()).read_bytes()
    assert pointer.startswith(b"version https://git-lfs.github.com/spec/v1")

    setup(admin, project_id, remote.as_uri(), lfs=False)
    assert not (base / ".gitattributes").exists()


def test_repair_through_automatic_run_is_shown(admin, env, remote, monkeypatch):
    project_id = create(admin)
    setup(admin, project_id, remote.as_uri(), autoCommitMinutes=5)
    sync(admin, project_id)
    base = folder(env, project_id)
    head = git(base, "rev-parse", "HEAD").strip()
    (base / ".git" / git_sync.RESTORE_MARKER).write_text(head + "\n")
    (base / "notes" / "pending.md").write_text("pending\n")

    git_sync.run_due()
    git_sync._last_auto[project_id] -= 301
    git_sync.run_due()
    current = status(admin, project_id)
    [ref] = current["recoveredRefs"]
    assert current["lastStatus"] == "error" and ref in current["lastError"]
    assert git(base, "show", f"{ref}:notes/pending.md") == "pending\n"
    assert not (base / "notes" / "pending.md").exists()

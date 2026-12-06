import json
import os
from pathlib import Path

import pytest
import yaml
from test_entities import folder, new_entity
from test_projects import create

from dreamforge_api import markdown
from dreamforge_api.markdown import Loader, load_yaml, read_markdown_entry, read_markdown_file

FIXTURES = Path(__file__).parent / "fixtures"

TRICKY = [
    "v: yes\nw: 2024-01-01\nx: 1:20\ny: 017\nz: 0o17\n",
    "a: 0x1F\nb: 1e3\nc: 1.5\nd: .inf\ne: -.Inf\nf: ~\ng: ''\nh: null\n",
    "s: 'single ''quoted'''\nt: \"double \\\"quoted\\\" \\u00e9\"\nu: plain, with colon:x\n",
    "list:\n  - one\n  - 2\n  - true\n  - [x, y]\n  - {k: v}\nempty: []\nmap: {}\n",
    "lit: |\n  line one\n  line two\nfold: >\n  folded\n  text\nkeep: |+\n  kept\n\n",
    "text: Some **bold** & more * stars\nref: &r scalar\nuse: *r\n",
    "ünï: cödé ✓\n'quoted key': 1\n? complex\n: value\n",
    "n: -0\nm: +12\no: 1_000\np: 0b101\nq: 12e-3\n",
]


@pytest.mark.skipif(markdown.CParser is None, reason="PyYAML has no libyaml")
@pytest.mark.parametrize("source", TRICKY)
def test_fast_loader_matches_pure_python_loader(source):
    expected = yaml.load(source, Loader=Loader)  # noqa: S506
    assert load_yaml(source) == expected
    assert yaml.load(source, Loader=markdown.FastLoader) == expected  # noqa: S506


@pytest.mark.skipif(markdown.CParser is None, reason="PyYAML has no libyaml")
def test_fast_loader_reads_the_node_fixture_the_same():
    text = (FIXTURES / "node-entity.md").read_text("utf-8").split("---\n")[1]
    expected = yaml.load(text, Loader=Loader)  # noqa: S506
    assert yaml.load(text, Loader=markdown.FastLoader) == expected  # noqa: S506


def test_shared_lists_fall_back_to_the_capped_loader():
    assert load_yaml("a: &a [x]\nb: *a\n") == {"a": ["x"], "b": ["x"]}
    bomb = "a: &a [x, x]\n" + "".join(f"b{i}: [*a, *a]\n" for i in range(60))
    with pytest.raises(yaml.YAMLError):
        load_yaml(bomb)


def test_merge_key_bombs_hit_the_alias_cap():
    lines = ["a0: &a0 {x: 1}"]
    for i in range(1, 31):
        lines.append(f"a{i}: &a{i} {{!!merge '<<': [*a{i - 1}, *a{i - 1}], y{i}: 1}}")
    with pytest.raises(yaml.YAMLError):
        load_yaml("\n".join(lines) + "\n")


def test_merge_chains_under_the_alias_cap_stay_bounded():
    lines = ["a0: &a0 {x: 1}"]
    for i in range(1, 19):
        lines.append(f"a{i}: &a{i} {{!!merge '<<': [*a{i - 1}, *a{i - 1}], y{i}: 1}}")
    with pytest.raises(yaml.YAMLError):
        load_yaml("\n".join(lines) + "\n")
    assert load_yaml("base: &b {x: 1}\nuse: {!!merge '<<': *b, y: 2}\n")["use"] == {
        "x": 1,
        "y": 2,
    }


def test_copies_keep_aliases_shared(tmp_path):
    lines = ["a0: &a0 [x]"] + [f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}]" for i in range(1, 25)]
    file = tmp_path / "shared.md"
    file.write_text("---\nid: s\n" + "\n".join(lines) + "\nloop: &loop [*loop]\n---\n")
    frontmatter, _body = read_markdown_file(file)
    assert frontmatter["a24"][0] is frontmatter["a24"][1]
    assert frontmatter["loop"][0] is frontmatter["loop"]


def test_sets_are_copied(tmp_path):
    file = tmp_path / "set.md"
    file.write_text("---\nid: s\nlabels: !!set {x: null}\n---\n")
    first, _body = read_markdown_file(file)
    first["labels"].add("y")
    assert read_markdown_file(file)[0]["labels"] == {"x"}


def test_cache_returns_copies_and_sees_outside_edits(tmp_path):
    file = tmp_path / "a.md"
    file.write_text("---\nid: a\nname: One\ntags:\n  - x\n---\n\nbody\n")
    first, _body = read_markdown_file(file)
    first["tags"].append("mutated")
    first["name"] = "changed"
    again, body, revision = read_markdown_entry(file)
    assert again == {"id": "a", "name": "One", "tags": ["x"]} and body == "body\n"
    # An in-place edit with the same size still changes the mtime.
    stat = file.stat()
    file.write_text("---\nid: a\nname: Two\ntags:\n  - x\n---\n\nbody\n")
    os.utime(file, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    edited, _body, new_revision = read_markdown_entry(file)
    assert edited["name"] == "Two" and new_revision != revision
    file.unlink()
    assert read_markdown_file(file) is None


def test_lone_carriage_returns_read_as_newlines(tmp_path):
    file = tmp_path / "cr.md"
    file.write_bytes(b"---\rid: a\r---\r\rbody\r")
    assert read_markdown_file(file) == ({"id": "a"}, "body\n")


def test_shell_skips_rescan_until_a_file_changes(admin, env, monkeypatch):
    from dreamforge_api.services import entities

    project_id = create(admin)
    ana = new_entity(admin, project_id)
    shell = f"/api/projects/{project_id}/shell"
    metadata = folder(env, project_id) / "metadata.json"
    metadata.unlink(missing_ok=True)
    assert admin.get(shell).json()["entityCounts"] == {"character": 1}
    assert metadata.exists()
    scans = []
    original = entities.scan_project
    monkeypatch.setattr(entities, "scan_project", lambda db, p: (scans.append(1), original(db, p)))
    # The first scan had to write metadata.json, so the next load scans once more.
    admin.get(shell)
    assert scans == [1]
    admin.get(shell)
    assert scans == [1]
    scans.clear()
    file = folder(env, project_id) / "characters" / "ana.md"
    file.write_text(file.read_text().replace("name: Ana", "name: Outside"))
    listing = admin.get(f"/api/projects/{project_id}/entities/characters").json()
    assert listing["entities"][0]["name"] == "Outside"
    admin.get(shell)
    assert scans == [1]
    index = admin.get(f"/api/projects/{project_id}/palette").json()["entities"]
    assert [e["name"] for e in index] == ["Outside"]
    (folder(env, project_id) / "characters" / "copy.md").write_text(
        file.read_text().replace(ana["id"], "other-id")
    )
    assert admin.get(shell).json()["entityCounts"] == {"character": 2}
    assert admin.post(f"/api/projects/{project_id}/sync").status_code == 200
    assert len(scans) == 3


def test_fixing_a_duplicate_clears_its_problem(admin, env):
    project_id = create(admin)
    ana = new_entity(admin, project_id)
    chars = folder(env, project_id) / "characters"
    (chars / "twin.md").write_text((chars / "ana.md").read_text())
    shell = f"/api/projects/{project_id}/shell"
    problems = admin.get(shell).json()["storageProblems"]
    assert [p["file"] for p in problems] == ["characters/twin.md"]
    assert ana["id"] in problems[0]["message"]
    # twin.md is unchanged, so the rescan reads it from the cache.
    (chars / "ana.md").unlink()
    assert admin.get(shell).json()["storageProblems"] == []


def test_a_file_changed_during_a_scan_forces_the_next_one(admin, env, monkeypatch):
    from dreamforge_api.services import entities

    project_id = create(admin)
    new_entity(admin, project_id)
    shell = f"/api/projects/{project_id}/shell"
    admin.get(shell)
    metadata = folder(env, project_id) / "metadata.json"
    created = json.loads(metadata.read_text())
    metadata.unlink()
    original_sync = entities.sync_project_metadata

    def sync_then_edit(db, project):
        original_sync(db, project)  # writes metadata.json from the database
        field = {
            "id": "field-mood",
            "projectId": project_id,
            "entityType": "character",
            "key": "mood",
            "label": "Mood",
            "fieldType": "text",
            "refEntityType": None,
            "placeholder": None,
            "required": False,
            "sortOrder": 0,
        }
        edited = {**created, "fields": [*created["fields"], field]}
        metadata.write_text(json.dumps(edited))

    monkeypatch.setattr(entities, "sync_project_metadata", sync_then_edit)
    assert admin.post(f"/api/projects/{project_id}/sync").status_code == 200
    monkeypatch.setattr(entities, "sync_project_metadata", original_sync)
    scans = []
    original = entities.scan_project
    monkeypatch.setattr(entities, "scan_project", lambda db, p: (scans.append(1), original(db, p)))
    admin.get(shell)
    admin.get(shell)
    assert scans == [1]
    fields = admin.get(f"/api/projects/{project_id}/fields").json()
    assert [f["key"] for f in fields] == ["mood"]

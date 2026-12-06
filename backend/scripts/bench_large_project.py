"""Time the API on a generated large project: ``uv run python scripts/bench_large_project.py``.

Builds a throwaway instance in a temporary folder (or BENCH_DIR, to serve it afterwards)
with one project of ENTITIES characters, each with FIELDS custom fields filled in, then
times the requests a session makes most.
"""

import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ENTITIES = int(os.environ.get("BENCH_ENTITIES", "500"))
FIELDS = int(os.environ.get("BENCH_FIELDS", "120"))
RUNS = int(os.environ.get("BENCH_RUNS", "5"))


def main() -> None:
    tmp = Path(os.environ.get("BENCH_DIR") or tempfile.mkdtemp(prefix="dreamforge-bench-"))
    tmp.mkdir(parents=True, exist_ok=True)
    if any(tmp.iterdir()):
        sys.exit(f"{tmp} is not empty: give BENCH_DIR a new or empty folder")
    os.environ.update(
        DATABASE_PATH=str(tmp / "dreamforge.db"),
        DATA_DIR=str(tmp / "projects"),
        FRONTEND_DIR=str(tmp / "build"),
        ADMIN_EMAIL="bench@example.test",
        ADMIN_PASSWORD="bench-initial-password",
    )
    from fastapi.testclient import TestClient

    from dreamforge_api.main import create_app
    from dreamforge_api.markdown import write_markdown_file
    from dreamforge_api.utils import generate_id, iso_now

    def ok(res, status=200):
        assert res.status_code == status, (res.request.url, res.status_code, res.text[:200])
        return res

    with TestClient(create_app()) as client:
        ok(
            client.post(
                "/api/auth/login",
                json={"email": "bench@example.test", "password": "bench-initial-password"},
            )
        )
        res = client.patch(
            "/api/account",
            json={
                "currentPassword": "bench-initial-password",
                "email": "bench@example.test",
                "username": "bench",
                "password": "bench-new-password-1",
            },
        )
        ok(res)
        project_id = ok(client.post("/api/projects", json={"name": "Bench"}), 201).json()["id"]
        api = f"/api/projects/{project_id}"
        types = ["text", "textarea", "number", "tags", "boolean", "date", "markdown"]
        for i in range(FIELDS):
            res = client.post(
                f"{api}/fields",
                json={
                    "entityType": "character",
                    "key": f"field{i}",
                    "label": f"Field {i}",
                    "fieldType": types[i % len(types)],
                },
            )
            assert res.status_code == 201, res.text
        folder = tmp / "projects" / project_id / "characters"
        assert folder.parent.is_dir(), folder.parent
        now = iso_now()
        for n in range(ENTITIES):
            fields = {}
            for i in range(FIELDS):
                kind = types[i % len(types)]
                fields[f"field{i}"] = {
                    "text": f"Value {n}-{i} with a few words",
                    "textarea": f"Line one for {n}\nLine two for field {i}",
                    "number": n * i,
                    "tags": [f"tag{n % 7}", f"tag{i % 5}"],
                    "boolean": (n + i) % 2 == 0,
                    "date": "2024-01-15",
                    "markdown": f"Some **bold** text mentioning entity {n} and field {i}.",
                }[kind]
            write_markdown_file(
                folder / f"character-{n}.md",
                {
                    "id": generate_id(),
                    "name": f"Character {n}",
                    "slug": f"character-{n}",
                    "type": "character",
                    "tags": ["bench"],
                    "status": "draft",
                    "imagePath": None,
                    "created": now,
                    "modified": now,
                    **fields,
                },
                f"Body of character {n}.\n\n" + "Lorem ipsum dolor sit amet. " * 40,
            )

        def timed(label, call):
            samples = []
            for _ in range(RUNS):
                start = time.perf_counter()
                res = call()
                samples.append((time.perf_counter() - start) * 1000)
                assert res.status_code < 300, (label, res.status_code, res.text[:200])
            print(
                f"{label:<34} median {statistics.median(samples):8.1f} ms   "
                f"first {samples[0]:8.1f} ms",
                flush=True,
            )
            return res

        print(f"{ENTITIES} characters x {FIELDS} fields, {RUNS} runs each", flush=True)
        timed("GET shell (first scans, rest skip)", lambda: client.get(f"{api}/shell"))
        listing = timed("GET characters list", lambda: client.get(f"{api}/entities/characters"))
        entity = listing.json()["entities"][ENTITIES // 2]
        path = f"{api}/entities/characters/{entity['id']}"
        timed("GET character page", lambda: client.get(path))
        timed("GET character content", lambda: client.get(f"{path}/content"))
        counter = iter(range(10**6))
        timed(
            "PATCH one cell (overwrite)",
            lambda: client.patch(
                path, json={"fields": {"field0": f"edit {next(counter)}"}, "overwrite": True}
            ),
        )

        def edit_then_shell():
            ok(
                client.patch(
                    path, json={"fields": {"field1": f"x{next(counter)}"}, "overwrite": True}
                )
            )
            start = time.perf_counter()
            res = ok(client.get(f"{api}/shell"))
            res.elapsed_ms = (time.perf_counter() - start) * 1000
            return res

        samples = [edit_then_shell().elapsed_ms for _ in range(RUNS)]
        print(f"{'GET shell after an edit':<34} median {statistics.median(samples):8.1f} ms")
        timed("GET search", lambda: client.get(f"{api}/search?q=zzz-no-match"))
        timed("GET palette", lambda: client.get(f"{api}/palette"))


if __name__ == "__main__":
    sys.exit(main())

"""A tela só entrega arquivo de frontend/, e um job só lê e apaga arquivo de JOBS_DIR."""

import json
import os
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from src import store
from src.api import app

client = TestClient(app)

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
INDEX = (FRONTEND / "index.html").read_bytes()
NETWORK = ["\\\\servidor\\pasta\\arquivo", "//servidor/pasta/arquivo"]


def _encoded(path) -> str:
    return quote(str(path), safe="")


# ── Tela ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["index.html", "package.json", "assets/index.css", "src/index.js"])
def test_frontend_file_is_served(name):
    assert client.get(f"/{name}").content == (FRONTEND / name).read_bytes()


@pytest.mark.parametrize("route", ["", "rota-da-tela", "rota/da/tela", "pasta%2F..%2Findex.html"])
def test_other_routes_get_the_index(route):
    assert client.get(f"/{route}").content == INDEX


@pytest.mark.parametrize(
    "route",
    [
        "..%2Fpyproject.toml",
        "..%5Cpyproject.toml",
        "x%2F..%5C..%2Fpyproject.toml",
        _encoded(ROOT / "pyproject.toml"),
        _encoded((ROOT / "pyproject.toml").as_posix()),
    ],
)
def test_file_outside_frontend_gets_the_index(route):
    assert client.get(f"/{route}").content == INDEX


@pytest.mark.parametrize("path", ["../x", "..\\x", str(ROOT / "x"), *NETWORK])
def test_path_outside_frontend_is_refused_before_the_disk(monkeypatch, path):
    touched = []
    monkeypatch.setattr(Path, "is_file", lambda self: touched.append(self))
    client.get(f"/{_encoded(path)}")
    assert all(Path(os.path.abspath(p)).is_relative_to(FRONTEND) for p in touched), touched


@pytest.mark.parametrize("folder", ["assets", "src"])
@pytest.mark.parametrize("path", ["Z:/x", "Z:\\x", "..\\..\\x", "x/..\\..\\..\\x", *NETWORK])
def test_path_outside_a_static_folder_is_refused_before_the_disk(monkeypatch, folder, path):
    touched = []
    monkeypatch.setattr(os.path, "realpath", lambda p, **_: touched.append(p) or os.path.abspath(p))
    assert client.get(f"/{folder}/{quote(path)}").status_code == 404
    assert all(Path(os.path.abspath(p)).is_relative_to(FRONTEND / folder) for p in touched), touched


# ── Jobs ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def outside(tmp_path, monkeypatch):
    """Um arquivo com cara de job ao lado de JOBS_DIR."""
    monkeypatch.setattr(store, "JOBS_DIR", tmp_path / "jobs")
    (tmp_path / "jobs").mkdir()
    file = tmp_path / "fora.json"
    file.write_text(json.dumps({"status": "running", "original_skill": "segredo"}), encoding="utf-8")
    return file


@pytest.mark.parametrize("job_id", ["0b6f2a3e-1111-4222-8333-444455556666", "job_órfão"])
def test_job_in_the_folder_is_read_and_deleted(outside, job_id):
    (store.JOBS_DIR / f"{job_id}.json").write_text('{"status": "completed"}', encoding="utf-8")
    assert client.get(f"/api/jobs/{job_id}").json() == {"status": "completed"}
    assert client.delete(f"/api/jobs/{job_id}").status_code == 200
    assert client.get(f"/api/jobs/{job_id}").status_code == 404


@pytest.mark.parametrize("job_id", ["../fora", "..\\fora", "x/../../fora", "{absoluto}", "{absoluto com /}"])
def test_job_outside_the_folder_is_not_read_nor_deleted(outside, job_id):
    absolute = outside.with_suffix("")
    job_id = {"{absoluto}": str(absolute), "{absoluto com /}": absolute.as_posix()}.get(job_id, job_id)
    assert store.load_job(job_id) is None
    assert store.delete_job(job_id) is False
    assert outside.exists()


@pytest.mark.parametrize("absolute", [False, True])
def test_job_routes_refuse_a_path(outside, absolute):
    before = outside.read_bytes()
    job_id = _encoded(outside.with_suffix("") if absolute else "..\\fora")
    assert client.get(f"/api/jobs/{job_id}").status_code == 404
    assert client.get(f"/api/stream/{job_id}").status_code == 404
    assert client.delete(f"/api/jobs/{job_id}").status_code == 404
    assert outside.read_bytes() == before


@pytest.mark.parametrize("job_id", ["../x", "..\\x", "C:\\x", "C:x", *NETWORK])
def test_job_path_is_refused_before_the_disk(outside, monkeypatch, job_id):
    touched = []
    monkeypatch.setattr(Path, "exists", lambda self: touched.append(self))
    store.load_job(job_id)
    store.delete_job(job_id)
    assert touched == []

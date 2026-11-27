"""Phone diagnostics upload, and the ?token= query for opening a record in a browser."""
import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch, fake_provider):
    monkeypatch.setenv("FC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FC_CACHE_MODE", "off")
    monkeypatch.setenv("FC_MODEL", "fake-model")
    monkeypatch.setenv("FC_API_TOKEN", "s3cret")
    import app.main as main
    importlib.reload(main)
    main.provider = fake_provider
    yield TestClient(main.app), tmp_path / "data"
    monkeypatch.delenv("FC_API_TOKEN")
    importlib.reload(main)


def test_diagnostics_saved_as_text_file(client):
    c, data = client
    r = c.post("/v1/diagnostics", content="FATAL EXCEPTION: main\nat com.fieldcapture.X".encode(),
               headers={"X-FC-Token": "s3cret", "Content-Type": "text/plain; charset=utf-8"})
    assert r.status_code == 200, r.text
    saved = data / r.json()["saved"]
    assert saved.read_text(encoding="utf-8").startswith("FATAL EXCEPTION")


def test_diagnostics_needs_token_and_a_body(client):
    c, _ = client
    assert c.post("/v1/diagnostics", content=b"x").status_code == 401
    assert c.post("/v1/diagnostics", content=b"   ", headers={"X-FC-Token": "s3cret"}).status_code == 400


def test_diagnostics_size_limit(client):
    import app.main as main
    c, _ = client
    big = b"x" * (main.MAX_DIAGNOSTICS_BYTES + 1)
    assert c.post("/v1/diagnostics", content=big, headers={"X-FC-Token": "s3cret"}).status_code == 413


def test_get_accepts_token_query_for_browsers(client):
    c, _ = client
    assert c.get("/v1/jobs").status_code == 401
    assert c.get("/v1/jobs?token=wrong").status_code == 401
    assert c.get("/v1/jobs?token=s3cret").status_code == 200
    assert c.get("/v1/jobs", headers={"X-FC-Token": "s3cret"}).status_code == 200
    # writes still need the header
    assert c.put("/v1/jobs/job_x_0001/manifest?token=s3cret", json={"job_id": "job_x_0001"}).status_code == 401

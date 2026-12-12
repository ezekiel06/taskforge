from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_index_page_loads():
    r = client.get("/")
    assert r.status_code == 200
    assert "taskforge" in r.text

from fastapi.testclient import TestClient

from app.main import app
from tests.helpers import AuthedClient


def test_health():
    # /health needs no login and shows no task or user data (SPEC 7.2 req 1).
    r = TestClient(app).get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_index_page_loads():
    r = AuthedClient(app).get("/")
    assert r.status_code == 200
    assert "taskforge" in r.text

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app


def test_health_returns_ok():
    client = TestClient(create_app())

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_health_reports_the_deployed_commit(monkeypatch):
    # The deploy smoke test relies on this to tell the new release from the old.
    sha = "05b5a3f5ca66ad39243f3141e757706dddc4f243"
    monkeypatch.setenv("GIT_SHA", sha)
    get_settings.cache_clear()
    try:
        response = TestClient(create_app()).get("/health")
    finally:
        get_settings.cache_clear()

    assert response.json() == {"status": "ok", "version": sha}


def test_health_version_defaults_to_dev(monkeypatch):
    monkeypatch.delenv("GIT_SHA", raising=False)
    get_settings.cache_clear()
    try:
        response = TestClient(create_app()).get("/health")
    finally:
        get_settings.cache_clear()

    assert response.json()["version"] == "dev"

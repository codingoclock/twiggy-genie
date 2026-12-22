from fastapi.testclient import TestClient

from app.core.db import get_db
from app.main import app


class FakeOkSession:
    def execute(self, *_args, **_kwargs):
        return None


class FakeBrokenSession:
    def execute(self, *_args, **_kwargs):
        raise RuntimeError("password=hunter2 host=secret.example")


def test_health_ok(client: TestClient) -> None:
    app.dependency_overrides[get_db] = lambda: FakeOkSession()
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["db"] == "ok"
    assert isinstance(body["db_ms"], int) and body["db_ms"] >= 0
    assert body["time_ist"].endswith("+05:30")
    assert body["version"]


def test_health_db_failure_hides_exception(client: TestClient) -> None:
    app.dependency_overrides[get_db] = lambda: FakeBrokenSession()
    r = client.get("/api/health")
    assert r.status_code == 503
    assert r.json() == {"status": "degraded", "db": "error"}
    assert "hunter2" not in r.text


def test_index_page(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "Twiggy Genie" in r.text

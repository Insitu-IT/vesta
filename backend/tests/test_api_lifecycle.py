"""Verify retirement on the installed operator routes and documented contract."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

REMOVED = (
    ("GET", "/activity/unified"),
    ("GET", "/health/agents"),
    ("GET", "/health/backups"),
    ("GET", "/health/system"),
    ("GET", "/health/detailed"),
    ("GET", "/stats"),
    ("GET", "/s3/discover"),
    ("POST", "/s3/import"),
    ("PUT", "/settings/{setting_id}"),
    ("POST", "/backups/{backup_id}/retry-upload"),
    ("GET", "/notifications/rules"),
    ("POST", "/notifications/rules"),
    ("GET", "/notifications/rules/{rule_id}"),
    ("PUT", "/notifications/rules/{rule_id}"),
    ("DELETE", "/notifications/rules/{rule_id}"),
)


def test_openapi_removes_expired_operations_and_keeps_their_replacements():
    from app import app

    paths = app.openapi()["paths"]
    for method, path in REMOVED:
        assert method.lower() not in paths.get("/api/v1" + path, {})
    for method, path in (
        ("get", "/activity"),
        ("get", "/health"),
        ("get", "/health/diagnostics"),
        ("post", "/health/agents/{agent_id}/heartbeat"),
        ("post", "/agents/backups/{backup_id}/storage-control"),
        ("get", "/dashboard/summary"),
        ("post", "/recovery/s3/discover"),
        ("post", "/recovery/s3/points/{backup_id}/preview"),
        ("post", "/recovery/s3/points/{backup_id}/restore"),
        ("put", "/settings"),
        ("put", "/settings/v3"),
        ("post", "/backups/{backup_id}/resume"),
        ("get", "/notifications"),
        ("get", "/notifications/logs"),
        ("get", "/notifications/rule-history"),
        ("get", "/notifications/settings"),
    ):
        assert method in paths["/api/v1" + path]
    stream = paths["/api/v1/updates"]["get"]
    parameters = {p["name"]: p for p in stream["parameters"]}
    assert set(parameters) == {"contract", "limit", "cursor"}
    assert parameters["contract"]["required"] is True
    assert parameters["contract"]["schema"]["const"] == 2
    assert stream["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/RealtimePage"
    }
    assert all(
        op["x-vesta-availability"] == {"profile": "demo", "disabled_status": 404}
        for path, methods in paths.items()
        if path.startswith("/api/v1/demo/")
        for op in methods.values()
        if "operationId" in op
    )


@pytest.mark.parametrize("method,path", REMOVED)
def test_removed_api_does_not_reach_storage_or_session(method, path, monkeypatch):
    from app import app
    from database import get_db
    from deps import get_current_user

    def forbidden():
        pytest.fail("Removed route reached a live database or session dependency")

    monkeypatch.setitem(app.dependency_overrides, get_db, forbidden)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, forbidden)
    url = "/api/v1" + path.format(
        backup_id="historical-backup", setting_id="old-setting", rule_id="old-rule"
    )
    client = TestClient(app.router)
    result = client.request(method, url)
    assert result.status_code in (404, 405)
    assert "Deprecation" not in result.headers


def test_rule_history_requires_an_authenticated_user():
    from routers.notifications import router

    app = FastAPI()
    app.include_router(router)
    result = TestClient(app).get("/api/v1/notifications/rule-history")
    assert result.status_code == 401

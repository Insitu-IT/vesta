"""The published migration guidance matches mounted HTTP behavior."""

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api_lifecycle import DEPRECATION_DATE, GUIDE, OPERATIONS, describe_lifecycle
from core.metrics import REGISTRY
from core.tenant_context import TenantContext
from database import get_db
from deps import get_admin_user, get_current_user
from middleware import RequestLoggingMiddleware
from routers import notifications, realtime, s3_import


def test_openapi_operations_and_realtime_parameter_have_scoped_replacements():
    from app import app

    paths = app.openapi()["paths"]
    for (method, path), entry in OPERATIONS.items():
        operation = paths[path][method.lower()]
        assert operation["deprecated"] is True
        assert operation["x-vesta-lifecycle"] == entry.metadata()
        if entry.replacement:
            next_method, next_path = entry.replacement
            assert not paths[next_path][next_method.lower()].get("deprecated")
    stream = paths["/api/v1/updates"]["get"]
    assert not stream.get("deprecated")
    assert [p["name"] for p in stream["parameters"] if p.get("deprecated")] == ["since"]
    assert (
        paths["/api/v1/s3/import"]["post"]["x-vesta-lifecycle"]["status"] == "retired"
    )
    assert all(
        op["x-vesta-availability"] == {"profile": "demo", "disabled_status": 404}
        for path, methods in paths.items()
        if path.startswith("/api/v1/demo/")
        for op in methods.values()
        if "operationId" in op
    )
    empty = {"paths": {}}
    describe_lifecycle(empty)
    assert empty == {"paths": {}}


def test_mounted_lifecycle_for_retirement_dynamic_ids_and_realtime_modes():
    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)
    for router in (realtime.router, s3_import.router, notifications.router):
        app.include_router(router)
    user = SimpleNamespace(id="operator", org_id="organization", role="admin")
    app.dependency_overrides[get_admin_user] = lambda: user
    app.dependency_overrides[get_current_user] = lambda: user
    # These requests exercise the real routes without an external database.
    app.dependency_overrides[get_db] = lambda: None
    client = TestClient(app)

    def check(response, code):
        assert response.status_code == code, response.text
        assert response.headers["Deprecation"] == DEPRECATION_DATE
        assert f'<{GUIDE}>; rel="deprecation"' in response.headers["Link"]
        assert "Sunset" not in response.headers

    check(client.post("/api/v1/s3/import"), 410)
    del app.dependency_overrides[get_current_user]
    del app.dependency_overrides[get_admin_user]
    refused = client.get("/api/v1/notifications/rules/any-private-id")
    assert refused.status_code in (401, 403)
    check(refused, refused.status_code)
    samples = REGISTRY.get_sample_value(
        "vesta_api_deprecated_requests_total",
        {
            "method": "GET",
            "route": "/api/v1/notifications/rules/{rule_id}",
            "mode": "operation",
        },
    )
    assert samples and samples >= 1
    app.dependency_overrides[get_current_user] = lambda: user
    with TenantContext("00000000-0000-0000-0000-000000000001"):
        legacy = client.get("/api/v1/updates")
        check(legacy, 200)
        assert isinstance(legacy.json(), list)
        check(client.get("/api/v1/updates?since=invalid"), 400)
        current = client.get("/api/v1/updates?contract=2")
        assert current.status_code == 200
        assert "next_cursor" in current.json()
        assert "Deprecation" not in current.headers
        assert "Deprecation" not in client.get("/api/v1/unregistered").headers

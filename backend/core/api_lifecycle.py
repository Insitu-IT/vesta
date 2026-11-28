"""Published operator API deprecations, shared by OpenAPI and HTTP responses."""

from dataclasses import dataclass

from core.metrics import deprecated_api_requests

GUIDE = "https://vestabackup.com/docs/api/guide/#deprecated-operations"
# RFC 9745 structured date, the 2026-11-28 lifecycle announcement.
DEPRECATION_DATE = "@1795824000"


@dataclass(frozen=True)
class Lifecycle:
    guidance: str
    replacement: tuple[str, str] | None = None
    since: str = "6.3.0"
    status: str = "deprecated"

    def metadata(self):
        fields = {"status": self.status, "since": self.since, "guidance": self.guidance}
        if self.replacement:
            method, path = self.replacement
            fields["replacement"] = {"method": method, "path": path}
        return fields


HEALTH = ("GET", "/api/v1/health")
RULES = Lifecycle(
    "These records store rule definitions only. For delivered alerts, use the "
    "global preferences at /api/v1/notifications/settings."
)
CURSOR = Lifecycle(
    "Use contract=2 and the returned next_cursor. A reset requires fresh resource snapshots. "
    "The timestamp array cannot guarantee complete delivery."
)
OPERATIONS = {
    ("GET", "/api/v1/activity/unified"): Lifecycle(
        "Use the activity feed with the same filters and pagination.",
        ("GET", "/api/v1/activity"),
    ),
    ("GET", "/api/v1/health/agents"): Lifecycle(
        "Use the agents section of consolidated health for totals and the agent inventory for individual hosts.",
        HEALTH,
    ),
    ("GET", "/api/v1/health/backups"): Lifecycle(
        "Use the metrics section of consolidated health and query backups for individual failures.",
        HEALTH,
    ),
    ("GET", "/api/v1/health/system"): Lifecycle(
        "Read component observations from consolidated health. Its response has different fields.",
        HEALTH,
    ),
    ("GET", "/api/v1/health/detailed"): Lifecycle(
        "Use consolidated health directly.", HEALTH
    ),
    ("GET", "/api/v1/stats"): Lifecycle(
        "Use the dashboard summary for current totals. Its completed and failed breakdowns cover 24 hours; "
        "the older counters cover all retained backups.",
        ("GET", "/api/v1/dashboard/summary"),
    ),
    ("GET", "/api/v1/s3/discover"): Lifecycle(
        "Use the signed recovery discovery request and its paged points response.",
        ("POST", "/api/v1/recovery/s3/discover"),
    ),
    ("POST", "/api/v1/s3/import"): Lifecycle(
        "Unsigned catalog import is retired. Discover signed points for a fresh destination. "
        "Use the standalone recovery guide for complete historical unsigned generations.",
        ("POST", "/api/v1/recovery/s3/discover"),
        since="6.2.0",
        status="retired",
    ),
    ("PUT", "/api/v1/settings/{setting_id}"): Lifecycle(
        "Use a named setting. Use the typed settings patch for keys it advertises, "
        "or the bulk settings interface for its legacy keys. Database row IDs are installation-specific."
    ),
    ("POST", "/api/v1/backups/{backup_id}/retry-upload"): Lifecycle(
        "This request records a refused replay. Inspect the original attempt and explicitly "
        "request resume only when it is eligible; resuming can dispatch work.",
        ("POST", "/api/v1/backups/{backup_id}/resume"),
    ),
    ("GET", "/api/v1/notifications/rules"): RULES,
    ("POST", "/api/v1/notifications/rules"): RULES,
    ("GET", "/api/v1/notifications/rules/{rule_id}"): RULES,
    ("PUT", "/api/v1/notifications/rules/{rule_id}"): RULES,
    ("DELETE", "/api/v1/notifications/rules/{rule_id}"): RULES,
}


def describe_lifecycle(document):
    """Annotate only mounted operations in this installed profile."""
    paths = document["paths"]
    for (method, path), lifecycle in OPERATIONS.items():
        operation = paths.get(path, {}).get(method.lower())
        if operation is not None:
            operation["deprecated"] = True
            operation["x-vesta-lifecycle"] = lifecycle.metadata()
    updates = paths.get("/api/v1/updates", {}).get("get", {})
    for param in updates.get("parameters", []):
        if param.get("in") == "query" and param.get("name") == "since":
            param["deprecated"] = True
            param["x-vesta-lifecycle"] = CURSOR.metadata()
    for path, methods in paths.items():
        if path.startswith("/api/v1/demo/"):
            for operation in methods.values():
                if isinstance(operation, dict) and "operationId" in operation:
                    operation["x-vesta-availability"] = {
                        "profile": "demo",
                        "disabled_status": 404,
                    }


def add_lifecycle_headers(request, response):
    route = getattr(request.scope.get("route"), "path", None)
    mode = "operation"
    if (request.method, route) not in OPERATIONS:
        if (
            request.method != "GET"
            or route != "/api/v1/updates"
            or "contract" in request.query_params
        ):
            return
        mode = "legacy_array"
    deprecated_api_requests.labels(request.method, route, mode).inc()
    response.headers["Deprecation"] = DEPRECATION_DATE
    response.headers.append("Link", f'<{GUIDE}>; rel="deprecation"; type="text/html"')

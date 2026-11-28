"""Exercise report definitions and generated output through the mounted HTTP router."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import report_generator
from database import get_db
from deps import get_current_user
from models import Report, ReportExecution
from routers.reports import router

from .conftest import make_agent, make_backup, make_vm

NOW = datetime(2026, 8, 20, 12, 0, 0)


@pytest.fixture
def report_client(session_factory, monkeypatch):
    class FixedClock(datetime):
        @classmethod
        def utcnow(cls):
            return NOW

    monkeypatch.setattr(report_generator, "datetime", FixedClock)
    app = FastAPI()
    app.include_router(router)
    route = app.openapi()["paths"]["/api/v1/report-capabilities"]["get"]
    assert route["operationId"] == "get_report_capabilities"

    def db():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id="operator-id", role="operator"
    )
    with TestClient(app) as client:
        yield client


def create_report(client, **settings):
    body = {"name": "Example report", "report_type": "backup_summary", "format": "json"}
    return client.post("/api/v1/reports", json={**body, **settings})


def generate_and_download(client, report_id):
    response = client.post(f"/api/v1/reports/{report_id}/generate")
    assert response.status_code == 200
    execution = response.json()
    assert execution["status"] == "completed", execution
    return client.get(f"/api/v1/report-executions/{execution['execution_id']}/download")


@pytest.mark.parametrize(
    "settings, saved_range, days, size",
    [
        ({"filters": {"date_range": "7d"}}, "7d", 7, 42),
        ({"date_range": "week"}, "7d", 7, 42),
        ({"filters": {"date_range": "week"}, "date_range": "7d"}, "7d", 7, 42),
        ({}, None, 30, 142),
    ],
)
def test_week_includes_exact_bounds_and_excludes_older_backups(
    report_client, db_session, settings, saved_range, days, size
):
    agent = make_agent(db_session)
    vm = make_vm(db_session, agent)
    for created_at, size_bytes in (
        (NOW - timedelta(days=10), 100),
        (NOW - timedelta(days=7), 40),
        (NOW - timedelta(days=1), 1),
        (NOW, 1),
        (NOW + timedelta(microseconds=1), 1000),
    ):
        make_backup(
            db_session,
            vm,
            created_at=created_at,
            size_bytes=size_bytes,
            status="completed",
        )
    created = create_report(report_client, **settings)
    assert created.status_code == 200
    report = created.json()
    assert report["filters"].get("date_range") == saved_range
    download = generate_and_download(report_client, report["id"])
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/json"
    output = download.json()
    assert output["data"]["total_size"] == size
    assert output["period"] == {
        "start": (NOW - timedelta(days=days)).isoformat() + "Z",
        "end": NOW.isoformat() + "Z",
    }


def test_registry_describes_every_generatable_report(report_client):
    response = report_client.get("/api/v1/report-capabilities")
    assert response.status_code == 200
    capabilities = response.json()
    assert capabilities["delivery"] == {
        "on_demand": True,
        "scheduled": False,
        "email": False,
    }
    assert set(capabilities["formats"]) == {"pdf", "csv", "json", "html"}
    assert capabilities["date_ranges"] == [
        "today",
        "7d",
        "30d",
        "90d",
        "365d",
        "custom",
    ]
    assert {t["id"] for t in capabilities["report_types"]} == {
        "backup_summary",
        "vm_inventory",
        "schedule_status",
        "failed_backups",
        "storage_usage",
        "agent_health",
    }
    assert {
        t["id"] for t in capabilities["report_types"] if t["supports_date_range"]
    } == {
        "backup_summary",
        "failed_backups",
        "agent_health",
    }
    for report_type in capabilities["report_types"]:
        report_id = create_report(report_client, report_type=report_type["id"]).json()[
            "id"
        ]
        payload = generate_and_download(report_client, report_id).json()
        assert payload["type"] == report_type["id"]
        assert bool(payload["period"]["start"]) == report_type["supports_date_range"]


@pytest.mark.parametrize("report_type", ["compliance", "health", "activity", "custom"])
def test_creation_rejects_ungeneratable_types(report_client, db_session, report_type):
    rejected = create_report(report_client, report_type=report_type)
    assert rejected.status_code == 400
    assert report_type in rejected.json()["detail"]
    assert "backup_summary" in rejected.json()["detail"]
    assert db_session.query(Report).count() == 0


@pytest.mark.parametrize(
    "settings, expected",
    [
        ({"filters": {"date_range": "semester"}}, "filters.date_range"),
        ({"filters": {"date_range": None}}, "filters.date_range"),
        ({"date_range": None}, "filters.date_range"),
        ({"filters": {"date_range": ["7d"]}}, "filters.date_range"),
        ({"date_range": "week", "filters": {"date_range": "30d"}}, "same period"),
        ({"filters": {"date_range": "custom", "start_date": "2026-08-19"}}, "end_date"),
        (
            {
                "filters": {
                    "date_range": "custom",
                    "start_date": "nope",
                    "end_date": "2026-08-19",
                }
            },
            "start_date",
        ),
        (
            {
                "filters": {
                    "date_range": "custom",
                    "start_date": "2026-08-20",
                    "end_date": "2026-08-19",
                }
            },
            "at or before",
        ),
    ],
)
def test_invalid_explicit_range_does_not_create_a_definition(
    report_client, db_session, settings, expected
):
    response = create_report(report_client, **settings)
    assert response.status_code == 400
    assert expected in response.json()["detail"]
    assert db_session.query(Report).count() == 0


def test_agent_health_uses_both_custom_utc_boundaries(report_client, db_session):
    agent = make_agent(db_session)
    vm = make_vm(db_session, agent)
    start = NOW - timedelta(hours=2)
    end = NOW - timedelta(hours=1)
    for when, status in (
        (start - timedelta(microseconds=1), "failed"),
        (start, "completed"),
        (end, "failed"),
        (end + timedelta(microseconds=1), "completed"),
    ):
        make_backup(db_session, vm, created_at=when, status=status)
    created = create_report(
        report_client,
        report_type="agent_health",
        filters={
            "date_range": "custom",
            "start_date": "2026-08-20T12:00:00+02:00",
            "end_date": "2026-08-20T11:00:00Z",
        },
    )
    assert created.status_code == 200
    output = generate_and_download(report_client, created.json()["id"]).json()
    assert output["period"] == {
        "start": start.isoformat() + "Z",
        "end": end.isoformat() + "Z",
    }
    assert output["data"]["agents"][0]["recent_completed"] == 1
    assert output["data"]["agents"][0]["recent_failed"] == 1


def test_legacy_definition_can_be_repaired_without_losing_execution_history(
    report_client, db_session, tmp_path
):
    report = Report(
        name="Saved Definition",
        report_type="compliance",
        format="pdf",
        schedule="weekly",
        recipients=["operator@example.test"],
        filters={"date_range": "unrecognized"},
        created_by="operator-id",
    )
    db_session.add(report)
    db_session.flush()
    file_path = tmp_path / "original.pdf"
    file_path.write_bytes(b"%PDF historical content")
    old_execution = ReportExecution(
        report_id=report.id, status="completed", file_path=str(file_path)
    )
    db_session.add(old_execution)
    db_session.commit()
    path = f"/api/v1/reports/{report.id}"
    download_path = f"/api/v1/report-executions/{old_execution.id}/download"

    saved = report_client.get(path).json()
    assert saved["last_execution"] == old_execution.id
    assert {item["code"] for item in saved["warnings"]} == {
        "unsupported_report_type",
        "report_email_unavailable",
        "report_scheduling_unavailable",
    }
    failed = report_client.post(path + "/generate").json()
    assert failed["status"] == "failed" and "compliance" in failed["error"]

    repaired_type = report_client.put(
        path, json={"report_type": "backup_summary"}
    ).json()
    assert any(
        w["code"] == "invalid_report_date_range" for w in repaired_type["warnings"]
    )
    rejected = report_client.put(
        path,
        params={"name": "Should not be saved"},
        json={"filters": {"date_range": "bad"}},
    )
    assert rejected.status_code == 400
    assert report_client.get(path).json()["name"] == "Saved Definition"
    failed_range = report_client.post(path + "/generate").json()
    assert (
        failed_range["status"] == "failed"
        and "filters.date_range" in failed_range["error"]
    )

    repaired = report_client.put(
        path,
        params={"name": "Repaired Definition", "format": "json", "enabled": "false"},
        json={"filters": {"date_range": "week"}, "schedule": None, "recipients": []},
    )
    assert repaired.status_code == 200
    assert repaired.json()["filters"] == {"date_range": "7d"}
    assert repaired.json()["schedule"] is None
    assert repaired.json()["recipients"] == []
    assert repaired.json()["enabled"] is False
    assert "warnings" not in repaired.json()
    assert (
        generate_and_download(report_client, report.id).json()["type"]
        == "backup_summary"
    )
    history = report_client.get(path + "/executions").json()["executions"]
    assert [row["status"] for row in history].count("completed") == 2
    assert [row["status"] for row in history].count("failed") == 2
    historical = report_client.get(download_path)
    assert historical.headers["content-type"] == "application/pdf"
    assert historical.content == file_path.read_bytes()


@pytest.mark.parametrize(
    "delivery", [{"schedule": "weekly"}, {"recipients": ["operator@example.test"]}]
)
def test_new_report_delivery_is_rejected_without_saving(
    report_client, db_session, delivery
):
    refused = create_report(report_client, **delivery)
    assert refused.status_code == 400
    assert db_session.query(Report).count() == 0
    saved = create_report(report_client).json()
    target = f"/api/v1/reports/{saved['id']}"
    assert (
        report_client.put(target, json={"name": "changed", **delivery}).status_code
        == 400
    )
    assert report_client.get(target).json()["name"] == saved["name"]


def test_legacy_delivery_metadata_is_preserved_with_clear_feedback(
    report_client, db_session
):
    historical = Report(
        name="Saved",
        report_type="backup_summary",
        format="json",
        schedule="weekly",
        recipients=["operator@example.test"],
        filters={},
        created_by="operator-id",
    )
    db_session.add(historical)
    db_session.commit()
    report = report_client.get(f"/api/v1/reports/{historical.id}").json()
    assert report["schedule"] == "weekly"
    assert report["recipients"] == ["operator@example.test"]
    assert {item["code"] for item in report["warnings"]} == {
        "report_email_unavailable",
        "report_scheduling_unavailable",
    }
    generated = generate_and_download(report_client, report["id"])
    assert generated.status_code == 200
    listed = report_client.get("/api/v1/reports").json()["reports"][0]
    assert listed["warnings"] == report["warnings"]
    updated = report_client.put(
        f"/api/v1/reports/{report['id']}",
        json={"date_range": "quarter"},
    )
    assert updated.status_code == 200
    assert updated.json()["filters"]["date_range"] == "90d"
    assert updated.json()["warnings"] == report["warnings"]


def test_snapshot_preserves_legacy_range_metadata_and_reports_current_data(
    report_client,
):
    created = create_report(
        report_client, report_type="vm_inventory", filters={"date_range": "7d"}
    ).json()
    assert created["filters"] == {"date_range": "7d"}
    assert created["warnings"][0]["code"] == "report_date_range_not_applied"
    output = generate_and_download(report_client, created["id"]).json()
    assert output["period"] == {"start": None, "end": None}


def test_download_preserves_non_ascii_report_names(report_client):
    created = create_report(report_client, name="גיבוי יומי").json()
    download = generate_and_download(report_client, created["id"])
    assert download.json()["report"] == "גיבוי יומי"
    assert download.headers["content-disposition"].startswith(
        "attachment; filename*=utf-8''%D7%92"
    )

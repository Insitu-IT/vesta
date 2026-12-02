"""Unified history paging, tenant boundaries, and summary projections."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
import pytest
from sqlalchemy import event
from sqlalchemy.dialects import postgresql

from deps import get_current_user
from models import (
    FileBackup,
    OperatorDispatch,
    OperatorRequest,
    Organization,
    OrganizationDefault,
)
from routers import backup_history

from .conftest import make_agent, make_backup, make_vm

CREATED = datetime(2026, 11, 27, 10, tzinfo=timezone.utc)
PATH = "/api/v1/backup-history"


def file_row(org, agent, **kwargs):
    values = {
        "id": str(uuid4()),
        "org_id": org,
        "agent_id": agent,
        "file_set": "exports",
        "status": "pending",
        "actor_id": str(uuid4()),
        "storage_endpoint": "https://internal.storage.test",
        "storage_region": "us-east-1",
        "storage_bucket": "private-bucket",
        "storage_prefix": "private-prefix",
        "storage_recipient_sha256": "a" * 64,
        "next_check_at": CREATED,
        "created_at": CREATED,
    }
    return FileBackup(**(values | kwargs))


@pytest.fixture
def history(db_session, session_factory):
    org = db_session.get(OrganizationDefault, "oss").org_id
    tenant = Organization(name="other")
    db_session.add(tenant)
    db_session.commit()
    actor = SimpleNamespace(org_id=org, role="viewer")

    def read(**params):
        with session_factory() as session:
            result = backup_history.list_backup_history(
                db=session, user=actor, **params
            )
            return result.model_dump(mode="json")

    return SimpleNamespace(read=read, org=org, other=tenant.id, actor=actor)


def test_ties_cross_kind_identity_and_scope(history, db_session):
    h = history
    owner = make_agent(db_session, display_name="File Console", org_id=h.org)
    outsider = make_agent(db_session, display_name="Foreign Label", org_id=h.other)
    vm = make_vm(db_session, owner, name="Database VM", org_id=h.org)
    other_vm = make_vm(db_session, outsider, name="Private VM", org_id=h.other)
    common_id = str(uuid4())
    make_backup(
        db_session,
        vm,
        id=common_id,
        org_id=h.org,
        status="uploading",
        created_at=CREATED.replace(tzinfo=None),
        tags={
            "owner_token": "private-tag",
            "estimated_completion": CREATED.isoformat(),
        },
        storage_path="s3://private-metadata",
    )
    make_backup(db_session, other_vm, org_id=h.other, created_at=CREATED)
    make_backup(db_session, other_vm, org_id=h.org, created_at=CREATED)
    db_session.add_all(
        [
            file_row(h.org, owner.id, id=common_id),
            file_row(h.org, outsider.id, created_at=CREATED - timedelta(seconds=1)),
            file_row(h.other, outsider.id),
        ]
    )
    db_session.commit()

    records = []
    for offset in range(3):
        page = h.read(limit=1, offset=offset)
        assert page["total"] == 3
        assert page["offset"] == offset
        records.extend(page["items"])
    assert [(row["kind"], row["id"]) for row in records[:2]] == [
        ("file", common_id),
        ("vm", common_id),
    ]
    assert records[0]["host_name"] == "File Console"
    assert records[1]["name"] == "Database VM"
    assert records[2]["host_name"] == outsider.id
    assert records[0]["created_at"] == records[1]["created_at"]
    assert not any(
        secret in str(records)
        for secret in (
            "private-prefix",
            "private-metadata",
            "private-tag",
            "Foreign Label",
        )
    )
    beyond = h.read(limit=1, offset=999)
    assert beyond == {"items": [], "total": 3, "limit": 1, "offset": 999}
    for role in ("operator", "admin"):
        h.actor.role = role
        assert h.read()["items"] == records
    h.actor.org_id = h.other
    assert h.read()["total"] == 2


def test_search_active_filter_and_large_history(history, db_session, db_engine):
    h = history
    agent = make_agent(db_session, display_name="Alpha Team", org_id=h.org)
    vm = make_vm(db_session, agent, name="Alpha%_Database", org_id=h.org)
    make_backup(db_session, vm, org_id=h.org, status="running", created_at=CREATED)
    nearby = make_vm(db_session, agent, name="Alpha XX Database", org_id=h.org)
    make_backup(db_session, nearby, org_id=h.org, status="failed", created_at=CREATED)
    db_session.add_all([file_row(h.org, agent.id) for _ in range(1051)])
    db_session.commit()

    selections = []

    def capture(_conn, _cursor, sql, _params, _context, _many):
        selections.append(sql)

    event.listen(db_engine, "before_cursor_execute", capture)
    try:
        body = h.read(kind="file", offset=1050, status="active", search="alpha")
        assert body["total"] == 1051
        assert len(body["items"]) == 1
        assert len(selections) == 1
        assert "LIMIT " in selections[0]
        selections.clear()
        body = h.read(search="alpha%_database")
        assert body["total"] == 1
        assert body["items"][0]["status"] == "running"
        assert len(selections) == 2
    finally:
        event.remove(db_engine, "before_cursor_execute", capture)
    assert h.read(status="failed")["total"] == 1
    assert h.read(kind="file", search="EXPORTS")["total"] == 1051
    assert h.read(kind="file", status="uploading")["total"] == 0


def test_history_projects_only_scoped_display_fields(history, db_session):
    h = history
    agent = make_agent(db_session, org_id=h.org)
    vm = make_vm(db_session, agent, org_id=h.org)
    backup = make_backup(
        db_session,
        vm,
        org_id=h.org,
        status="failed",
        storage_progress={
            "phase": "uploading",
            "bytes_transferred": 10,
            "total_bytes": 100,
            "reservation_id": "internal-reservation",
        },
        tags={
            "storage_hold": {
                "schema": 2,
                "diagnostic": {
                    "stage": "export_admission",
                    "reason": "native_volume_count_mismatch",
                    "disposition": "refused",
                    "observed_native_volumes": 0,
                },
            }
        },
    )
    request = OperatorRequest(
        org_id=h.other,
        request_id=str(uuid4()),
        actor_id=str(uuid4()),
        action="backup.create",
        fingerprint="a" * 64,
    )
    db_session.add(request)
    db_session.flush()
    dispatch = OperatorDispatch(
        org_id=h.other,
        request_record_id=request.id,
        kind="backup",
        resource_id=backup.id,
        actor_id=request.actor_id,
        state="held",
        reason="unknown_handoff",
    )
    db_session.add(dispatch)
    db_session.commit()
    item = h.read()["items"][0]
    assert item["operator_dispatch"] is None
    assert item["storage_progress"] == {
        "phase": "uploading",
        "bytes_transferred": 10,
        "total_bytes": 100,
    }
    assert item["safety_diagnostic"] == {
        "stage": "export_admission",
        "reason": "native_volume_count_mismatch",
        "disposition": "refused",
    }
    request.org_id = h.org
    dispatch.org_id = h.org
    db_session.commit()
    assert h.read()["items"][0]["operator_dispatch"] == {
        "request_id": request.request_id,
        "state": "held",
        "reason": "unknown_handoff",
    }


def test_history_http_contract_requires_authenticated_read_and_bounds_queries():
    app = FastAPI()
    app.include_router(backup_history.router)
    operation = app.openapi()["paths"][PATH]["get"]
    assert operation["security"]
    route = backup_history.router.routes[0]
    assert any(
        dependency.call == get_current_user
        for dependency in route.dependant.dependencies
    )
    params = {item["name"]: item["schema"] for item in operation["parameters"]}
    assert params["offset"]["minimum"] == 0
    assert params["limit"]["minimum"] == 1
    assert params["limit"]["maximum"] == 100
    assert params["search"]["anyOf"][0]["maxLength"] == 255
    assert params["kind"]["anyOf"][0]["enum"] == ["vm", "file"]


def test_postgres_query_normalizes_file_and_vm_dates():
    dialect = postgresql.dialect()
    session = SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=dialect))
    query = backup_history._history_query(session, "test-org", None, None, None)
    sql = str(query.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
    assert "timezone('UTC', file_backups.created_at)" in sql
    assert "UNION ALL" in sql

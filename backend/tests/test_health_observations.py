"""Exercise measured health and lifetime statistics with tenant-owned records."""

import asyncio
from datetime import datetime, timedelta
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from database import get_db
from deps import get_current_user, iso_utc
from models import BackupQueue, Organization, OrganizationDefault
from routers import health, stats
from routers.dashboard import get_dashboard_summary
from .conftest import make_agent, make_backup, make_vm


def org_user(db):
    return SimpleNamespace(org_id=db.query(OrganizationDefault).one().org_id)


def observe(db, include=None):
    return asyncio.run(health.get_health(include, org_user(db), db))


def metrics(observed_at, *, low=False, **overrides):
    return {
        "updated_at": iso_utc(observed_at) if observed_at is not None else None,
        "health_status": "degraded" if low else "healthy",
        "health_reasons": ["storage_low"] if low else [],
        "backup_storage_free_bytes": 1 if low else 100,
        "backup_storage_total_bytes": 1000,
        **overrides,
    }


def test_storage_uses_fresh_complete_agent_measurements_only(db_session):
    db = db_session
    assert observe(db, "storage")["storage"] == {
        "status": "unknown",
        "scope": "agent_staging_or_journal",
        "observed_at": None,
        "agents_total": 0,
        "agents_measured": 0,
        "agents_low": 0,
        "agents_unknown": 0,
        "used_space": 0,
        "backup_count": 0,
        "note": "Storage managed by agents",
    }
    now = datetime.utcnow()
    oldest = now - timedelta(minutes=2)
    agent = make_agent(db, last_heartbeat=now, metrics=metrics(oldest))
    vm = make_vm(db, agent)
    make_backup(db, vm, status="completed", size_bytes=555)
    complete = observe(db, "storage")["storage"]
    assert complete["status"] == "healthy"
    assert complete["observed_at"] == iso_utc(oldest)
    assert complete["used_space"] == 555

    for invalid in (
        metrics(None),
        metrics(now + timedelta(days=1)),
        metrics(now - timedelta(minutes=6), low=True),
        metrics(now, backup_storage_total_bytes=None),
        metrics(now, backup_storage_total_bytes=0),
        metrics(now, backup_storage_free_bytes=True),
        metrics(now, backup_storage_free_bytes=2000),
        metrics(now, health_reasons=["storage_unknown"]),
        metrics(now, health_reasons=None),
        metrics(now, storage_measurement_error="unavailable"),
    ):
        make_agent(db, last_heartbeat=now, metrics=invalid)
    partial = observe(db, "storage")["storage"]
    assert partial["status"] == "unknown"
    assert partial["agents_total"] == 11
    assert partial["agents_measured"] == 1
    assert partial["agents_unknown"] == 10
    assert partial["agents_low"] == 0

    make_agent(db, last_heartbeat=now, metrics=metrics(now, low=True))
    degraded = observe(db, "storage")
    assert degraded["status"] == "degraded"
    assert degraded["storage"]["status"] == "degraded"
    assert degraded["storage"]["agents_low"] == 1
    assert degraded["storage"]["agents_measured"] == 2
    assert degraded["storage"]["observed_at"] == iso_utc(oldest)


def test_health_metrics_and_stats_keep_tenant_and_time_boundaries(
    db_session, monkeypatch
):
    db = db_session
    app = FastAPI()
    app.include_router(health.router)
    app.include_router(stats.router)
    user = org_user(db)
    now = datetime.utcnow()
    agent = make_agent(db, last_heartbeat=now, metrics=metrics(now))
    vm = make_vm(db, agent)
    make_vm(db, agent, inventory_present=False)
    other = Organization(name="Another organization")
    db.add(other)
    db.flush()
    other_agent = make_agent(
        db, org_id=other.id, last_heartbeat=now, metrics=metrics(now, low=True)
    )
    other_vm = make_vm(db, other_agent, org_id=other.id)
    for status in ("queued", "queued", "processing", "held_unclaimed"):
        db.add(BackupQueue(vm_id=vm.id, status=status))
    db.add(BackupQueue(vm_id=other_vm.id, status="queued"))
    db.commit()

    make_backup(
        db, vm, status="completed", size_bytes=1024, created_at=now - timedelta(days=5)
    )
    make_backup(db, vm, status="completed")
    make_backup(db, vm, status="running", size_bytes=2048)
    make_backup(db, vm, status="failed", size_bytes=4096)
    make_backup(db, other_vm, org_id=other.id, status="completed", size_bytes=8192)
    make_backup(db, other_vm, org_id=other.id, status="failed")
    app.dependency_overrides[get_db] = lambda: db

    def unexpected_probe(_):
        pytest.fail(
            "metrics, storage and API observations should skip S3 configuration"
        )

    monkeypatch.setattr(health.SettingsService, "get_s3_config", unexpected_probe)
    with TestClient(app) as client:
        assert client.get("/api/v1/health?include=metrics").status_code == 401
        assert client.get("/api/v1/stats").status_code == 401
        app.dependency_overrides[get_current_user] = lambda: user
        response = client.get("/api/v1/health?include=metrics,storage,api")
        assert response.status_code == 200
        observed = response.json()
        assert "s3" not in observed
        assert observed["metrics"] == {
            "active_backups": 1,
            "pending_jobs": 2,
            "failed_jobs_24h": 1,
            "online_agents": 1,
            "total_vms": 1,
            "total_backups": 4,
        }
        assert observed["storage"]["status"] == "healthy"
        assert observed["storage"]["agents_total"] == 1
        assert observed["api"]["scope"] == "process_liveness"
        assert observed["api"]["observed_at"] == observed["timestamp"]
        lifetime = client.get("/api/v1/stats").json()
    assert lifetime == {
        "vms": {"total": 1},
        "backups": {"total": 4, "running": 1, "completed": 2, "failed": 1},
        "storage": {"total_bytes": 1024, "total_gb": 0.0},
    }
    daily = asyncio.run(get_dashboard_summary(current_user=user, db=db))
    assert daily["backups"]["last_24h"] == 7
    assert daily["backups"]["by_status"]["completed"] == 1


def test_s3_probe_runs_off_loop_only_for_relevant_sections(
    db_session, monkeypatch, caplog
):
    main_thread = get_ident()
    calls = []
    config = {
        "endpoint": "https://fixture:credential-marker@storage.example.test/prefix?private=query",
        "bucket": "fixtures",
        "access_key": "credential-marker",
        "secret_key": "credential-marker",
    }

    def configured(_):
        calls.append("config")
        return config

    def probe(received):
        assert get_ident() != main_thread
        assert received is config
        calls.append("probe")

    monkeypatch.setattr(health.SettingsService, "get_s3_config", configured)
    monkeypatch.setattr(health, "_probe_s3_bucket", probe)
    for include in ("metrics", "storage", "api", "database", "agents"):
        assert "s3" not in observe(db_session, include)
    assert calls == []
    data = observe(db_session, "s3")
    assert calls == ["config", "probe"]
    assert data["s3"]["status"] == "healthy"
    assert data["s3"]["endpoint"] == "https://storage.example.test"
    assert data["s3"]["last_check"]
    assert any(
        row["name"] == "S3 Storage"
        for row in observe(db_session, "services")["services"]
    )
    assert observe(db_session)["s3"]["status"] == "healthy"

    def broken(*_):
        raise RuntimeError("credential-marker")

    monkeypatch.setattr(health, "_probe_s3_bucket", broken)
    failed = observe(db_session, "s3")["s3"]
    assert failed["configured"] and failed["status"] == "unhealthy"
    assert "credential-marker" not in str(failed)
    assert "credential-marker" not in caplog.text
    monkeypatch.setattr(health.SettingsService, "get_s3_config", broken)
    failed = observe(db_session, "s3,metrics")
    assert failed["s3"]["status"] == "unknown"
    assert failed["metrics"]["pending_jobs"] == 0
    assert "credential-marker" not in str(failed)


def test_database_outage_does_not_claim_zero_work_or_storage():
    db = MagicMock()
    db.execute.side_effect = RuntimeError("unavailable")
    observed = asyncio.run(
        health.get_health(current_user=SimpleNamespace(org_id="site"), db=db)
    )
    assert observed["status"] == "unhealthy"
    assert observed["database"]["response_time"] is None
    assert observed["metrics"]["pending_jobs"] is None
    assert observed["storage"]["used_space"] is None
    assert observed["storage"]["agents_measured"] is None
    assert observed["api"]["status"] == "healthy"
    assert observed["api"]["scope"] == "process_liveness"
    assert observed["s3"]["status"] == "unknown"


def test_legacy_backup_failure_detail_uses_safe_per_record_reasons(db_session):
    db = db_session
    agent = make_agent(db)
    vm = make_vm(db, agent)
    safe = make_backup(db, vm, status="failed", tags={"error": "pre_dispatch_refused"})
    structured = make_backup(
        db,
        vm,
        status="failed",
        tags={
            "storage_hold": {
                "schema": 2,
                "diagnostic": {
                    "stage": "native_capture",
                    "reason": "scratch_exhausted",
                    "disposition": "refused",
                },
            }
        },
    )
    legacy = make_backup(db, vm, status="failed", tags={"error": "credential-marker"})
    view = asyncio.run(health.get_backup_health_deprecated(org_user(db), db))
    rows = {row["id"]: row["error"] for row in view["recent_failures"]}
    assert rows == {
        safe.id: "Backup refused before dispatch",
        structured.id: "Scratch exhausted",
        legacy.id: "Backup failed",
    }

"""Exercise operator requests, effective readback and SMTP dispatch without networking."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

import database
from core import notifications, settings_reader
from core.settings_reader import invalidate_cache
from deps import get_current_user
from models import (
    ActivityLog,
    NotificationRule,
    Organization,
    OrganizationDefault,
    SystemSettings,
    User,
)
from routers import config, mail_diagnostics, notifications as notification_routes


@pytest_asyncio.fixture
async def api(monkeypatch, session_factory):
    monkeypatch.setattr(database, "SessionLocal", session_factory)
    monkeypatch.setattr(database, "SyncSessionLocal", session_factory)
    monkeypatch.setattr(notifications, "SessionLocal", session_factory)
    for key in (
        "EMAIL_NOTIFICATIONS_ENABLED",
        "NOTIFY_ON_SUCCESS",
        "NOTIFY_ON_FAILURE",
        "NOTIFY_AGENT_OFFLINE",
        "SMTP_SERVER",
        "SMTP_PORT",
        "SMTP_FROM",
        "NOTIFICATION_RECIPIENTS",
    ):
        monkeypatch.delenv(key, raising=False)
    invalidate_cache()
    with session_factory() as db:
        user = User(
            username="notification-settings-test",
            email="operator@example.invalid",
            password_hash="not-used",
            role="admin",
            org_id=db.get(OrganizationDefault, "oss").org_id,
        )
        db.add(user)
        db.commit()
        db.refresh(user)

    app = FastAPI()
    app.include_router(config.router)
    app.include_router(notification_routes.router)

    app.dependency_overrides[get_current_user] = lambda: user
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/"
    ) as client:
        yield client
    invalidate_cache()


def add_setting(db, key, value, category="notifications", value_type="boolean"):
    row = SystemSettings(category=category, key=key, value=value, value_type=value_type)
    db.add(row)
    db.commit()
    return row


@pytest.mark.asyncio
async def test_readback_resolves_canonical_db_then_env_then_legacy(
    api, db_session, monkeypatch
):
    add_setting(db_session, "notify_backup_success", "true")
    add_setting(db_session, "notify_backup_failure", "true")
    add_setting(db_session, "notify_on_failure", "false", value_type="string")
    add_setting(db_session, "notify_storage_low", "true")
    add_setting(db_session, "notify_agent_offline", "false", category="general")
    monkeypatch.setenv("NOTIFY_ON_FAILURE", "yes")
    monkeypatch.setenv("EMAIL_NOTIFICATIONS_ENABLED", "on")

    async def read_both():
        inbox = (await api.get("notifications/settings")).json()["settings"]
        system = (
            await api.get("settings", params={"category": "notifications"})
        ).json()["settings"]
        assert inbox == {
            "email_enabled": True,
            "backup_success": system["notify_on_success"],
            "backup_failure": system["notify_on_failure"],
            "agent_offline": True,
            "storage_low": False,
        }
        assert system["notify_backup_success"] == inbox["backup_success"]
        assert system["notify_backup_failure"] == inbox["backup_failure"]
        assert system["notify_storage_low"] is False
        return inbox

    settings = await read_both()
    assert (settings["backup_success"], settings["backup_failure"]) == (True, False)
    monkeypatch.setenv("NOTIFY_ON_SUCCESS", "off")
    settings = await read_both()
    assert (settings["backup_success"], settings["backup_failure"]) == (False, False)

    # An explicit API edit overrides old configuration and survives both projections.
    assert (
        await api.put("notifications/settings", json={"backup_success": True})
    ).status_code == 200
    settings = await read_both()
    assert (settings["backup_success"], settings["backup_failure"]) == (True, False)


@pytest.mark.asyncio
async def test_both_settings_surfaces_drive_vm_file_and_agent_dispatch(
    api, db_session, monkeypatch
):
    add_setting(db_session, "smtp_port", "587", "email", "integer")
    monkeypatch.setenv("SMTP_PORT", "2525")
    monkeypatch.setenv("SMTP_SERVER", "old.example.invalid")
    monkeypatch.setenv("SMTP_FROM", "vesta@example.invalid")
    monkeypatch.setenv("NOTIFICATION_RECIPIENTS", "operator@example.invalid")
    service = notifications.NotificationService()
    sends = []

    def fake_smtp(message, recipients, settings):
        assert recipients == ["operator@example.invalid"]
        assert settings["enabled"] is True
        assert settings["server"] == "new.example.invalid"
        assert settings["port"] == 2526
        sends.append(message["Subject"])

    monkeypatch.setattr(service, "_send_smtp", fake_smtp)
    backup = SimpleNamespace(
        id="backup",
        vm_id="vm",
        backup_type="full",
        status="completed",
        created_at=None,
        completed_at=None,
        size_bytes=None,
        retention_days=30,
        tags={},
    )
    agent = SimpleNamespace(
        id="agent", hostname="host", last_heartbeat=None, ip_address=None
    )

    async def exercise_dispatch(expected):
        sends.clear()
        for event in ("success", "failure"):
            await service.send_backup_notification(backup, event, db=db_session)
        for success in (True, False):
            await service.send_file_backup_notification(
                success, "file-backup", "host", "set", None
            )
        await service.send_agent_offline_notification(agent, db=db_session)
        assert len(sends) == len(expected)
        assert all(fragment in subject for fragment, subject in zip(expected, sends))

    base = (await api.get("settings")).json()["settings"]
    assert base["smtp_port"] == 2525
    assert base["notification_recipients"] == "operator@example.invalid"
    assert base["email_enabled"] is False
    assert (
        settings_reader.get_setting(
            "notifications", "email_enabled", False, db=db_session
        )
        is False
    )
    await exercise_dispatch([])

    result = await api.put(
        "settings",
        json={
            "email_enabled": True,
            "notify_on_success": True,
            "notify_on_failure": False,
            "notify_agent_offline": True,
            "smtp_server": "new.example.invalid",
            "smtp_port": 2526,
        },
    )
    assert result.json()["updated_count"] == 6
    # Simulate another replica retaining its prior settings cache.
    monkeypatch.setattr(settings_reader, "_cache_timestamp", datetime.utcnow())
    assert (
        settings_reader.get_setting(
            "notifications", "email_enabled", False, db=db_session
        )
        is False
    )
    inbox = (await api.get("notifications/settings")).json()["settings"]
    assert inbox == {
        "email_enabled": True,
        "backup_success": True,
        "backup_failure": False,
        "agent_offline": True,
        "storage_low": False,
    }
    await exercise_dispatch(
        ["Backup completed", "File backup completed", "Agent OFFLINE"]
    )

    result = await api.put(
        "notifications/settings",
        json={
            "backup_success": False,
            "backup_failure": True,
            "agent_offline": False,
        },
    )
    assert result.status_code == 200
    system = (await api.get("settings")).json()["settings"]
    assert system["notify_on_success"] is False
    assert system["notify_on_failure"] is True
    assert system["notify_agent_offline"] is False
    await exercise_dispatch(["Backup FAILED", "File backup failed"])

    # An enabled event must still respect the installation-wide mail switch.
    assert (
        await api.put("notifications/settings", json={"email_enabled": False})
    ).status_code == 200
    await exercise_dispatch([])
    inbox = (await api.get("notifications")).json()
    logs = (await api.get("notifications/logs")).json()
    assert inbox["total"] == logs["total"] == 5
    item = inbox["notifications"][0]
    row = logs["items"][0]
    assert item["id"] == row["id"]
    assert item["type"] == row["event_type"] == "file_backup_failure"
    assert item["title"] == row["subject"]
    assert item["read"] is False and "File set: set" in item["message"]
    assert row["recipient"] == "operator@example.invalid" and "message" not in row
    assert (await api.put(f"notifications/{item['id']}/read")).status_code == 200
    assert (await api.get("notifications")).json()["notifications"][0]["read"] is True


@pytest.mark.asyncio
async def test_validation_is_atomic_and_historical_rows_remain_readable(
    api, db_session
):
    alias = add_setting(db_session, "notify_backup_failure", "true")
    storage = add_setting(db_session, "notify_storage_low", "true")
    for path, body in (
        ("notifications/settings", {"backup_failure": False, "email_enabled": "false"}),
        ("notifications/settings", {"backup_failure": False, "storage_low": True}),
        ("settings", {"maintenance_mode": True, "notify_on_failure": 0}),
        (
            "settings",
            {
                "maintenance_mode": True,
                "notify_on_failure": True,
                "notify_backup_failure": False,
            },
        ),
        ("settings", {"notify_backup_failure": None}),
        ("settings", {"notify_storage_low": True}),
    ):
        reply = await api.put(path, json=body)
        assert reply.status_code == 400
        assert isinstance(reply.json()["detail"], str)
    result = (await api.get("settings")).json()["settings"]
    assert "maintenance_mode" not in result
    assert result["notify_on_failure"] is True

    reply = await api.put("settings", json={"notify_backup_failure": False})
    assert reply.json()["updated_count"] == 1
    assert (await api.get("notifications/settings")).json()["settings"][
        "backup_failure"
    ] is False
    reply = await api.put("notifications/settings", json={"storage_low": False})
    assert reply.status_code == 200
    db_session.refresh(storage)
    db_session.refresh(alias)
    assert storage.value == alias.value == "true"


@pytest.mark.asyncio
async def test_rule_history_exports_saved_metadata_without_affecting_dispatch(
    api, db_session, monkeypatch
):
    user = db_session.query(User).filter_by(username="notification-settings-test").one()
    other = Organization(name="Other notification organization")
    db_session.add(other)
    db_session.flush()
    db_session.add_all(
        [
            NotificationRule(
                id="expected",
                org_id=user.org_id,
                name="legacy",
                event_type="backup_failure",
                recipients=["legacy@example.invalid"],
                conditions={"nested": {"legacy": [True, None]}},
                template="Saved text",
                created_by=user.id,
                created_at=datetime(2026, 11, 28),
            ),
            NotificationRule(
                id="second",
                org_id=user.org_id,
                name="second",
                event_type="backup_failure",
                created_by=user.id,
                created_at=datetime(2026, 11, 28),
            ),
            NotificationRule(
                id="foreign",
                org_id=other.id,
                name="foreign",
                event_type="backup_failure",
                created_by=user.id,
                created_at=datetime(2026, 11, 28),
            ),
        ]
    )
    db_session.commit()
    path = "notifications/rule-history"
    page = (
        await api.get(path, params={"limit": 1, "event_type": "backup_failure"})
    ).json()
    item = page["items"][0]
    assert page["has_more"] and item["id"] == "expected"
    assert item["recipients"] == ["legacy@example.invalid"]
    assert item["conditions"] == {"nested": {"legacy": [True, None]}}
    assert (
        item["template"] == "Saved text"
        and item["created_at"] == "2026-11-28T00:00:00Z"
    )
    next_page = (await api.get(path, params={"skip": 1, "limit": 2})).json()
    assert [rule["id"] for rule in next_page["items"]] == ["second"]
    assert not next_page["has_more"]
    assert (await api.get(path, params={"event_type": "other"})).json()["items"] == []
    assert (await api.get(path, params={"limit": 101})).status_code == 422

    monkeypatch.setenv("EMAIL_NOTIFICATIONS_ENABLED", "on")
    monkeypatch.setenv("SMTP_SERVER", "smtp.example.invalid")
    monkeypatch.setenv("SMTP_FROM", "vesta@example.invalid")
    monkeypatch.setenv("NOTIFICATION_RECIPIENTS", "operator@example.invalid")
    service = notifications.NotificationService()
    sent = []
    monkeypatch.setattr(
        service, "_send_smtp", lambda _, recipients, config: sent.extend(recipients)
    )
    backup = SimpleNamespace(
        id="backup",
        vm_id="vm",
        backup_type="full",
        status="failed",
        created_at=None,
        tags={},
    )
    await service.send_backup_notification(backup, "failure", db=db_session)
    assert sent == ["operator@example.invalid"]
    item = (await api.get("notifications/logs")).json()["items"][0]
    assert item["rule_id"] is None and item["recipient"] == "operator@example.invalid"


@pytest.mark.asyncio
async def test_both_mail_diagnostics_share_validation_sender_and_preserve_audit(
    api, db_session, monkeypatch
):
    smtp = AsyncMock(return_value=True)
    monkeypatch.setattr(mail_diagnostics.notification_service, "_send_email", smtp)
    monkeypatch.setattr(mail_diagnostics, "product_name", lambda: "Vesta Fixture")
    monkeypatch.setenv("SMTP_SERVER", "smtp.example.invalid")
    monkeypatch.setenv("SMTP_FROM", "vesta@example.invalid")

    for path in ("settings/test-email", "notifications/test"):
        disabled = await api.post(path, json={"recipient": "operator@example.invalid"})
        assert disabled.json() == {"detail": "Email notifications are disabled"}
        assert disabled.status_code == 400
    smtp.assert_not_awaited()
    assert (
        await api.put("notifications/settings", json={"email_enabled": True})
    ).status_code == 200
    invalid = await api.post("notifications/test", json={})
    assert invalid.status_code == 400
    assert invalid.json() == {"detail": "Recipient email required"}
    assert (
        await api.post(
            "settings/test-email", json={"recipient": ["operator@example.invalid"]}
        )
    ).status_code == 400
    smtp.assert_not_awaited()

    settings = await api.post("settings/test-email", json={})
    assert settings.status_code == 200
    assert settings.json() == {
        "message": "Test email sent successfully",
        "recipient": "operator@example.invalid",
    }
    notification = await api.post(
        "notifications/test", json={"recipient": "alerts@example.invalid"}
    )
    assert notification.status_code == 200
    assert notification.json() == {
        "message": "Test notification sent successfully",
        "recipient": "alerts@example.invalid",
    }
    assert smtp.await_count == 2
    for call, recipient in zip(
        smtp.await_args_list, ["operator@example.invalid", "alerts@example.invalid"]
    ):
        assert call.kwargs["subject"] == "Vesta Fixture Test Email"
        assert "This is a test email from Vesta Fixture." in call.kwargs["body"]
        assert "vnbui" not in call.kwargs["body"]
        assert call.kwargs["recipients"] == [recipient]
        assert call.kwargs["config"]["server"] == "smtp.example.invalid"
    audit = {row.action: row for row in db_session.query(ActivityLog)}
    assert audit["email_test_sent"].resource_type == "settings"
    assert audit["email_test_sent"].resource_id == "email"
    assert audit["email_test_sent"].details == {"recipient": "operator@example.invalid"}
    assert audit["notification_test_sent"].resource_type == "notification"
    assert audit["notification_test_sent"].details == {
        "recipient": "alerts@example.invalid"
    }

    smtp.side_effect = RuntimeError("synthetic provider detail")
    for path, detail in (
        ("settings/test-email", "Failed to send email"),
        ("notifications/test", "Failed to send notification"),
    ):
        failed = await api.post(path, json={"recipient": "operator@example.invalid"})
        assert failed.status_code == 500 and failed.json() == {"detail": detail}
        assert "synthetic provider detail" not in failed.text
    assert db_session.query(ActivityLog).count() == 2


@pytest.mark.asyncio
async def test_organization_admin_cannot_test_installation_mail(api, monkeypatch):
    monkeypatch.setattr("core.tenant_context.commercial_mode", lambda: True)
    smtp = AsyncMock(side_effect=AssertionError("unprivileged transport"))
    monkeypatch.setattr(mail_diagnostics.notification_service, "_send_email", smtp)
    for path in ("settings/test-email", "notifications/test"):
        denied = await api.post(path, json={"recipient": "operator@example.invalid"})
        assert denied.status_code == 403
        assert denied.json() == {"detail": "Installation authority required"}
    smtp.assert_not_awaited()

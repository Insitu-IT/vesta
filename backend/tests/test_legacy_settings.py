"""Installation settings route compatibility with a disposable database."""

from types import SimpleNamespace

from cryptography.fernet import Fernet
from fastapi import FastAPI
import httpx
import pytest
import pytest_asyncio

import database
from core import settings_service
from core.installation_config import RECOVERY_SIGNING_SEED
from deps import get_current_user
from models import (
    ActivityLog,
    OrganizationDefault,
    SecretV3,
    SettingV3,
    SystemSettings,
    User,
)
from routers import config


@pytest_asyncio.fixture
async def api(monkeypatch, session_factory):
    monkeypatch.setattr(database, "SessionLocal", session_factory)
    with session_factory() as db:
        user = User(
            username="legacy-settings-test",
            password_hash="unused",
            role="admin",
            org_id=db.get(OrganizationDefault, "oss").org_id,
        )
        db.add(user)
        db.commit()
        actor = SimpleNamespace(
            id=user.id, username=user.username, role=user.role, org_id=user.org_id
        )
    app = FastAPI()
    app.include_router(config.router)
    app.dependency_overrides[get_current_user] = lambda: actor
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/"
    ) as client:
        yield client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key",
    [
        "storage.s3.bucket",
        "storage.s3.secret_key",
        "S3_SECRET_KEY",
        RECOVERY_SIGNING_SEED,
    ],
)
async def test_bulk_rejects_v3_and_recovery_names_before_any_write(
    api, db_session, key
):
    denied = await api.put(
        "settings",
        json={"log_level": "WARN", "notify_on_failure": False, key: "fixture-value"},
    )
    assert denied.status_code == 400
    assert "fixture-value" not in denied.text
    expected = (
        "recovery custody"
        if key == RECOVERY_SIGNING_SEED
        else "PUT /api/v1/settings/v3"
    )
    assert expected in denied.json()["detail"]
    assert db_session.query(SystemSettings).count() == 0
    assert db_session.query(ActivityLog).count() == 0


@pytest.mark.asyncio
async def test_read_hides_historical_shadows(api, db_session):
    rows = [
        SystemSettings(
            category="general", key="oidc.client_secret", value="synthetic-shadow"
        ),
        SystemSettings(
            category="general", key="storage.s3.bucket", value="old-typed-shadow"
        ),
        SystemSettings(category="email", key="smtp_password", value="synthetic-smtp"),
        SystemSettings(category="general", key="log_level", value="INFO"),
    ]
    db_session.add_all(rows)
    db_session.commit()
    for category in (None, "general", "email"):
        params = {"category": category} if category else {}
        result = await api.get("settings", params=params)
        assert result.status_code == 200
        assert not {row.key for row in rows[:3]} & result.json()["settings"].keys()
        assert "synthetic" not in result.text and "old-typed-shadow" not in result.text
    db_session.expire_all()
    assert rows[0].value == "synthetic-shadow"
    assert rows[1].value == "old-typed-shadow"
    assert rows[2].value == "synthetic-smtp"
    assert rows[3].value == "INFO"


@pytest.mark.asyncio
async def test_legacy_scalar_forms_and_atomic_refusals(api, db_session):
    update = await api.put(
        "settings",
        json={
            "maintenance_mode": "off",
            "max_concurrent_backups": " 7 ",
            "custom": "retained",
        },
    )
    assert update.json()["updated_count"] == 3
    rows = {row.key: row for row in db_session.query(SystemSettings)}
    settings = (await api.get("settings")).json()["settings"]
    assert settings["maintenance_mode"] is False
    assert settings["max_concurrent_backups"] == 7
    assert settings["custom"] == "retained"
    for value in (True, 1.5, "false"):
        bad = await api.put(
            "settings", json={"maintenance_mode": True, "max_concurrent_backups": value}
        )
        assert bad.status_code == 400
        assert (await api.get("settings")).json()["settings"][
            "maintenance_mode"
        ] is False
    for value in ("on", "false", 1, 0):
        update = await api.put("settings", json={"maintenance_mode": value})
        assert update.status_code == 200
        assert (await api.get("settings")).json()["settings"]["maintenance_mode"] is (
            value in ("on", 1)
        )
    db_session.expire_all()
    assert rows["max_concurrent_backups"].value == "7"


@pytest.mark.asyncio
async def test_real_typed_settings_route_owns_dotted_keys_and_encrypts(
    api, db_session, monkeypatch
):
    monkeypatch.delenv("VNBUI_OIDC_ENABLED", raising=False)
    fernet = Fernet(Fernet.generate_key())
    monkeypatch.setattr(settings_service, "_fernet", fernet)
    result = await api.put(
        "settings/v3",
        json={
            "storage.s3.bucket": "fixture-bucket",
            "storage.s3.secret_key": "synthetic-key",
        },
    )
    assert result.status_code == 200, result.text
    assert "synthetic-key" not in result.text
    assert db_session.get(SettingV3, "storage.s3.bucket").value == "fixture-bucket"
    secret = db_session.get(SecretV3, "storage.s3.secret_key")
    assert secret.encrypted_value != "synthetic-key"
    assert fernet.decrypt(secret.encrypted_value.encode()) == b"synthetic-key"
    assert db_session.query(SystemSettings).count() == 0
    read = await api.get("settings/v3")
    assert read.status_code == 200
    assert read.json()["settings"]["storage.s3.bucket"] == "fixture-bucket"
    assert read.json()["secrets"]["storage.s3.secret_key"]["configured"] is True
    assert "synthetic-key" not in read.text


def test_storage_path_prefers_explicit_settings_over_fresh_install_default(
    db_session, monkeypatch
):
    from core.settings_service import SettingsService
    from models import SettingV3

    monkeypatch.delenv("VESTA_STORAGE_PATH", raising=False)
    monkeypatch.delenv("VNBUI_STORAGE_PATH", raising=False)
    service = SettingsService(db_session)

    def assert_path(path):
        assert service.get("storage.path") == path
        assert service.get_many(["storage.path"]) == {"storage.path": path}

    assert_path("/var/lib/vnbui/backups")
    db_session.add(
        SettingV3(key="storage.path", value="/var/lib/vesta/backups", source="default")
    )
    db_session.commit()
    assert_path("/var/lib/vesta/backups")
    monkeypatch.setenv("VNBUI_STORAGE_PATH", "/existing/env/storage")
    assert_path("/existing/env/storage")
    monkeypatch.setenv("VESTA_STORAGE_PATH", "/configured/storage")
    assert_path("/configured/storage")
    service.set("storage.path", "/actual/persisted/storage")
    assert_path("/actual/persisted/storage")

"""Effective email preferences shared by installation settings and dispatch."""

from datetime import datetime

from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from core.installation_config import read_configuration
from core.settings_reader import DEFAULTS, resolve_setting
from models import SystemSettings

CATEGORY = "notifications"
INBOX_FIELDS = {
    "email_enabled": "email_enabled",
    "backup_success": "notify_on_success",
    "backup_failure": "notify_on_failure",
    "agent_offline": "notify_agent_offline",
    "storage_low": "notify_storage_low",
}
LEGACY_BACKUP_KEYS = {
    "notify_on_success": "notify_backup_success",
    "notify_on_failure": "notify_backup_failure",
}
SYSTEM_FIELDS = {key: key for key in INBOX_FIELDS.values()}
SYSTEM_FIELDS.update({alias: key for key, alias in LEGACY_BACKUP_KEYS.items()})
SMTP_KEYS = {
    "server": "smtp_server",
    "port": "smtp_port",
    "username": "smtp_username",
    "password": "smtp_password",
    "from_email": "smtp_from",
    "use_tls": "smtp_use_tls",
    "recipients": "notification_recipients",
}
_UNSET = object()


def read_notification_settings(db):
    """Read one committed snapshot so settings changes reach every backend replica."""
    rows = read_configuration(db, SystemSettings, category=CATEGORY)
    return resolve_notification_settings(rows)


def resolve_notification_settings(rows):
    stored = {row.key: row.value for row in rows if row.category == CATEGORY}
    settings = {"notify_storage_low": False}
    for key in INBOX_FIELDS.values():
        if key == "notify_storage_low":
            continue
        # Preserve a value the previous sender actually used (database or env).
        value = resolve_setting(CATEGORY, key, stored.get(key), _UNSET, "boolean")
        if value is _UNSET:
            alias = LEGACY_BACKUP_KEYS.get(key)
            value = resolve_setting(
                CATEGORY, alias, stored.get(alias), DEFAULTS[CATEGORY, key], "boolean"
            )
        settings[key] = value
    for key in SMTP_KEYS.values():
        settings[key] = resolve_setting(
            CATEGORY, key, stored.get(key), DEFAULTS[CATEGORY, key]
        )
    return settings


def smtp_configuration(settings):
    return {
        "enabled": settings["email_enabled"],
        **{field: settings[key] for field, key in SMTP_KEYS.items()},
    }


def notification_patch(values, fields):
    """Validate supplied switches, preserving the legacy handling of extra keys."""
    patch = {}
    for field, value in values.items():
        key = fields.get(field)
        if key is None:
            continue
        if not isinstance(value, bool):
            raise ValueError(f"{field} must be a JSON boolean")
        if key == "notify_storage_low":
            if value:
                raise ValueError(
                    "Storage-low email is unavailable. Leave storage_low false."
                )
            continue
        if key in patch and patch[key] != value:
            raise ValueError(f"Conflicting values for {key}")
        patch[key] = value
    return patch


def store_notification_preferences(db, patch, updated_by):
    """Stage canonical boolean rows in the caller's transaction."""
    if not patch:
        return
    insert = (
        sqlite_insert if db.get_bind().dialect.name == "sqlite" else postgres_insert
    )
    table = SystemSettings.__table__
    now = datetime.utcnow()
    statement = insert(table).values(
        [
            {
                "category": CATEGORY,
                "key": key,
                "value": "true" if value else "false",
                "value_type": "boolean",
                "updated_at": now,
                "updated_by": updated_by,
            }
            for key, value in sorted(patch.items())
        ]
    )
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[table.c.category, table.c.key],
            set_={
                "value": statement.excluded.value,
                "value_type": statement.excluded.value_type,
                "updated_at": statement.excluded.updated_at,
                "updated_by": statement.excluded.updated_by,
            },
        )
    )

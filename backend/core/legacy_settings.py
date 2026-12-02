"""Compatibility rules for the legacy SystemSettings HTTP surface."""

import json

from core.installation_config import RESERVED_RECOVERY_SETTINGS
from core.settings_reader import DEFAULTS
from core.settings_service import SettingsService

_V3_KEYS = (
    set(SettingsService.DEFINITIONS)
    | set(SettingsService.SECRET_DEFINITIONS)
    | {
        f"{prefix}_{key.upper().replace('.', '_')}"
        for key in SettingsService.DEFINITIONS
        for prefix in ("VESTA", "VNBUI")
    }
    | {item["env"] for item in SettingsService.SECRET_DEFINITIONS.values()}
)
_BOOLEAN_TRUE = {"true", "1", "yes", "on"}
_BOOLEAN_FALSE = {"false", "0", "no", "off"}
_KNOWN_TYPES = {
    key: "boolean" if isinstance(value, bool) else "integer"
    for (_, key), value in DEFAULTS.items()
    if isinstance(value, int)
}


def legacy_value_visible(key):
    return (
        key != "smtp_password"
        and key not in _V3_KEYS
        and key not in RESERVED_RECOVERY_SETTINGS
    )


def validate_legacy_key(key):
    if key in _V3_KEYS:
        raise ValueError("Use PUT /api/v1/settings/v3 for this installation setting.")
    if key in RESERVED_RECOVERY_SETTINGS:
        raise ValueError("This setting is reserved for installation recovery custody.")


def decode_legacy_value(key, value, stored_type):
    value_type = _KNOWN_TYPES.get(key, stored_type)
    if value is None or value == "":
        return value
    if value_type == "boolean":
        return value.strip().lower() in _BOOLEAN_TRUE
    try:
        if value_type == "integer":
            return int(value)
        if value_type == "json":
            return json.loads(value)
    except ValueError:
        # Old bulk writes could put text into a typed row. Keep it repairable.
        pass
    return value


def encode_legacy_value(key, value, stored_type):
    value_type = _KNOWN_TYPES.get(key, stored_type)
    if value_type is None:
        if isinstance(value, bool):
            value_type = "boolean"
        elif isinstance(value, int):
            value_type = "integer"
        else:
            value_type = "string"

    if value_type == "boolean":
        normalized = str(value).strip().lower()
        if normalized in _BOOLEAN_TRUE:
            return "true", value_type
        if normalized in _BOOLEAN_FALSE:
            return "false", value_type
        raise ValueError(
            "This legacy setting requires a boolean or its recognized text form."
        )
    if value_type == "integer":
        if not isinstance(value, bool) and isinstance(value, (int, str)):
            try:
                return str(int(value)), value_type
            except ValueError:
                pass
        raise ValueError(
            "This legacy setting requires an integer or an integer string."
        )
    if value_type == "json":
        return json.dumps(value), value_type
    return str(value), value_type

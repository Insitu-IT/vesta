"""
Password Validation

Validates passwords against configurable rules from settings.
"""

from typing import Tuple, List
from sqlalchemy.orm import Session

from vesta_password_policy import (
    DEFAULT_PASSWORD_MIN_LENGTH,
    DEFAULT_REQUIRE_PASSWORD_COMPLEXITY,
    password_rule_errors,
)
from .settings_reader import get_setting


def validate_password(password: str, db: Session = None) -> Tuple[bool, List[str]]:
    """
    Validate a password against configured rules.

    Args:
        password: The password to validate
        db: Optional database session for reading settings

    Returns:
        Tuple of (is_valid, list_of_errors)
    """
    min_length, require_complexity = _configured_policy(db)
    errors = password_rule_errors(password, min_length, require_complexity)
    return not errors, errors


def _configured_policy(db):
    min_length = get_setting(
        "security", "password_min_length", DEFAULT_PASSWORD_MIN_LENGTH, "integer", db
    )
    require_complexity = get_setting(
        "security",
        "require_password_complexity",
        DEFAULT_REQUIRE_PASSWORD_COMPLEXITY,
        "boolean",
        db,
    )
    return min_length, require_complexity


def get_password_requirements(db: Session = None) -> dict:
    """
    Get current password requirements for display to users.

    Args:
        db: Optional database session

    Returns:
        Dictionary describing password requirements
    """
    min_length, require_complexity = _configured_policy(db)

    requirements = {
        "min_length": min_length,
        "require_complexity": require_complexity,
        "rules": [f"At least {min_length} characters"],
    }

    if require_complexity:
        requirements["rules"].extend(
            [
                "At least one lowercase letter",
                "At least one uppercase letter",
                "At least one number",
                'At least one special character (!@#$%^&*(),.?":{}|<>)',
            ]
        )

    return requirements

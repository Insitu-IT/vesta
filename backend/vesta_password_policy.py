"""Password rules shared by the backend and the stock installation launcher."""

import re

DEFAULT_PASSWORD_MIN_LENGTH = 8
DEFAULT_REQUIRE_PASSWORD_COMPLEXITY = True
BCRYPT_MAX_PASSWORD_BYTES = 72


def password_rule_errors(
    password: str,
    min_length: int = DEFAULT_PASSWORD_MIN_LENGTH,
    require_complexity: bool = DEFAULT_REQUIRE_PASSWORD_COMPLEXITY,
) -> list[str]:
    errors = []
    if len(password) < min_length:
        errors.append(f"Password must be at least {min_length} characters long")

    if require_complexity:
        if not re.search(r"[a-z]", password):
            errors.append("Password must contain at least one lowercase letter")
        if not re.search(r"[A-Z]", password):
            errors.append("Password must contain at least one uppercase letter")
        if not re.search(r"\d", password):
            errors.append("Password must contain at least one number")
        if not re.search(r'[!@#$%^&*(),.?":{}|<>]', password):
            errors.append("Password must contain at least one special character")
    return errors


def fresh_admin_password_errors(secret_text: str) -> list[str]:
    # Match the universal newline handling and trim of the mounted password
    # file, including CRLF input. Keep spaces and other characters verbatim.
    password = secret_text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    errors = password_rule_errors(password)
    if len(password.encode("utf-8")) > BCRYPT_MAX_PASSWORD_BYTES:
        errors.append(
            f"Password must be at most {BCRYPT_MAX_PASSWORD_BYTES} bytes in UTF-8"
        )
    return errors

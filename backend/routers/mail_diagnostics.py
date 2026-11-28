"""Shared validation and dispatch for installation SMTP diagnostics."""

from datetime import datetime, timezone

from fastapi import HTTPException

from core.notification_settings import read_notification_settings, smtp_configuration
from core.notifications import notification_service
from core.product_identity import product_name
from deps import iso_utc


async def send_test_email(db, username, recipient, *, failure_detail):
    if (
        not isinstance(recipient, str)
        or not recipient.strip()
        or any(char in recipient for char in "\r\n")
    ):
        raise HTTPException(400, "Recipient email required")
    recipient = recipient.strip()

    try:
        config = smtp_configuration(read_notification_settings(db))
    except Exception:
        raise HTTPException(500, failure_detail) from None
    if not config["enabled"]:
        raise HTTPException(400, "Email notifications are disabled")
    if not config["server"]:
        raise HTTPException(400, "SMTP server not configured")
    if not config["from_email"]:
        raise HTTPException(400, "SMTP from address not configured")

    try:
        product = product_name()
        sent = await notification_service._send_email(
            subject=f"{product} Test Email",
            body=(
                f"This is a test email from {product}.\n\n"
                f"Sent by: {username}\n"
                f"Timestamp: {iso_utc(datetime.now(timezone.utc))}"
            ),
            recipients=[recipient],
            config=config,
        )
    except Exception:
        raise HTTPException(500, failure_detail) from None
    if not sent:
        raise HTTPException(500, failure_detail)
    return recipient

"""
Notification settings, email history, and legacy rule metadata.
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from datetime import datetime
from typing import Any

from core.notification_settings import (
    INBOX_FIELDS,
    notification_patch,
    read_notification_settings,
    store_notification_preferences,
)
from core.settings_reader import invalidate_cache
from database import get_db
from models import NotificationRule, NotificationLog
from deps import get_current_user, log_activity, iso_utc
from deps import get_installation_admin, get_installation_db
from routers.mail_diagnostics import send_test_email

router = APIRouter(prefix="/api/v1", tags=["notifications"])


class HistoricalNotificationRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    event_type: str
    enabled: bool | None
    notification_type: str | None
    recipients: Any = Field(
        json_schema_extra={
            "x-open-schema-reason": "Preserves arbitrary historical JSON."
        }
    )
    conditions: Any = Field(
        json_schema_extra={
            "x-open-schema-reason": "Preserves arbitrary historical JSON."
        }
    )
    template: str | None
    created_at: datetime | None


class NotificationRuleHistoryPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[HistoricalNotificationRule]
    has_more: bool
    skip: int
    limit: int


@router.get("/notifications/rule-history", response_model=NotificationRuleHistoryPage)
def export_notification_rule_history(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    event_type: str | None = Query(None, max_length=50),
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Read saved rule definitions for this organization. They do not control delivery."""
    query = db.query(NotificationRule).filter_by(org_id=current_user.org_id)
    if event_type is not None:
        query = query.filter_by(event_type=event_type)

    rules = (
        query.order_by(
            NotificationRule.created_at.desc().nulls_last(), NotificationRule.id.asc()
        )
        .offset(skip)
        .limit(limit + 1)
        .all()
    )
    return {
        "items": [
            HistoricalNotificationRule(
                id=rule.id,
                name=rule.name,
                event_type=rule.event_type,
                enabled=rule.enabled,
                notification_type=rule.notification_type,
                recipients=rule.recipients,
                conditions=rule.conditions,
                template=rule.template,
                created_at=iso_utc(rule.created_at),
            )
            for rule in rules[:limit]
        ],
        "has_more": len(rules) > limit,
        "skip": skip,
        "limit": limit,
    }


@router.get("/notifications/logs")
async def list_notification_logs(
    skip: int = 0,
    limit: int = 50,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List dispatch history for the active organization, including recipients."""
    total = db.query(NotificationLog).count()
    logs = (
        db.query(NotificationLog)
        .order_by(NotificationLog.sent_at.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )

    return {
        "items": [
            {
                "id": log.id,
                "rule_id": log.rule_id,
                "event_type": log.event_type,
                "recipient": log.recipient,
                "subject": log.subject,
                "status": log.status,
                "created_at": iso_utc(log.sent_at),
            }
            for log in logs
        ],
        "total": total,
        "skip": skip,
        "limit": limit,
    }


@router.post("/notifications/test")
async def test_notification(
    test_data: dict,
    current_user=Depends(get_installation_admin),
    db: Session = Depends(get_installation_db),
):
    """Send a test notification using the installation's SMTP settings."""
    recipient = await send_test_email(
        db,
        current_user.username,
        test_data.get("recipient"),
        failure_detail="Failed to send notification",
    )
    log_activity(
        db,
        current_user,
        action="notification_test_sent",
        resource_type="notification",
        resource_id=None,
        details={"recipient": recipient},
    )
    return {"message": "Test notification sent successfully", "recipient": recipient}


# --- User-facing notification inbox endpoints ---
# These power the Notifications page (distinct from admin notification rules)


@router.get("/notifications")
async def list_notifications(
    skip: int = 0,
    limit: int = 50,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List organization inbox entries with message and read state."""
    total = db.query(NotificationLog).count()
    logs = (
        db.query(NotificationLog)
        .order_by(NotificationLog.sent_at.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )

    return {
        "notifications": [
            {
                "id": log.id,
                "type": log.event_type,
                "title": log.subject,
                "message": log.body,
                "status": log.status,
                "read": log.read,
                "created_at": iso_utc(log.sent_at),
            }
            for log in logs
        ],
        "total": total,
    }


@router.get("/notifications/settings")
async def get_notification_settings(
    current_user=Depends(get_installation_admin),
    db: Session = Depends(get_installation_db),
):
    """Get effective installation email notification preferences."""
    settings = read_notification_settings(db)
    return {"settings": {field: settings[key] for field, key in INBOX_FIELDS.items()}}


@router.put("/notifications/settings")
async def update_notification_settings(
    settings_data: dict,
    current_user=Depends(get_installation_admin),
    db: Session = Depends(get_installation_db),
):
    """Update installation email notification preferences."""
    try:
        patch = notification_patch(settings_data, INBOX_FIELDS)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    store_notification_preferences(db, patch, current_user.id)
    db.commit()
    invalidate_cache()
    return {"status": "ok"}


@router.put("/notifications/{notification_id}/read")
async def mark_notification_read(
    notification_id: str,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Mark a notification as read."""
    log = (
        db.query(NotificationLog).filter(NotificationLog.id == notification_id).first()
    )
    if not log:
        raise HTTPException(status_code=404, detail="Notification not found")
    log.read = True
    db.commit()
    return {"status": "ok"}


@router.post("/notifications/mark-all-read")
async def mark_all_notifications_read(
    current_user=Depends(get_current_user), db: Session = Depends(get_db)
):
    """Mark all notifications as read."""
    db.query(NotificationLog).filter(
        NotificationLog.read == False  # noqa: E712
    ).update({"read": True})
    db.commit()
    return {"status": "ok"}


@router.delete("/notifications/{notification_id}")
async def delete_notification(
    notification_id: str,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Delete a notification."""
    log = (
        db.query(NotificationLog).filter(NotificationLog.id == notification_id).first()
    )
    if not log:
        raise HTTPException(status_code=404, detail="Notification not found")
    db.delete(log)
    db.commit()
    return {"status": "ok"}

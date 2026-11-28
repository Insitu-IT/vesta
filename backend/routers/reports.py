"""
Reports & Export endpoints: create, list, get, update, delete, generate, download.
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response, FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from datetime import datetime
from typing import Optional, List
from urllib.parse import quote
import os
import logging

from database import get_db
from models import Report, ReportExecution, User
from deps import get_current_user, get_operator_or_admin, log_activity, iso_utc
from schemas import ReportCreate
from core.report_generator import (
    DATE_RANGE_ALIASES,
    DEFAULT_DATE_RANGE,
    REPORT_DATE_RANGES,
    REPORT_FORMATS,
    REPORT_GENERATORS,
    REPORT_MEDIA_TYPES,
    canonical_date_range,
    generate_report as generate_report_content,
    parse_date_range,
    unsupported_report_type,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["reports"])


class ReportTypeCapability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    supports_date_range: bool


class ReportDeliveryCapability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on_demand: bool
    scheduled: bool
    email: bool


class ReportCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_types: list[ReportTypeCapability]
    formats: list[str]
    date_ranges: list[str]
    date_range_aliases: dict[str, str]
    default_date_range: str
    delivery: ReportDeliveryCapability


class ReportUpdate(BaseModel):
    name: Optional[str] = None
    report_type: Optional[str] = None
    schedule: Optional[str] = Field(
        default=None, description="Read or clear a historical schedule with null."
    )
    format: Optional[str] = None
    recipients: Optional[List[str]] = Field(
        default=None,
        description="Clear historical email recipients with an empty list.",
    )
    filters: Optional[dict] = None
    enabled: Optional[bool] = None
    date_range: Optional[str] = Field(
        default=None, description="Compatibility alias for filters.date_range"
    )


def _validate_report_type(report_type: str) -> None:
    if report_type not in REPORT_GENERATORS:
        raise HTTPException(
            status_code=400, detail=unsupported_report_type(report_type)
        )


def _validate_format(format: str) -> None:
    if format not in REPORT_FORMATS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid format. Choose one of: {', '.join(REPORT_FORMATS)}.",
        )


def _validated_filters(
    filters: dict, *, has_legacy_range: bool = False, legacy_range: Optional[str] = None
) -> dict:
    result = dict(filters)
    try:
        if has_legacy_range:
            token = canonical_date_range(legacy_range)
            if (
                "date_range" in result
                and canonical_date_range(result["date_range"]) != token
            ):
                raise ValueError(
                    "date_range and filters.date_range must describe the same period."
                )
            result["date_range"] = token
        if "date_range" in result:
            result["date_range"] = canonical_date_range(result["date_range"])
        parse_date_range(result)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


def _validate_delivery(schedule, recipients, existing=None):
    if schedule and (existing is None or schedule != existing.schedule):
        raise HTTPException(
            400, "Reports run on demand. Omit schedule and call the generate operation."
        )
    if recipients and (existing is None or recipients != existing.recipients):
        raise HTTPException(
            400,
            "Download the generated report on demand. Email delivery is unavailable.",
        )


def _report_warnings(report: Report) -> dict:
    warnings = []
    generator = REPORT_GENERATORS.get(report.report_type)
    if generator is None:
        warnings.append(
            {
                "code": "unsupported_report_type",
                "message": unsupported_report_type(report.report_type),
            }
        )
    elif generator.supports_date_range:
        try:
            parse_date_range({} if report.filters is None else report.filters)
        except ValueError as exc:
            warnings.append({"code": "invalid_report_date_range", "message": str(exc)})
    elif isinstance(report.filters, dict) and "date_range" in report.filters:
        warnings.append(
            {
                "code": "report_date_range_not_applied",
                "message": "This report shows a current snapshot. Clear the saved date range.",
            }
        )
    if report.format not in REPORT_FORMATS:
        warnings.append(
            {
                "code": "unsupported_report_format",
                "message": f"Choose a supported report format: {', '.join(REPORT_FORMATS)}.",
            }
        )
    if report.schedule:
        warnings.append(
            {
                "code": "report_scheduling_unavailable",
                "message": (
                    "Stored schedules are inactive. Generate reports on demand "
                    "and clear schedule with a null value."
                ),
            }
        )
    if report.recipients:
        warnings.append(
            {
                "code": "report_email_unavailable",
                "message": (
                    "Stored recipients are inactive. Download the report and clear "
                    "recipients with an empty list."
                ),
            }
        )
    return {"warnings": warnings} if warnings else {}


@router.get(
    "/report-capabilities",
    response_model=ReportCapabilities,
    operation_id="get_report_capabilities",
)
def get_report_capabilities(
    current_user: User = Depends(get_current_user),
):
    """Discover on-demand report types, formats and date ranges."""
    return {
        "report_types": [
            {
                "id": report_type,
                "label": generator.label,
                "supports_date_range": generator.supports_date_range,
            }
            for report_type, generator in REPORT_GENERATORS.items()
        ],
        "formats": list(REPORT_FORMATS),
        "date_ranges": list(REPORT_DATE_RANGES),
        "date_range_aliases": DATE_RANGE_ALIASES,
        "default_date_range": DEFAULT_DATE_RANGE,
        "delivery": {"on_demand": True, "scheduled": False, "email": False},
    }


@router.post("/reports")
def create_report(
    report_data: ReportCreate,
    current_user: User = Depends(get_operator_or_admin),
    db: Session = Depends(get_db),
):
    """Create an on-demand report definition."""
    _validate_delivery(report_data.schedule, report_data.recipients)
    _validate_report_type(report_data.report_type)
    _validate_format(report_data.format)
    filters = _validated_filters(
        report_data.filters or {},
        has_legacy_range="date_range" in report_data.model_fields_set,
        legacy_range=report_data.date_range,
    )

    report = Report(
        name=report_data.name,
        report_type=report_data.report_type,
        schedule=report_data.schedule,
        format=report_data.format,
        recipients=report_data.recipients or [],
        filters=filters,
        enabled=report_data.enabled,
        created_by=current_user.id,
        created_at=datetime.utcnow(),
    )

    db.add(report)
    db.commit()
    db.refresh(report)

    # Log activity
    log_activity(
        db,
        current_user,
        action="report_created",
        resource_type="report",
        resource_id=report.id,
        details={"name": report_data.name, "report_type": report_data.report_type},
    )

    return {
        "id": report.id,
        "name": report.name,
        "report_type": report.report_type,
        "schedule": report.schedule,
        "format": report.format,
        "recipients": report.recipients,
        "filters": report.filters,
        "enabled": report.enabled,
        "created_at": iso_utc(report.created_at),
        **_report_warnings(report),
    }


@router.get("/reports")
def list_reports(
    report_type: Optional[str] = Query(None),
    enabled: Optional[bool] = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List all reports"""
    query = db.query(Report)

    if report_type:
        query = query.filter(Report.report_type == report_type)
    if enabled is not None:
        query = query.filter(Report.enabled == enabled)

    reports = query.order_by(Report.created_at.desc()).all()

    result = []
    for r in reports:
        user = db.query(User).filter(User.id == r.created_by).first()
        result.append(
            {
                "id": r.id,
                "name": r.name,
                "report_type": r.report_type,
                "schedule": r.schedule,
                "format": r.format,
                "recipients": r.recipients,
                "filters": r.filters,
                "enabled": r.enabled,
                "last_run_at": iso_utc(r.last_run_at),
                "next_run_at": iso_utc(r.next_run_at),
                "created_by_user": (
                    {"id": user.id, "username": user.username} if user else None
                ),
                "created_at": iso_utc(r.created_at),
                **_report_warnings(r),
            }
        )

    return {"reports": result, "total": len(result)}


@router.get("/reports/{report_id}")
def get_report(
    report_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Get a specific report configuration"""
    report = db.query(Report).filter(Report.id == report_id).first()

    if not report:
        raise HTTPException(status_code=404, detail="Report not found")

    user = db.query(User).filter(User.id == report.created_by).first()

    # Get most recent completed execution for download
    last_execution = (
        db.query(ReportExecution)
        .filter(
            ReportExecution.report_id == report_id,
            ReportExecution.status == "completed",
        )
        .order_by(ReportExecution.created_at.desc())
        .first()
    )

    return {
        "id": report.id,
        "name": report.name,
        "report_type": report.report_type,
        "schedule": report.schedule,
        "format": report.format,
        "recipients": report.recipients,
        "filters": report.filters,
        "enabled": report.enabled,
        "last_run_at": iso_utc(report.last_run_at),
        "next_run_at": iso_utc(report.next_run_at),
        "last_execution": last_execution.id if last_execution else None,
        "created_by_user": (
            {"id": user.id, "username": user.username, "role": user.role}
            if user
            else None
        ),
        "created_at": iso_utc(report.created_at),
        "updated_at": iso_utc(report.updated_at),
        **_report_warnings(report),
    }


@router.put("/reports/{report_id}")
def update_report(
    report_id: str,
    name: Optional[str] = None,
    schedule: Optional[str] = None,
    format: Optional[str] = None,
    enabled: Optional[bool] = None,
    data: Optional[ReportUpdate] = None,
    current_user: User = Depends(get_operator_or_admin),
    db: Session = Depends(get_db),
):
    """Update a report configuration"""
    report = db.query(Report).filter(Report.id == report_id).first()

    if not report:
        raise HTTPException(status_code=404, detail="Report not found")

    # Retain the original query fields and embedded filters/recipients.
    changes = {
        key: value
        for key, value in {
            "name": name,
            "schedule": schedule,
            "format": format,
            "enabled": enabled,
        }.items()
        if value is not None
    }
    if data is not None:
        changes.update(
            data.model_dump(
                exclude_unset=True, exclude_none=True, exclude={"date_range"}
            )
        )
        if "schedule" in data.model_fields_set:
            changes["schedule"] = data.schedule

    _validate_delivery(
        changes.get("schedule"), changes.get("recipients"), existing=report
    )
    if "report_type" in changes:
        _validate_report_type(changes["report_type"])
    if "format" in changes:
        _validate_format(changes["format"])
    has_legacy_range = data is not None and "date_range" in data.model_fields_set
    if "filters" in changes or has_legacy_range:
        new_filters = changes.get("filters")
        if new_filters is None:
            new_filters = (
                dict(report.filters) if isinstance(report.filters, dict) else {}
            )
            new_filters.pop("date_range", None)
        changes["filters"] = _validated_filters(
            new_filters,
            has_legacy_range=has_legacy_range,
            legacy_range=data.date_range if data is not None else None,
        )
    for key, value in changes.items():
        setattr(report, key, value)

    report.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(report)

    # Log activity
    log_activity(
        db,
        current_user,
        action="report_updated",
        resource_type="report",
        resource_id=report_id,
        details={"name": report.name},
    )

    return {
        "id": report.id,
        "name": report.name,
        "report_type": report.report_type,
        "schedule": report.schedule,
        "format": report.format,
        "recipients": report.recipients,
        "filters": report.filters,
        "enabled": report.enabled,
        "updated_at": iso_utc(report.updated_at),
        **_report_warnings(report),
    }


@router.delete("/reports/{report_id}")
def delete_report(
    report_id: str,
    current_user: User = Depends(get_operator_or_admin),
    db: Session = Depends(get_db),
):
    """Delete a report configuration"""
    report = db.query(Report).filter(Report.id == report_id).first()

    if not report:
        raise HTTPException(status_code=404, detail="Report not found")

    report_name = report.name

    # Delete associated report executions first
    db.query(ReportExecution).filter(ReportExecution.report_id == report_id).delete()

    db.delete(report)
    db.commit()

    # Log activity
    log_activity(
        db,
        current_user,
        action="report_deleted",
        resource_type="report",
        resource_id=report_id,
        details={"name": report_name},
    )

    return {"message": "Report deleted successfully"}


@router.post("/reports/{report_id}/generate")
def generate_report(
    report_id: str,
    current_user: User = Depends(get_operator_or_admin),
    db: Session = Depends(get_db),
):
    """Generate a report immediately"""
    report = db.query(Report).filter(Report.id == report_id).first()

    if not report:
        raise HTTPException(status_code=404, detail="Report not found")

    # Create execution record
    execution = ReportExecution(
        report_id=report_id, status="pending", created_at=datetime.utcnow()
    )
    db.add(execution)
    db.commit()
    db.refresh(execution)

    # Start report generation
    execution.status = "running"
    execution.started_at = datetime.utcnow()
    db.commit()

    try:
        # Generate report using report generator
        content, filename = generate_report_content(report, db)

        # Determine content type
        content_type = REPORT_MEDIA_TYPES.get(report.format, "application/octet-stream")

        # Store in database (preferred over filesystem for K8s)
        execution.status = "completed"
        execution.completed_at = datetime.utcnow()
        execution.file_content = content
        execution.file_name = filename
        execution.content_type = content_type
        execution.file_size_bytes = len(content)

    except ValueError as e:
        # Invalid saved configuration.
        execution.status = "failed"
        execution.completed_at = datetime.utcnow()
        execution.error_message = str(e)
        logger.warning(f"Report generation failed: {e}")

    except Exception as e:
        # Other errors
        execution.status = "failed"
        execution.completed_at = datetime.utcnow()
        execution.error_message = f"Report generation error: {str(e)}"
        logger.exception(f"Report generation error for {report_id}: {e}")

    db.commit()
    db.refresh(execution)

    # Update report's last_run_at
    report.last_run_at = datetime.utcnow()
    db.commit()

    # Log activity
    log_activity(
        db,
        current_user,
        action="report_generated",
        resource_type="report",
        resource_id=report_id,
        details={"execution_id": execution.id, "format": report.format},
    )

    result = {
        "execution_id": execution.id,
        "report_id": report_id,
        "status": execution.status,
        "file_path": execution.file_path,
        "started_at": iso_utc(execution.started_at),
        "completed_at": iso_utc(execution.completed_at),
    }

    if execution.file_size_bytes:
        result["file_size_bytes"] = execution.file_size_bytes
        result["file_size_mb"] = round(execution.file_size_bytes / (1024 * 1024), 2)

    if execution.error_message:
        result["error"] = execution.error_message

    return result


@router.get("/reports/{report_id}/executions")
def list_report_executions(
    report_id: str,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List execution history for a report"""
    # Verify report exists
    report = db.query(Report).filter(Report.id == report_id).first()
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")

    # Get executions
    total = (
        db.query(ReportExecution).filter(ReportExecution.report_id == report_id).count()
    )
    executions = (
        db.query(ReportExecution)
        .filter(ReportExecution.report_id == report_id)
        .order_by(ReportExecution.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    return {
        "report_id": report_id,
        "report_name": report.name,
        "executions": [
            {
                "id": e.id,
                "status": e.status,
                "file_path": e.file_path,
                "file_size_bytes": e.file_size_bytes,
                "file_size_mb": (
                    round(e.file_size_bytes / (1024 * 1024), 2)
                    if e.file_size_bytes
                    else 0
                ),
                "error_message": e.error_message,
                "started_at": iso_utc(e.started_at),
                "completed_at": iso_utc(e.completed_at),
                "created_at": iso_utc(e.created_at),
            }
            for e in executions
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/report-executions/{execution_id}")
def get_report_execution(
    execution_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Get details of a specific report execution"""
    execution = (
        db.query(ReportExecution).filter(ReportExecution.id == execution_id).first()
    )

    if not execution:
        raise HTTPException(status_code=404, detail="Report execution not found")

    report = db.query(Report).filter(Report.id == execution.report_id).first()

    return {
        "id": execution.id,
        "report_id": execution.report_id,
        "report_name": report.name if report else "Unknown",
        "status": execution.status,
        "file_path": execution.file_path,
        "file_size_bytes": execution.file_size_bytes,
        "file_size_mb": (
            round(execution.file_size_bytes / (1024 * 1024), 2)
            if execution.file_size_bytes
            else 0
        ),
        "error_message": execution.error_message,
        "started_at": iso_utc(execution.started_at),
        "completed_at": iso_utc(execution.completed_at),
        "created_at": iso_utc(execution.created_at),
    }


@router.get("/report-executions/{execution_id}/download")
def download_report(
    execution_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Download a generated report file"""
    execution = (
        db.query(ReportExecution).filter(ReportExecution.id == execution_id).first()
    )

    if not execution:
        raise HTTPException(status_code=404, detail="Report execution not found")

    if execution.status != "completed":
        raise HTTPException(
            status_code=400, detail=f"Report is not ready (status: {execution.status})"
        )

    # Prefer database storage, fall back to file path for legacy
    if execution.file_content is not None:
        # Serve from database
        filename = execution.file_name or f"report_{execution_id}"
        content_type = execution.content_type or "application/octet-stream"
        safe_ascii = all(
            32 <= ord(character) < 127 and character not in '"\\'
            for character in filename
        )
        disposition = f'attachment; filename="{filename}"'
        if not safe_ascii:
            disposition = f"attachment; filename*=utf-8''{quote(filename, safe='')}"
        return Response(
            content=execution.file_content,
            media_type=content_type,
            headers={"Content-Disposition": disposition},
        )
    elif execution.file_path and os.path.exists(execution.file_path):
        # Legacy: serve from file system
        report = db.query(Report).filter(Report.id == execution.report_id).first()
        filename = os.path.basename(execution.file_path)
        extension = os.path.splitext(filename)[1].lower().lstrip(".")
        report_format = report.format if report else "pdf"
        media_type = REPORT_MEDIA_TYPES.get(
            extension, REPORT_MEDIA_TYPES.get(report_format, "application/octet-stream")
        )
        return FileResponse(
            path=execution.file_path, filename=filename, media_type=media_type
        )
    else:
        raise HTTPException(status_code=404, detail="Report file not found")

"""Shared, paginated backup history for virtual machines and managed file sets."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import DateTime, and_, func, literal, or_, select, true, union_all
from sqlalchemy.orm import Session

from config import settings
from core.operator_requests import dispatch_metadata
from core.storage_hold_observation import public_safety_diagnostic
from database import get_db
from deps import get_current_user, iso_utc
from models import Agent, Backup, FileBackup, User, VM

router = APIRouter(prefix="/api/v1", tags=["backups"])
ACTIVE = ("pending", "running", "uploading")


class HistoryContract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BackupDispatchSummary(HistoryContract):
    state: Literal["pending", "dispatching", "delivered", "held"]
    reason: Annotated[str, Field(max_length=64)] | None
    request_id: UUID


SafetyWord = Annotated[str, Field(pattern=r"^[a-z][a-z_]{0,79}$")]


class BackupSafetySummary(HistoryContract):
    stage: SafetyWord
    reason: SafetyWord
    disposition: Literal["refused", "transient", "uncertain"]


TransferBytes = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]


class BackupTransferSummary(HistoryContract):
    phase: Literal["pending", "preparing", "uploading", "finalizing"]
    bytes_transferred: TransferBytes
    total_bytes: TransferBytes


class BackupHistorySummary(HistoryContract):
    id: str
    name: str
    status: str | None
    created_at: datetime | None
    size_bytes: int | None


class VMBackupHistorySummary(BackupHistorySummary):
    kind: Literal["vm"] = "vm"
    backup_type: str
    progress: int | None
    retention_days: int
    capacity_state: str
    unverified_legacy_s3: bool
    operator_dispatch: BackupDispatchSummary | None
    safety_diagnostic: BackupSafetySummary | None
    storage_progress: BackupTransferSummary | None
    native_hold: bool
    error_preview: str | None
    upload_error_preview: str | None
    estimated_completion: str | None


class FileBackupHistorySummary(BackupHistorySummary):
    kind: Literal["file"] = "file"
    host_name: str
    files: int | None
    source_bytes: int | None
    error_preview: str | None


class BackupHistoryPage(HistoryContract):
    items: list[
        Annotated[
            VMBackupHistorySummary | FileBackupHistorySummary,
            Field(discriminator="kind"),
        ]
    ]
    total: int
    offset: int
    limit: int


def _filter(query, status_column, status, names, search):
    if status == "active":
        query = query.where(status_column.in_(ACTIVE))
    elif status:
        query = query.where(status_column == status)
    if search:
        query = query.where(
            or_(*(name.icontains(search, autoescape=True) for name in names))
        )
    return query


def _history_query(db, org_id, kind, status, search):
    vm_rows = (
        select(
            literal("vm").label("kind"),
            Backup.id,
            Backup.created_at,
            Backup.status,
            VM.name,
            literal(None).label("host_name"),
        )
        .join(VM, and_(VM.id == Backup.vm_id, VM.org_id == Backup.org_id))
        .where(Backup.org_id == org_id)
    )
    vm_rows = _filter(vm_rows, Backup.status, status, (VM.name,), search)
    if kind == "vm":
        return vm_rows

    host = func.coalesce(
        func.nullif(Agent.display_name, ""), Agent.hostname, FileBackup.agent_id
    )
    # VM timestamps are stored as naive UTC. Convert file timestamps explicitly
    # so their ordering is independent of the PostgreSQL session time zone.
    file_created_at = FileBackup.created_at
    if db.get_bind().dialect.name == "postgresql":
        file_created_at = func.timezone("UTC", file_created_at, type_=DateTime())
    file_rows = (
        select(
            literal("file").label("kind"),
            FileBackup.id,
            file_created_at.label("created_at"),
            FileBackup.status,
            FileBackup.file_set.label("name"),
            host.label("host_name"),
        )
        .outerjoin(
            Agent,
            and_(Agent.id == FileBackup.agent_id, Agent.org_id == FileBackup.org_id),
        )
        .where(FileBackup.org_id == org_id)
    )
    if settings.demo_mode:
        file_rows = file_rows.where(False)
    file_rows = _filter(
        file_rows, FileBackup.status, status, (FileBackup.file_set, host), search
    )
    return file_rows if kind == "file" else union_all(vm_rows, file_rows)


def _preview(value, limit):
    if not isinstance(value, str):
        return None
    return value[:limit] + ("…" if len(value) > limit else "")


def _transfer_summary(value):
    if not isinstance(value, dict):
        return None
    try:
        summary = BackupTransferSummary(
            phase=value.get("phase"),
            bytes_transferred=value.get("bytes_transferred"),
            total_bytes=value.get("total_bytes"),
        )
    except ValidationError:
        return None
    return summary if summary.bytes_transferred <= summary.total_bytes else None


@router.get("/backup-history", response_model=BackupHistoryPage)
def list_backup_history(
    kind: Literal["vm", "file"] | None = None,
    status: Annotated[
        str | None,
        Query(
            max_length=20,
            description="Exact backup status, or active for pending, running, and uploading",
        ),
    ] = None,
    search: Annotated[
        str | None,
        Query(
            max_length=255,
            description="Literal case-insensitive VM name, file set, or file host search",
        ),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=9223372036854775807)] = 0,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """List backup summaries newest first. The pair (kind, id) identifies a row."""
    org_id = user.org_id
    history = (
        _history_query(db, org_id, kind, status, search)
        .cte("history")
        .prefix_with("NOT MATERIALIZED", dialect="postgresql")
    )
    page = (
        select(history)
        .order_by(
            history.c.created_at.desc().nulls_last(),
            history.c.kind,
            history.c.id.desc(),
        )
        .limit(limit)
        .offset(offset)
        .cte("page")
    )
    count = select(func.count().label("total")).select_from(history).subquery()
    rows = db.execute(
        select(
            count.c.total,
            page,
            Backup.backup_type,
            Backup.progress,
            Backup.retention_days,
            Backup.capacity_state,
            Backup.unverified_legacy_s3,
            Backup.size_bytes,
            Backup.tags,
            Backup.storage_progress,
            FileBackup.archive_size_bytes,
            FileBackup.files,
            FileBackup.bytes.label("source_bytes"),
            FileBackup.error.label("file_error"),
        )
        .select_from(count)
        .outerjoin(page, true())
        .outerjoin(
            Backup,
            and_(page.c.kind == "vm", page.c.id == Backup.id, Backup.org_id == org_id),
        )
        .outerjoin(
            FileBackup,
            and_(
                page.c.kind == "file",
                page.c.id == FileBackup.id,
                FileBackup.org_id == org_id,
            ),
        )
        .order_by(page.c.created_at.desc().nulls_last(), page.c.kind, page.c.id.desc())
    ).all()
    deliveries = dispatch_metadata(
        db, "backup", [row.id for row in rows if row.kind == "vm"], org_id=org_id
    )

    items = []
    for row in rows:
        if row.id is None:
            continue
        common = {
            "id": row.id,
            "name": row.name,
            "created_at": iso_utc(row.created_at),
            "status": row.status,
        }
        if row.kind == "file":
            items.append(
                FileBackupHistorySummary(
                    **common,
                    host_name=row.host_name,
                    files=row.files,
                    source_bytes=row.source_bytes,
                    size_bytes=row.archive_size_bytes,
                    error_preview=_preview(row.file_error, 80),
                )
            )
        else:
            tags = row.tags or {}
            eta = tags.get("estimated_completion")
            diagnostic = public_safety_diagnostic(row)
            safety = (
                BackupSafetySummary(
                    stage=diagnostic["stage"],
                    reason=diagnostic["reason"],
                    disposition=diagnostic["disposition"],
                )
                if diagnostic
                else None
            )
            items.append(
                VMBackupHistorySummary(
                    **common,
                    backup_type=row.backup_type or "full",
                    progress=row.progress,
                    retention_days=row.retention_days,
                    capacity_state=row.capacity_state,
                    unverified_legacy_s3=row.unverified_legacy_s3,
                    size_bytes=row.size_bytes,
                    operator_dispatch=deliveries.get(row.id),
                    safety_diagnostic=safety,
                    storage_progress=_transfer_summary(row.storage_progress),
                    native_hold=bool(tags.get("native_hold")),
                    error_preview=_preview(tags.get("error"), 80),
                    upload_error_preview=_preview(tags.get("upload_error"), 120),
                    estimated_completion=(
                        eta if isinstance(eta, str) and len(eta) <= 40 else None
                    ),
                )
            )
    return BackupHistoryPage(
        items=items, total=rows[0].total, offset=offset, limit=limit
    )

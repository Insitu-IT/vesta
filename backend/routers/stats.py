"""
Lifetime catalog statistics.
"""

from fastapi import APIRouter, Depends
from sqlalchemy import func
from sqlalchemy.orm import Session

from database import get_db
from models import VM, Backup
from deps import get_current_user

router = APIRouter(prefix="/api/v1", tags=["stats"])


@router.get("/stats")
async def get_stats(
    db: Session = Depends(get_db), current_user=Depends(get_current_user)
):
    """Get current VM inventory and lifetime backup catalog totals."""
    org_id = current_user.org_id
    total_vms = (
        db.query(VM).filter(VM.org_id == org_id, VM.inventory_present.is_(True)).count()
    )
    completed = Backup.status == "completed"
    total, running, successful, failed, size = (
        db.query(
            func.count(Backup.id),
            func.count(Backup.id).filter(Backup.status == "running"),
            func.count(Backup.id).filter(completed),
            func.count(Backup.id).filter(Backup.status == "failed"),
            func.coalesce(func.sum(Backup.size_bytes).filter(completed), 0),
        )
        .filter(Backup.org_id == org_id)
        .one()
    )
    total_size_bytes = int(size)

    return {
        "vms": {"total": total_vms},
        "backups": {
            "total": total,
            "running": running,
            "completed": successful,
            "failed": failed,
        },
        "storage": {
            "total_bytes": total_size_bytes,
            "total_gb": round(total_size_bytes / (1024**3), 2),
        },
    }

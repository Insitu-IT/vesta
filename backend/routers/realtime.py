"""
Real-time updates via WebSocket and polling fallback.
"""

from fastapi import (
    APIRouter,
    WebSocket,
    WebSocketDisconnect,
    Depends,
    Query,
    Request,
    HTTPException,
)
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel
import os
import logging
from functools import wraps

from core.websocket import PUBLIC_SUBPROTOCOLS, websocket_manager
from core.realtime import realtime
from deps import get_current_user
from models import User
from database import SessionLocal
from core.tenant_context import TenantContext, commercial_mode, extract_org_from_jwt

logger = logging.getLogger(__name__)

router = APIRouter(tags=["realtime"])


def owned_socket_route(handler):
    @wraps(handler)
    async def call(*args, **kwargs):
        with websocket_manager.dispatch_lifetime.admission():
            return await handler(*args, **kwargs)

    return call


async def connect_authenticated(websocket, backup_id=None):
    """WebSockets do not run HTTP middleware; authenticate before accepting."""
    from models import Backup
    from jwt import InvalidTokenError

    protocols = [
        offer.strip()
        for offer in websocket.headers.get("sec-websocket-protocol", "").split(",")
    ]
    credentials = [offer[7:] for offer in protocols if offer.startswith("bearer.")]
    token = credentials[0] if len(credentials) == 1 else ""
    if websocket.query_params.get("token"):
        token = ""  # Credential-bearing URLs are not a supported 6.0 transport.
    try:
        org = extract_org_from_jwt(token) if commercial_mode() else None
        with TenantContext(org), SessionLocal() as db:
            user = get_current_user(token, db)
            if backup_id is not None and db.get(Backup, backup_id) is None:
                raise HTTPException(404, "Backup unavailable")
            metadata = {
                "org_id": user.org_id,
                "role": user.role,
                "backup_id": backup_id,
            }
            user_id = user.id
        return await websocket_manager.connect(
            websocket,
            user_id,
            metadata,
            subprotocol=next(
                (name for name in PUBLIC_SUBPROTOCOLS if name in protocols), None
            ),
        )
    except (HTTPException, InvalidTokenError, ValueError):
        await websocket.close(code=1008, reason="Invalid credentials or subscription")
        return False


@router.get("/api/v1/config/realtime")
async def get_realtime_config(current_user: User = Depends(get_current_user)):
    """Get real-time configuration for the client."""
    config = {
        "enableWebSocket": True,
        "enablePolling": True,
        "pollingInterval": 5000,
        "wsReconnectDelay": 5000,
        "wsMaxReconnectAttempts": 3,
    }

    if os.getenv("DISABLE_WEBSOCKET", "false").lower() == "true":
        config["enableWebSocket"] = False

    if current_user.role == "viewer":
        config["pollingInterval"] = 10000

    return config


@router.websocket("/ws")
@owned_socket_route
async def websocket_endpoint(websocket: WebSocket):
    """
    WebSocket endpoint for real-time updates.

    Clients connect here to receive live updates about:
    - Backup progress
    - Backup completion/failure
    - Agent status changes
    - VM lifecycle events

    Authentication uses a bearer subprotocol offer, never a credential-bearing URL.
    """
    if not await connect_authenticated(websocket):
        return
    try:
        while True:
            # Keep connection alive and handle incoming messages
            data = await websocket.receive_text()

            # Handle ping/pong for connection health
            if data == "ping":
                await websocket_manager.send_socket(websocket, text="pong")
            else:
                # Echo back or handle other messages
                await websocket_manager.send_socket(
                    websocket, message={"type": "ack", "message": data}
                )

    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
    except Exception:
        logger.error("WebSocket session failed")
    finally:
        await websocket_manager.disconnect(websocket)


@router.websocket("/ws/backups/{backup_id}")
@owned_socket_route
async def backup_progress_websocket(websocket: WebSocket, backup_id: str):
    """
    WebSocket endpoint for specific backup progress updates.

    Provides real-time progress updates for a specific backup job.
    """
    if not await connect_authenticated(websocket, backup_id):
        return
    try:
        # Send initial connection confirmation
        await websocket_manager.send_socket(
            websocket,
            message={
                "type": "connected",
                "backup_id": backup_id,
                "message": f"Subscribed to backup {backup_id} updates",
            },
        )

        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket_manager.send_socket(websocket, text="pong")

    except WebSocketDisconnect:
        pass
    except Exception:
        logger.error("Backup WebSocket session failed")
    finally:
        await websocket_manager.disconnect(websocket)


class CursorRealtimeEvent(BaseModel):
    type: str
    payload: Dict[str, Any]
    timestamp: datetime

    sequence: int


class RealtimePage(BaseModel):
    items: List[CursorRealtimeEvent]
    next_cursor: str
    has_more: bool
    reset_required: bool
    reset_reason: Optional[
        Literal[
            "initial",
            "process_changed",
            "scope_changed",
            "cursor_expired",
            "history_lost",
        ]
    ]
    retention_seconds: Literal[300]
    delivery: Literal["best_effort"]


class RealtimeErrorDetail(BaseModel):
    code: Literal[
        "realtime_contract_unsupported",
        "realtime_parameters_conflict",
        "realtime_cursor_invalid",
        "realtime_cursor_contract_required",
    ]
    message: str


class RealtimeErrorResponse(BaseModel):
    detail: RealtimeErrorDetail


@router.get(
    "/api/v1/updates",
    response_model=RealtimePage,
    responses={
        400: {
            "model": RealtimeErrorResponse,
            "description": "Stable coded contract or cursor refusal; no cursor content is echoed.",
            "content": {
                "application/json": {
                    "examples": {
                        "invalid_cursor": {
                            "value": {
                                "detail": {
                                    "code": "realtime_cursor_invalid",
                                    "message": "Invalid realtime cursor",
                                }
                            }
                        },
                        "unsupported_contract": {
                            "value": {
                                "detail": {
                                    "code": "realtime_contract_unsupported",
                                    "message": "Unsupported realtime contract",
                                }
                            }
                        },
                    }
                }
            },
        }
    },
)
async def get_updates(
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    contract: Optional[int] = Query(
        None,
        description="Send 2 for the cursor envelope. Missing contract returns HTTP 400.",
    ),
    cursor: Optional[str] = Query(
        None, max_length=2048, description="Opaque continuation from contract=2"
    ),
    current_user: User = Depends(get_current_user),
):
    """Return best-effort process-local invalidations as a cursor page.

    The cursor is bound to this process and authenticated organization/user/role.
    History retains at most 1000 events for 300 seconds. Initial, expired,
    overflowed, restarted or different-worker/scope cursors require a full-state
    resynchronization. Capture next_cursor, read snapshots, then continue from
    that cursor. Socket messages are hints.
    """
    if contract not in (None, 2):
        raise HTTPException(
            400,
            detail={
                "code": "realtime_contract_unsupported",
                "message": "Unsupported realtime contract; send contract=2",
            },
        )
    if contract is None:
        raise HTTPException(
            400,
            detail={
                "code": "realtime_cursor_contract_required",
                "message": "Updates require contract=2",
            },
        )
    if "since" in request.query_params:
        raise HTTPException(
            400,
            detail={
                "code": "realtime_parameters_conflict",
                "message": "Timestamp polling has been removed; use contract=2 with cursor",
            },
        )
    try:
        return realtime.get_event_page(
            cursor=cursor,
            user_id=current_user.id,
            role=current_user.role,
            limit=limit,
        )
    except ValueError:
        raise HTTPException(
            400,
            detail={
                "code": "realtime_cursor_invalid",
                "message": "Invalid realtime cursor",
            },
        ) from None

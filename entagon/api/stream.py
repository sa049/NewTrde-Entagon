import json
import time
import uuid

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse

from entagon.api.overview import build_overview
from entagon.config import get_settings
from entagon.db import get_session_factory
from entagon.deps import get_current_user
from entagon.models import User
from entagon.schemas import Environment

router = APIRouter(prefix="/stream", tags=["stream"])


def _event_stream(user_id: uuid.UUID, environment: str | None, interval: float, ticks: int | None):
    factory = get_session_factory()
    sent = 0
    try:
        while ticks is None or sent < ticks:
            with factory() as db:
                user = db.get(User, user_id)
                if user is None:
                    break
                payload = build_overview(db, user, environment)
            yield f"event: overview\ndata: {json.dumps(jsonable_encoder(payload))}\n\n"
            sent += 1
            if ticks is not None and sent >= ticks:
                break
            time.sleep(interval)
    finally:
        yield ": stream closed\n\n"


@router.get("/overview")
def stream_overview(
    environment: Environment | None = Query(default=None),
    ticks: int | None = Query(default=None, ge=1, le=1000),
    user: User = Depends(get_current_user),
):
    interval = get_settings().stream_interval_seconds
    return StreamingResponse(
        _event_stream(user.id, environment, interval, ticks),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Camera, Event
from .common import (
    flash,
    redirect_to,
    render,
    verify_csrf,
)

router = APIRouter()


@router.get("/events", response_class=HTMLResponse, name="events")
async def events_view(
    request: Request,
    kind: str = "",
    camera_id: str = "",
    db: Session = Depends(get_db),
):
    query = select(Event).order_by(Event.created_at.desc())
    if kind:
        query = query.where(Event.kind == kind)
    if camera_id.isdigit():
        query = query.where(Event.camera_id == int(camera_id))
    events = db.scalars(query.limit(200)).all()
    cameras = db.scalars(select(Camera).order_by(Camera.name)).all()
    kinds = db.scalars(select(Event.kind).distinct().order_by(Event.kind)).all()
    return render(
        request,
        "events.html",
        events=events,
        cameras=cameras,
        camera_names={camera.id: camera.name for camera in cameras},
        kinds=kinds,
        selected_kind=kind,
        selected_camera=camera_id,
    )


@router.post("/events/clear", name="events_clear")
async def events_clear(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    db.execute(delete(Event))
    db.commit()
    flash(request, "Event history cleared.", "warn")
    return redirect_to(request, "/events")

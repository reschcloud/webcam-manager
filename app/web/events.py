# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..i18n import N_, t
from ..models import Camera, Destination, Event
from ..util import utcnow
from .common import (
    confirmation_page,
    flash,
    redirect_to,
    render,
    verify_csrf,
)

router = APIRouter()

PERIODS = {"1": N_("Last 24 hours"), "7": N_("Last 7 days"), "30": N_("Last 30 days")}


@router.get("/events", response_class=HTMLResponse, name="events")
async def events_view(
    request: Request,
    kind: str = "",
    camera_id: str = "",
    destination_id: str = "",
    source: str = "",
    days: str = "",
    page: int = 1,
    db: Session = Depends(get_db),
):
    page = max(1, page)
    # The GUI has one "source" list: camera:<id> or destination:<id>.
    if source.startswith("camera:"):
        camera_id = source.split(":", 1)[1]
    elif source.startswith("destination:"):
        destination_id = source.split(":", 1)[1]
    if not source:
        source = (
            f"camera:{camera_id}"
            if camera_id.isdigit()
            else (f"destination:{destination_id}" if destination_id.isdigit() else "")
        )
    limit = 200
    filters = []
    if kind:
        filters.append(Event.kind == kind)
    if camera_id.isdigit():
        filters.append(Event.camera_id == int(camera_id))
    if destination_id.isdigit():
        filters.append(Event.destination_id == int(destination_id))
    if days in PERIODS:
        filters.append(Event.created_at >= utcnow() - timedelta(days=int(days)))

    total = db.scalar(select(func.count()).select_from(Event).where(*filters)) or 0
    events = db.scalars(
        select(Event)
        .where(*filters)
        .order_by(Event.created_at.desc())
        .limit(limit)
        .offset((page - 1) * limit)
    ).all()
    cameras = db.scalars(select(Camera).order_by(Camera.name)).all()
    destinations = db.scalars(select(Destination).order_by(Destination.name)).all()
    kinds = db.scalars(select(Event.kind).distinct().order_by(Event.kind)).all()
    query = urlencode(
        {
            key: value
            for key, value in {
                "kind": kind,
                "source": source,
                "days": days,
            }.items()
            if value
        }
    )
    return render(
        request,
        "events.html",
        events=events,
        cameras=cameras,
        camera_names={camera.id: camera.name for camera in cameras},
        destinations=destinations,
        destination_names={destination.id: destination.name for destination in destinations},
        kinds=kinds,
        periods=PERIODS,
        selected_kind=kind,
        selected_camera=camera_id,
        selected_destination=destination_id,
        selected_days=days,
        selected_source=source,
        query=query,
        page=page,
        total=total,
        start=(page - 1) * limit + 1 if total else 0,
        end=min(page * limit, total),
        has_previous=page > 1,
        has_next=page * limit < total,
    )


@router.post("/events/clear", name="events_clear")
async def events_clear(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    verify_csrf(request, form)
    confirm = confirmation_page(
        request,
        form,
        title=t("Delete all events?"),
        message=t("The server deletes all events. You cannot undo this."),
        button=t("Clear events"),
        cancel="/events",
    )
    if confirm is not None:
        return confirm
    db.execute(delete(Event))
    db.commit()
    flash(request, t("All events are deleted."), "warn")
    return redirect_to(request, "/events")

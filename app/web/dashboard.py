# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from .. import stats
from ..config import get_settings
from ..db import get_db
from .common import render

router = APIRouter()


@router.get("/", response_class=HTMLResponse, name="dashboard")
def dashboard_view(request: Request, db: Session = Depends(get_db)):
    settings = get_settings()
    data = stats.dashboard(db, settings)
    return render(request, "dashboard.html", stats=data, tz=settings.tz)

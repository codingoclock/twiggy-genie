"""GET /api/health: proves the app is up AND can reach the database."""

import os
import time
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.db import get_db

router = APIRouter()

IST = ZoneInfo("Asia/Kolkata")


@router.get("/api/health")
def health(db: Annotated[Session, Depends(get_db)]) -> JSONResponse:
    """Runs a real SELECT 1 (a green page with a dead DB is a lie).

    On failure we return 503 with a fixed body: exception text can contain
    the connection string, so it is never sent to the client.
    """
    # The session connects lazily, so this timing includes connect + query.
    start = time.perf_counter()
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse({"status": "degraded", "db": "error"}, status_code=503)
    db_ms = round((time.perf_counter() - start) * 1000)
    sha = os.environ.get("VERCEL_GIT_COMMIT_SHA", "")
    return JSONResponse(
        {
            "status": "ok",
            "db": "ok",
            "db_ms": db_ms,
            "time_ist": datetime.now(IST).isoformat(),
            "version": sha[:7] if sha else "local",
        }
    )

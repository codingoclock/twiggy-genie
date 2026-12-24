"""Debug-only endpoints. They exist to PROVE platform behaviour (here: how long a streaming
response may live) and are switched off unless DEBUG_ENDPOINTS=true: otherwise they 404,
exactly like a URL that does not exist.
"""

import time
from collections.abc import Iterator

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.core.config import get_settings

router = APIRouter()
MAX_TEST_SECONDS = 600


@router.get("/api/debug/stream-test")
def stream_test(seconds: int = Query(25, ge=1, le=MAX_TEST_SECONDS)) -> StreamingResponse:
    """Stream `: ping <elapsed>` once a second for N seconds, then `event: done`.

    Run `curl -N .../api/debug/stream-test?seconds=25` and see WHEN the stream stops: if the
    platform kills the function early, the last ping shows the real limit.
    """
    if not get_settings().debug_endpoints:
        raise HTTPException(status_code=404, detail="Not Found")

    def pings() -> Iterator[str]:
        started = time.monotonic()
        for _ in range(seconds):
            yield f": ping {time.monotonic() - started:.1f}s\n\n"
            time.sleep(1)
        yield f'event: done\ndata: {{"seconds": {seconds}}}\n\n'

    return StreamingResponse(
        pings(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )

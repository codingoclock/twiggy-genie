"""FastAPI entrypoint. Vercel detects `app` in app/main.py automatically."""

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route

from app.api import commerce, debug, eval_token, health, me, tracking
from app.mcp.server import mcp_asgi_app
from app.services.errors import DomainError
from app.web import chat, pages
from app.web.templating import demo_context, is_logged_in, templates

WEB_DIR = Path(__file__).parent / "web"

app = FastAPI(title="Twiggy Genie")
app.include_router(health.router)
app.include_router(debug.router)
app.include_router(me.router)
app.include_router(eval_token.router)
app.include_router(commerce.router)
app.include_router(tracking.router)
app.include_router(pages.router)
app.include_router(chat.router)
# EXACTLY /mcp: a Route (not a Mount), so no /mcp/mcp and no redirect to /mcp/.
app.router.routes.append(Route("/mcp", endpoint=mcp_asgi_app))


@app.exception_handler(DomainError)
def domain_error_handler(_request: Request, exc: DomainError) -> JSONResponse:
    """Every business-rule failure becomes {"error": {code, message, details}}."""
    return JSONResponse(exc.to_dict(), status_code=exc.http_status)


app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> Response:
    if is_logged_in(request):
        return RedirectResponse("/chat", status_code=303)
    return templates.TemplateResponse(request, "index.html", demo_context())

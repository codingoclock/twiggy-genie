"""FastAPI entrypoint. Vercel detects `app` in app/main.py automatically."""

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.api import eval_token, health, me
from app.web import pages
from app.web.templating import templates

WEB_DIR = Path(__file__).parent / "web"

app = FastAPI(title="Twiggy Genie")
app.include_router(health.router)
app.include_router(me.router)
app.include_router(eval_token.router)
app.include_router(pages.router)
app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "index.html")

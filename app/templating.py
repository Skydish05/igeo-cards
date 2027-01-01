"""Jinja2 environment shared by the page routes and the HTMX fragments."""

import hashlib
import math
from datetime import datetime
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"

# One instance for the whole app, so every router renders with the same loader
# and autoescaping (on for .html, which keeps LLM-written sentences inert).
templates = Jinja2Templates(directory=APP_DIR / "templates")


def wants_html(request: Request) -> bool:
    """True for HTMX requests, which get an HTML fragment instead of JSON.

    One route serves both clients (PLAN.md: the JSON API is the contract), so
    there is a single copy of each query and of the ownership checks.
    """
    return request.headers.get("HX-Request") == "true"


def asset(path: str) -> str:
    """The URL of a file in app/static, with a hash of its content.

    Nginx lets browsers cache /static/ for a year. A changed file gets a new URL,
    so a deploy is never hidden behind an old cached copy. Hashed on every call
    rather than once: the files are small, and a rebuilt app.css then shows up
    locally without restarting the server.
    """
    try:
        digest = hashlib.sha256((STATIC_DIR / path).read_bytes()).hexdigest()[:12]
    except FileNotFoundError:
        # app.css only exists once it's compiled (see app/styles/app.css).
        return f"/static/{path}"
    return f"/static/{path}?v={digest}"


def due_label(when: datetime, now: datetime) -> str:
    """'due now', 'due in 5 h', 'due tomorrow', 'due in 4 days'.

    `now` is passed in (from the route's clock dependency) rather than read here,
    so the label always agrees with the due check the route made.
    """
    seconds = (when - now).total_seconds()
    if seconds <= 0:
        return "due now"
    # Rounded up, so a card due in 30 minutes never reads as "due in 0 h". The
    # comparison is on the rounded hours, so "a day minus a few seconds" (a wrong
    # answer, shown a moment later) reads "due tomorrow", not "due in 24 h".
    hours = math.ceil(seconds / 3600)
    if hours < 24:
        return f"due in {hours} h"
    days = math.ceil(seconds / 86400)
    return "due tomorrow" if days == 1 else f"due in {days} days"


templates.env.filters["due_label"] = due_label
templates.env.globals["asset"] = asset

"""Rendering helpers: templates, number and date formats, chart data."""
import hashlib
from datetime import date, datetime
from pathlib import Path

from fastapi import Request
from starlette.templating import Jinja2Templates

from .config import LOCAL_TZ

HERE = Path(__file__).parent
HEAT_LEVELS = 5
MONTHS_AS_BARS = 24    # longer histories are drawn as a year-by-month grid

templates = Jinja2Templates(directory=HERE / "templates")


def _fingerprint() -> str:
    """Changes with every release that touches a page or a static file."""
    digest = hashlib.sha256()
    for path in sorted([*HERE.glob("static/**/*"), *HERE.glob("templates/*")]):
        if path.is_file():
            digest.update(path.name.encode() + path.read_bytes())
    return digest.hexdigest()[:12]


VERSION = _fingerprint()


def asset(name: str) -> str:
    """Address of a static file. It is new when the file is, so browsers may keep it for good."""
    return f"/static/{name}?v={VERSION}"


def number(value: float, decimals: int = 0) -> str:
    return f"{value:,.{decimals}f}"


def short_days(value: float) -> str:
    return number(value, 1 if value >= 10 else 2)


def local_date(moment: datetime | None) -> str:
    if moment is None:
        return "–"
    local = moment.astimezone(LOCAL_TZ)
    return f"{local.day} {local:%b %Y}"


def local_datetime(moment: datetime | None) -> str:
    return "–" if moment is None else f"{local_date(moment)}, {moment.astimezone(LOCAL_TZ):%H:%M}"


def day_text(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def day_range(first: date, last: date) -> str:
    start = f"{first.day} {first:%b}" if first.year == last.year else day_text(first)
    return f"{start} – {day_text(last)}"


def plural(count: int, word: str) -> str:
    return f"{number(count)} {word}{'' if count == 1 else 's'}"


templates.env.filters |= {"number": number, "short_days": short_days, "local_date": local_date,
                          "local_datetime": local_datetime, "day_text": day_text}
templates.env.globals |= {"plural": plural, "day_range": day_range, "asset": asset, "version": VERSION}


def nice_max(value: float) -> float:
    """Smallest round whole number that is at least `value`, for the top gridline."""
    if value <= 1:
        return 1
    power = 10 ** (len(str(int(value))) - 1)
    steps = (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10)
    return next(int(s * power) for s in steps if s * power >= value and (s * power).is_integer())


def _value(row: dict, metric: str) -> str:
    return plural(row["streams"], "stream") if metric == "streams" else f"{number(row['minutes'])} min"


def hour_chart(rows: list[dict], metric: str) -> dict:
    top = nice_max(max(r[metric] for r in rows))
    return {"top": top, "bars": [
        {"label": f"{r['hour']:02d}:00", "tick": f"{r['hour']:02d}" if r["hour"] % 6 == 0 else "",
         "value": _value(r, metric), "height": round(100 * r[metric] / top, 2)} for r in rows]}


def month_chart(rows: list[dict], metric: str) -> dict | None:
    if not rows:
        return None
    peak = max(r[metric] for r in rows) or 1
    cells = [{"label": f"{r['month']:%b %Y}", "value": _value(r, metric), "month": r["month"],
              "amount": r[metric]} for r in rows]
    if len(rows) <= MONTHS_AS_BARS:
        top = nice_max(peak)
        every = 1 if len(rows) <= 7 else 3
        return {"top": top, "bars": [
            {**c, "tick": f"{c['month']:%b}" if i % every == 0 else "",
             "height": round(100 * c["amount"] / top, 2)} for i, c in enumerate(cells)]}
    by_month = {(c["month"].year, c["month"].month): c for c in cells}
    for cell in cells:
        # Level 0 is reserved for silence, so a quiet month still shows a trace.
        share = cell["amount"] / peak
        cell["level"] = 0 if not cell["amount"] else min(HEAT_LEVELS, 1 + int(share * HEAT_LEVELS))
    years = range(cells[0]["month"].year, cells[-1]["month"].year + 1)
    return {"grid": [{"year": y, "cells": [by_month.get((y, m)) for m in range(1, 13)]}
                     for y in years], "table": cells}


def flash(request: Request, message: str, kind: str = "ok") -> None:
    request.session["flash"] = [kind, message]


def render(request: Request, template: str, status_code: int = 200, **context):
    return templates.TemplateResponse(
        request, template, {"flash": request.session.pop("flash", None), **context},
        status_code=status_code)

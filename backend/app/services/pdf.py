"""HTML -> PDF for the breakdown and the huddle sheet (WeasyPrint)."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy.orm import Session

from app.models import Practice, VerificationRun
from app.services.views import run_detail

_env = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parents[1] / "templates"),
    autoescape=select_autoescape(["html"]),
)


def _fmt_dt(value: str | None) -> str:
    if not value:
        return ""
    return datetime.fromisoformat(value).strftime("%a %b %d, %Y %I:%M %p")


def _money(value) -> str:
    return "Unknown" if value is None else f"${float(value):,.2f}"


_env.filters["dt"] = _fmt_dt
_env.filters["money"] = _money


def _no_fetch(url: str, *args, **kwargs):
    # The PDF renderer never loads anything from the network or disk.
    raise ValueError("external resources are disabled")


def html_to_pdf(html: str) -> bytes:
    from weasyprint import HTML

    return HTML(string=html, url_fetcher=_no_fetch).write_pdf()


def render_breakdown_html(db: Session, run: VerificationRun) -> str:
    practice = db.get(Practice, run.practice_id)
    return _env.get_template("breakdown.html").render(
        practice=practice.name if practice else "", d=run_detail(db, run),
        generated=datetime.now().strftime("%b %d, %Y %I:%M %p"))


def render_breakdown_pdf(db: Session, run: VerificationRun) -> bytes:
    return html_to_pdf(render_breakdown_html(db, run))


def render_huddle_pdf(practice_name: str, day: str, rows: list[dict]) -> bytes:
    html = _env.get_template("huddle.html").render(
        practice=practice_name, day=day, rows=rows, generated=datetime.now().strftime("%b %d, %Y %I:%M %p"))
    return html_to_pdf(html)

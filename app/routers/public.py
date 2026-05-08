"""Public (anonymous) routes for viewing shared folders / decks.

URL structure
-------------
* ``GET  /s/{share_token}/``                    -> folder index (list of decks)
* ``GET  /s/{share_token}/{deck_slug}``         -> render the HTML deck
* ``POST /s/{share_token}/unlock``              -> submit folder password

Resolution
----------
``share_token`` resolves to a ``ShareLink`` row (one of possibly many
attached to a folder). The link's ``folder`` is what we actually
display. Each link can revoke independently — deleting a link doesn't
affect any sibling links on the same folder.

Security
--------
* No database id ever appears in a public URL; we only use the
  unguessable per-link ``share_token``.
* If the link is not active, the URL 404s.
* If the link has a password and the visitor hasn't unlocked it, all
  routes redirect to the password page.
* Successful unlocks are remembered in a signed, HttpOnly cookie that
  expires after ``FOLDER_UNLOCK_MINUTES`` and is scoped to ``/s``.
* The password endpoint is rate-limited to slow brute-force.
* When GA is configured we inject the gtag snippet into the served
  deck HTML so the viewer's browser sends a ``deck_view`` event with
  the share_token / folder_uid / share_link_uid / deck_slug
  parameters.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.analytics import inject_ga_into_html, render_ga_snippet
from app.config import get_settings
from app.database import get_db
from app.models import Deck, Folder, ShareLink
from app.rate_limit import limiter
from app.security import (
    UNLOCK_COOKIE_NAME,
    make_unlock_token,
    read_unlock_token,
    verify_password,
)

settings = get_settings()
router = APIRouter(prefix="/s", tags=["public"])
templates = Jinja2Templates(directory="app/templates")


def _get_active_link_or_404(db: Session, share_token: str) -> ShareLink:
    link = (
        db.query(ShareLink)
        .filter(ShareLink.share_token == share_token, ShareLink.is_active.is_(True))
        .one_or_none()
    )
    if link is None:
        # Don't leak whether the token ever existed.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return link


def _is_unlocked(request: Request, share_token: str) -> bool:
    raw = request.cookies.get(UNLOCK_COOKIE_NAME, "")
    return share_token in read_unlock_token(raw)


def _set_unlocked(response, request: Request, share_token: str) -> None:
    """Append ``share_token`` to the user's unlock cookie."""
    existing = read_unlock_token(request.cookies.get(UNLOCK_COOKIE_NAME, ""))
    existing.add(share_token)
    response.set_cookie(
        key=UNLOCK_COOKIE_NAME,
        value=make_unlock_token(sorted(existing)),
        max_age=settings.folder_unlock_minutes * 60,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/s",
    )


# ----------------------------------------------------------------------
# Password page (GET form, POST verify)
# ----------------------------------------------------------------------
@router.get(
    "/{share_token}/unlock",
    response_class=HTMLResponse,
    name="public_unlock_form",
)
def unlock_form(
    share_token: str,
    request: Request,
    next: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
):
    link = _get_active_link_or_404(db, share_token)
    if not link.is_password_protected:
        return RedirectResponse(url=f"/s/{share_token}/", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(
        request,
        "public/password.html",
        {
            "folder_name": link.folder.name if link.folder else "Shared folder",
            "share_token": share_token,
            "next": next or f"/s/{share_token}/",
            "error": error,
        },
    )


@router.post("/{share_token}/unlock", name="public_unlock_submit")
@limiter.limit("10/minute")
def unlock_submit(
    share_token: str,
    request: Request,
    password: str = Form(...),
    next: str = Form(default=""),
    db: Session = Depends(get_db),
):
    link = _get_active_link_or_404(db, share_token)
    if not link.is_password_protected:
        return RedirectResponse(url=f"/s/{share_token}/", status_code=status.HTTP_303_SEE_OTHER)

    if not verify_password(password, link.password_hash or ""):
        return templates.TemplateResponse(
            request,
            "public/password.html",
            {
                "folder_name": link.folder.name if link.folder else "Shared folder",
                "share_token": share_token,
                "next": next or f"/s/{share_token}/",
                "error": "Incorrect password.",
            },
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    redirect_to = next if next.startswith(f"/s/{share_token}/") else f"/s/{share_token}/"
    response = RedirectResponse(url=redirect_to, status_code=status.HTTP_303_SEE_OTHER)
    _set_unlocked(response, request, share_token)
    return response


# ----------------------------------------------------------------------
# Folder index (list decks in the shared folder)
# ----------------------------------------------------------------------
@router.get("/{share_token}/", response_class=HTMLResponse, name="public_folder_index")
@router.get("/{share_token}", response_class=HTMLResponse, include_in_schema=False)
def folder_index(
    share_token: str,
    request: Request,
    db: Session = Depends(get_db),
):
    link = _get_active_link_or_404(db, share_token)
    if link.is_password_protected and not _is_unlocked(request, share_token):
        return RedirectResponse(
            url=f"/s/{share_token}/unlock?next=/s/{share_token}/",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    folder: Folder = link.folder
    return templates.TemplateResponse(
        request,
        "public/folder_index.html",
        {
            "folder": folder,
            "decks": folder.decks,
            "share_token": share_token,
        },
    )


# ----------------------------------------------------------------------
# Deck rendering (with GA injection)
# ----------------------------------------------------------------------
@router.get("/{share_token}/{deck_slug}", name="public_deck")
def render_deck(
    share_token: str,
    deck_slug: str,
    request: Request,
    db: Session = Depends(get_db),
):
    link = _get_active_link_or_404(db, share_token)
    if link.is_password_protected and not _is_unlocked(request, share_token):
        return RedirectResponse(
            url=f"/s/{share_token}/unlock?next=/s/{share_token}/{deck_slug}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    folder: Folder = link.folder
    deck = (
        db.query(Deck)
        .filter(Deck.folder_id == folder.id, Deck.slug == deck_slug)
        .one_or_none()
    )
    if deck is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Deck not found")

    file_path = (settings.decks_path / deck.filename).resolve()
    try:
        file_path.relative_to(settings.decks_path.resolve())
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Deck not found")

    if not file_path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Deck file missing on disk")

    try:
        html = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        html = file_path.read_bytes().decode("utf-8", errors="replace")

    ga_snippet = render_ga_snippet(
        share_token=share_token,
        share_link_uid=link.uid,
        folder_uid=folder.uid,
        deck_slug=deck.slug,
    )
    if ga_snippet:
        html = inject_ga_into_html(html, ga_snippet)

    return HTMLResponse(content=html, status_code=200)

"""Public (anonymous) routes for viewing shared folders / decks.

URL structure
-------------
* ``GET  /s/{share_token}/``                    -> folder index (list of decks)
* ``GET  /s/{share_token}/{deck_slug}``         -> render the HTML deck
* ``POST /s/{share_token}/unlock``              -> submit folder password

Security
--------
* No database id ever appears in a public URL; we only use the
  unguessable ``share_token``.
* If the folder is not ``is_shared``, the URL 404s.
* If the folder has a password and the visitor hasn't unlocked it, all
  routes (including deck rendering) redirect to the password page.
* Successful unlocks are remembered in a signed, HttpOnly cookie that
  expires after ``FOLDER_UNLOCK_MINUTES``.
* The password endpoint is rate-limited to slow brute force.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import Deck, Folder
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


def _get_shared_folder_or_404(db: Session, share_token: str) -> Folder:
    folder = (
        db.query(Folder)
        .filter(Folder.share_token == share_token, Folder.is_shared.is_(True))
        .one_or_none()
    )
    if folder is None:
        # Don't leak whether the token ever existed.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return folder


def _is_unlocked(request: Request, share_token: str) -> bool:
    raw = request.cookies.get(UNLOCK_COOKIE_NAME, "")
    return share_token in read_unlock_token(raw)


def _set_unlocked(response, request: Request, share_token: str) -> None:
    """Add ``share_token`` to the user's unlock cookie."""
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
    folder = _get_shared_folder_or_404(db, share_token)
    if not folder.is_password_protected:
        # Nothing to unlock; send them in.
        return RedirectResponse(url=f"/s/{share_token}/", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(
        request,
        "public/password.html",
        {
            "folder_name": folder.name,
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
    folder = _get_shared_folder_or_404(db, share_token)
    if not folder.is_password_protected:
        return RedirectResponse(url=f"/s/{share_token}/", status_code=status.HTTP_303_SEE_OTHER)

    if not verify_password(password, folder.password_hash or ""):
        return templates.TemplateResponse(
            request,
            "public/password.html",
            {
                "folder_name": folder.name,
                "share_token": share_token,
                "next": next or f"/s/{share_token}/",
                "error": "Incorrect password.",
            },
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    # Constrain redirect target to this share's namespace to stop
    # open-redirect attacks (?next=https://evil.com/...).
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
    folder = _get_shared_folder_or_404(db, share_token)
    if folder.is_password_protected and not _is_unlocked(request, share_token):
        return RedirectResponse(
            url=f"/s/{share_token}/unlock?next=/s/{share_token}/",
            status_code=status.HTTP_303_SEE_OTHER,
        )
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
# Deck rendering
# ----------------------------------------------------------------------
@router.get("/{share_token}/{deck_slug}", name="public_deck")
def render_deck(
    share_token: str,
    deck_slug: str,
    request: Request,
    db: Session = Depends(get_db),
):
    folder = _get_shared_folder_or_404(db, share_token)
    if folder.is_password_protected and not _is_unlocked(request, share_token):
        return RedirectResponse(
            url=f"/s/{share_token}/unlock?next=/s/{share_token}/{deck_slug}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    deck = (
        db.query(Deck)
        .filter(Deck.folder_id == folder.id, Deck.slug == deck_slug)
        .one_or_none()
    )
    if deck is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Deck not found")

    file_path = (settings.decks_path / deck.filename).resolve()
    # Defensive: never serve a file that escaped our managed dir.
    try:
        file_path.relative_to(settings.decks_path.resolve())
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Deck not found")

    if not file_path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Deck file missing on disk")

    try:
        html = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # Fall back to bytes if the deck used a non-UTF8 encoding.
        html = file_path.read_bytes().decode("utf-8", errors="replace")

    return HTMLResponse(content=html, status_code=200)

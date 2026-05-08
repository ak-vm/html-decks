"""Admin UI: browse folders, manage decks, manage *multiple* share links.

All endpoints require an authenticated admin session. The login flow
itself lives in ``app.routers.auth``.

Highlights
----------
* Folders carry a short ``uid`` and an optional ``purpose`` so the
  operator can disambiguate folders that share a name and remember why
  they exist.
* A folder may have *many* share links. Each link has its own token,
  optional bcrypt-hashed password, optional purpose, and is revoked
  individually.
* When a share-settings form fails validation (e.g. password
  protection ticked but no password provided) we redirect the admin
  back to the folder page with an inline ``?error=...`` flash, instead
  of dumping a JSON error page.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.analytics import (
    DEFAULT_PAGE_SIZE,
    GAUnavailable,
    PaginatedSummaries,
    RECENT_OPENS_HARD_CAP,
    try_get_client,
)
from app.config import get_settings
from app.database import get_db
from app.dependencies import AdminPrincipal, get_current_admin
from app.models import Deck, Folder, ShareLink
from app.security import (
    ADMIN_COOKIE_NAME,
    generate_share_token,
    generate_uid,
    hash_password,
    read_admin_token,
    safe_storage_filename,
    slugify,
)

settings = get_settings()
router = APIRouter(prefix="/admin", tags=["admin"])
templates = Jinja2Templates(directory="app/templates")

ALLOWED_HTML_CONTENT_TYPES = {
    "text/html",
    "application/xhtml+xml",
    "application/octet-stream",  # browsers occasionally send this for .html
    "",
}


# ----------------------------------------------------------------------
# Auth helper – HTML pages prefer a 303 redirect over a 401 JSON
# ----------------------------------------------------------------------
def _require_admin_or_redirect(request: Request) -> AdminPrincipal | RedirectResponse:
    token = request.cookies.get(ADMIN_COOKIE_NAME, "")
    username = read_admin_token(token)
    if username is None:
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    return AdminPrincipal(username=username)


# ----------------------------------------------------------------------
# Slug + UID helpers
# ----------------------------------------------------------------------
def _unique_folder_uid(db: Session) -> str:
    for _ in range(20):
        uid = generate_uid()
        if db.query(Folder).filter(Folder.uid == uid).one_or_none() is None:
            return uid
    raise RuntimeError("could not generate a unique folder uid")  # pragma: no cover


def _unique_share_link_uid(db: Session) -> str:
    for _ in range(20):
        uid = generate_uid()
        if db.query(ShareLink).filter(ShareLink.uid == uid).one_or_none() is None:
            return uid
    raise RuntimeError("could not generate a unique share-link uid")  # pragma: no cover


def _unique_share_token(db: Session) -> str:
    for _ in range(10):
        tok = generate_share_token()
        if db.query(ShareLink).filter(ShareLink.share_token == tok).one_or_none() is None:
            return tok
    raise RuntimeError("could not generate a unique share token")  # pragma: no cover


# ----------------------------------------------------------------------
# Dashboard
# ----------------------------------------------------------------------
@router.get("", response_class=HTMLResponse, name="admin_dashboard")
def dashboard(request: Request, db: Session = Depends(get_db)):
    admin = _require_admin_or_redirect(request)
    if isinstance(admin, RedirectResponse):
        return admin
    folders = db.query(Folder).order_by(Folder.created_at.desc()).all()
    folder_rows = [
        {
            "folder": f,
            "link_count": len(f.share_links),
            "deck_count": len(f.decks),
        }
        for f in folders
    ]
    return templates.TemplateResponse(
        request,
        "admin/dashboard.html",
        {
            "admin": admin,
            "folder_rows": folder_rows,
        },
    )


# ----------------------------------------------------------------------
# Folder CRUD
# ----------------------------------------------------------------------
@router.post("/folders", name="admin_create_folder")
def create_folder(
    name: str = Form(...),
    purpose: str | None = Form(default=None),
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    name = (name or "").strip()
    purpose = (purpose or "").strip() or None
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Folder name is required")
    if len(name) > 120:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Folder name too long")
    if purpose and len(purpose) > 1000:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Purpose too long")

    folder = Folder(
        uid=_unique_folder_uid(db),
        name=name,
        slug=slugify(name),
        purpose=purpose,
    )
    db.add(folder)
    db.commit()
    db.refresh(folder)
    return RedirectResponse(
        url=f"/admin/folders/{folder.id}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/folders/{folder_id}/delete", name="admin_delete_folder")
def delete_folder(
    folder_id: int,
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    folder = db.get(Folder, folder_id)
    if folder is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Folder not found")

    # Best-effort cleanup of disk files (DB cascade handles rows).
    for deck in folder.decks:
        try:
            (settings.decks_path / deck.filename).unlink(missing_ok=True)
        except OSError:
            pass

    db.delete(folder)
    db.commit()
    return RedirectResponse(url="/admin", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/folders/{folder_id}/update", name="admin_update_folder")
def update_folder(
    folder_id: int,
    name: str = Form(...),
    purpose: str | None = Form(default=None),
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    folder = db.get(Folder, folder_id)
    if folder is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Folder not found")
    name = (name or "").strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Folder name is required")
    if len(name) > 120:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Folder name too long")
    purpose = (purpose or "").strip() or None
    if purpose and len(purpose) > 1000:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Purpose too long")
    folder.name = name
    folder.slug = slugify(name)
    folder.purpose = purpose
    db.commit()
    return RedirectResponse(
        url=f"/admin/folders/{folder.id}", status_code=status.HTTP_303_SEE_OTHER
    )


# ----------------------------------------------------------------------
# Folder detail (with share links table + decks list)
# ----------------------------------------------------------------------
@router.get("/folders/{folder_id}", response_class=HTMLResponse, name="admin_folder_detail")
def folder_detail(
    folder_id: int,
    request: Request,
    error: str | None = None,
    db: Session = Depends(get_db),
):
    admin = _require_admin_or_redirect(request)
    if isinstance(admin, RedirectResponse):
        return admin
    folder = db.get(Folder, folder_id)
    if folder is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Folder not found")

    base = settings.app_base_url.rstrip("/")
    share_rows = [
        {
            "link": link,
            "url": f"{base}/s/{link.share_token}/",
        }
        for link in folder.share_links
    ]

    # Map machine error codes -> human messages so we never bounce the
    # admin to a JSON error page for routine validation problems.
    error_messages = {
        "password_required": "Please enter a password (or untick password protection).",
        "password_too_short": "Password must be at least 4 characters.",
        "purpose_too_long": "Purpose is too long (max 500 characters).",
    }

    return templates.TemplateResponse(
        request,
        "admin/folder.html",
        {
            "admin": admin,
            "folder": folder,
            "decks": folder.decks,
            "share_rows": share_rows,
            "max_upload_mb": settings.max_upload_mb,
            "error_message": error_messages.get(error or ""),
        },
    )


# ----------------------------------------------------------------------
# Share-link CRUD (multiple per folder)
# ----------------------------------------------------------------------
def _flash_error_redirect(folder_id: int, code: str) -> RedirectResponse:
    return RedirectResponse(
        url=f"/admin/folders/{folder_id}?error={code}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/folders/{folder_id}/links", name="admin_create_link")
def create_share_link(
    folder_id: int,
    has_password: str | None = Form(default=None),
    password: str | None = Form(default=None),
    purpose: str | None = Form(default=None),
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    folder = db.get(Folder, folder_id)
    if folder is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Folder not found")

    purpose = (purpose or "").strip() or None
    if purpose and len(purpose) > 500:
        return _flash_error_redirect(folder_id, "purpose_too_long")

    pwd_hash: str | None = None
    if has_password:
        pwd = (password or "").strip()
        if not pwd:
            return _flash_error_redirect(folder_id, "password_required")
        if len(pwd) < 4:
            return _flash_error_redirect(folder_id, "password_too_short")
        pwd_hash = hash_password(pwd)

    link = ShareLink(
        folder_id=folder.id,
        uid=_unique_share_link_uid(db),
        share_token=_unique_share_token(db),
        password_hash=pwd_hash,
        purpose=purpose,
        is_active=True,
    )
    db.add(link)
    db.commit()
    return RedirectResponse(
        url=f"/admin/folders/{folder.id}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/links/{link_id}/delete", name="admin_delete_link")
def delete_share_link(
    link_id: int,
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    link = db.get(ShareLink, link_id)
    if link is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Link not found")
    folder_id = link.folder_id
    db.delete(link)
    db.commit()
    return RedirectResponse(
        url=f"/admin/folders/{folder_id}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/links/{link_id}/rotate", name="admin_rotate_link")
def rotate_share_link(
    link_id: int,
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    link = db.get(ShareLink, link_id)
    if link is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Link not found")
    link.share_token = _unique_share_token(db)
    db.commit()
    return RedirectResponse(
        url=f"/admin/folders/{link.folder_id}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/links/{link_id}/update", name="admin_update_link")
def update_share_link(
    link_id: int,
    has_password: str | None = Form(default=None),
    password: str | None = Form(default=None),
    purpose: str | None = Form(default=None),
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    link = db.get(ShareLink, link_id)
    if link is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Link not found")

    purpose = (purpose or "").strip() or None
    if purpose and len(purpose) > 500:
        return _flash_error_redirect(link.folder_id, "purpose_too_long")
    link.purpose = purpose

    if has_password:
        pwd = (password or "").strip()
        if pwd:
            if len(pwd) < 4:
                return _flash_error_redirect(link.folder_id, "password_too_short")
            link.password_hash = hash_password(pwd)
        elif not link.password_hash:
            # User asked for a password but didn't provide one and nothing is saved.
            return _flash_error_redirect(link.folder_id, "password_required")
        # else: keep existing password
    else:
        link.password_hash = None

    db.commit()
    return RedirectResponse(
        url=f"/admin/folders/{link.folder_id}", status_code=status.HTTP_303_SEE_OTHER
    )


# ----------------------------------------------------------------------
# Decks: upload / replace / rename / delete
# ----------------------------------------------------------------------
def _validate_html_upload(file: UploadFile) -> None:
    if file.filename is None or not file.filename.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Missing filename")
    suffix = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if suffix not in {"html", "htm"}:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Only .html / .htm files are accepted"
        )
    if file.content_type and file.content_type.lower() not in ALLOWED_HTML_CONTENT_TYPES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Unsupported content-type: {file.content_type}",
        )


def _save_upload(file: UploadFile, dest: Path) -> int:
    written = 0
    chunk_size = 64 * 1024
    max_bytes = settings.max_upload_bytes
    with dest.open("wb") as out:
        while True:
            chunk = file.file.read(chunk_size)
            if not chunk:
                break
            written += len(chunk)
            if written > max_bytes:
                out.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(
                    status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    f"File exceeds {settings.max_upload_mb} MB limit",
                )
            out.write(chunk)
    return written


@router.post("/folders/{folder_id}/decks", name="admin_upload_deck")
def upload_deck(
    folder_id: int,
    name: str = Form(...),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    folder = db.get(Folder, folder_id)
    if folder is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Folder not found")

    name = (name or "").strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Deck name is required")
    if len(name) > 200:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Deck name too long")

    _validate_html_upload(file)

    base_slug = slugify(name)
    slug = base_slug
    counter = 1
    while (
        db.query(Deck)
        .filter(Deck.folder_id == folder.id, Deck.slug == slug)
        .one_or_none()
        is not None
    ):
        counter += 1
        slug = f"{base_slug}-{counter}"

    storage_name = safe_storage_filename(file.filename or "deck.html")
    dest = settings.decks_path / storage_name
    size = _save_upload(file, dest)

    deck = Deck(
        folder_id=folder.id,
        name=name,
        slug=slug,
        filename=storage_name,
        size_bytes=size,
    )
    db.add(deck)
    db.commit()

    return RedirectResponse(
        url=f"/admin/folders/{folder.id}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/decks/{deck_id}/replace", name="admin_replace_deck")
def replace_deck(
    deck_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    deck = db.get(Deck, deck_id)
    if deck is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Deck not found")

    _validate_html_upload(file)

    new_storage_name = safe_storage_filename(file.filename or "deck.html")
    dest = settings.decks_path / new_storage_name
    size = _save_upload(file, dest)

    old_path = settings.decks_path / deck.filename
    deck.filename = new_storage_name
    deck.size_bytes = size
    db.commit()

    try:
        old_path.unlink(missing_ok=True)
    except OSError:
        pass

    return RedirectResponse(
        url=f"/admin/folders/{deck.folder_id}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/decks/{deck_id}/rename", name="admin_rename_deck")
def rename_deck(
    deck_id: int,
    name: str = Form(...),
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    deck = db.get(Deck, deck_id)
    if deck is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Deck not found")
    name = (name or "").strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Deck name is required")
    if len(name) > 200:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Deck name too long")
    deck.name = name
    db.commit()
    return RedirectResponse(
        url=f"/admin/folders/{deck.folder_id}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/decks/{deck_id}/delete", name="admin_delete_deck")
def delete_deck(
    deck_id: int,
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    deck = db.get(Deck, deck_id)
    if deck is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Deck not found")
    folder_id = deck.folder_id
    file_path = settings.decks_path / deck.filename

    db.delete(deck)
    db.commit()

    try:
        file_path.unlink(missing_ok=True)
    except OSError:
        pass

    return RedirectResponse(
        url=f"/admin/folders/{folder_id}", status_code=status.HTTP_303_SEE_OTHER
    )


# ----------------------------------------------------------------------
# Analytics page (Google Analytics 4)
# ----------------------------------------------------------------------
_ALLOWED_PERIODS = ("7", "14", "30", "60", "90", "180", "365", "all")


def _normalize_period(period: str | None, days: int | None) -> str:
    """Pick a canonical period string from either ``?period=`` or
    legacy ``?days=`` query params. Falls back to "30"."""
    if period and period.strip().lower() in _ALLOWED_PERIODS:
        return period.strip().lower()
    if days is not None:
        try:
            d = int(days)
            if d > 0:
                return str(min(d, 365))
        except (TypeError, ValueError):
            pass
    return "30"


@router.get("/analytics", response_class=HTMLResponse, name="admin_analytics")
def analytics_overview(
    request: Request,
    period: str | None = None,
    days: int | None = None,  # legacy alias kept for bookmarked URLs
    page: int = 1,
    link_uid: str | None = None,
    db: Session = Depends(get_db),
):
    admin = _require_admin_or_redirect(request)
    if isinstance(admin, RedirectResponse):
        return admin

    # Read settings fresh on each request so changes to GA_* env vars
    # take effect on the next request without a process restart (handy
    # for tests + dev iteration).
    s = get_settings()
    period_norm = _normalize_period(period, days)
    page_num = max(1, int(page or 1))

    link_index: dict[str, dict] = {}
    for link in db.query(ShareLink).all():
        link_index[link.uid] = {
            "uid": link.uid,
            "folder_name": link.folder.name if link.folder else "(deleted)",
            "folder_uid": link.folder.uid if link.folder else "",
            "purpose": link.purpose,
            "created_at": link.created_at,
        }

    summaries_page: PaginatedSummaries | None = None
    recent: list = []
    error: str | None = None
    enabled = s.ga_enabled_for_reporting
    # If only OAuth is configured but the operator hasn't run the
    # local consent CLI yet, we don't try the API call (that would
    # just produce a confusing error). Instead the template prompts
    # them to run scripts/ga_oauth_login.py.
    can_call_api = enabled and (
        s.ga_service_account_configured or s.ga_oauth_token_present()
    )

    client = try_get_client() if can_call_api else None
    if can_call_api and client is None:
        error = (
            "Google Analytics is configured but the client could not be "
            "initialised. Check the server logs and ANALYTICS.md."
        )
    elif client is not None:
        try:
            summaries_page = client.per_link_summary(
                period=period_norm,
                link_uid=link_uid,
                page=page_num,
                page_size=DEFAULT_PAGE_SIZE,
            )
            recent = client.recent_opens(
                share_link_uid=link_uid,
                period=period_norm,
                limit=RECENT_OPENS_HARD_CAP,
            )
        except GAUnavailable as e:
            error = str(e)
        except Exception as e:  # pragma: no cover - network errors etc.
            error = f"GA query failed: {type(e).__name__}: {e}"

    # Connection-mode for the template (OAuth via local CLI script,
    # or service account, or nothing yet).
    oauth_token_present = s.ga_oauth_configured and s.ga_oauth_token_present()
    if oauth_token_present:
        connection_mode = "oauth"
    elif s.ga_service_account_configured:
        connection_mode = "service_account"
    elif s.ga_oauth_configured:
        connection_mode = "oauth_pending"
    else:
        connection_mode = "none"

    return templates.TemplateResponse(
        request,
        "admin/analytics.html",
        {
            "admin": admin,
            "ga_injection_enabled": s.ga_enabled_for_injection,
            "ga_reporting_enabled": enabled,
            "ga_property_id": s.ga_property_id,
            "ga_oauth_configured": s.ga_oauth_configured,
            "ga_oauth_token_present": oauth_token_present,
            "ga_oauth_token_path": s.ga_oauth_token_file,
            "ga_service_account_configured": s.ga_service_account_configured,
            "connection_mode": connection_mode,
            "period": period_norm,
            "period_options": _ALLOWED_PERIODS,
            "selected_link_uid": link_uid,
            "summaries_page": summaries_page,
            "summaries": summaries_page.rows if summaries_page else [],
            "recent": recent,
            "recent_cap": RECENT_OPENS_HARD_CAP,
            "link_index": link_index,
            "error": error,
        },
    )

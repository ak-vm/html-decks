"""Admin UI: browse folders, upload / replace / delete HTML decks, manage sharing.

All endpoints require an authenticated admin session. The login flow
itself lives in ``app.routers.auth``.

Security highlights
-------------------
* Every write endpoint requires ``get_current_admin``.
* Uploaded files are validated by extension AND content-type AND size.
* On-disk filenames are server-generated UUIDs, never user-provided.
* Folder share URLs use unguessable tokens (``secrets.token_urlsafe``).
* Folder passwords are bcrypt-hashed.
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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.dependencies import AdminPrincipal, get_current_admin
from app.models import Deck, Folder
from app.security import (
    ADMIN_COOKIE_NAME,
    generate_share_token,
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
    "application/octet-stream",  # some browsers send this for .html
    "",  # tolerate empty Content-Type from curl etc.
}


# ----------------------------------------------------------------------
# Auth-redirect helpers (HTML pages prefer redirect over 401)
# ----------------------------------------------------------------------
def _require_admin_or_redirect(request: Request) -> AdminPrincipal | RedirectResponse:
    token = request.cookies.get(ADMIN_COOKIE_NAME, "")
    username = read_admin_token(token)
    if username is None:
        return RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    return AdminPrincipal(username=username)


# ----------------------------------------------------------------------
# Dashboard / folder list
# ----------------------------------------------------------------------
@router.get("", response_class=HTMLResponse, name="admin_dashboard")
def dashboard(request: Request, db: Session = Depends(get_db)):
    admin = _require_admin_or_redirect(request)
    if isinstance(admin, RedirectResponse):
        return admin
    folders = db.query(Folder).order_by(Folder.name.asc()).all()
    return templates.TemplateResponse(
        request,
        "admin/dashboard.html",
        {
            "admin": admin,
            "folders": folders,
            "base_url": settings.app_base_url.rstrip("/"),
        },
    )


# ----------------------------------------------------------------------
# Create / delete folder
# ----------------------------------------------------------------------
@router.post("/folders", name="admin_create_folder")
def create_folder(
    name: str = Form(...),
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    name = (name or "").strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Folder name is required")
    if len(name) > 120:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Folder name too long")

    base_slug = slugify(name)
    slug = base_slug
    counter = 1
    while db.query(Folder).filter(Folder.slug == slug).one_or_none() is not None:
        counter += 1
        slug = f"{base_slug}-{counter}"

    folder = Folder(name=name, slug=slug, is_shared=False)
    db.add(folder)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Folder slug already exists")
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


# ----------------------------------------------------------------------
# Folder detail page (decks + share controls)
# ----------------------------------------------------------------------
@router.get("/folders/{folder_id}", response_class=HTMLResponse, name="admin_folder_detail")
def folder_detail(
    folder_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    admin = _require_admin_or_redirect(request)
    if isinstance(admin, RedirectResponse):
        return admin
    folder = db.get(Folder, folder_id)
    if folder is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Folder not found")

    public_url = None
    if folder.is_shared and folder.share_token:
        public_url = f"{settings.app_base_url.rstrip('/')}/s/{folder.share_token}/"

    return templates.TemplateResponse(
        request,
        "admin/folder.html",
        {
            "admin": admin,
            "folder": folder,
            "decks": folder.decks,
            "public_url": public_url,
            "max_upload_mb": settings.max_upload_mb,
        },
    )


# ----------------------------------------------------------------------
# Sharing controls
# ----------------------------------------------------------------------
@router.post("/folders/{folder_id}/share", name="admin_update_share")
def update_share(
    folder_id: int,
    is_shared: str | None = Form(default=None),
    has_password: str | None = Form(default=None),
    password: str | None = Form(default=None),
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    """Update sharing settings for a folder.

    Form contract:
      is_shared       -> 'on' if shared
      has_password    -> 'on' if password protection is desired
      password        -> the password (only if changing it; blank = keep)
    """
    folder = db.get(Folder, folder_id)
    if folder is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Folder not found")

    shared = bool(is_shared)
    wants_password = bool(has_password)

    if shared:
        if not folder.share_token:
            folder.share_token = generate_share_token()
        folder.is_shared = True
    else:
        # Stop sharing: rotate token (so old links die) and clear password.
        folder.is_shared = False
        folder.share_token = None
        folder.password_hash = None

    if shared:
        if wants_password:
            if password:  # set / change
                if len(password) < 4:
                    raise HTTPException(
                        status.HTTP_400_BAD_REQUEST,
                        "Password must be at least 4 characters",
                    )
                folder.password_hash = hash_password(password)
            elif not folder.password_hash:
                # User asked for a password but didn't provide one and
                # there's nothing already saved.
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    "Please provide a password (or uncheck password protection).",
                )
        else:
            folder.password_hash = None

    db.commit()
    return RedirectResponse(
        url=f"/admin/folders/{folder.id}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/folders/{folder_id}/rotate-link", name="admin_rotate_link")
def rotate_share_link(
    folder_id: int,
    db: Session = Depends(get_db),
    admin: AdminPrincipal = Depends(get_current_admin),
):
    folder = db.get(Folder, folder_id)
    if folder is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Folder not found")
    if not folder.is_shared:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Folder is not shared, nothing to rotate"
        )
    folder.share_token = generate_share_token()
    db.commit()
    return RedirectResponse(
        url=f"/admin/folders/{folder.id}", status_code=status.HTTP_303_SEE_OTHER
    )


# ----------------------------------------------------------------------
# Decks: upload / replace / delete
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
    """Stream the upload to ``dest``; enforce MAX_UPLOAD_BYTES; return byte count."""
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

    # Slug unique within folder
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

    # Best-effort: remove the old file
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

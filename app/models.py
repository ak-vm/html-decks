"""SQLAlchemy ORM models.

Schema
------
* ``Folder``     – a logical grouping of HTML decks. Folders no longer
  have any sharing fields directly; sharing happens via ``ShareLink``
  rows so the same folder can be shared with many viewers under
  independent links + passwords + purposes.

* ``Deck``       – one uploaded HTML file inside a folder.

* ``ShareLink``  – a public URL for a folder. A folder can have any
  number of share links; each one has its own unguessable token,
  optional bcrypt-hashed password, and optional human-friendly
  ``purpose`` field (e.g. "Customer ACME demo").

The admin user lives ONLY in ``.env`` (``ADMIN_USERNAME`` /
``ADMIN_PASSWORD``); there is no ``admins`` table. All folder and
share passwords are bcrypt-hashed before persistence — plaintext is
never stored.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Folder(Base):
    __tablename__ = "folders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Short unguessable identifier shown in the admin UI so the operator
    # can tell two folders with the same name apart.
    uid: Mapped[str] = mapped_column(String(16), unique=True, nullable=False, index=True)
    # Display name. NOT unique — many folders may share a name.
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # URL-friendly slug derived from name, for display only. Not unique.
    slug: Mapped[str] = mapped_column(String(140), nullable=False)
    # Optional free-form text the admin uses to remember why a folder
    # was created (e.g. "Q3 customer outreach material").
    purpose: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )

    decks: Mapped[list["Deck"]] = relationship(
        back_populates="folder",
        cascade="all, delete-orphan",
        order_by="Deck.name",
    )
    share_links: Mapped[list["ShareLink"]] = relationship(
        back_populates="folder",
        cascade="all, delete-orphan",
        order_by="ShareLink.created_at.desc()",
    )


class Deck(Base):
    __tablename__ = "decks"
    __table_args__ = (
        UniqueConstraint("folder_id", "slug", name="uq_deck_folder_slug"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    folder_id: Mapped[int] = mapped_column(
        ForeignKey("folders.id", ondelete="CASCADE"), nullable=False, index=True
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # Slug used inside the URL: /s/{share_token}/{deck.slug}
    slug: Mapped[str] = mapped_column(String(220), nullable=False)
    # On-disk filename (we control this, not the user) under DECKS_DIR
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )

    folder: Mapped[Folder] = relationship(back_populates="decks")


class ShareLink(Base):
    """A publicly-shareable URL for a folder.

    Each ShareLink owns its own token + (optional) password + purpose,
    so a single folder can be shared with multiple distinct audiences
    using independent links – revoking one does not affect the others.
    """

    __tablename__ = "share_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    folder_id: Mapped[int] = mapped_column(
        ForeignKey("folders.id", ondelete="CASCADE"), nullable=False, index=True
    )

    # Short identifier shown in the admin UI (8 url-safe chars).
    uid: Mapped[str] = mapped_column(String(16), unique=True, nullable=False, index=True)
    # The unguessable token used in the public URL: /s/{share_token}/...
    share_token: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)

    # Optional bcrypt-hashed password gating the link.
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Optional human-friendly note ("Demo for ACME, March 14th").
    purpose: Mapped[str | None] = mapped_column(Text, nullable=True)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )

    folder: Mapped[Folder] = relationship(back_populates="share_links")

    @property
    def is_password_protected(self) -> bool:
        return bool(self.password_hash)

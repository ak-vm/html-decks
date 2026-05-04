"""SQLAlchemy ORM models.

The schema is intentionally tiny:

* ``Folder`` – a logical group of HTML decks. May be made "shared" with
  an optional bcrypt-hashed password. The public share URL uses an
  unguessable token, not the database id.
* ``Deck``   – one uploaded HTML file inside a folder.

The admin user lives ONLY in ``.env`` (``ADMIN_USERNAME`` /
``ADMIN_PASSWORD``); there is no ``admins`` table. Folder share
passwords are bcrypt-hashed before being stored — plaintext is never
persisted.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Folder(Base):
    __tablename__ = "folders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # Slug used inside admin URLs (human-friendly). Globally unique.
    slug: Mapped[str] = mapped_column(String(140), unique=True, nullable=False, index=True)
    # Random unguessable token used in PUBLIC share URLs.
    # Generated only when the folder is shared; rotates if sharing is reset.
    share_token: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True, index=True)

    is_shared: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Null = no password required for viewers
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )

    decks: Mapped[list["Deck"]] = relationship(
        back_populates="folder",
        cascade="all, delete-orphan",
        order_by="Deck.name",
    )

    @property
    def is_password_protected(self) -> bool:
        return bool(self.password_hash)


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

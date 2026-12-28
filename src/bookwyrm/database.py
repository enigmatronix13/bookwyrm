"""SQLite records for works, source editions, acquisitions, and resumable run state."""

from __future__ import annotations

import builtins
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from .models import BookInput, EditionCandidate, normalize_text


class Base(DeclarativeBase):
    pass


class Book(Base):
    __tablename__ = "books"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    title: Mapped[str] = mapped_column(String(1000))
    author: Mapped[str | None] = mapped_column(String(500), nullable=True)
    isbn: Mapped[str | None] = mapped_column(String(20), nullable=True)
    language: Mapped[str | None] = mapped_column(String(35), nullable=True)
    year: Mapped[int | None]
    # Retained for compatibility with databases created by the earlier CLI.
    subjects: Mapped[list[str]] = mapped_column(JSON, default=list)
    title_key: Mapped[str] = mapped_column(String(1000), index=True)
    author_key: Mapped[str] = mapped_column(String(500), default="")
    editions: Mapped[list[Edition]] = relationship(
        back_populates="book", cascade="all, delete-orphan"
    )


class Edition(Base):
    __tablename__ = "editions"
    __table_args__ = (UniqueConstraint("source", "source_id", name="uq_edition_source"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    book_id: Mapped[str] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(100))
    source_id: Mapped[str] = mapped_column(String(300))
    title: Mapped[str] = mapped_column(String(1000))
    authors: Mapped[list[str]] = mapped_column(JSON, default=list)
    isbn: Mapped[str | None] = mapped_column(String(20), nullable=True)
    year: Mapped[int | None]
    # Retained for compatibility with databases created by the earlier CLI.
    subjects: Mapped[list[str]] = mapped_column(JSON, default=list)
    formats: Mapped[list[str]] = mapped_column(JSON, default=list)
    download_links: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    access: Mapped[str] = mapped_column(String(30), default="unknown")
    license: Mapped[str | None] = mapped_column(String(500), nullable=True)
    url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    match_score: Mapped[float] = mapped_column(default=0.0)
    confidence: Mapped[str] = mapped_column(String(20), default="low")
    match_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    book: Mapped[Book] = relationship(back_populates="editions")


class Acquisition(Base):
    __tablename__ = "acquisitions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    edition_id: Mapped[str] = mapped_column(
        ForeignKey("editions.id", ondelete="RESTRICT"), index=True
    )
    path: Mapped[str] = mapped_column(String(4000))
    sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    size_bytes: Mapped[int]
    format: Mapped[str] = mapped_column(String(20))
    acquired_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(UTC))


class RunItem(Base):
    __tablename__ = "run_items"
    item_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(1000))
    author: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[str] = mapped_column(String(30), index=True)
    reason: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    source: Mapped[str | None] = mapped_column(String(100), nullable=True)
    edition_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    format: Mapped[str | None] = mapped_column(String(20), nullable=True)
    path: Mapped[str | None] = mapped_column(String(4000), nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    size_bytes: Mapped[int] = mapped_column(default=0)
    speed_bps: Mapped[float] = mapped_column(default=0.0)
    attempts: Mapped[int] = mapped_column(default=0)
    updated_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(UTC))


class Library:
    def __init__(self, database: Path | None = None) -> None:
        location = (
            database
            or Path(
                os.getenv("BOOKWYRM_DATABASE", "~/.local/share/bookwyrm/library.sqlite3")
            ).expanduser()
        )
        location.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(
            f"sqlite:///{location}", connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self._acquisition_lock = threading.Lock()

    def add(self, item: BookInput) -> tuple[Book, bool]:
        title_key = normalize_text(item.title)
        author_key = normalize_text(item.author)
        with self.sessions.begin() as session:
            existing = session.scalar(
                select(Book).where(Book.title_key == title_key, Book.author_key == author_key)
            )
            if existing:
                if not existing.isbn and item.isbn:
                    existing.isbn = item.isbn
                return existing, False
            book = Book(
                title=item.title,
                author=item.author,
                isbn=item.isbn,
                language=None,
                year=None,
                title_key=title_key,
                author_key=author_key,
            )
            session.add(book)
            session.flush()
            return book, True

    def get_book(self, book_id: str) -> Book | None:
        with self.sessions() as session:
            return session.get(Book, book_id)

    def list(self) -> builtins.list[Book]:
        with self.sessions() as session:
            return list(session.scalars(select(Book).order_by(Book.title)))

    def editions(self, book_id: str) -> builtins.list[Edition]:
        with self.sessions() as session:
            return list(session.scalars(select(Edition).where(Edition.book_id == book_id)))

    def get_edition(self, edition_id: str) -> Edition | None:
        with self.sessions() as session:
            return session.get(Edition, edition_id)

    def save_candidate(
        self,
        book_id: str,
        candidate: EditionCandidate,
        score: float,
        confidence: str,
        reasons: builtins.list[str],
    ) -> Edition:
        with self.sessions.begin() as session:
            edition = session.scalar(
                select(Edition).where(
                    Edition.source == candidate.source, Edition.source_id == candidate.source_id
                )
            )
            values = {
                "book_id": book_id,
                "title": candidate.title,
                "authors": list(candidate.authors),
                "isbn": candidate.isbn,
                "year": candidate.year,
                "formats": list(candidate.formats),
                "download_links": candidate.download_links,
                "access": candidate.access.value,
                "license": candidate.license,
                "url": candidate.url,
                "match_score": score,
                "confidence": confidence,
                "match_reasons": reasons,
            }
            if edition is None:
                edition = Edition(source=candidate.source, source_id=candidate.source_id, **values)
                session.add(edition)
            else:
                for name, value in values.items():
                    setattr(edition, name, value)
            session.flush()
            return edition

    def get_run_item(self, item_key: str) -> RunItem | None:
        with self.sessions() as session:
            return session.get(RunItem, item_key)

    def set_run_item(
        self,
        item_key: str,
        title: str,
        author: str | None,
        status: str,
        *,
        reason: str | None = None,
        source: str | None = None,
        edition_id: str | None = None,
        fmt: str | None = None,
        path: str | None = None,
        sha256: str | None = None,
        size_bytes: int = 0,
        speed_bps: float = 0.0,
        increment_attempts: bool = False,
    ) -> RunItem:
        with self.sessions.begin() as session:
            item = session.get(RunItem, item_key)
            if item is None:
                item = RunItem(
                    item_key=item_key,
                    title=title,
                    author=author,
                    status=status,
                    updated_at=datetime.now(UTC),
                )
                session.add(item)
            item.title = title
            item.author = author
            item.status = status
            item.reason = reason
            item.source = source
            item.edition_id = edition_id
            item.format = fmt
            item.path = path
            item.sha256 = sha256
            item.size_bytes = size_bytes
            item.speed_bps = speed_bps
            item.updated_at = datetime.now(UTC)
            if increment_attempts:
                item.attempts += 1
            session.flush()
            return item

    def run_items(self) -> builtins.list[RunItem]:
        with self.sessions() as session:
            return list(session.scalars(select(RunItem).order_by(RunItem.title)))

    def record_acquisition(
        self, edition_id: str, path: Path, digest: str, size: int, fmt: str
    ) -> Acquisition:
        with self._acquisition_lock, self.sessions.begin() as session:
            existing = session.scalar(select(Acquisition).where(Acquisition.sha256 == digest))
            if existing:
                if not Path(existing.path).is_file():
                    existing.edition_id = edition_id
                    existing.path = str(path)
                    existing.size_bytes = size
                    existing.format = fmt.casefold()
                return existing
            record = Acquisition(
                edition_id=edition_id,
                path=str(path),
                sha256=digest,
                size_bytes=size,
                format=fmt.casefold(),
            )
            session.add(record)
            session.flush()
            return record

    def acquisitions(self) -> builtins.list[Acquisition]:
        with self.sessions() as session:
            return list(
                session.scalars(select(Acquisition).order_by(Acquisition.acquired_at.desc()))
            )

    def close(self) -> None:
        self.engine.dispose()

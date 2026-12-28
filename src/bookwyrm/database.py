"""Transactional SQLite persistence for requests, editions, and acquisitions."""

from __future__ import annotations

import builtins
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint, create_engine, select, text
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    sessionmaker,
)

from .models import BookInput, EditionCandidate, normalize_text


class Base(DeclarativeBase):
    pass


class Book(Base):
    __tablename__ = "books"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    title: Mapped[str] = mapped_column(String(1000))
    author: Mapped[str | None] = mapped_column(String(500), nullable=True)
    isbn: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    language: Mapped[str | None] = mapped_column(String(35), nullable=True)
    year: Mapped[int | None]
    publisher: Mapped[str | None] = mapped_column(String(500), nullable=True)
    description: Mapped[str | None] = mapped_column(nullable=True)
    subjects: Mapped[list[str]] = mapped_column(JSON, default=list)
    series: Mapped[str | None] = mapped_column(String(500), nullable=True)
    edition_label: Mapped[str | None] = mapped_column(String(300), nullable=True)
    preferred_format: Mapped[str | None] = mapped_column(String(20), nullable=True)
    notes: Mapped[str | None] = mapped_column(nullable=True)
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
    language: Mapped[str | None] = mapped_column(String(35), nullable=True)
    publisher: Mapped[str | None] = mapped_column(String(500), nullable=True)
    edition_label: Mapped[str | None] = mapped_column(String(300), nullable=True)
    series: Mapped[str | None] = mapped_column(String(500), nullable=True)
    description: Mapped[str | None] = mapped_column(nullable=True)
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


class MetadataObservation(Base):
    __tablename__ = "metadata_observations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    book_id: Mapped[str] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict[str, object]] = mapped_column(JSON)
    observed_at: Mapped[datetime] = mapped_column(default=lambda: datetime.now(UTC))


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
        with self.engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5("
                "book_id UNINDEXED, title, author, isbn, publisher, description, "
                "subjects, series, edition)"
            )
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

    def add(self, item: BookInput) -> tuple[Book, bool]:
        with self.sessions.begin() as session:
            query = select(Book).where(
                Book.title_key == normalize_text(item.title),
                Book.author_key == normalize_text(item.author),
            )
            existing = session.scalar(query)
            if existing:
                if not existing.isbn and item.isbn:
                    existing.isbn = item.isbn
                    self._update_search_index(session, existing)
                return existing, False
            book = Book(
                title=item.title,
                author=item.author,
                isbn=item.isbn,
                language=item.language,
                year=item.publication_year,
                publisher=item.publisher,
                description=item.description,
                subjects=list(item.subjects),
                series=item.series,
                edition_label=item.edition,
                preferred_format=item.preferred_format,
                notes=item.notes,
                title_key=normalize_text(item.title),
                author_key=normalize_text(item.author),
            )
            session.add(book)
            session.flush()
            self._update_search_index(session, book)
            return book, True

    @staticmethod
    def _update_search_index(session: Session, book: Book) -> None:
        session.execute(
            text("DELETE FROM books_fts WHERE book_id = :book_id"), {"book_id": book.id}
        )
        session.execute(
            text(
                "INSERT INTO books_fts (book_id,title,author,isbn,publisher,description,"
                "subjects,series,edition) VALUES (:id,:title,:author,:isbn,:publisher,"
                ":description,:subjects,:series,:edition)"
            ),
            {
                "id": book.id,
                "title": book.title,
                "author": book.author or "",
                "isbn": book.isbn or "",
                "publisher": book.publisher or "",
                "description": book.description or "",
                "subjects": " ".join(book.subjects),
                "series": book.series or "",
                "edition": book.edition_label or "",
            },
        )

    def get_book(self, book_id: str) -> Book | None:
        with self.sessions() as session:
            return session.get(Book, book_id)

    def list(self) -> builtins.list[Book]:
        with self.sessions() as session:
            return list(session.scalars(select(Book).order_by(Book.title)))

    def search(self, query: str) -> builtins.list[Book]:
        from rapidfuzz import fuzz

        needle = normalize_text(query)
        if not needle:
            return []
        fts_query = " OR ".join(f'"{part}"*' for part in needle.split())
        with self.engine.connect() as connection:
            indexed_ids: builtins.list[str] = list(
                connection.execute(
                    text(
                        "SELECT book_id FROM books_fts WHERE books_fts MATCH :query ORDER BY rank"
                    ),
                    {"query": fts_query},
                ).scalars()
            )
        candidates = self.list()
        scored = [
            (
                fuzz.partial_ratio(
                    needle,
                    normalize_text(
                        " ".join(
                            filter(
                                None,
                                [
                                    b.title,
                                    b.author,
                                    b.isbn,
                                    b.publisher,
                                    b.description,
                                    b.series,
                                    b.edition_label,
                                    *b.subjects,
                                ],
                            )
                        )
                    ),
                ),
                b,
            )
            for b in candidates
        ]
        fuzzy_ids = [
            book
            for score, book in sorted(scored, key=lambda pair: pair[0], reverse=True)
            if score >= 60
        ]
        by_id = {book.id: book for book in fuzzy_ids}
        return [by_id[book_id] for book_id in indexed_ids if book_id in by_id] + [
            book for book in fuzzy_ids if book.id not in indexed_ids
        ]

    def save_candidate(
        self,
        book_id: str,
        candidate: EditionCandidate,
        score: float = 0.0,
        confidence: str = "low",
        reasons: builtins.list[str] | None = None,
    ) -> Edition:
        with self.sessions.begin() as session:
            edition = session.scalar(
                select(Edition).where(
                    Edition.source == candidate.source, Edition.source_id == candidate.source_id
                )
            )
            if edition is None:
                edition = Edition(
                    book_id=book_id,
                    source=candidate.source,
                    source_id=candidate.source_id,
                    title=candidate.title,
                    authors=list(candidate.authors),
                    isbn=candidate.isbn,
                    year=candidate.year,
                    language=candidate.language,
                    publisher=candidate.publisher,
                    edition_label=candidate.edition,
                    series=candidate.series,
                    description=candidate.description,
                    subjects=list(candidate.subjects),
                    formats=list(candidate.formats),
                    download_links=candidate.download_links,
                    access=candidate.access.value,
                    license=candidate.license,
                    url=candidate.url,
                    match_score=score,
                    confidence=confidence,
                    match_reasons=reasons or [],
                )
                session.add(edition)
            else:
                edition.book_id = book_id
                edition.title = candidate.title
                edition.authors = list(candidate.authors)
                edition.isbn = candidate.isbn
                edition.year = candidate.year
                edition.language = candidate.language
                edition.publisher = candidate.publisher
                edition.edition_label = candidate.edition
                edition.series = candidate.series
                edition.description = candidate.description
                edition.subjects = list(candidate.subjects)
                edition.formats = list(candidate.formats)
                edition.download_links = candidate.download_links
                edition.access = candidate.access.value
                edition.license = candidate.license
                edition.url = candidate.url
                edition.match_score = score
                edition.confidence = confidence
                edition.match_reasons = reasons or []
            session.flush()
            session.add(
                MetadataObservation(
                    book_id=book_id,
                    source=candidate.source,
                    payload=candidate.model_dump(mode="json"),
                )
            )
            book = session.get(Book, book_id)
            if book is None:
                raise ValueError(f"Unknown book ID: {book_id}")
            for field, value in (
                ("author", candidate.authors[0] if candidate.authors else None),
                ("isbn", candidate.isbn),
                ("year", candidate.year),
                ("language", candidate.language),
                ("publisher", candidate.publisher),
                ("description", candidate.description),
                ("series", candidate.series),
                ("edition_label", candidate.edition),
            ):
                if not getattr(book, field) and value:
                    setattr(book, field, value)
            if not book.subjects and candidate.subjects:
                book.subjects = list(candidate.subjects)
            self._update_search_index(session, book)
            return edition

    def get_edition(self, edition_id: str) -> Edition | None:
        with self.sessions() as session:
            return session.get(Edition, edition_id)

    def editions(self, book_id: str) -> builtins.list[Edition]:
        with self.sessions() as session:
            return list(session.scalars(select(Edition).where(Edition.book_id == book_id)))

    def apply_extracted_metadata(
        self, book_id: str, source: str, payload: dict[str, object]
    ) -> Book:
        """Store provenance and fill only missing bibliographic values."""
        with self.sessions.begin() as session:
            book = session.get(Book, book_id)
            if book is None:
                raise ValueError(f"Unknown book ID: {book_id}")
            session.add(MetadataObservation(book_id=book_id, source=source, payload=payload))
            for field in (
                "author",
                "publisher",
                "language",
                "description",
                "series",
                "edition_label",
            ):
                key = "edition" if field == "edition_label" else field
                value = payload.get(key)
                if not getattr(book, field) and isinstance(value, str) and value.strip():
                    setattr(book, field, value.strip())
            subjects = payload.get("subjects")
            if not book.subjects and isinstance(subjects, list):
                book.subjects = [item for item in subjects if isinstance(item, str)]
            identifiers = payload.get("identifiers")
            if not book.isbn and isinstance(identifiers, list):
                from .models import BookInput

                for identifier in identifiers:
                    if isinstance(identifier, str):
                        candidate = identifier.removeprefix("urn:isbn:").replace("-", "")
                        try:
                            book.isbn = BookInput(title=book.title, isbn=candidate).isbn
                            break
                        except ValueError:
                            continue
            session.flush()
            self._update_search_index(session, book)
            return book

    def metadata_for(self, book_id: str) -> builtins.list[MetadataObservation]:
        with self.sessions() as session:
            query = select(MetadataObservation).where(MetadataObservation.book_id == book_id)
            return list(session.scalars(query.order_by(MetadataObservation.observed_at.desc())))

    def record_acquisition(
        self, edition_id: str, path: Path, digest: str, size: int, fmt: str
    ) -> Acquisition:
        with self.sessions.begin() as session:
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

    def get_acquisition(self, acquisition_id: str) -> Acquisition | None:
        with self.sessions() as session:
            return session.get(Acquisition, acquisition_id)

    def close(self) -> None:
        self.engine.dispose()

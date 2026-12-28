"""Metadata extraction from locally validated EPUB and PDF files."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pymupdf as fitz
from ebooklib import epub


@dataclass(frozen=True)
class ExtractedMetadata:
    source: str
    title: str | None = None
    authors: tuple[str, ...] = ()
    identifiers: tuple[str, ...] = ()
    publisher: str | None = None
    language: str | None = None
    description: str | None = None
    subjects: tuple[str, ...] = ()


def extract_metadata(path: Path, fmt: str) -> ExtractedMetadata:
    """Read bibliographic fields without executing document content."""
    if fmt.casefold().lstrip(".") == "epub":
        book = epub.read_epub(str(path), options={"ignore_ncx": True})
        return ExtractedMetadata(
            source="epub",
            title=_first(book.get_metadata("DC", "title")),
            authors=tuple(
                filter(None, (_first((item,)) for item in book.get_metadata("DC", "creator")))
            ),
            identifiers=tuple(
                filter(None, (_first((item,)) for item in book.get_metadata("DC", "identifier")))
            ),
            publisher=_first(book.get_metadata("DC", "publisher")),
            language=_first(book.get_metadata("DC", "language")),
            description=_first(book.get_metadata("DC", "description")),
            subjects=tuple(
                filter(None, (_first((item,)) for item in book.get_metadata("DC", "subject")))
            ),
        )
    if fmt.casefold().lstrip(".") == "pdf":
        with fitz.open(path) as document:
            values = document.metadata or {}
            return ExtractedMetadata(
                source="pdf",
                title=_clean(values.get("title")),
                authors=tuple(filter(None, (_clean(values.get("author")),))),
                description=_clean(values.get("subject")),
                identifiers=tuple(filter(None, (_clean(values.get("isbn")),))),
            )
    raise ValueError(f"Metadata extraction is unsupported for {fmt!r}")


def _first(values: Sequence[object]) -> str | None:
    if not values:
        return None
    value = values[0]
    if isinstance(value, tuple) and value:
        return _clean(value[0])
    if isinstance(value, str):
        return _clean(value)
    return None


def _clean(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value or None

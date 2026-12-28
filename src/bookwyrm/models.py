"""Validated domain models shared across ingestion and discovery."""

from __future__ import annotations

import re
import unicodedata
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AccessStatus(StrEnum):
    PUBLIC_DOMAIN = "public_domain"
    OPEN_ACCESS = "open_access"
    FREE_DOWNLOAD = "free_download"
    LENDING = "lending"
    COMMERCIAL = "commercial"
    UNKNOWN = "unknown"


class BookInput(BaseModel):
    """A user's requested work, preserving the supplied title."""

    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=1000)
    author: str | None = Field(default=None, max_length=500)
    isbn: str | None = Field(default=None, max_length=20)
    language: str | None = Field(default=None, max_length=35)
    preferred_format: str | None = Field(default=None, max_length=20)
    publication_year: int | None = Field(default=None, ge=1, le=2200)
    publisher: str | None = Field(default=None, max_length=500)
    edition: str | None = Field(default=None, max_length=300)
    series: str | None = Field(default=None, max_length=500)
    description: str | None = None
    subjects: tuple[str, ...] = ()
    notes: str | None = None

    @field_validator("isbn")
    @classmethod
    def clean_isbn(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        compact = re.sub(r"[\s-]", "", value).upper()
        if not re.fullmatch(r"(?:\d{9}[\dX]|\d{13})", compact):
            raise ValueError("ISBN must be ISBN-10 or ISBN-13")
        if len(compact) == 10:
            if (
                sum(
                    (10 - index) * (10 if char == "X" else int(char))
                    for index, char in enumerate(compact)
                )
                % 11
            ):
                raise ValueError("ISBN-10 checksum is invalid")
        elif (
            sum((1 if index % 2 == 0 else 3) * int(char) for index, char in enumerate(compact)) % 10
        ):
            raise ValueError("ISBN-13 checksum is invalid")
        return compact


class EditionCandidate(BaseModel):
    """Provider result with explicit provenance and access classification."""

    model_config = ConfigDict(frozen=True)
    source: str
    source_id: str
    title: str
    authors: tuple[str, ...] = ()
    isbn: str | None = None
    year: int | None = None
    language: str | None = None
    publisher: str | None = None
    edition: str | None = None
    series: str | None = None
    description: str | None = None
    subjects: tuple[str, ...] = ()
    formats: tuple[str, ...] = ()
    download_links: dict[str, str] = Field(default_factory=dict)
    access: AccessStatus = AccessStatus.UNKNOWN
    license: str | None = None
    url: str | None = None


def normalize_text(value: str | None) -> str:
    """Normalize Unicode and punctuation for matching without changing display text."""
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return " ".join("".join(c if c.isalnum() or c.isspace() else " " for c in decomposed).split())

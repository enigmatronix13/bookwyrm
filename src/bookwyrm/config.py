"""Small TOML settings for batch discovery and downloads."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Settings:
    database: Path = Path("~/.local/share/bookwyrm/library.sqlite3").expanduser()
    output_directory: Path = Path("~/Downloads/Bookwyrm").expanduser()
    preferred_formats: tuple[str, ...] = ("epub", "pdf")
    enabled_sources: tuple[str, ...] = (
        "openlibrary",
        "gutenberg",
        "internet_archive",
        "crossref",
        "doab",
        "standard_ebooks",
    )
    allowed_download_hosts: tuple[str, ...] = (
        "www.gutenberg.org",
        "gutenberg.org",
        "standardebooks.org",
        "www.standardebooks.org",
    )
    request_timeout: float = 20.0
    retry_count: int = 2
    max_download_bytes: int = 100 * 1024 * 1024
    download_concurrency: int = 4
    source_concurrency: int = 8
    auto_match_threshold: float = 85.0
    approval_mode: str = "interactive"

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        config_path = (
            path
            or Path(os.getenv("BOOKWYRM_CONFIG", "~/.config/bookwyrm/config.toml")).expanduser()
        )
        data: dict[str, Any] = {}
        if config_path.exists():
            with config_path.open("rb") as handle:
                data = tomllib.load(handle)
        values = data.get("bookwyrm", {})
        output = os.getenv(
            "BOOKWYRM_OUTPUT",
            values.get("output_directory", values.get("library", str(cls.output_directory))),
        )
        formats = tuple(
            str(fmt).casefold().lstrip(".")
            for fmt in values.get("preferred_formats", cls.preferred_formats)
        )
        if not formats or any(fmt not in {"epub", "pdf"} for fmt in formats):
            raise ValueError("preferred_formats must contain epub and/or pdf")
        approval_mode = str(values.get("approval_mode", cls.approval_mode)).casefold()
        if approval_mode not in {"interactive", "skip"}:
            raise ValueError("approval_mode must be 'interactive' or 'skip'")
        return cls(
            database=Path(
                os.getenv("BOOKWYRM_DATABASE", values.get("database", str(cls.database)))
            ).expanduser(),
            output_directory=Path(output).expanduser(),
            preferred_formats=formats,
            enabled_sources=tuple(values.get("enabled_sources", cls.enabled_sources)),
            allowed_download_hosts=tuple(
                values.get("allowed_download_hosts", cls.allowed_download_hosts)
            ),
            request_timeout=float(values.get("request_timeout", cls.request_timeout)),
            retry_count=max(0, int(values.get("retry_count", cls.retry_count))),
            max_download_bytes=max(
                1, int(values.get("max_download_bytes", cls.max_download_bytes))
            ),
            download_concurrency=max(
                1, int(values.get("download_concurrency", cls.download_concurrency))
            ),
            source_concurrency=max(
                1, int(values.get("source_concurrency", cls.source_concurrency))
            ),
            auto_match_threshold=float(
                values.get("auto_match_threshold", cls.auto_match_threshold)
            ),
            approval_mode=approval_mode,
        )

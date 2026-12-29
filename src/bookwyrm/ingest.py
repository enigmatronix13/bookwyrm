"""Streaming readers for text, CSV, and JSON reading lists."""

from __future__ import annotations

import csv
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import ijson
from pydantic import ValidationError

from .models import BookInput


def parse_file(path: Path) -> Iterator[BookInput]:
    """Yield validated entries; malformed rows report their source location."""
    suffix = path.suffix.casefold()
    try:
        if suffix == ".csv":
            with path.open(encoding="utf-8-sig", newline="") as handle:
                for line, row in enumerate(csv.DictReader(handle), start=2):
                    yield _parse_row(row, f"{path}:{line}")
        elif suffix == ".json":
            mode = _json_mode(path)
            with path.open("rb") as handle:
                rows = ijson.items(handle, mode)
                for index, row in enumerate(rows, start=1):
                    yield _parse_row(row, f"{path}:item {index}")
        else:
            with path.open(encoding="utf-8") as handle:
                for line, text in enumerate(handle, start=1):
                    text = text.strip()
                    if not text or text.startswith("#"):
                        continue
                    if " - " in text:
                        title, separator, author = text.partition(" - ")
                    else:
                        title, separator, author = text.partition(",")
                    yield _parse_row(
                        {"title": title, "author": author if separator else None}, f"{path}:{line}"
                    )
    except (OSError, ijson.JSONError) as exc:
        raise ValueError(f"Could not read {path}: {exc}") from exc


def _json_mode(path: Path) -> str:
    """Select a streaming JSON array prefix without materializing its records."""
    with path.open("rb") as handle:
        events = iter(ijson.parse(handle))
        try:
            _, event, _ = next(events)
        except StopIteration as exc:
            raise ValueError(f"{path}: JSON input is empty") from exc
        if event == "start_array":
            return "item"
        if event != "start_map":
            raise ValueError(f"{path}: JSON must contain an object or an array of book objects")
        for prefix, event, value in events:
            if prefix == "" and event == "map_key" and value == "books":
                try:
                    books_prefix, books_event, _ = next(events)
                except StopIteration:
                    raise ValueError(f"{path}: JSON field 'books' has no value") from None
                if books_prefix != "books" or books_event != "start_array":
                    raise ValueError(f"{path}: JSON field 'books' must be an array")
                return "books.item"
        return ""


def _parse_row(row: Any, location: str) -> BookInput:
    if not isinstance(row, dict):
        raise ValueError(f"{location}: expected a book object")
    try:
        return BookInput.model_validate(
            {k: v for k, v in row.items() if k in BookInput.model_fields}
        )
    except ValidationError as exc:
        raise ValueError(f"{location}: {exc.errors()[0]['msg']}") from exc

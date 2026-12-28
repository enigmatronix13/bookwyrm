"""Streaming readers for text, CSV, and JSON reading lists."""

from __future__ import annotations

import csv
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .models import BookInput


def parse_file(path: Path) -> Iterator[BookInput]:
    """Stream plain-text blocks or CSV rows with an optional author."""
    suffix = path.suffix.casefold()
    try:
        if suffix == ".csv":
            with path.open(encoding="utf-8-sig", newline="") as handle:
                for line, row in enumerate(csv.DictReader(handle), start=2):
                    yield _parse_row(row, f"{path}:{line}")
        elif suffix in {".txt", ""}:
            with path.open(encoding="utf-8-sig") as handle:
                block: list[tuple[int, str]] = []
                for line, text in enumerate(handle, start=1):
                    text = text.strip()
                    if not text:
                        yield from _plain_block(block, path)
                        block.clear()
                        continue
                    if "," in text:
                        yield from _plain_block(block, path)
                        block.clear()
                        title, _, author = text.partition(",")
                        yield _parse_row(
                            {"title": title, "author": author or None}, f"{path}:{line}"
                        )
                        continue
                    block.append((line, text))
                    # Keep memory bounded if an input has no blank separators.
                    if len(block) > 2:
                        for block_line, title in block:
                            yield _parse_row({"title": title}, f"{path}:{block_line}")
                        block.clear()
                yield from _plain_block(block, path)
        else:
            raise ValueError(f"Unsupported input format {suffix!r}; use .txt or .csv")
    except OSError as exc:
        raise ValueError(f"Could not read {path}: {exc}") from exc


def _plain_block(block: list[tuple[int, str]], path: Path) -> Iterator[BookInput]:
    if not block:
        return
    if len(block) == 2:
        yield _parse_row({"title": block[0][1], "author": block[1][1]}, f"{path}:{block[0][0]}")
    else:
        for line, title in block:
            yield _parse_row({"title": title}, f"{path}:{line}")


def _parse_row(row: Any, location: str) -> BookInput:
    if not isinstance(row, dict):
        raise ValueError(f"{location}: expected a book object")
    try:
        return BookInput.model_validate(
            {k: v for k, v in row.items() if k in BookInput.model_fields}
        )
    except ValidationError as exc:
        raise ValueError(f"{location}: {exc.errors()[0]['msg']}") from exc

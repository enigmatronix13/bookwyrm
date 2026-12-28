"""One-command book-list discovery, safe selection, acquisition, and CSV reporting."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import os
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

import httpx

from .config import Settings
from .database import Edition, Library
from .downloads import DownloadError, DownloadManager
from .matching import Match, rank
from .models import AccessStatus, BookInput, EditionCandidate, normalize_text
from .sources import Source, SourceRegistry


@dataclass(frozen=True)
class RunResult:
    title: str
    author: str | None
    status: str
    reason: str = ""
    source: str = ""
    edition_id: str = ""
    format: str = ""
    path: str = ""
    sha256: str = ""
    size_bytes: int = 0
    speed_bps: float = 0.0
    attempts: int = 0


ChooseMatch = Callable[[BookInput, list[Match]], Match | None]
StatusCallback = Callable[[str, str, bool], None]


class BatchRunner:
    def __init__(
        self,
        library: Library,
        settings: Settings,
        sources: list[Source] | None = None,
    ) -> None:
        self.library = library
        self.settings = settings
        registry = SourceRegistry(sources, settings.request_timeout)
        self.sources = [
            source for source in registry.all() if source.name in settings.enabled_sources
        ]
        self.source_semaphore = asyncio.Semaphore(settings.source_concurrency)
        self.download_semaphore = asyncio.Semaphore(settings.download_concurrency)

    async def run(
        self,
        books: Iterable[BookInput],
        *,
        choose_match: ChooseMatch | None = None,
        resume: bool = True,
        on_status: StatusCallback | None = None,
    ) -> list[RunResult]:
        """Discover serially for useful per-book updates, then download concurrently."""
        input_books = list(books)
        input_positions: dict[str, list[int]] = {}
        for index, book in enumerate(input_books):
            input_positions.setdefault(item_key(book), []).append(index)
        seen: set[str] = set()
        results: list[RunResult] = []
        queued: list[tuple[BookInput, str, Edition, str, str, str]] = []
        for book in input_books:
            key = item_key(book)
            if key in seen:
                results.append(
                    RunResult(book.title, book.author, "duplicate_input", "Repeated in input file")
                )
                if on_status:
                    on_status(book.title, "duplicate input", True)
                continue
            seen.add(key)
            prior = self.library.get_run_item(key)
            if (
                resume
                and prior
                and prior.status in {"downloaded", "duplicate"}
                and _valid_previous_download(prior.path, prior.sha256)
            ):
                results.append(
                    RunResult(
                        book.title,
                        book.author,
                        "already_downloaded",
                        "Resumed from download history",
                        prior.source or "",
                        prior.edition_id or "",
                        prior.format or "",
                        prior.path or "",
                        prior.sha256 or "",
                        prior.size_bytes,
                        prior.speed_bps,
                        prior.attempts,
                    )
                )
                if on_status:
                    on_status(book.title, "already downloaded", True)
                continue

            stored_book, _ = self.library.add(book)
            self.library.set_run_item(key, book.title, book.author, "searching")
            if on_status:
                on_status(book.title, "searching sources", False)
            candidates, errors = await self._discover(book)
            if not candidates:
                reason = "; ".join(errors) if errors else "No catalogue results"
                status = (
                    "sources_failed" if errors and len(errors) == len(self.sources) else "no_match"
                )
                self.library.set_run_item(key, book.title, book.author, status, reason=reason)
                results.append(RunResult(book.title, book.author, status, reason))
                if on_status:
                    on_status(book.title, status.replace("_", " "), True)
                continue

            matches = rank(book, candidates)
            top_score = matches[0].score if matches else 0.0
            saved: list[tuple[Match, Edition]] = []
            for match in matches:
                confidence = (
                    "ambiguous"
                    if len(matches) > 1 and top_score - match.score < 5
                    else match.confidence
                )
                edition = self.library.save_candidate(
                    stored_book.id,
                    match.candidate,
                    match.score,
                    confidence,
                    list(match.reasons),
                )
                saved.append((match, edition))
            eligible: list[tuple[Match, Edition, str]] = []
            source_warning = (
                f"Some catalogue searches failed: {'; '.join(errors)}" if errors else ""
            )
            with_file_link: list[Match] = []
            for match, edition in saved:
                fmt = next(
                    (
                        preferred
                        for preferred in self.settings.preferred_formats
                        if match.candidate.download_links.get(preferred)
                    ),
                    None,
                )
                if fmt:
                    with_file_link.append(match)
                if match.candidate.access not in {
                    AccessStatus.PUBLIC_DOMAIN,
                    AccessStatus.OPEN_ACCESS,
                }:
                    continue
                if not match.candidate.license:
                    continue
                if fmt:
                    eligible.append((match, edition, fmt))
            if not eligible:
                reason = _no_eligible_reason(matches)
                if source_warning:
                    reason = f"{reason}; {source_warning}"
                self.library.set_run_item(
                    key, book.title, book.author, "not_eligible", reason=reason
                )
                results.append(RunResult(book.title, book.author, "not_eligible", reason))
                if on_status:
                    on_status(book.title, "no eligible file", True)
                continue

            eligible.sort(key=lambda row: row[0].score, reverse=True)
            selected = eligible[0]
            close_eligible = [row for row in eligible if selected[0].score - row[0].score < 5]
            top_with_link = with_file_link[0] if with_file_link else None
            exact_top_is_eligible = (
                top_with_link is not None
                and top_with_link.candidate.source == selected[0].candidate.source
                and top_with_link.candidate.source_id == selected[0].candidate.source_id
            )
            auto_accept = (
                selected[0].confidence == "high"
                and selected[0].score >= self.settings.auto_match_threshold
                and len(close_eligible) == 1
                and exact_top_is_eligible
            )
            if not auto_accept:
                choices = [row[0] for row in eligible]
                selected_match = choose_match(book, choices) if choose_match else None
                if selected_match is None:
                    reason = "Ambiguous eligible editions need approval"
                    if source_warning:
                        reason = f"{reason}; {source_warning}"
                    self.library.set_run_item(
                        key, book.title, book.author, "approval_required", reason=reason
                    )
                    results.append(RunResult(book.title, book.author, "approval_required", reason))
                    if on_status:
                        on_status(book.title, "approval required", True)
                    continue
                selected = next(
                    row for row in eligible if row[0].candidate == selected_match.candidate
                )

            match, edition, fmt = selected
            self.library.set_run_item(
                key,
                book.title,
                book.author,
                "queued",
                source=match.candidate.source,
                edition_id=edition.id,
                fmt=fmt,
            )
            queued.append((book, key, edition, fmt, match.candidate.source, source_warning))

        async def acquire_one(row: tuple[BookInput, str, Edition, str, str, str]) -> RunResult:
            book, key, edition, fmt, source, source_warning = row
            async with self.download_semaphore:
                job = self.library.get_run_item(key)
                attempts = (job.attempts if job else 0) + 1
                self.library.set_run_item(
                    key,
                    book.title,
                    book.author,
                    "downloading",
                    source=source,
                    edition_id=edition.id,
                    fmt=fmt,
                    increment_attempts=True,
                )
                if on_status:
                    on_status(book.title, "downloading", False)
                started = monotonic()
                try:
                    acquisition = await DownloadManager(
                        self.library,
                        self.settings.output_directory,
                        self.settings.max_download_bytes,
                        self.settings.retry_count,
                        self.settings.allowed_download_hosts,
                    ).acquire(edition, fmt, approved=True)
                    elapsed = max(monotonic() - started, 0.001)
                    speed = acquisition.size_bytes / elapsed
                    duplicate = acquisition.edition_id != edition.id
                    status = "duplicate" if duplicate else "downloaded"
                    reason = "Identical file already stored" if duplicate else ""
                    if source_warning:
                        reason = f"{reason}; {source_warning}" if reason else source_warning
                    self.library.set_run_item(
                        key,
                        book.title,
                        book.author,
                        status,
                        source=source,
                        edition_id=edition.id,
                        fmt=fmt,
                        path=acquisition.path,
                        sha256=acquisition.sha256,
                        size_bytes=acquisition.size_bytes,
                        speed_bps=speed,
                    )
                    result = RunResult(
                        book.title,
                        book.author,
                        status,
                        reason,
                        source,
                        edition.id,
                        fmt,
                        acquisition.path,
                        acquisition.sha256,
                        acquisition.size_bytes,
                        speed,
                        attempts,
                    )
                except (DownloadError, httpx.HTTPError, OSError) as exc:
                    reason = str(exc)
                    if source_warning:
                        reason = f"{reason}; {source_warning}"
                    self.library.set_run_item(
                        key,
                        book.title,
                        book.author,
                        "failed",
                        reason=reason,
                        source=source,
                        edition_id=edition.id,
                        fmt=fmt,
                    )
                    result = RunResult(
                        book.title,
                        book.author,
                        "failed",
                        reason,
                        source,
                        edition.id,
                        fmt,
                        attempts=attempts,
                    )
                if on_status:
                    on_status(book.title, result.status, True)
                return result

        if queued:
            results.extend(await asyncio.gather(*(acquire_one(row) for row in queued)))
        grouped: dict[str, list[RunResult]] = {}
        for result in results:
            key = item_key(BookInput(title=result.title, author=result.author))
            grouped.setdefault(key, []).append(result)
        ordered: list[tuple[int, RunResult]] = []
        for key, group in grouped.items():
            group.sort(key=lambda result: result.status == "duplicate_input")
            ordered.extend(zip(input_positions.get(key, []), group, strict=False))
        return [result for _, result in sorted(ordered, key=lambda row: row[0])]

    async def _discover(self, book: BookInput) -> tuple[list[EditionCandidate], list[str]]:
        async def search_one(source: Source) -> tuple[list[EditionCandidate], str | None]:
            async with self.source_semaphore:
                try:
                    return await source.search(book), None
                except Exception as exc:
                    return [], f"{source.name}: {exc}"

        rows = await asyncio.gather(*(search_one(source) for source in self.sources))
        candidates = [candidate for found, _ in rows for candidate in found]
        errors = [error for _, error in rows if error]
        return candidates, errors


def item_key(book: BookInput) -> str:
    value = f"{normalize_text(book.title)}\n{normalize_text(book.author)}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def write_report(path: Path, results: list[RunResult]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = [
        "title",
        "author",
        "status",
        "reason",
        "source",
        "edition_id",
        "format",
        "path",
        "sha256",
        "size_bytes",
        "speed_bps",
        "attempts",
    ]
    descriptor, temp_name = tempfile.mkstemp(
        prefix=".bookwyrm-report-", suffix=".csv", dir=path.parent
    )
    os.close(descriptor)
    temp_path = Path(temp_name)
    try:
        with temp_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            for result in results:
                writer.writerow({column: getattr(result, column) for column in columns})
        temp_path.replace(path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def _valid_previous_download(path: str | None, digest: str | None) -> bool:
    if not path or not digest or not Path(path).is_file():
        return False
    hasher = hashlib.sha256()
    try:
        with Path(path).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(chunk)
    except OSError:
        return False
    return hasher.hexdigest() == digest


def _no_eligible_reason(matches: list[Match]) -> str:
    if not matches:
        return "No catalogue results"
    access = sorted({match.candidate.access.value for match in matches})
    return (
        "No listed EPUB/PDF with explicit public-domain or open-access rights; results: "
        + ", ".join(access)
    )

"""Command line for ingestion, discovery, approved acquisition, and library management."""

from __future__ import annotations

import asyncio
import csv
from pathlib import Path
from typing import Annotated
from urllib.parse import urlparse

import httpx
import typer
from lxml import etree
from rich.console import Console
from rich.table import Table

from .config import Settings
from .database import Library
from .downloads import DownloadError, DownloadManager, validate_file
from .ingest import parse_file
from .matching import rank
from .metadata import extract_metadata
from .models import BookInput, EditionCandidate
from .sources import SOURCE_CATALOG, Source, SourceRegistry

app = typer.Typer(no_args_is_help=True, help="Discover and manage a lawful digital book library.")
sources_app = typer.Typer(no_args_is_help=True, help="Inspect configured catalogue adapters.")
config_app = typer.Typer(no_args_is_help=True, help="Inspect Bookwyrm configuration.")
metadata_app = typer.Typer(no_args_is_help=True, help="Inspect and extract bibliographic metadata.")
app.add_typer(sources_app, name="sources")
app.add_typer(config_app, name="config")
app.add_typer(metadata_app, name="metadata")
console = Console()
VERSION = "0.1.0"


def _library() -> Library:
    return Library(Settings.load().database)


@app.command()
def run(
    file: Path,
    sources: Path | None = None,
    output: Path | None = None,
    fmt: Annotated[str, typer.Option("--format")] = "both",
) -> None:
    """Search a list of books and offer eligible matches for download."""
    if not file.is_file():
        raise typer.BadParameter(f"Input file does not exist: {file}")
    if fmt not in {"epub", "pdf", "both"}:
        raise typer.BadParameter("--format must be epub, pdf, or both")
    settings = Settings.load()
    if output is not None:
        settings = settings.__class__(**{**settings.__dict__, "library": output.expanduser()})
    allowed = set(settings.enabled_sources)
    if sources:
        if not sources.is_file():
            raise typer.BadParameter(f"Source file does not exist: {sources}")
        requested = {
            line.strip() for line in sources.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        known_names = {source.name for source in SourceRegistry().all()}
        url_names = {
            urlparse(url).hostname: key for key, (_, url, _) in SOURCE_CATALOG.items()
        }
        selected: set[str] = set()
        unknown: set[str] = set()
        for entry in requested:
            if entry in known_names:
                selected.add(entry)
                continue
            host = urlparse(entry if "://" in entry else f"https://{entry}").hostname
            source_name = url_names.get(host)
            if source_name in known_names:
                selected.add(source_name)
            else:
                unknown.add(entry)
        if unknown:
            console.print(f"[yellow]No enabled search adapter for:[/yellow] {', '.join(sorted(unknown))}")
        allowed &= selected
    items = list(parse_file(file))
    console.print("[bold cyan]Bookwyrm[/bold cyan] v" + VERSION + " — batch discovery")
    console.print(f"Enabled adapters: {', '.join(sorted(allowed)) or 'none'}")
    counts = {"downloaded": 0, "present": 0, "unavailable": 0, "failed": 0}
    library = _library()
    for index, request in enumerate(items, 1):
        console.print(f"\n[bold]{index}/{len(items)} Searching:[/bold] {request.title}")
        try:
            if not allowed:
                counts["unavailable"] += 1
                console.print("[yellow]No enabled source adapters to search.[/yellow]")
                continue
            discover(request.title, request.author, request.isbn, source_names=allowed)
            book = next((item for item in library.list() if item.title == request.title), None)
            editions = library.editions(book.id) if book else []
            choices = [
                edition for edition in editions
                if edition.source in allowed
                and edition.access in {"public_domain", "open_access"}
                and edition.license
                and any(key in edition.download_links for key in (("epub", "pdf") if fmt == "both" else (fmt,)))
            ]
            if not choices:
                counts["unavailable"] += 1
                console.print("[yellow]No eligible downloadable match.[/yellow]")
                continue
            edition = choices[0]
            formats = [key for key in (("epub", "pdf") if fmt == "both" else (fmt,)) if key in edition.download_links]
            console.print(f"Best eligible match: {edition.title} — {edition.source} ({', '.join(formats)})")
            if not typer.confirm("Download this match?", default=False):
                counts["unavailable"] += 1
                continue
            manager = DownloadManager(library, settings.library, settings.max_download_bytes,
                                      settings.retry_count, settings.allowed_download_hosts)
            for file_format in formats:
                try:
                    result = asyncio.run(manager.acquire(edition, file_format, approved=True))
                    counts["downloaded"] += 1
                    console.print(f"[green]Saved[/green] {result.path}")
                except DownloadError as exc:
                    counts["failed"] += 1
                    console.print(f"[red]Download failed:[/red] {exc}")
        except (ValueError, httpx.HTTPError, OSError) as exc:
            counts["failed"] += 1
            console.print(f"[red]Book failed:[/red] {exc}")
        except typer.Exit:
            counts["failed"] += 1
            console.print("[red]Book failed:[/red] all selected sources were unavailable")
    console.print("\n[bold]BOOKWYRM COMPLETE[/bold]")
    console.print(f"Books requested: {len(items)} | Downloaded: {counts['downloaded']} | Already present: {counts['present']} | No eligible match: {counts['unavailable']} | Failed: {counts['failed']}")
    console.print(f"Output: {settings.library}")


@app.command()
def add(file: Path) -> None:
    """Import titles from CSV, JSON, or plain text into the local library."""
    if not file.is_file():
        raise typer.BadParameter(f"Input file does not exist: {file}")
    library = _library()
    added = skipped = 0
    for item in parse_file(file):
        _, created = library.add(item)
        added += int(created)
        skipped += int(not created)
    console.print(f"Added [green]{added}[/green]; skipped duplicates: {skipped}.")


@app.command()
def search(query: str) -> None:
    """Search the local collection by title, author, or ISBN."""
    table = Table("ID", "Title", "Author", "ISBN", "Editions")
    library = _library()
    for book in library.search(query):
        table.add_row(
            book.id,
            book.title,
            book.author or "",
            book.isbn or "",
            str(len(library.editions(book.id))),
        )
    console.print(table)


@app.command("library")
def library_list() -> None:
    """List books and matched edition counts."""
    table = Table("ID", "Title", "Author", "ISBN", "Editions")
    library = _library()
    for book in library.list():
        table.add_row(
            book.id,
            book.title,
            book.author or "",
            book.isbn or "",
            str(len(library.editions(book.id))),
        )
    console.print(table)


@app.command()
def discover(
    title: str,
    author: str | None = None,
    isbn: str | None = None,
    source_names: Annotated[set[str] | None, typer.Option(hidden=True)] = None,
) -> None:
    """Search enabled public catalogues, rank editions, and persist provenance."""
    request = BookInput(title=title, author=author, isbn=isbn)
    settings = Settings.load()
    library = _library()
    book, _ = library.add(request)
    registry = SourceRegistry(request_timeout=settings.request_timeout)
    selected_sources = set(settings.enabled_sources)
    if source_names is not None:
        selected_sources &= source_names
    enabled = [source for source in registry.all() if source.name in selected_sources]

    async def run() -> None:
        async def search_one(
            source: Source,
        ) -> tuple[Source, list[EditionCandidate], str | None]:
            try:
                return source, await source.search(request), None
            except (httpx.HTTPError, etree.XMLSyntaxError, ValueError) as exc:
                return source, [], str(exc)

        results = await asyncio.gather(*(search_one(source) for source in enabled))
        candidates = []
        failures = 0
        for source, found, error in results:
            if error:
                failures += 1
                console.print(f"[yellow]{source.name} unavailable:[/yellow] {error}")
            candidates.extend(found)
        if failures == len(enabled) and not candidates:
            raise typer.Exit(code=1)
        ranked = rank(request, candidates)
        # Close candidates receive an ambiguous label; users must select the precise record.
        top_score = ranked[0].score if ranked else 0
        table = Table(
            "Edition ID", "Score", "Confidence", "Title", "Authors", "Source", "Access", "Formats"
        )
        for match in ranked:
            confidence = (
                "ambiguous" if top_score - match.score < 5 and len(ranked) > 1 else match.confidence
            )
            edition = library.save_candidate(
                book.id, match.candidate, match.score, confidence, list(match.reasons)
            )
            table.add_row(
                edition.id,
                str(match.score),
                confidence,
                match.candidate.title,
                ", ".join(match.candidate.authors),
                match.candidate.source,
                match.candidate.access.value,
                ", ".join(match.candidate.formats),
            )
        console.print(f"Book ID: {book.id}")
        console.print(table)
        console.print("Review source access terms. No files are downloaded by discovery.")

    asyncio.run(run())


@app.command()
def download(
    edition_id: str,
    fmt: Annotated[str, typer.Option("--format", help="Permitted format, such as epub or pdf")],
    approve: Annotated[
        bool, typer.Option("--approve", help="Confirm this eligible acquisition")
    ] = False,
) -> None:
    """Acquire an eligible catalogue file after explicit user approval."""
    settings = Settings.load()
    library = _library()
    edition = library.get_edition(edition_id)
    if edition is None:
        raise typer.BadParameter(f"Unknown edition ID: {edition_id}")
    try:
        acquisition = asyncio.run(
            DownloadManager(
                library,
                settings.library,
                settings.max_download_bytes,
                settings.retry_count,
                settings.allowed_download_hosts,
            ).acquire(edition, fmt, approve)
        )
    except (DownloadError, httpx.HTTPError) as exc:
        console.print(f"[red]Acquisition failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(f"Saved and validated {acquisition.path} ({acquisition.size_bytes} bytes)")


@app.command()
def status() -> None:
    """Show acquisition history and whether stored files remain present."""
    table = Table("Acquisition", "Format", "Bytes", "File status", "Path")
    for item in _library().acquisitions():
        table.add_row(
            item.id,
            item.format,
            str(item.size_bytes),
            "present" if Path(item.path).is_file() else "missing",
            item.path,
        )
    console.print(table)


@app.command()
def verify() -> None:
    """Recheck stored file integrity and report missing or corrupt acquisitions."""
    library = _library()
    failed = 0
    table = Table("Acquisition", "Result", "Path")
    for item in library.acquisitions():
        path = Path(item.path)
        try:
            if not path.is_file():
                raise DownloadError("file is missing")
            import hashlib

            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest != item.sha256:
                raise DownloadError("SHA-256 changed")
            validate_file(path, item.format)
            outcome = "valid"
        except (DownloadError, OSError) as exc:
            failed += 1
            outcome = f"invalid: {exc}"
        table.add_row(item.id, outcome, str(path))
    console.print(table)
    if failed:
        raise typer.Exit(code=1)


@app.command()
def export(output: Annotated[Path, typer.Argument(help="CSV output path")]) -> None:
    """Export the local collection to CSV."""
    with output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "title", "author", "isbn", "language", "publication_year"])
        for book in _library().list():
            writer.writerow([book.id, book.title, book.author, book.isbn, book.language, book.year])
    console.print(f"Exported library to {output}")


@app.command()
def stats() -> None:
    """Show basic collection and storage statistics."""
    library = _library()
    books = library.list()
    acquisitions = library.acquisitions()
    total_bytes = sum(item.size_bytes for item in acquisitions)
    console.print(
        f"Books: {len(books)} | Acquisitions: {len(acquisitions)} | Stored bytes: {total_bytes}"
    )


@sources_app.command("list")
def sources_list() -> None:
    """List source registry entries, adapter support, and status."""
    table = Table("Source", "Website", "Status", "Enabled")
    enabled = set(Settings.load().enabled_sources)
    adapters = {source.name for source in SourceRegistry(request_timeout=Settings.load().request_timeout).all()}
    for key, (name, url, status) in SOURCE_CATALOG.items():
        detail = status if key in adapters else status + "; no adapter"
        table.add_row(name, url, detail, "yes" if key in enabled else "no")
    console.print(table)


@sources_app.command("check")
def sources_check() -> None:
    """Make a bounded public-catalogue connectivity request to each enabled source."""
    request = BookInput(title="Pride and Prejudice", author="Jane Austen")

    async def run() -> int:
        failed = 0
        for source in SourceRegistry(request_timeout=Settings.load().request_timeout).all():
            if source.name not in Settings.load().enabled_sources:
                continue
            try:
                results = await source.search(request)
                console.print(f"[green]{source.name}[/green]: reachable ({len(results)} results)")
            except (httpx.HTTPError, etree.XMLSyntaxError, ValueError) as exc:
                failed += 1
                console.print(f"[red]{source.name}[/red]: {exc}")
        return failed

    if asyncio.run(run()):
        raise typer.Exit(code=1)


@metadata_app.command("show")
def metadata_show(book_id: str) -> None:
    """Show stored metadata observations and their providers."""
    observations = _library().metadata_for(book_id)
    if not observations:
        raise typer.BadParameter("No metadata observations for this book ID")
    for item in observations:
        console.print(f"[bold]{item.source}[/bold] {item.observed_at.isoformat()}")
        console.print_json(data=item.payload)


@metadata_app.command("extract")
def metadata_extract(acquisition_id: str) -> None:
    """Extract local EPUB/PDF metadata and fill only blank user fields."""
    library = _library()
    acquisition = library.get_acquisition(acquisition_id)
    if acquisition is None:
        raise typer.BadParameter(f"Unknown acquisition ID: {acquisition_id}")
    path = Path(acquisition.path)
    if not path.is_file():
        raise typer.BadParameter("Acquired file is missing")
    try:
        validate_file(path, acquisition.format)
    except DownloadError as exc:
        raise typer.BadParameter(f"Acquired file failed validation: {exc}") from exc
    extracted = extract_metadata(path, acquisition.format)
    edition = library.get_edition(acquisition.edition_id)
    if edition is None:
        raise typer.BadParameter("Acquisition refers to a missing edition")
    library.apply_extracted_metadata(
        edition.book_id,
        extracted.source,
        {
            "title": extracted.title,
            "authors": list(extracted.authors),
            "author": extracted.authors[0] if extracted.authors else None,
            "identifiers": list(extracted.identifiers),
            "publisher": extracted.publisher,
            "language": extracted.language,
            "description": extracted.description,
            "subjects": list(extracted.subjects),
        },
    )
    console.print(f"Extracted metadata from {path}; original user metadata was preserved.")


@config_app.command("show")
def config_show() -> None:
    """Display effective non-secret settings."""
    settings = Settings.load()
    console.print(
        f"Database: {settings.database}\nLibrary: {settings.library}\n"
        f"Timeout: {settings.request_timeout}s\nRetries: {settings.retry_count}\n"
        f"Max download bytes: {settings.max_download_bytes}\n"
        f"Allowed download hosts: {', '.join(settings.allowed_download_hosts)}\n"
        f"Preferred formats: {', '.join(settings.preferred_formats)}\n"
        f"Enabled sources: {', '.join(settings.enabled_sources)}\n"
        f"Automatic match threshold: {settings.auto_match_threshold}"
    )


if __name__ == "__main__":
    app()

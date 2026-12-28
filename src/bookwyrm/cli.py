"""The Bookwyrm batch downloader command line."""

from __future__ import annotations

import asyncio
import hashlib
import sys
from dataclasses import replace
from pathlib import Path
from typing import Annotated

import httpx
import typer
from lxml import etree
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

from .config import Settings
from .database import Library
from .downloads import DownloadError, validate_file
from .ingest import parse_file
from .matching import Match
from .models import BookInput
from .sources import SourceRegistry
from .workflow import BatchRunner, RunResult, write_report

app = typer.Typer(
    no_args_is_help=True,
    help="Find and download eligible digital editions from a book list.",
)
sources_app = typer.Typer(no_args_is_help=True, help="Check catalogue source connectivity.")
config_app = typer.Typer(no_args_is_help=True, help="Show batch downloader settings.")
app.add_typer(sources_app, name="sources")
app.add_typer(config_app, name="config")
console = Console()


@app.command()
def run(
    file: Annotated[Path, typer.Argument(help="A plain text or CSV book list")],
    output: Annotated[
        Path | None, typer.Option("--output", help="Output directory override")
    ] = None,
    fmt: Annotated[
        str | None, typer.Option("--format", help="Preferred format: epub or pdf")
    ] = None,
    approval: Annotated[
        str | None,
        typer.Option("--approval", help="Ambiguous match handling: interactive or skip"),
    ] = None,
    resume: Annotated[
        bool, typer.Option("--resume/--fresh", help="Reuse valid prior downloads")
    ] = True,
) -> None:
    """Search a list, download eligible matches, and write report.csv."""
    if not file.is_file():
        raise typer.BadParameter(f"Book list does not exist: {file}")
    try:
        books = list(parse_file(file))
    except ValueError as exc:
        console.print(f"[red]Could not read book list:[/red] {exc}")
        raise typer.Exit(code=2) from exc
    if not books:
        console.print("Book list is empty.")
        raise typer.Exit(code=2)

    settings = Settings.load()
    if fmt:
        normalized_format = fmt.casefold().lstrip(".")
        if normalized_format not in {"epub", "pdf"}:
            raise typer.BadParameter("--format must be epub or pdf")
        settings = replace(settings, preferred_formats=(normalized_format,))
    if output:
        settings = replace(settings, output_directory=output.expanduser())
    if approval:
        approval = approval.casefold()
        if approval not in {"interactive", "skip"}:
            raise typer.BadParameter("--approval must be interactive or skip")
        settings = replace(settings, approval_mode=approval)

    library = Library(settings.database)
    runner = BatchRunner(library, settings)
    with Progress(
        SpinnerColumn(),
        TextColumn("{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task_id = progress.add_task("Starting Bookwyrm", total=len(books))

        def on_status(title: str, status: str, done: bool) -> None:
            progress.update(task_id, description=f"{title}: {status}")
            if done:
                progress.advance(task_id)

        choose_match = _interactive_match if settings.approval_mode == "interactive" else None
        results = asyncio.run(
            runner.run(books, choose_match=choose_match, resume=resume, on_status=on_status)
        )

    report_path = settings.output_directory / "report.csv"
    write_report(report_path, results)
    _print_summary(results, report_path)
    unsuccessful = {"failed", "sources_failed", "no_match", "not_eligible", "approval_required"}
    if any(result.status in unsuccessful for result in results):
        raise typer.Exit(code=1)


def _interactive_match(book: BookInput, matches: list[Match]) -> Match | None:
    if not sys.stdin.isatty():
        return None
    console.print(f"[bold]Choose an edition for {book.title}[/bold]")
    table = Table("#", "Score", "Title", "Authors", "Source", "Access", "Formats", "Record")
    for index, match in enumerate(matches, start=1):
        candidate = match.candidate
        table.add_row(
            str(index),
            str(match.score),
            candidate.title,
            ", ".join(candidate.authors),
            candidate.source,
            candidate.access.value,
            ", ".join(candidate.formats),
            candidate.url or "",
        )
    console.print(table)
    try:
        choice = int(typer.prompt("Choose a number (0 skips this book)", default="0"))
    except (ValueError, typer.Abort):
        return None
    return matches[choice - 1] if 1 <= choice <= len(matches) else None


def _print_summary(results: list[RunResult], report_path: Path) -> None:
    table = Table("Book", "Status", "Source", "Format", "Speed", "Details")
    for result in results:
        speed = f"{result.speed_bps / (1024 * 1024):.2f} MiB/s" if result.speed_bps else ""
        detail = result.path or result.reason
        table.add_row(result.title, result.status, result.source, result.format, speed, detail)
    console.print(table)
    counts: dict[str, int] = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    console.print(
        "Summary: " + ", ".join(f"{status}={count}" for status, count in sorted(counts.items()))
    )
    console.print(f"Report: {report_path}")


@app.command()
def status() -> None:
    """Show recent per-book run states, including items that can be resumed."""
    table = Table("Book", "Author", "Status", "Attempts", "Reason", "File")
    for item in Library(Settings.load().database).run_items():
        table.add_row(
            item.title,
            item.author or "",
            item.status,
            str(item.attempts),
            item.reason or "",
            item.path or "",
        )
    console.print(table)


@app.command()
def verify() -> None:
    """Recheck output files against saved checksums and EPUB/PDF structure."""
    library = Library(Settings.load().database)
    failed = 0
    table = Table("File", "Result", "Path")
    for record in library.acquisitions():
        path = Path(record.path)
        try:
            if not path.is_file():
                raise DownloadError("file is missing")
            hasher = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    hasher.update(chunk)
            if hasher.hexdigest() != record.sha256:
                raise DownloadError("SHA-256 changed")
            validate_file(path, record.format)
            result = "valid"
        except (DownloadError, OSError) as exc:
            failed += 1
            result = str(exc)
        table.add_row(record.format, result, str(path))
    console.print(table)
    if failed:
        raise typer.Exit(code=1)


@sources_app.command("list")
def sources_list() -> None:
    """List configured adapters; this does not imply live availability."""
    settings = Settings.load()
    table = Table("Source", "Enabled", "Live check")
    for source in SourceRegistry(request_timeout=settings.request_timeout).all():
        table.add_row(
            source.name, "yes" if source.name in settings.enabled_sources else "no", "not checked"
        )
    console.print(table)


@sources_app.command("check")
def sources_check() -> None:
    """Make a live catalogue search request and report observed results or errors."""
    settings = Settings.load()
    request = BookInput(title="Pride and Prejudice", author="Jane Austen")

    async def check() -> list[tuple[str, str]]:
        results = []
        for source in SourceRegistry(request_timeout=settings.request_timeout).all():
            if source.name not in settings.enabled_sources:
                continue
            try:
                found = await source.search(request)
                results.append((source.name, f"responded ({len(found)} catalogue records)"))
            except (httpx.HTTPError, etree.XMLSyntaxError, ValueError) as exc:
                results.append((source.name, f"failed: {exc}"))
        return results

    failed = False
    table = Table("Source", "Observed result")
    for source, result in asyncio.run(check()):
        table.add_row(source, result)
        failed |= result.startswith("failed:")
    console.print(table)
    if failed:
        raise typer.Exit(code=1)


@config_app.command("show")
def config_show() -> None:
    """Show the small set of effective run settings."""
    settings = Settings.load()
    console.print(
        f"Output directory: {settings.output_directory}\n"
        f"Preferred formats: {', '.join(settings.preferred_formats)}\n"
        f"Approval mode: {settings.approval_mode}\n"
        f"Download concurrency: {settings.download_concurrency}\n"
        f"Retry count: {settings.retry_count}\n"
        f"Database: {settings.database}"
    )


if __name__ == "__main__":
    app()

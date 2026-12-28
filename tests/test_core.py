from __future__ import annotations

import sqlite3
from pathlib import Path

import httpx
import pymupdf as fitz
import pytest
import respx
from httpx import Response
from typer.testing import CliRunner

from bookwyrm.cli import app
from bookwyrm.config import Settings
from bookwyrm.database import Library
from bookwyrm.downloads import DownloadError, DownloadManager, validate_file
from bookwyrm.ingest import parse_file
from bookwyrm.matching import rank
from bookwyrm.models import AccessStatus, BookInput, EditionCandidate
from bookwyrm.sources import (
    DOAB,
    Crossref,
    Gutenberg,
    InternetArchive,
    OpenLibrary,
    SourceRegistry,
    StandardEbooks,
)
from bookwyrm.workflow import BatchRunner, write_report


def pdf_bytes(text: str = "Fixture book") -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    payload = document.tobytes()
    document.close()
    return payload


def test_plain_text_blocks_and_inline_authors(tmp_path: Path) -> None:
    path = tmp_path / "books.txt"
    path.write_text(
        "The Bell Jar\nSylvia Plath\n\n"
        "The Secret History, Donna Tartt\n"
        "Norwegian Wood, Haruki Murakami\n",
        encoding="utf-8",
    )
    books = list(parse_file(path))
    assert [(book.title, book.author) for book in books] == [
        ("The Bell Jar", "Sylvia Plath"),
        ("The Secret History", "Donna Tartt"),
        ("Norwegian Wood", "Haruki Murakami"),
    ]


def test_text_title_without_author_and_csv(tmp_path: Path) -> None:
    path = tmp_path / "books.txt"
    path.write_text("A title without an author\n", encoding="utf-8")
    assert list(parse_file(path)) == [BookInput(title="A title without an author")]
    csv_path = tmp_path / "books.csv"
    csv_path.write_text(
        "title,author,isbn\nDune,Frank Herbert,9780441172719\nNo Author,,\n", encoding="utf-8"
    )
    assert list(parse_file(csv_path)) == [
        BookInput(title="Dune", author="Frank Herbert", isbn="9780441172719"),
        BookInput(title="No Author"),
    ]


def test_input_errors_include_path_and_line(tmp_path: Path) -> None:
    path = tmp_path / "bad.csv"
    path.write_text("title,author\n,\n", encoding="utf-8")
    with pytest.raises(ValueError, match="bad.csv:2"):
        list(parse_file(path))
    path = tmp_path / "books.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported input format"):
        list(parse_file(path))


def test_settings_overrides_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        '[bookwyrm]\noutput_directory="./out"\npreferred_formats=["pdf"]\n'
        'enabled_sources=["gutenberg"]\napproval_mode="skip"\n',
        encoding="utf-8",
    )
    settings = Settings.load(config)
    assert settings.output_directory == Path("./out").expanduser()
    assert settings.preferred_formats == ("pdf",)
    assert settings.enabled_sources == ("gutenberg",)
    assert settings.approval_mode == "skip"
    monkeypatch.setenv("BOOKWYRM_DATABASE", str(tmp_path / "selected.sqlite"))
    assert Settings.load(config).database == tmp_path / "selected.sqlite"


def test_library_deduplicates_requests_and_keeps_distinct_authors(tmp_path: Path) -> None:
    library = Library(tmp_path / "books.sqlite")
    first, inserted = library.add(
        BookInput(title="The Left Hand of Darkness", author="Ursula Le Guin")
    )
    duplicate, inserted_again = library.add(
        BookInput(title=" the left-hand of darkness ", author="URSULA LE GUIN")
    )
    other, other_inserted = library.add(BookInput(title="The Left Hand of Darkness"))
    assert inserted and not inserted_again and other_inserted
    assert first.id == duplicate.id
    assert first.id != other.id


def test_existing_sqlite_book_schema_still_accepts_new_run_state(tmp_path: Path) -> None:
    database = tmp_path / "legacy.sqlite"
    connection = sqlite3.connect(database)
    connection.execute(
        "CREATE TABLE books ("
        "id VARCHAR(36) PRIMARY KEY, title VARCHAR(1000) NOT NULL, "
        "author VARCHAR(500), isbn VARCHAR(20), language VARCHAR(35), year INTEGER, "
        "publisher VARCHAR(500), description TEXT, subjects JSON NOT NULL, series VARCHAR(500), "
        "edition_label VARCHAR(300), preferred_format VARCHAR(20), notes TEXT, "
        "title_key VARCHAR(1000) NOT NULL, author_key VARCHAR(500) NOT NULL)"
    )
    connection.commit()
    connection.close()
    library = Library(database)
    book, inserted = library.add(BookInput(title="A saved book"))
    library.set_run_item("a" * 64, book.title, None, "failed", reason="Try again")
    assert inserted
    assert library.get_run_item("a" * 64).reason == "Try again"


def test_rank_explains_exact_match() -> None:
    request = BookInput(title="Dune", author="Frank Herbert", isbn="9780441172719")
    candidate = EditionCandidate(
        source="test", source_id="1", title="Dune", authors=("Frank Herbert",),
        isbn="9780441172719", access=AccessStatus.UNKNOWN,
    )
    result = rank(request, [candidate])[0]
    assert result.score == 100
    assert result.confidence == "high"
    assert "strong ISBN agreement" in result.reasons


@pytest.mark.asyncio
@respx.mock
async def test_gutenberg_adapter_marks_only_explicit_public_domain() -> None:
    respx.get("https://gutendex.com/books/").mock(
        return_value=Response(
            200,
            json={"results": [{
                "id": 84,
                "title": "Frankenstein",
                "authors": [{"name": "Mary Shelley"}],
                "copyright": False,
                "formats": {"application/epub+zip": "https://www.gutenberg.org/files/84/84.epub"},
            }]},
        )
    )
    candidates = await Gutenberg().search(BookInput(title="Frankenstein"))
    assert candidates[0].access is AccessStatus.PUBLIC_DOMAIN
    assert candidates[0].formats == ("epub",)
    assert candidates[0].download_links["epub"].endswith("84.epub")


@pytest.mark.asyncio
@respx.mock
async def test_catalogue_adapters_keep_unclear_access_restricted() -> None:
    respx.get("https://openlibrary.org/search.json").mock(
        return_value=Response(200, json={"docs": [{
            "key": "/works/OL1W", "title": "Dune", "author_name": ["Frank Herbert"],
            "public_scan_b": True, "ebook_access": "borrowable",
        }]}),
    )
    openlibrary = await OpenLibrary().search(BookInput(title="Dune"))
    assert openlibrary[0].access is AccessStatus.LENDING
    assert not openlibrary[0].download_links

    respx.get("https://archive.org/advancedsearch.php").mock(
        return_value=Response(200, json={"response": {"docs": [{
            "identifier": "sample-book", "title": "Sample", "creator": "A. Writer",
            "rights": "Copyrighted",
        }]}}),
    )
    respx.get("https://api.crossref.org/works").mock(
        return_value=Response(200, json={"message": {"items": [{
            "DOI": "10.1/test", "title": ["Sample"],
            "author": [{"given": "A.", "family": "Writer"}],
            "publisher": "Publisher", "issued": {"date-parts": [[2020]]},
        }]}}),
    )
    request = BookInput(title="Sample")
    archive = await InternetArchive().search(request)
    crossref = await Crossref().search(request)
    assert archive[0].access is AccessStatus.UNKNOWN
    assert not archive[0].download_links
    assert crossref[0].year == 2020
    assert crossref[0].access is AccessStatus.UNKNOWN


@pytest.mark.asyncio
@respx.mock
async def test_standard_ebooks_and_doab_adapters_keep_license_provenance() -> None:
    feed = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
      <id>https://standardebooks.org/ebooks/example</id><title>Example Book</title>
      <author><name>Example Author</name></author>
      <link rel="http://opds-spec.org/acquisition/open-access" type="application/epub+zip"
      href="https://standardebooks.org/ebooks/example/downloads/example.epub" />
      </entry></feed>'''
    respx.get("https://standardebooks.org/opds/all").mock(return_value=Response(200, content=feed))
    standard = await StandardEbooks().search(BookInput(title="Example Book"))
    assert standard[0].access is AccessStatus.PUBLIC_DOMAIN
    assert standard[0].download_links["epub"].endswith("example.epub")

    respx.get("https://directory.doabooks.org/api/v2/search/books").mock(
        return_value=Response(200, json={"content": [
            {"id": "book-1", "title": "Open Book", "authors": ["A. Author"],
             "license": "https://creativecommons.org/licenses/by/4.0/",
             "fullTextUrl": "https://publisher.example/open-book.pdf",
             "publicationDate": "2021-05-01"},
            {"id": "book-2", "title": "Unclear Book", "license": ""},
        ]}),
    )
    results = await DOAB().search(BookInput(title="Open Book"))
    assert results[0].access is AccessStatus.OPEN_ACCESS
    assert results[0].download_links["pdf"].startswith("https://")
    assert results[0].year == 2021
    assert results[1].access is AccessStatus.UNKNOWN


def test_source_registry_contains_six_adapters() -> None:
    assert {source.name for source in SourceRegistry().all()} == {
        "openlibrary", "gutenberg", "internet_archive", "crossref", "doab", "standard_ebooks"
    }


@pytest.mark.asyncio
@respx.mock
async def test_batch_workflow_reports_matches_ambiguity_restrictions_duplicates_and_resume(
    tmp_path: Path,
) -> None:
    books_file = tmp_path / "books.txt"
    books_file.write_text(
        "The Bell Jar, Sylvia Plath\n"
        "The Secret History, Donna Tartt\n"
        "Norwegian Wood, Haruki Murakami\n"
        "The Bell Jar, Sylvia Plath\n",
        encoding="utf-8",
    )
    pdf = pdf_bytes("same valid PDF for duplicate detection")

    def openlibrary_response(request: httpx.Request) -> Response:
        title = request.url.params["title"]
        authors = {
            "The Bell Jar": "Sylvia Plath",
            "The Secret History": "Donna Tartt",
            "Norwegian Wood": "Haruki Murakami",
        }
        return Response(200, json={"docs": [{
            "key": f"/works/{title.replace(' ', '')}",
            "title": title,
            "author_name": [authors[title]],
        }]})

    def gutenberg_response(request: httpx.Request) -> Response:
        title = request.url.params["search"]
        if title == "The Bell Jar":
            rows = [{"id": 1, "title": title, "authors": [{"name": "Sylvia Plath"}],
                     "copyright": False, "formats": {"application/pdf": "https://www.gutenberg.org/files/1/book.pdf"}}]
        elif title == "The Secret History":
            rows = [
                {"id": 2, "title": title, "authors": [{"name": "Donna Tartt"}],
                 "copyright": False, "formats": {"application/pdf": "https://www.gutenberg.org/files/2/book.pdf"}},
                {"id": 3, "title": title, "authors": [{"name": "Donna Tartt"}],
                 "copyright": False, "formats": {"application/pdf": "https://www.gutenberg.org/files/3/book.pdf"}},
            ]
        else:
            rows = [{"id": 4, "title": title, "authors": [{"name": "Haruki Murakami"}],
                     "copyright": True, "formats": {"application/pdf": "https://www.gutenberg.org/files/4/book.pdf"}}]
        return Response(200, json={"results": rows})

    respx.get("https://openlibrary.org/search.json").mock(side_effect=openlibrary_response)
    respx.get("https://gutendex.com/books/").mock(side_effect=gutenberg_response)
    for identifier in (1, 2, 3):
        respx.get(f"https://www.gutenberg.org/files/{identifier}/book.pdf").mock(
            return_value=Response(200, content=pdf)
        )

    settings = Settings(
        database=tmp_path / "db.sqlite",
        output_directory=tmp_path / "custom output",
        preferred_formats=("pdf",),
        enabled_sources=("openlibrary", "gutenberg"),
    )
    library = Library(settings.database)
    runner = BatchRunner(library, settings)
    books = list(parse_file(books_file))
    results = await runner.run(
        books,
        choose_match=lambda _book, choices: choices[-1],
    )
    assert [result.title for result in results] == [
        "The Bell Jar",
        "The Secret History",
        "Norwegian Wood",
        "The Bell Jar",
    ]
    by_title = {result.title: result for result in results if result.status != "duplicate_input"}
    assert by_title["The Bell Jar"].status == "downloaded"
    assert by_title["The Secret History"].status == "duplicate"
    assert by_title["Norwegian Wood"].status == "not_eligible"
    assert sum(result.status == "duplicate_input" for result in results) == 1
    assert Path(by_title["The Bell Jar"].path).parent == settings.output_directory
    assert by_title["The Secret History"].sha256 == by_title["The Bell Jar"].sha256

    report = settings.output_directory / "report.csv"
    write_report(report, results)
    report_text = report.read_text(encoding="utf-8")
    assert "Norwegian Wood" in report_text
    assert "not_eligible" in report_text
    assert "sha256" in report_text.splitlines()[0]

    resumed = await runner.run(books, choose_match=lambda _book, choices: choices[0], resume=True)
    assert any(result.status == "already_downloaded" for result in resumed)
    # Resume skips saved downloads but still checks the book without an eligible result.
    assert respx.calls.call_count >= 8


@pytest.mark.asyncio
@respx.mock
async def test_failed_interrupted_download_can_resume(tmp_path: Path) -> None:
    pdf = pdf_bytes("recovered")
    candidate = EditionCandidate(
        source="gutenberg", source_id="recover-1", title="Recover me", authors=("Writer",),
        formats=("pdf",), download_links={"pdf": "https://www.gutenberg.org/files/recover.pdf"},
        access=AccessStatus.PUBLIC_DOMAIN, license="Public domain in catalogue",
    )

    class FixtureSource:
        name = "gutenberg"
        timeout = 1.0

        async def search(self, book: BookInput) -> list[EditionCandidate]:
            assert book.title == "Recover me"
            return [candidate]

    route = respx.get("https://www.gutenberg.org/files/recover.pdf")
    class CutOffStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"%PDF-1.7 partial document"
            raise httpx.ReadError("connection interrupted")

    route.mock(side_effect=[Response(200, stream=CutOffStream()), Response(200, content=pdf)])
    settings = Settings(
        database=tmp_path / "recovery.sqlite",
        output_directory=tmp_path / "files",
        preferred_formats=("pdf",),
        enabled_sources=("gutenberg",),
        retry_count=0,
    )
    library = Library(settings.database)
    runner = BatchRunner(library, settings, [FixtureSource()])
    book = BookInput(title="Recover me", author="Writer")
    first = await runner.run([book])
    assert first[0].status == "failed"
    assert first[0].attempts == 1
    assert list(settings.output_directory.iterdir()) == []
    second = await runner.run([book], resume=True)
    assert second[0].status == "downloaded"
    assert second[0].attempts == 2
    assert Path(second[0].path).is_file()


@pytest.mark.asyncio
@respx.mock
async def test_one_hundred_book_batch_uses_mocked_source_and_deduplicates_concurrently(
    tmp_path: Path,
) -> None:
    list_path = tmp_path / "hundred.txt"
    list_path.write_text(
        "".join(f"Fixture Book {index:03}, Fixture Author\n" for index in range(100)),
        encoding="utf-8",
    )
    payload = pdf_bytes("identical legal fixture")

    def catalogue(request: httpx.Request) -> Response:
        title = request.url.params["search"]
        number = title.rsplit(" ", 1)[-1]
        return Response(
            200,
            json={"results": [{
                "id": number,
                "title": title,
                "authors": [{"name": "Fixture Author"}],
                "copyright": False,
                "formats": {
                    "application/pdf": f"https://www.gutenberg.org/files/{number}/book.pdf"
                },
            }]},
        )

    respx.get("https://gutendex.com/books/").mock(side_effect=catalogue)
    downloads = respx.route(
        method="GET", url__regex=r"https://www\.gutenberg\.org/files/\d+/book\.pdf"
    )
    downloads.mock(return_value=Response(200, content=payload))
    settings = Settings(
        database=tmp_path / "hundred.sqlite",
        output_directory=tmp_path / "hundred output",
        preferred_formats=("pdf",),
        enabled_sources=("gutenberg",),
        download_concurrency=8,
    )
    library = Library(settings.database)
    results = await BatchRunner(library, settings).run(list(parse_file(list_path)))
    assert len(results) == 100
    assert sum(result.status == "downloaded" for result in results) == 1
    assert sum(result.status == "duplicate" for result in results) == 99
    assert len(library.acquisitions()) == 1
    assert len(list(settings.output_directory.glob("*.pdf"))) == 1
    assert downloads.call_count == 100


@pytest.mark.asyncio
@respx.mock
async def test_download_retries_transient_responses_and_rejects_unsafe_records(
    tmp_path: Path,
) -> None:
    library = Library(tmp_path / "downloads.sqlite")
    book, _ = library.add(BookInput(title="A Good Book", author="A. Writer"))
    candidate = EditionCandidate(
        source="gutenberg", source_id="99", title="A Good Book", authors=("A. Writer",),
        formats=("pdf",), download_links={"pdf": "https://www.gutenberg.org/files/99/book.pdf"},
        access=AccessStatus.PUBLIC_DOMAIN, license="Project Gutenberg public domain status",
    )
    edition = library.save_candidate(book.id, candidate, 100, "high", ["title agreement"])
    route = respx.get("https://www.gutenberg.org/files/99/book.pdf")
    route.mock(side_effect=[Response(503), Response(200, content=pdf_bytes())])
    acquisition = await DownloadManager(library, tmp_path / "library", retries=1).acquire(
        edition, "pdf", approved=True
    )
    assert Path(acquisition.path).is_file()
    assert acquisition.sha256

    restricted_book, _ = library.add(BookInput(title="Restricted"))
    restricted = library.save_candidate(
        restricted_book.id,
        EditionCandidate(
            source="openlibrary", source_id="borrow", title="Restricted", formats=("pdf",),
            download_links={"pdf": "https://www.gutenberg.org/files/99/book.pdf"},
            access=AccessStatus.LENDING, license="Borrow only",
        ),
        100, "high", [],
    )
    with pytest.raises(DownloadError, match="not eligible"):
        await DownloadManager(library).acquire(restricted, "pdf", approved=True)

    unsafe = library.save_candidate(
        restricted_book.id,
        EditionCandidate(
            source="doab", source_id="unsafe", title="Restricted", formats=("pdf",),
            download_links={"pdf": "https://evil.example/file.pdf"},
            access=AccessStatus.OPEN_ACCESS, license="CC BY 4.0",
        ),
        100, "high", [],
    )
    with pytest.raises(DownloadError, match="supported catalogue host"):
        await DownloadManager(library, tmp_path / "library").acquire(unsafe, "pdf", approved=True)


def test_validation_rejects_corrupt_pdf_and_unsupported_format(tmp_path: Path) -> None:
    path = tmp_path / "bad.pdf"
    path.write_bytes(b"not a pdf")
    with pytest.raises(DownloadError, match="Invalid PDF"):
        validate_file(path, "pdf")
    with pytest.raises(DownloadError, match="Unsupported format"):
        validate_file(path, "exe")


@respx.mock
def test_cli_run_is_the_one_command_and_writes_report(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    output = tmp_path / "out path"
    database = tmp_path / "db.sqlite"
    config.write_text(
        "[bookwyrm]\n"
        f'database = "{database}"\n'
        f'output_directory = "{output}"\n'
        'preferred_formats = ["pdf"]\n'
        'enabled_sources = ["gutenberg"]\n'
        'approval_mode = "skip"\n',
        encoding="utf-8",
    )
    list_file = tmp_path / "books.txt"
    list_file.write_text("Frankenstein, Mary Shelley\n", encoding="utf-8")
    respx.get("https://gutendex.com/books/").mock(
        return_value=Response(200, json={"results": [{
            "id": 84, "title": "Frankenstein", "authors": [{"name": "Mary Shelley"}],
            "copyright": False,
            "formats": {"application/pdf": "https://www.gutenberg.org/files/84/book.pdf"},
        }]}),
    )
    respx.get("https://www.gutenberg.org/files/84/book.pdf").mock(
        return_value=Response(200, content=pdf_bytes("Frankenstein"))
    )
    result = CliRunner().invoke(app, ["run", str(list_file)], env={"BOOKWYRM_CONFIG": str(config)})
    assert result.exit_code == 0, (result.output, result.exception)
    assert "downloaded=1" in result.output
    assert (output / "Frankenstein.pdf").is_file()
    assert (output / "report.csv").is_file()


def test_cli_lists_sources_and_resume_status(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        f'[bookwyrm]\ndatabase = "{tmp_path / "db.sqlite"}"\n', encoding="utf-8"
    )
    env = {"BOOKWYRM_CONFIG": str(config)}
    runner = CliRunner()
    sources = runner.invoke(app, ["sources", "list"], env=env)
    assert sources.exit_code == 0
    assert "standard_ebooks" in sources.output
    status = runner.invoke(app, ["status"], env=env)
    assert status.exit_code == 0
    assert "Status" in status.output
    assert runner.invoke(app, ["--help"]).exit_code == 0
    assert "run" in runner.invoke(app, ["--help"]).output

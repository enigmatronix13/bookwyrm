from pathlib import Path

import pymupdf as fitz
import pytest
import respx
from ebooklib import epub as ebook
from httpx import Response
from typer.testing import CliRunner

from bookwyrm.cli import app
from bookwyrm.config import Settings
from bookwyrm.database import Library
from bookwyrm.downloads import DownloadError, DownloadManager, validate_file
from bookwyrm.ingest import parse_file
from bookwyrm.matching import rank
from bookwyrm.metadata import extract_metadata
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


def test_csv_ingestion_and_location_error(tmp_path: Path) -> None:
    file = tmp_path / "books.csv"
    file.write_text("title,author,isbn\nCafé Society,An Author,9780306406157\n", encoding="utf-8")
    assert next(parse_file(file)).title == "Café Society"
    file.write_text("title\n \n", encoding="utf-8")
    with pytest.raises(ValueError, match="books.csv:2"):
        list(parse_file(file))


@pytest.mark.parametrize(
    ("filename", "contents", "expected"),
    [
        ("books.json", '[{"title":"雪国","author":"川端康成"}]', "雪国"),
        ("books.txt", "The Dispossessed, Ursula Le Guin\n", "The Dispossessed"),
    ],
)
def test_other_ingestion_formats(
    tmp_path: Path, filename: str, contents: str, expected: str
) -> None:
    file = tmp_path / filename
    file.write_text(contents, encoding="utf-8")
    assert next(parse_file(file)).title == expected


def test_text_reading_list_hyphen_and_comments(tmp_path: Path) -> None:
    file = tmp_path / "books.txt"
    file.write_text("# list\n\nThe Hobbit - J.R.R. Tolkien\nPride and Prejudice, Jane Austen\n", encoding="utf-8")
    assert [(book.title, book.author) for book in parse_file(file)] == [
        ("The Hobbit", "J.R.R. Tolkien"),
        ("Pride and Prejudice", "Jane Austen"),
    ]


def test_streamed_json_wrapped_books_and_malformed_json(tmp_path: Path) -> None:
    file = tmp_path / "wrapped.json"
    file.write_text('{"books":[{"title":"Book One"},{"title":"Book Two"}]}', encoding="utf-8")
    assert [book.title for book in parse_file(file)] == ["Book One", "Book Two"]
    file.write_text("not json", encoding="utf-8")
    with pytest.raises(ValueError, match="Could not read"):
        list(parse_file(file))


def test_isbn_checksums_and_settings_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="checksum"):
        BookInput(title="Wrong ISBN", isbn="9780306406158")
    monkeypatch.setenv("BOOKWYRM_DATABASE", str(tmp_path / "selected.sqlite"))
    assert Settings.load().database == tmp_path / "selected.sqlite"


def test_library_deduplicates_and_fuzzy_searches(tmp_path: Path) -> None:
    library = Library(tmp_path / "books.sqlite")
    first, inserted = library.add(
        BookInput(title="The Left Hand of Darkness", author="Ursula Le Guin")
    )
    duplicate, inserted_again = library.add(
        BookInput(title=" the left-hand of darkness ", author="URSULA LE GUIN")
    )
    assert inserted and not inserted_again
    assert first.id == duplicate.id
    assert library.search("Left Hand Darkness")[0].id == first.id


def test_rank_explains_matching_and_conflict() -> None:
    requested = BookInput(title="Dune", author="Frank Herbert", isbn="9780441172719")
    candidate = EditionCandidate(
        source="test",
        source_id="1",
        title="Dune",
        authors=("Frank Herbert",),
        isbn="9780441172719",
        access=AccessStatus.UNKNOWN,
    )
    result = rank(requested, [candidate])[0]
    assert result.score == 100
    assert result.confidence == "high"
    assert "strong ISBN agreement" in result.reasons


def test_cli_add_list_search_and_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOOKWYRM_DATABASE", str(tmp_path / "library.sqlite"))
    source = tmp_path / "books.csv"
    source.write_text("title,author\nDune,Frank Herbert\n", encoding="utf-8")
    runner = CliRunner()
    assert runner.invoke(app, ["add", str(source)]).exit_code == 0
    assert "Dune" in runner.invoke(app, ["library"]).output
    assert "Dune" in runner.invoke(app, ["search", "Frank Herbert"]).output
    export = tmp_path / "export.csv"
    assert runner.invoke(app, ["export", str(export)]).exit_code == 0
    assert "Dune" in export.read_text(encoding="utf-8")


@pytest.mark.asyncio
@respx.mock
async def test_gutenberg_adapter_is_catalogue_only() -> None:
    respx.get("https://gutendex.com/books/").mock(
        return_value=Response(
            200,
            json={
                "results": [
                    {
                        "id": 84,
                        "title": "Frankenstein",
                        "authors": [{"name": "Mary Shelley"}],
                        "copyright": False,
                        "formats": {
                            "application/epub+zip": "https://www.gutenberg.org/files/84/84-0.epub"
                        },
                    }
                ]
            },
        )
    )
    candidates = await Gutenberg().search(BookInput(title="Frankenstein"))
    assert candidates[0].access is AccessStatus.PUBLIC_DOMAIN
    assert candidates[0].formats == ("epub",)
    assert candidates[0].source_id == "84"
    assert candidates[0].download_links["epub"] == "https://www.gutenberg.org/files/84/84-0.epub"


@pytest.mark.asyncio
@respx.mock
async def test_openlibrary_does_not_treat_scan_as_download_permission() -> None:
    respx.get("https://openlibrary.org/search.json").mock(
        return_value=Response(
            200,
            json={
                "docs": [
                    {
                        "key": "/works/OL1W",
                        "title": "Dune",
                        "author_name": ["Frank Herbert"],
                        "public_scan_b": True,
                        "ebook_access": "borrowable",
                    }
                ]
            },
        )
    )
    result = await OpenLibrary().search(BookInput(title="Dune"))
    assert result[0].access is AccessStatus.LENDING
    assert not result[0].download_links


@pytest.mark.asyncio
@respx.mock
async def test_internet_archive_and_crossref_keep_unknown_access_unknown() -> None:
    respx.get("https://archive.org/advancedsearch.php").mock(
        return_value=Response(
            200,
            json={
                "response": {
                    "docs": [
                        {
                            "identifier": "sample-book",
                            "title": "A Sample Book",
                            "creator": "A. Writer",
                            "rights": "Copyrighted",
                        }
                    ]
                }
            },
        )
    )
    respx.get("https://api.crossref.org/works").mock(
        return_value=Response(
            200,
            json={
                "message": {
                    "items": [
                        {
                            "DOI": "10.1/test",
                            "title": ["A Sample Book"],
                            "author": [{"given": "A.", "family": "Writer"}],
                            "publisher": "Publisher",
                            "issued": {"date-parts": [[2020]]},
                        }
                    ]
                }
            },
        )
    )
    request = BookInput(title="A Sample Book")
    archive = await InternetArchive().search(request)
    crossref = await Crossref().search(request)
    assert archive[0].access is AccessStatus.UNKNOWN
    assert not archive[0].download_links
    assert crossref[0].year == 2020
    assert crossref[0].access is AccessStatus.UNKNOWN


@pytest.mark.asyncio
@respx.mock
async def test_standard_ebooks_parses_catalogue_acquisition_link() -> None:
    xml = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
      <id>https://standardebooks.org/ebooks/example</id><title>Example Book</title>
      <author><name>Example Author</name></author>
      <link rel="http://opds-spec.org/acquisition/open-access" type="application/epub+zip"
      href="https://standardebooks.org/ebooks/example/downloads/example.epub" />
      </entry></feed>"""
    respx.get("https://standardebooks.org/opds/all").mock(return_value=Response(200, content=xml))
    candidates = await StandardEbooks().search(BookInput(title="Example Book"))
    assert candidates[0].access is AccessStatus.PUBLIC_DOMAIN
    assert candidates[0].download_links["epub"].endswith("example.epub")


@pytest.mark.asyncio
@respx.mock
async def test_doab_only_marks_records_oa_with_an_explicit_license() -> None:
    respx.get("https://directory.doabooks.org/api/v2/search/books").mock(
        return_value=Response(
            200,
            json={
                "content": [
                    {
                        "id": "book-1",
                        "title": "Open Book",
                        "authors": ["A. Author"],
                        "license": "https://creativecommons.org/licenses/by/4.0/",
                        "fullTextUrl": "https://publisher.example/open-book.pdf",
                        "publicationDate": "2021-05-01",
                    },
                    {"id": "book-2", "title": "Unclear Book", "license": ""},
                ]
            },
        )
    )
    results = await DOAB().search(BookInput(title="Open Book"))
    assert results[0].access is AccessStatus.OPEN_ACCESS
    assert results[0].download_links["pdf"].startswith("https://")
    assert results[0].year == 2021
    assert results[1].access is AccessStatus.UNKNOWN


def test_source_registry_has_unique_catalogues() -> None:
    assert {source.name for source in SourceRegistry().all()} == {
        "openlibrary",
        "gutenberg",
        "internet_archive",
        "crossref",
        "doab",
        "standard_ebooks",
    }


@respx.mock
def test_discover_returns_failure_when_all_sources_are_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BOOKWYRM_DATABASE", str(tmp_path / "library.sqlite"))
    respx.get("https://openlibrary.org/search.json").mock(return_value=Response(503))
    respx.get("https://gutendex.com/books/").mock(return_value=Response(503))
    respx.get("https://archive.org/advancedsearch.php").mock(return_value=Response(503))
    respx.get("https://api.crossref.org/works").mock(return_value=Response(503))
    respx.get("https://directory.doabooks.org/api/v2/search/books").mock(return_value=Response(503))
    respx.get("https://standardebooks.org/opds/all").mock(return_value=Response(503))
    result = CliRunner().invoke(app, ["discover", "Frankenstein"])
    assert result.exit_code == 1
    assert "unavailable" in result.output


@respx.mock
def test_discover_persists_ranked_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BOOKWYRM_DATABASE", str(tmp_path / "discovery.sqlite"))
    respx.get("https://openlibrary.org/search.json").mock(
        return_value=Response(
            200,
            json={
                "docs": [
                    {"key": "/works/OL1W", "title": "Frankenstein", "author_name": ["Mary Shelley"]}
                ]
            },
        )
    )
    respx.get("https://gutendex.com/books/").mock(
        return_value=Response(
            200,
            json={
                "results": [
                    {
                        "id": 84,
                        "title": "Frankenstein",
                        "authors": [{"name": "Mary Shelley"}],
                        "copyright": False,
                        "formats": {
                            "application/epub+zip": "https://www.gutenberg.org/files/84.epub"
                        },
                    }
                ]
            },
        )
    )
    respx.get("https://archive.org/advancedsearch.php").mock(
        return_value=Response(200, json={"response": {"docs": []}})
    )
    respx.get("https://api.crossref.org/works").mock(
        return_value=Response(200, json={"message": {"items": []}})
    )
    respx.get("https://directory.doabooks.org/api/v2/search/books").mock(
        return_value=Response(200, json={"content": []})
    )
    respx.get("https://standardebooks.org/opds/all").mock(
        return_value=Response(200, content=b'<feed xmlns="http://www.w3.org/2005/Atom"/>')
    )
    result = CliRunner().invoke(app, ["discover", "Frankenstein", "--author", "Mary Shelley"])
    assert result.exit_code == 0, result.exception
    book_id = result.output.split("Book ID: ", 1)[1].splitlines()[0]
    editions = Library(tmp_path / "discovery.sqlite").editions(book_id)
    assert {edition.source for edition in editions} == {"gutenberg", "openlibrary"}


@pytest.mark.asyncio
@respx.mock
async def test_download_rejects_noneligible_and_unsafe_urls(tmp_path: Path) -> None:
    library = Library(tmp_path / "deny.sqlite")
    book, _ = library.add(BookInput(title="Restricted book"))
    candidate = EditionCandidate(
        source="test",
        source_id="deny",
        title="Restricted book",
        formats=("pdf",),
        download_links={"pdf": "https://evil.example/file.pdf"},
        access=AccessStatus.LENDING,
        license="borrow only",
    )
    edition = library.save_candidate(book.id, candidate)
    with pytest.raises(DownloadError, match="not eligible"):
        await DownloadManager(library, tmp_path / "books").acquire(edition, "pdf", True)
    permitted = EditionCandidate(
        source="doab",
        source_id="licensed",
        title="Restricted book",
        formats=("pdf",),
        download_links={"pdf": "https://publisher.example/file.pdf"},
        access=AccessStatus.OPEN_ACCESS,
        license="CC BY 4.0",
    )
    eligible = library.save_candidate(book.id, permitted, 100, "high")
    with pytest.raises(DownloadError, match="supported catalogue host"):
        await DownloadManager(library, tmp_path / "books").acquire(eligible, "pdf", True)


def test_file_validation_rejects_corrupt_pdf_and_unsupported_type(tmp_path: Path) -> None:
    file = tmp_path / "bad.pdf"
    file.write_bytes(b"not a pdf")
    with pytest.raises(DownloadError, match="Invalid PDF"):
        validate_file(file, "pdf")
    with pytest.raises(DownloadError, match="Unsupported format"):
        validate_file(file, "exe")


def test_epub_validation_and_metadata_extraction(tmp_path: Path) -> None:
    book = ebook.EpubBook()
    book.set_identifier("urn:isbn:9780306406157")
    book.set_title("EPUB fixture")
    book.set_language("en")
    book.add_author("Fixture Author")
    chapter = ebook.EpubHtml(title="Chapter", file_name="chapter.xhtml", lang="en")
    chapter.content = b"<h1>Chapter</h1><p>Fixture text.</p>"
    book.add_item(chapter)
    book.add_item(ebook.EpubNcx())
    book.add_item(ebook.EpubNav())
    book.spine = ["nav", chapter]
    path = tmp_path / "fixture.epub"
    ebook.write_epub(str(path), book)
    validate_file(path, "epub")
    metadata = extract_metadata(path, "epub")
    assert metadata.title == "EPUB fixture"
    assert metadata.authors == ("Fixture Author",)
    assert metadata.language == "en"


@pytest.mark.asyncio
@respx.mock
async def test_download_size_limit_cleans_partial_files(tmp_path: Path) -> None:
    library = Library(tmp_path / "size.sqlite")
    book, _ = library.add(BookInput(title="Too large"))
    edition = library.save_candidate(
        book.id,
        EditionCandidate(
            source="gutenberg",
            source_id="large",
            title="Too large",
            formats=("txt",),
            download_links={"txt": "https://www.gutenberg.org/files/1/large.txt"},
            access=AccessStatus.PUBLIC_DOMAIN,
            license="Public domain",
        ),
    )
    respx.get("https://www.gutenberg.org/files/1/large.txt").mock(
        return_value=Response(200, content=b"x" * 64)
    )
    root = tmp_path / "limited"
    with pytest.raises(DownloadError, match="size limit"):
        await DownloadManager(library, root, max_bytes=32).acquire(edition, "txt", True)
    assert list(root.iterdir()) == []


@pytest.mark.asyncio
@respx.mock
async def test_download_requires_approval_and_validates_pdf(tmp_path: Path) -> None:
    library = Library(tmp_path / "books.sqlite")
    book, _ = library.add(BookInput(title="A Good Book", author="A. Writer"))
    candidate = EditionCandidate(
        source="gutenberg",
        source_id="99",
        title="A Good Book",
        authors=("A. Writer",),
        formats=("pdf",),
        download_links={"pdf": "https://www.gutenberg.org/files/99/book.pdf"},
        access=AccessStatus.PUBLIC_DOMAIN,
        license="Project Gutenberg public domain status",
    )
    edition = library.save_candidate(book.id, candidate, 100, "high", ["title agreement"])
    storage = tmp_path / "library"
    storage.mkdir()
    occupied = storage / "A._Writer_-_A_Good_Book.pdf"
    occupied.write_bytes(b"keep user file")
    manager = DownloadManager(library, storage)
    with pytest.raises(DownloadError, match="Explicit approval"):
        await manager.acquire(edition, "pdf")
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "A lawful test fixture")
    payload = pdf.tobytes()
    pdf.close()
    respx.get("https://www.gutenberg.org/files/99/book.pdf").mock(
        return_value=Response(200, content=payload, headers={"content-type": "application/pdf"})
    )
    acquired = await manager.acquire(edition, "pdf", approved=True)
    assert Path(acquired.path).is_file()
    assert acquired.sha256
    assert acquired.size_bytes == len(payload)
    assert occupied.read_bytes() == b"keep user file"
    assert Path(acquired.path) != occupied
    Path(acquired.path).unlink()
    recovered = await manager.acquire(edition, "pdf", approved=True)
    assert recovered.id == acquired.id
    assert Path(recovered.path).is_file()


@respx.mock
def test_cli_download_status_verify_metadata_and_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "cli.sqlite"
    storage = tmp_path / "files"
    monkeypatch.setenv("BOOKWYRM_DATABASE", str(database))
    monkeypatch.setenv("BOOKWYRM_LIBRARY", str(storage))
    library = Library(database)
    book, _ = library.add(BookInput(title="CLI fixture"))
    edition = library.save_candidate(
        book.id,
        EditionCandidate(
            source="gutenberg",
            source_id="cli-1",
            title="CLI fixture",
            formats=("pdf",),
            download_links={"pdf": "https://www.gutenberg.org/files/1/cli.pdf"},
            access=AccessStatus.PUBLIC_DOMAIN,
            license="Public domain in source catalogue",
        ),
    )
    document = fitz.open()
    document.new_page()
    document.set_metadata({"title": "CLI fixture", "author": "Fixture Author"})
    payload = document.tobytes()
    document.close()
    respx.get("https://www.gutenberg.org/files/1/cli.pdf").mock(
        return_value=Response(200, content=payload)
    )
    runner = CliRunner()
    downloaded = runner.invoke(app, ["download", edition.id, "--format", "pdf", "--approve"])
    assert downloaded.exit_code == 0, downloaded.exception
    assert "Saved and validated" in downloaded.output
    assert "present" in runner.invoke(app, ["status"]).output
    assert "valid" in runner.invoke(app, ["verify"]).output
    assert "Acquisitions: 1" in runner.invoke(app, ["stats"]).output
    acquisition = library.acquisitions()[0]
    extracted = runner.invoke(app, ["metadata", "extract", acquisition.id])
    assert extracted.exit_code == 0, extracted.exception
    assert "Fixture Author" in runner.invoke(app, ["search", "Fixture Author"]).output
    assert "pdf" in runner.invoke(app, ["metadata", "show", book.id]).output
    assert "gutenberg" in runner.invoke(app, ["sources", "list"]).output
    assert "Enabled sources" in runner.invoke(app, ["config", "show"]).output


def test_extracted_metadata_fills_only_missing_values(tmp_path: Path) -> None:
    pdf = fitz.open()
    pdf.new_page()
    pdf.set_metadata({"title": "Embedded title", "author": "Embedded author", "subject": "History"})
    path = tmp_path / "sample.pdf"
    pdf.save(path)
    pdf.close()
    extracted = extract_metadata(path, "pdf")
    library = Library(tmp_path / "metadata.sqlite")
    book, _ = library.add(BookInput(title="User title"))
    library.apply_extracted_metadata(
        book.id,
        extracted.source,
        {
            "author": extracted.authors[0],
            "description": extracted.description,
            "title": extracted.title,
            "identifiers": [],
            "subjects": [],
        },
    )
    stored = library.get_book(book.id)
    assert stored is not None
    assert stored.title == "User title"
    assert stored.author == "Embedded author"
    assert stored.description == "History"
    assert library.metadata_for(book.id)[0].source == "pdf"

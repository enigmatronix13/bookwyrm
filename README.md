# bookwyrm

<p align="center">
  <img src="logo.png" alt="Bookwyrm, a small dragon reading a book" width="300">
</p>

bookwyrm helps you keep a local book collection and look for legitimate digital editions. Give it a reading list, compare records from public catalogues, and save an eligible file when you choose. It does not get around paywalls, lending limits, DRM, or sign-in requirements.

## Install

Python 3.12+ and [uv](https://docs.astral.sh/uv/) are required.

```sh
uv sync --extra dev
uv run bookwyrm --help
```

The SQLite database defaults to `~/.local/share/bookwyrm/library.sqlite3`; acquired books default to `~/Books/Bookwyrm`. Environment variables `BOOKWYRM_DATABASE`, `BOOKWYRM_LIBRARY`, and `BOOKWYRM_CONFIG` override these paths.

## Workflow

For a simple batch discovery workflow, put one `Title - Author` entry per line
(`Title, Author` is also accepted; blank lines and `#` comments are ignored):

```sh
bookwyrm run books.txt --output ./ebooks --format epub
bookwyrm run books.txt --format both
```

Bookwyrm searches its enabled adapters, shows eligible records, and asks before
each acquisition. `--sources sources.txt` limits searches to adapter names in a
one-per-line file. `bookwyrm sources list` reports the full registry, including
catalogue-only entries and OceanofPDF's user-configured, disabled status. A
registry entry does not imply that a site has a working adapter or an authorized
download path.

Import titles, discover catalogue candidates, inspect their provenance and access class, then explicitly approve an eligible acquisition:

```sh
bookwyrm add reading-list.csv
bookwyrm library
bookwyrm discover "Frankenstein" --author "Mary Shelley"
bookwyrm download EDITION_ID --format epub --approve
bookwyrm verify
bookwyrm search "Mary Shelley"
bookwyrm export collection.csv
```

The `download` command requires `--approve`, an explicit license/public-domain provenance, a listed file format, and HTTPS from a configured host. Unknown, commercial, or lending records are refused. Downloads have a size cap, manually validated redirects, safe filenames, SHA-256 records, format checks, atomic no-overwrite placement, and bounded retries. Gutenberg public-domain status is territory dependent; users must check the source terms for their location.

## Input files

- **CSV:** `title,author,isbn,language,preferred_format,publication_year,notes` (also accepts `publisher,edition,series,description,subjects`).
- **JSON:** a single object, an array of objects, or `{"books": [...]}`; JSON arrays are streamed.
- **Text:** one `title, author` per line.

Titles are retained as entered. Whitespace and punctuation are normalized for duplicate detection and search. ISBN-10/13 shape and checksum are validated. Errors identify their row or item.

## Catalogue adapters

The registry has read-only adapters for Open Library, Gutendex/Project Gutenberg, Internet Archive metadata, Crossref, DOAB, and Standard Ebooks. Search responses are ranked and stored with provider provenance. Candidate metadata fills blank local fields and never overwrites the supplied title or existing values. Open Library, Internet Archive, and Crossref records do not imply download permission. DOAB full-text URLs are kept behind an explicit recognized license and an administrator configured download-host allowlist. Provider behavior is tested with mocked responses; live connectivity depends on the user's network policy.

## Commands

| Command | Purpose |
| --- | --- |
| `bookwyrm add FILE` | Stream and add CSV, JSON, or text reading lists |
| `bookwyrm discover TITLE [--author AUTHOR] [--isbn ISBN]` | Search providers, rank results, and persist edition IDs |
| `bookwyrm download EDITION_ID --format epub --approve` | Acquire and validate an eligible listed file |
| `bookwyrm library` / `bookwyrm search QUERY` | List and search the local FTS5/fuzzy collection |
| `bookwyrm metadata show BOOK_ID` | View metadata observations with source provenance |
| `bookwyrm metadata extract ACQUISITION_ID` | Extract EPUB/PDF fields and fill blank local fields |
| `bookwyrm verify` / `bookwyrm status` | Check acquisition integrity and report missing files |
| `bookwyrm export PATH` / `bookwyrm stats` | Export the collection and show counts |
| `bookwyrm sources list` / `bookwyrm sources check` | List adapters and make bounded live search checks |
| `bookwyrm config show` | Show effective non-secret settings |

## Configuration

Optional TOML file at `~/.config/bookwyrm/config.toml`:

```toml
[bookwyrm]
database = "~/.local/share/bookwyrm/library.sqlite3"
library = "~/Books/Bookwyrm"
request_timeout = 20
retry_count = 2
max_download_bytes = 104857600
preferred_formats = ["epub", "pdf"]
enabled_sources = ["openlibrary", "gutenberg", "internet_archive", "crossref", "doab", "standard_ebooks"]
allowed_download_hosts = ["www.gutenberg.org", "gutenberg.org", "standardebooks.org", "www.standardebooks.org"]
auto_match_threshold = 85
```

The database/library paths and config path can also be set with `BOOKWYRM_DATABASE`, `BOOKWYRM_LIBRARY`, and `BOOKWYRM_CONFIG`. Do not put credentials in this file. There are no credentials required by the current adapters.

## Development

```sh
uv sync --locked --extra dev
uv run pytest --cov=bookwyrm --cov-report=term-missing
uv run ruff check .
uv run ruff format --check .
uv run mypy src/bookwyrm
```

Tests mock HTTP responses and do not require live providers. Start with [architecture](docs/architecture.md), [adding a source](docs/adding_sources.md), [configuration](docs/configuration.md), and [troubleshooting](docs/troubleshooting.md).

## Current limits

Bookwyrm does not have automatic match acceptance, lending integration, DRM handling, remote authentication, download resumption, database migrations for deployed schema changes, configurable request concurrency, or live-provider CI. The schema is created with SQLAlchemy `create_all`; back up the SQLite database before upgrading an installation with an existing database. Providers may rate limit or change their API. This is a functioning CLI and acquisition path, not a claim that every feature in the larger project vision is complete.

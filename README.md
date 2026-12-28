# Bookwyrm

## Get started

Put books in a plain text file. A blank line separates a title from its author; `Title, Author` also works on one line. A title can stand alone.

```text
The Bell Jar
Sylvia Plath

The Secret History, Donna Tartt
Norwegian Wood, Haruki Murakami
```

Run the list:

```bash
bookwyrm run books.txt
```

Bookwyrm searches its enabled catalogues, ranks editions, downloads eligible EPUB or PDF files, checks each file, and writes `report.csv`. By default, files and the report go to `~/Downloads/Bookwyrm/`.

<img src="logo.png" alt="Bookwyrm logo" width="180">

### CSV lists

CSV files need a `title` column. `author` and `isbn` are optional.

```csv
title,author
The Bell Jar,Sylvia Plath
The Secret History,Donna Tartt
A title without an author,
```

### Pick an output folder or format

```bash
bookwyrm run books.csv --output ./Downloads/Bookwyrm --format epub
```

The default format preference is EPUB, then PDF. Change it in the configuration file to prefer PDF first.

## What happens during a run

Bookwyrm searches the enabled sources for each title and ranks the results by title, author, and ISBN agreement. A clear, high scoring match can download automatically when the source marks it public domain or open access, states a license, and lists a supported file link. Bookwyrm asks you to choose when eligible editions are close or confidence is lower. If approval is set to `skip`, it records the item for review instead.

Bookwyrm does not treat a catalogue record as permission to download. It does not bypass DRM, paywalls, lending rules, sign-in checks, or other access controls. Unknown or unclear access conditions are reported without downloading.

Downloads run concurrently, retry temporary failures, and are checked as EPUB/PDF files before they are saved. SHA-256 hashes catch identical files. The database keeps run state and acquisition history so a failed run can be resumed:

```bash
bookwyrm run books.txt --resume
bookwyrm status
```

Resume is the default. Use `--fresh` to search and process every input again. Each run writes a new `report.csv` in the output directory with a row for every book and its status, reason, source, path, checksum, size, speed when available, and attempts.

## Install

Requires Python 3.12 or newer.

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install .
```

For development and checks:

```bash
python -m pip install '.[dev]'
pytest
ruff check .
mypy src/bookwyrm
```

## Sources and limits

The current adapters search Open Library, Project Gutenberg via Gutendex, Internet Archive, Crossref, the Directory of Open Access Books, and Standard Ebooks. Catalog search and file retrieval are separate: records from Open Library, Internet Archive, and Crossref do not imply a right to download a file. Gutenberg and Standard Ebooks provide supported direct download links for eligible records. DOAB may list a licensed publisher file, but the publisher host must be explicitly allowed in configuration before Bookwyrm can retrieve it.

Adapter behavior is covered with mocked catalogue responses. Live availability depends on each provider and the current network. Run `bookwyrm sources check` to observe live catalogue responses in your environment; the command reports what it sees and does not guarantee that a direct file is available.

## Configuration

Settings live in `~/.config/bookwyrm/config.toml` by default. Set `BOOKWYRM_CONFIG` to use another file. Environment variables `BOOKWYRM_DATABASE` and `BOOKWYRM_OUTPUT` override the database and output paths.

```toml
[bookwyrm]
database = "~/.local/share/bookwyrm/library.sqlite3"
output_directory = "~/Downloads/Bookwyrm"
preferred_formats = ["epub", "pdf"]
enabled_sources = ["openlibrary", "gutenberg", "internet_archive", "crossref", "doab", "standard_ebooks"]
approval_mode = "interactive"
auto_match_threshold = 85
retry_count = 2
download_concurrency = 4
max_download_bytes = 104857600
allowed_download_hosts = ["www.gutenberg.org", "gutenberg.org", "standardebooks.org", "www.standardebooks.org"]
```

`approval_mode` can be `interactive` or `skip`. Only add a download host after confirming that it is the legitimate file host for the source and permitted for the edition. See [configuration details](docs/configuration.md) and [troubleshooting](docs/troubleshooting.md).

## Other commands

- `bookwyrm status` shows the latest state of each book and whether it can resume.
- `bookwyrm verify` checks stored files against their saved SHA-256 hashes and file structure.
- `bookwyrm sources list` lists configured adapters. `bookwyrm sources check` makes live catalogue requests.
- `bookwyrm config show` prints the effective run settings.

See [how the run works](docs/architecture.md) or [how to add a source](docs/adding_sources.md).

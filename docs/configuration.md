# Configuration

Bookwyrm reads `~/.config/bookwyrm/config.toml`, or the path in `BOOKWYRM_CONFIG`. Paths can also be overridden with `BOOKWYRM_DATABASE` and `BOOKWYRM_OUTPUT`.

```toml
[bookwyrm]
database = "~/.local/share/bookwyrm/library.sqlite3"
output_directory = "~/Downloads/Bookwyrm"
preferred_formats = ["epub", "pdf"]
enabled_sources = ["openlibrary", "gutenberg", "internet_archive", "crossref", "doab", "standard_ebooks"]
approval_mode = "interactive"
auto_match_threshold = 85
request_timeout = 20
retry_count = 2
max_download_bytes = 104857600
download_concurrency = 4
source_concurrency = 8
allowed_download_hosts = ["www.gutenberg.org", "gutenberg.org", "standardebooks.org", "www.standardebooks.org"]
```

`preferred_formats` accepts `epub` and/or `pdf`. `approval_mode` is `interactive` or `skip`. Interactive mode asks about ambiguous editions when attached to a terminal; otherwise Bookwyrm records `approval_required` in the report.

Downloads require an explicit public-domain/open-access classification, a license statement, a preferred format link, and an exact HTTPS host match. Keep the default host list narrow. Adding a publisher host can enable downloads from that host, so only add one after checking the source's direct-link and licensing behavior.

The SQLite database is local and stores catalogue matches, acquisition checksums, and resumable run state. It does not create a web service.

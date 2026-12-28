# Configuration

Settings are read from `~/.config/bookwyrm/config.toml` or the path in `BOOKWYRM_CONFIG`. Environment variables override path values. No secrets or API keys are used.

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

`BOOKWYRM_DATABASE`, `BOOKWYRM_LIBRARY`, and `BOOKWYRM_CONFIG` select paths. `allowed_download_hosts` is a strict exact-host list for file acquisition. Add a publisher or CDN only after verifying that the provider uses it for eligible direct downloads and that your network policy permits it. `auto_match_threshold` is reported for configuration visibility; automatic acquisition by score is deliberately not enabled. `preferred_formats` is also not used to choose a file automatically; the user selects a format explicitly.

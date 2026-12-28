# Run flow

`bookwyrm run FILE` parses text or CSV rows into title, optional author, and optional ISBN requests. It searches enabled read-only catalogue adapters, ranks returned editions, and saves source provenance in SQLite. A high-confidence eligible result can proceed without a prompt. Ambiguous or lower-confidence eligible results need a choice. Records with unclear access are reported and never queued.

```text
text / CSV list
      ↓
source searches → ranked editions → rights and link checks
                                      ↓
                         approval when required
                                      ↓
                  concurrent download → validation
                                      ↓
            output files + SQLite history + report.csv
```

SQLite stores book requests, candidate editions, acquisition records, and a small per-input run state. Acquisition records include the path, format, size, SHA-256, and observed transfer speed. A failed operation can be tried again with the same `run` command. A prior file is skipped only when it still exists and its checksum matches.

The download path accepts a direct HTTPS URL only when its exact hostname is configured. It bounds the response size, checks redirects, retries temporary network/server errors, validates EPUB/PDF structure, then places the file without overwriting an existing path. Temporary partial files are removed on failure.

Sources are read-only catalogue adapters. Mocked tests verify parsing and classification. `bookwyrm sources check` reports live catalogue responses from the user's network, but a search response does not prove that a downloadable edition exists.

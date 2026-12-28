# Architecture

## Data flow

`ingest` streams user files into Pydantic `BookInput` records. `database` stores requested works, provider editions, provenance observations, and verified acquisitions in SQLite. It maintains an FTS5 index and uses RapidFuzz for typo tolerant fallback. `sources` supplies async read-only adapters. `matching` scores only fields present on both sides and returns reasons, score, and confidence. `downloads` accepts only explicitly approved eligible records, downloads from HTTPS allowlisted hosts, validates bytes, and writes a SHA-256 acquisition record. `metadata` extracts local EPUB/PDF fields after validation and fills only empty local fields.

```text
CSV / JSON / text -> validated work -> SQLite collection
                                      |
                    source adapters -> ranked, stored editions
                                      |
            explicit approval + eligible license + allowed HTTPS host
                                      |
                  bounded download -> format validation -> organized file
                                      |
                      hash + acquisition history + extracted metadata
```

## Persistence

`books` retains the user supplied title and request metadata. `editions` stores each provider's source ID, metadata, access class, license statement, formats, links, and match rationale. `metadata_observations` records source payloads rather than silently replacing conflicting values. `acquisitions` stores file path, format, byte count, hash, and timestamp. `books_fts` is an SQLite FTS5 index for bibliographic search; fuzzy matching supplements FTS.

SQLAlchemy creates missing tables at startup. The current release does not yet have Alembic versioned schema migrations, so back up a database before upgrading between incompatible schema versions.

## Boundaries

Adapters do not download or authenticate. The download manager accepts only catalogued direct links, explicit approval, explicit public-domain/open-access provenance, and configured hosts. Open Library and Internet Archive availability markers do not grant download rights. No downloaded content is executed or extracted to arbitrary paths.

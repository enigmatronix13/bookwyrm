# Troubleshooting

- **Input file rejected:** use `.txt` or `.csv`. A CSV needs a `title` header. Text files use blank-delimited title/author pairs or `Title, Author` lines.
- **`no_match`:** enabled catalogues returned no matching records. Check the spelling, author, and source connectivity.
- **`sources_failed`:** every enabled source failed for that book. Try `bookwyrm sources check` and inspect the network or provider response.
- **`not_eligible`:** the catalogue did not provide a supported EPUB/PDF with clear public-domain or open-access status and a license statement. Bookwyrm records the reason and does not download it.
- **`approval_required`:** an eligible result needs a choice. Run from a terminal with `approval_mode = "interactive"`, or review the report and rerun with the desired setup.
- **`failed`:** inspect the report reason. Bookwyrm removes incomplete temporary files. Run the same `bookwyrm run FILE` command again to retry failed items; valid prior downloads are skipped.
- **Host rejected:** the direct file host is not in `allowed_download_hosts`. Add it only after confirming the source's link and rights, and only if you trust that host.
- **File verification failed:** the downloaded content was empty, over the size limit, encrypted, corrupt, or not a valid EPUB/PDF. Bookwyrm does not keep the partial file.
- **Duplicate:** a file with the same SHA-256 is already stored. Bookwyrm reuses the saved file rather than storing another copy.
- **Database path error:** check directory permissions and `BOOKWYRM_DATABASE`. The database keeps absolute paths for acquired files, so moving files requires updating the configured output or restoring the files in place.

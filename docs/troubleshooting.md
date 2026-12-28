# Troubleshooting

- **Invalid input row:** use a nonempty title and a valid ISBN-10/13 checksum. The error includes a CSV line or JSON item number.
- **No discovery results:** providers may rate limit, block egress, or return no records. Run `bookwyrm sources check`; discovery saves any successful providers and exits nonzero only if every enabled provider fails.
- **HTTP 403:** the hostname is not allowed by the environment's restricted egress policy or the provider refused the request. Add only the required provider host in environment settings, then save/publish that configuration before retrying.
- **Acquisition is refused:** check the stored edition's access and license fields. Unknown, commercial, and lending results are intentionally ineligible. `--approve` does not override missing rights or a disallowed host.
- **Invalid file or size:** corrupt, encrypted, empty, or oversized files are rejected and partial temporary files are removed. Check provider format/terms and retry a different explicitly listed format.
- **Duplicate acquisition:** identical SHA-256 content is recognized and not stored twice.
- **Missing file:** `bookwyrm verify` reports it. Keep a backup before moving library files; the database stores absolute paths.
- **Database write error:** check directory permissions and `BOOKWYRM_DATABASE`. Existing schema upgrades are not migrated automatically; back up before trying a newer schema.

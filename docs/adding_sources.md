# Adding a catalogue source

Implement `search(BookInput) -> list[EditionCandidate]` in `src/bookwyrm/sources.py` or a dedicated adapter module. Register it in `default_sources` and add its name to the default `Settings.enabled_sources` tuple.

Every candidate must include a stable provider identifier, source name, normalized bibliographic data, access classification, and provider record URL. Preserve provider source information in `EditionCandidate`; do not infer download permission from a title match or from an unlabeled file URL. For downloadable files, require an explicit public-domain or recognized open-access license, expose a direct HTTPS `download_links` entry, and add the actual file host to `allowed_download_hosts` only after checking the provider's terms. The download manager still validates every redirect against that explicit host list.

Use bounded timeouts, a descriptive User-Agent, TLS verification, and `follow_redirects=False`. Parse XML with entities and network access disabled. Do not add login, lending bypass, DRM removal, or paywall/captcha circumvention. Add respx tests for success, malformed/error responses, and access restrictions. Live provider tests must remain optional.

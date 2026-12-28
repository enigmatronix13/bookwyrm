# Adding a catalogue source

A source implements `search(BookInput) -> list[EditionCandidate]` in `src/bookwyrm/sources.py` and is registered in `default_sources`. Keep the adapter read-only and use the provider's documented API or catalogue. Add its name to the default enabled source tuple in `src/bookwyrm/config.py` only when it is ready to search.

Set `access` conservatively. A scan or file link does not establish permission. Only use `PUBLIC_DOMAIN` when the source explicitly identifies the record as public domain, or `OPEN_ACCESS` when an explicit open license is present. Keep lending, commercial, and unclear records ineligible. Include only direct file links advertised by the source; do not follow or automate around DRM, login, paywall, CAPTCHA, or lending controls.

Add a mocked response test for catalogue parsing, access classification, file formats, and link provenance. Do not describe an adapter as live-verified based on a mock. The `sources check` command can observe live catalogue responses in an environment, but file access and licensing still need separate verification.

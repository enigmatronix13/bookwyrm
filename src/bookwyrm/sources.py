"""Read-only adapters for public bibliographic catalogues."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol
from urllib.parse import quote, urlparse

import httpx
from lxml import etree

from .models import AccessStatus, BookInput, EditionCandidate

USER_AGENT = "Bookwyrm/0.1 (open-source digital library; contact: maintainers via repository)"

# Entries without an adapter remain visibly catalogue-only or user-configured.
SOURCE_CATALOG: dict[str, tuple[str, str, str]] = {
    "gutenberg": (
        "Project Gutenberg",
        "https://www.gutenberg.org/",
        "download-capable (Gutendex adapter)",
    ),
    "standard_ebooks": (
        "Standard Ebooks",
        "https://standardebooks.org/",
        "download-capable (OPDS adapter)",
    ),
    "internet_archive": ("Internet Archive", "https://archive.org/", "catalogue; access varies"),
    "wikisource": ("Wikisource", "https://wikisource.org/", "catalogue-only; adapter unavailable"),
    "openlibrary": ("Open Library", "https://openlibrary.org/", "catalogue-only; lending restrictions apply"),
    "doab": ("Directory of Open Access Books", "https://www.doabooks.org/", "catalogue; licensed links only"),
    "oapen": ("OAPEN", "https://www.oapen.org/", "catalogue-only; adapter unavailable"),
    "open_textbook_library": (
        "Open Textbook Library",
        "https://open.umn.edu/opentextbooks",
        "catalogue-only; adapter unavailable",
    ),
    "open_book_publishers": (
        "Open Book Publishers",
        "https://www.openbookpublishers.com/",
        "catalogue-only; adapter unavailable",
    ),
    "oceanofpdf": (
        "OceanofPDF",
        "https://oceanofpdf.com/",
        "user-configured; disabled pending user authorization and rights verification",
    ),
}


class Source(Protocol):
    name: str
    timeout: float

    async def search(self, book: BookInput) -> list[EditionCandidate]: ...


class OpenLibrary:
    """Bibliographic search only; never treats a scan indicator as a download grant."""

    name = "openlibrary"
    endpoint = "https://openlibrary.org/search.json"
    timeout = 20.0

    async def search(self, book: BookInput) -> list[EditionCandidate]:
        params: dict[str, str | int] = {"limit": 10}
        if book.isbn:
            params["isbn"] = book.isbn
        else:
            params["title"] = book.title
            if book.author:
                params["author"] = book.author
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as client:
            response = await client.get(
                self.endpoint, params=httpx.QueryParams(params), headers={"User-Agent": USER_AGENT}
            )
            response.raise_for_status()
        output = []
        for doc in response.json().get("docs", []):
            access = (
                AccessStatus.LENDING
                if doc.get("ebook_access") == "borrowable"
                else AccessStatus.UNKNOWN
            )
            output.append(
                EditionCandidate(
                    source=self.name,
                    source_id=doc.get("key", "unknown"),
                    title=doc.get("title") or "Untitled",
                    authors=tuple(doc.get("author_name", [])),
                    isbn=(doc.get("isbn") or [None])[0],
                    year=doc.get("first_publish_year"),
                    language=(doc.get("language") or [None])[0],
                    publisher=(doc.get("publisher") or [None])[0],
                    access=access,
                    url=f"https://openlibrary.org{doc['key']}" if doc.get("key") else None,
                )
            )
        return output


class Gutenberg:
    """Gutendex search. Only explicit copyright=false records are marked public domain."""

    name = "gutenberg"
    endpoint = "https://gutendex.com/books/"
    timeout = 20.0

    async def search(self, book: BookInput) -> list[EditionCandidate]:
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as client:
            response = await client.get(
                self.endpoint, params={"search": book.title}, headers={"User-Agent": USER_AGENT}
            )
            response.raise_for_status()
        output = []
        for doc in response.json().get("results", []):
            links = {
                fmt: url
                for fmt, url in doc.get("formats", {}).items()
                if fmt in {"application/epub+zip", "application/pdf", "text/plain; charset=utf-8"}
            }
            formats = tuple(
                sorted(
                    "epub" if "epub" in fmt else "pdf" if "pdf" in fmt else "txt" for fmt in links
                )
            )
            authors = tuple(a.get("name", "") for a in doc.get("authors", []) if a.get("name"))
            access = (
                AccessStatus.PUBLIC_DOMAIN
                if doc.get("copyright") is False
                else (
                    AccessStatus.COMMERCIAL
                    if doc.get("copyright") is True
                    else AccessStatus.UNKNOWN
                )
            )
            output.append(
                EditionCandidate(
                    source=self.name,
                    source_id=str(doc["id"]),
                    title=doc.get("title") or "Untitled",
                    authors=authors,
                    formats=formats,
                    download_links={
                        ("epub" if "epub" in fmt else "pdf" if "pdf" in fmt else "txt"): url
                        for fmt, url in links.items()
                    },
                    access=access,
                    license="Project Gutenberg public domain status; verify territory"
                    if access == AccessStatus.PUBLIC_DOMAIN
                    else None,
                    url=f"https://www.gutenberg.org/ebooks/{doc['id']}",
                )
            )
        return output


class InternetArchive:
    """Search IA metadata; availability is unknown unless an explicit license is recorded."""

    name = "internet_archive"
    endpoint = "https://archive.org/advancedsearch.php"
    timeout = 20.0

    async def search(self, book: BookInput) -> list[EditionCandidate]:
        params: list[tuple[str, str | int | float | bool | None]] = [
            ("q", f'title:"{book.title}" AND mediatype:texts'),
            ("fl[]", "identifier"),
            ("fl[]", "title"),
            ("fl[]", "creator"),
            ("fl[]", "year"),
            ("fl[]", "language"),
            ("fl[]", "licenseurl"),
            ("fl[]", "rights"),
            ("rows", "10"),
            ("output", "json"),
        ]
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as client:
            response = await client.get(
                self.endpoint, params=httpx.QueryParams(params), headers={"User-Agent": USER_AGENT}
            )
            response.raise_for_status()
        output = []
        for doc in response.json().get("response", {}).get("docs", []):
            license_url = doc.get("licenseurl")
            right = str(doc.get("rights", "")).casefold()
            license_text = str(license_url or doc.get("rights") or "")
            if license_url and any(
                term in license_url.casefold()
                for term in ("creativecommons.org/licenses/", "publicdomain/")
            ):
                access = AccessStatus.OPEN_ACCESS
            elif "public domain" in right:
                access = AccessStatus.PUBLIC_DOMAIN
            elif "borrow" in right or "lending" in right:
                access = AccessStatus.LENDING
            else:
                access = AccessStatus.UNKNOWN
            creator = doc.get("creator", [])
            authors = (creator,) if isinstance(creator, str) else tuple(creator or ())
            identifier = doc.get("identifier", "")
            output.append(
                EditionCandidate(
                    source=self.name,
                    source_id=identifier,
                    title=doc.get("title") or "Untitled",
                    authors=authors,
                    year=_as_year(doc.get("year")),
                    language=_first(doc.get("language")),
                    access=access,
                    license=license_text or None,
                    url=f"https://archive.org/details/{quote(identifier)}",
                )
            )
        return output


class Crossref:
    """Crossref bibliographic metadata; it does not provide a permitted-file assertion."""

    name = "crossref"
    endpoint = "https://api.crossref.org/works"
    timeout = 20.0

    async def search(self, book: BookInput) -> list[EditionCandidate]:
        params: dict[str, str | int] = {"query.title": book.title, "rows": 10}
        if book.author:
            params["query.author"] = book.author
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as client:
            response = await client.get(
                self.endpoint, params=params, headers={"User-Agent": USER_AGENT}
            )
            response.raise_for_status()
        output = []
        for doc in response.json().get("message", {}).get("items", []):
            title = _first(doc.get("title")) or "Untitled"
            authors = tuple(
                " ".join(filter(None, (person.get("given"), person.get("family"))))
                for person in doc.get("author", [])
            )
            year = None
            issued = doc.get("issued", {}).get("date-parts", [[]])
            if issued and issued[0]:
                year = _as_year(issued[0][0])
            doi = doc.get("DOI", "")
            output.append(
                EditionCandidate(
                    source=self.name,
                    source_id=doi or title,
                    title=title,
                    authors=authors,
                    isbn=(doc.get("ISBN") or [None])[0],
                    year=year,
                    publisher=doc.get("publisher"),
                    access=AccessStatus.UNKNOWN,
                    url=f"https://doi.org/{quote(doi)}" if doi else None,
                )
            )
        return output


class DOAB:
    """DOAB catalogue search; full-text rights require an explicit recognized license."""

    name = "doab"
    endpoint = "https://directory.doabooks.org/api/v2/search/books"
    timeout = 20.0

    async def search(self, book: BookInput) -> list[EditionCandidate]:
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as client:
            response = await client.get(
                self.endpoint,
                params={"query": book.title, "page": 0, "size": 10},
                headers={"User-Agent": USER_AGENT},
            )
            response.raise_for_status()
        payload = response.json()
        rows = payload.get("content", payload.get("results", payload.get("items", [])))
        output = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            doc = row.get("book", row)
            if not isinstance(doc, dict):
                continue
            title = _first(doc.get("title")) or _first(doc.get("name")) or "Untitled"
            raw_authors = doc.get("authors", doc.get("author", []))
            authors: tuple[str, ...]
            if isinstance(raw_authors, str):
                authors = (raw_authors,)
            elif isinstance(raw_authors, list):
                authors = tuple(
                    value if isinstance(value, str) else str(value.get("name", ""))
                    for value in raw_authors
                    if isinstance(value, (str, dict))
                )
            else:
                authors = ()
            license_value = _first(doc.get("license")) or doc.get("licenseUrl")
            license_text = license_value if isinstance(license_value, str) else None
            normalized_license = (license_text or "").casefold()
            allowed_license = any(
                license_id in normalized_license
                for license_id in (
                    "creativecommons.org/licenses/",
                    "creativecommons.org/publicdomain/",
                )
            ) or normalized_license in {"cc by", "cc by-sa", "cc by-nc", "cc0"}
            full_text = doc.get("fullTextUrl") or doc.get("downloadUrl")
            download_links: dict[str, str] = {}
            if allowed_license and isinstance(full_text, str):
                parsed = urlparse(full_text)
                if parsed.scheme == "https" and parsed.hostname:
                    suffix = parsed.path.rsplit(".", 1)[-1].casefold()
                    if suffix in {"epub", "pdf"}:
                        download_links[suffix] = full_text
            identifier = str(doc.get("id") or doc.get("doi") or title)
            output.append(
                EditionCandidate(
                    source=self.name,
                    source_id=identifier,
                    title=title,
                    authors=authors,
                    isbn=_first(doc.get("isbn")),
                    year=_as_year(doc.get("year") or doc.get("publicationDate")),
                    language=_first(doc.get("language")),
                    publisher=_first(doc.get("publisher")),
                    access=AccessStatus.OPEN_ACCESS if allowed_license else AccessStatus.UNKNOWN,
                    license=license_text,
                    download_links=download_links,
                    formats=tuple(download_links),
                    url=f"https://directory.doabooks.org/handle/{quote(identifier)}",
                )
            )
        return output


def _first(value: object) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, Sequence) and value and isinstance(value[0], str):
        return value[0]
    return None


def _as_year(value: object) -> int | None:
    if isinstance(value, list) and value:
        value = value[0]
    if not isinstance(value, (str, int)):
        return None
    if isinstance(value, str) and len(value) >= 4 and value[:4].isdigit():
        value = value[:4]
    try:
        year = int(value)
    except ValueError:
        return None
    return year if 1 <= year <= 2200 else None


class StandardEbooks:
    """Public-domain OPDS catalogue. Accepts only its own HTTPS acquisition URLs."""

    name = "standard_ebooks"
    endpoint = "https://standardebooks.org/opds/all"
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    timeout = 20.0

    async def search(self, book: BookInput) -> list[EditionCandidate]:
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as client:
            response = await client.get(self.endpoint, headers={"User-Agent": USER_AGENT})
            response.raise_for_status()
        parser = etree.XMLParser(
            resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False
        )
        root = etree.fromstring(response.content, parser)
        needle = book.title.casefold()
        candidates = []
        for entry in root.xpath("//atom:entry", namespaces=self.ns):
            title = entry.findtext("{http://www.w3.org/2005/Atom}title") or "Untitled"
            if needle not in title.casefold() and title.casefold() not in needle:
                continue
            identifier = entry.findtext("{http://www.w3.org/2005/Atom}id") or title
            authors = tuple(
                x.findtext("{http://www.w3.org/2005/Atom}name") or ""
                for x in entry.findall("{http://www.w3.org/2005/Atom}author")
            )
            links: dict[str, str] = {}
            for link in entry.findall("{http://www.w3.org/2005/Atom}link"):
                href = link.get("href", "")
                if "acquisition" in link.get("rel", "") and href.startswith(
                    "https://standardebooks.org/"
                ):
                    fmt = (
                        "epub"
                        if "epub" in link.get("type", "")
                        else "kepub"
                        if "kepub" in link.get("type", "")
                        else ""
                    )
                    if fmt:
                        links[fmt] = href
            candidates.append(
                EditionCandidate(
                    source=self.name,
                    source_id=identifier,
                    title=title,
                    authors=authors,
                    formats=tuple(links),
                    download_links=links,
                    access=AccessStatus.PUBLIC_DOMAIN,
                    license="Standard Ebooks public domain work; verify territory",
                    url=identifier if identifier.startswith("https://") else None,
                )
            )
        return candidates


def default_sources(request_timeout: float = 20.0) -> list[Source]:
    sources: list[Source] = [
        OpenLibrary(),
        Gutenberg(),
        InternetArchive(),
        Crossref(),
        DOAB(),
        StandardEbooks(),
    ]
    for source in sources:
        source.timeout = request_timeout
    return sources


class SourceRegistry:
    """Named adapters with duplicate protection."""

    def __init__(self, sources: list[Source] | None = None, request_timeout: float = 20.0) -> None:
        self._sources: dict[str, Source] = {}
        for source in sources if sources is not None else default_sources(request_timeout):
            self.register(source)

    def register(self, source: Source) -> None:
        if source.name in self._sources:
            raise ValueError(f"Source already registered: {source.name}")
        self._sources[source.name] = source

    def get(self, name: str) -> Source:
        try:
            return self._sources[name]
        except KeyError as exc:
            raise ValueError(
                f"Unknown source {name!r}; available: {', '.join(sorted(self._sources))}"
            ) from exc

    def all(self) -> list[Source]:
        return list(self._sources.values())

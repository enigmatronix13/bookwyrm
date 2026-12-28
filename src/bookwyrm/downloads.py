"""Explicitly approved, bounded, verified downloads from a small HTTPS host set."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pymupdf as fitz
from ebooklib import epub

from .database import Acquisition, Edition, Library
from .models import AccessStatus

ALLOWED_DOWNLOAD_HOSTS = {
    "www.gutenberg.org",
    "gutenberg.org",
    "standardebooks.org",
    "www.standardebooks.org",
}
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
MAX_REDIRECTS = 3


class DownloadError(RuntimeError):
    """A download or validation failed without leaving a partial library file."""


class DownloadManager:
    def __init__(
        self,
        library: Library,
        root: Path | None = None,
        max_bytes: int = MAX_DOWNLOAD_BYTES,
        retries: int = 2,
        allowed_hosts: tuple[str, ...] | None = None,
    ) -> None:
        self.library = library
        self.root = (
            root or Path(os.getenv("BOOKWYRM_LIBRARY", "~/Books/Bookwyrm")).expanduser()
        ).resolve()
        self.max_bytes = max_bytes
        self.retries = max(0, retries)
        self.allowed_hosts = set(ALLOWED_DOWNLOAD_HOSTS if allowed_hosts is None else allowed_hosts)

    async def acquire(self, edition: Edition, fmt: str, approved: bool = False) -> Acquisition:
        if not approved:
            raise DownloadError("Explicit approval is required; rerun with --approve")
        if edition.access not in (AccessStatus.PUBLIC_DOMAIN.value, AccessStatus.OPEN_ACCESS.value):
            raise DownloadError(f"Access status {edition.access!r} is not eligible for download")
        if not edition.license:
            raise DownloadError("No explicit license or public-domain provenance is recorded")
        fmt = fmt.casefold().lstrip(".")
        url = edition.download_links.get(fmt)
        if not url:
            raise DownloadError(f"No permitted {fmt} file is listed by this catalogue record")
        self.root.mkdir(parents=True, exist_ok=True)
        title_parts = self.library.get_book(edition.book_id)
        title = title_parts.title if title_parts else edition.title
        author = (
            title_parts.author
            if title_parts
            else (edition.authors[0] if edition.authors else "Unknown author")
        )
        stem = _slug(f"{author} - {title}")[:160].strip("._-") or "book"
        destination = (self.root / f"{stem}.{fmt}").resolve()
        if destination.parent != self.root:
            raise DownloadError("Unsafe destination path")
        temp_fd, temp_name = tempfile.mkstemp(prefix=".bookwyrm-", suffix=".part", dir=self.root)
        os.close(temp_fd)
        temp_path = Path(temp_name)
        try:
            digest, size = await self._download(url, temp_path)
            validate_file(temp_path, fmt)
            # Duplicate files share one stored object and one acquisition record.
            prior = next(
                (item for item in self.library.acquisitions() if item.sha256 == digest), None
            )
            if prior and Path(prior.path).is_file():
                temp_path.unlink(missing_ok=True)
                return prior
            destination = _place_without_overwrite(temp_path, self.root, stem, edition.id, fmt)
            try:
                return self.library.record_acquisition(edition.id, destination, digest, size, fmt)
            except Exception:
                destination.unlink(missing_ok=True)
                raise
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise

    async def _download(self, url: str, target: Path) -> tuple[str, int]:
        current = _checked_url(url, self.allowed_hosts)
        retries_left = self.retries
        redirects = 0
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
            while redirects <= MAX_REDIRECTS:
                try:
                    async with client.stream(
                        "GET", current, headers={"User-Agent": "Bookwyrm/0.1"}
                    ) as response:
                        if response.is_redirect:
                            location = response.headers.get("location")
                            if not location:
                                raise DownloadError(
                                    "Catalogue returned a redirect without a location"
                                )
                            current = _checked_url(
                                str(response.url.join(location)), self.allowed_hosts
                            )
                            redirects += 1
                            continue
                        if response.status_code in (429, 500, 502, 503, 504):
                            if retries_left:
                                retries_left -= 1
                                await asyncio.sleep(0.25 * (self.retries - retries_left))
                                continue
                            raise DownloadError(
                                f"Temporary download failure: HTTP {response.status_code}"
                            )
                        response.raise_for_status()
                        announced = response.headers.get("content-length")
                        if announced:
                            try:
                                if int(announced) > self.max_bytes:
                                    raise DownloadError(
                                        "File exceeds the configured download size limit"
                                    )
                            except ValueError as exc:
                                raise DownloadError(
                                    "Invalid Content-Length from catalogue"
                                ) from exc
                        hasher = hashlib.sha256()
                        size = 0
                        with target.open("wb") as handle:
                            async for chunk in response.aiter_bytes():
                                size += len(chunk)
                                if size > self.max_bytes:
                                    raise DownloadError(
                                        "File exceeds the configured download size limit"
                                    )
                                hasher.update(chunk)
                                handle.write(chunk)
                        if size == 0:
                            raise DownloadError("Catalogue returned an empty file")
                        return hasher.hexdigest(), size
                except httpx.TransportError as exc:
                    if retries_left:
                        retries_left -= 1
                        await asyncio.sleep(0.25 * (self.retries - retries_left))
                        continue
                    raise DownloadError(f"Download network failure: {exc}") from exc
            raise DownloadError("Too many redirects")


def validate_file(path: Path, fmt: str) -> None:
    """Validate file structure without executing or extracting its contents."""
    if fmt == "epub":
        if not zipfile.is_zipfile(path):
            raise DownloadError("Downloaded EPUB is not a ZIP container")
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                if "mimetype" not in names or "META-INF/container.xml" not in names:
                    raise DownloadError("EPUB is missing required container files")
                if (
                    names[0] != "mimetype"
                    or archive.getinfo("mimetype").compress_type != zipfile.ZIP_STORED
                ):
                    raise DownloadError("EPUB mimetype must be first and uncompressed")
                if sum(member.file_size for member in archive.infolist()) > 500 * 1024 * 1024:
                    raise DownloadError("EPUB expands beyond the safety limit")
                if archive.read("mimetype") != b"application/epub+zip":
                    raise DownloadError("EPUB has an invalid mimetype")
                bad_member = archive.testzip()
                if bad_member:
                    raise DownloadError(f"EPUB contains corrupt member {bad_member!r}")
            book = epub.read_epub(str(path), options={"ignore_ncx": True})
            if not book.get_items():
                raise DownloadError("EPUB contains no readable items")
        except (zipfile.BadZipFile, KeyError, OSError, ValueError) as exc:
            if isinstance(exc, DownloadError):
                raise
            raise DownloadError(f"Invalid EPUB: {exc}") from exc
    elif fmt == "pdf":
        try:
            with fitz.open(path) as document:
                if document.is_encrypted or document.page_count < 1:
                    raise DownloadError("PDF is encrypted or contains no pages")
        except (fitz.FileDataError, RuntimeError) as exc:
            raise DownloadError(f"Invalid PDF: {exc}") from exc
    elif fmt in {"txt", "text"}:
        try:
            if not path.read_text(encoding="utf-8").strip():
                raise DownloadError("Text file is empty")
        except UnicodeDecodeError as exc:
            raise DownloadError("Text file is not valid UTF-8") from exc
    else:
        raise DownloadError(f"Unsupported format: {fmt}")


def _checked_url(url: str, allowed_hosts: set[str] | None = None) -> str:
    parsed = urlparse(url)
    hosts = allowed_hosts or ALLOWED_DOWNLOAD_HOSTS
    if parsed.scheme != "https" or parsed.hostname not in hosts:
        raise DownloadError("Download URL must use HTTPS on a supported catalogue host")
    if parsed.username or parsed.password or parsed.port not in (None, 443):
        raise DownloadError("Download URL contains disallowed authority information")
    return url


def _slug(value: str) -> str:
    normalized = re.sub(r"[^\w.-]+", "_", value, flags=re.UNICODE)
    return re.sub(r"_+", "_", normalized).strip("._-")


def _place_without_overwrite(
    temp_path: Path, root: Path, stem: str, edition_id: str, fmt: str
) -> Path:
    for suffix in (
        "",
        f"-{edition_id[:8]}",
        *[f"-{edition_id[:8]}-{index}" for index in range(1, 1000)],
    ):
        destination = (root / f"{stem}{suffix}.{fmt}").resolve()
        if destination.parent != root:
            raise DownloadError("Unsafe destination path")
        try:
            os.link(temp_path, destination)
        except FileExistsError:
            continue
        temp_path.unlink()
        return destination
    raise DownloadError("Could not choose a unique destination filename")

from __future__ import annotations

import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urlparse

import httpx


class IngestionError(ValueError):
    """Raised when a blog post URL or markdown payload cannot be ingested."""


class _ArticleTextExtractor(HTMLParser):
    SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "aside"}
    BLOCK_TAGS = {"p", "div", "article", "section", "br", "li", "h1", "h2", "h3", "h4"}

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_title = False
        self._in_h1 = False
        self.title_parts: list[str] = []
        self.h1_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
        elif t == "title":
            self._in_title = True
        elif t == "h1":
            self._in_h1 = True
        if t in self.BLOCK_TAGS and self._skip_depth == 0:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif t == "title":
            self._in_title = False
        elif t == "h1":
            self._in_h1 = False
        if t in self.BLOCK_TAGS and self._skip_depth == 0:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._in_h1:
            self.h1_parts.append(data)
        self.text_parts.append(data)

    def result(self) -> tuple[str, str]:
        h1 = " ".join("".join(self.h1_parts).split())
        title = " ".join("".join(self.title_parts).split())
        raw_text = "".join(self.text_parts)
        lines = [" ".join(line.split()) for line in raw_text.splitlines()]
        cleaned = "\n".join(line for line in lines if line)
        return (h1 or title), cleaned


def validate_fetch_url(url: str) -> str:
    """Validate URL scheme and block private/loopback addresses (basic SSRF protection)."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise IngestionError("Only http:// and https:// URLs are allowed.")
    if not parsed.hostname:
        raise IngestionError("URL must include a valid hostname.")

    hostname = parsed.hostname.lower()
    if hostname in {"localhost"} or hostname.endswith(".local"):
        raise IngestionError("Fetching localhost or .local URLs is not allowed.")

    try:
        ip = ipaddress.ip_address(hostname)
        ips = [ip]
    except ValueError:
        try:
            infos = socket.getaddrinfo(hostname, None)
            ips = [ipaddress.ip_address(info[4][0]) for info in infos]
        except socket.gaierror as exc:
            raise IngestionError(f"Could not resolve hostname '{hostname}'.") from exc

    for ip in ips:
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise IngestionError(
                f"URL resolves to disallowed non-public IP address ({ip})."
            )
    return parsed.geturl()


def extract_markdown_post(markdown: str, explicit_title: str | None = None) -> tuple[str, str]:
    content = markdown.strip()
    if not content:
        raise IngestionError("Markdown content cannot be empty.")

    title = (explicit_title or "").strip()
    if not title:
        match = re.search(r"^\s*#\s+(.+?)\s*$", content, flags=re.MULTILINE)
        if match:
            title = match.group(1).strip()
        else:
            first_line = next((ln.strip() for ln in content.splitlines() if ln.strip()), "")
            title = first_line[:90].rstrip("# ").strip() or "Untitled Post"
    return title, content


def fetch_url_post(
    url: str,
    explicit_title: str | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    skip_dns_check: bool = False,
) -> tuple[str, str, str]:
    """Fetch a blog post from a URL and extract (normalized_url, title, content)."""
    if skip_dns_check:
        parsed = urlparse(url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise IngestionError("Only valid http:// and https:// URLs are allowed.")
        target_url = parsed.geturl()
    else:
        target_url = validate_fetch_url(url)

    try:
        with httpx.Client(
            timeout=15.0,
            follow_redirects=True,
            transport=transport,
            headers={"User-Agent": "omnipost-engine/1.0 (+social-media-studio)"},
        ) as client:
            response = client.get(target_url)
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise IngestionError(f"Failed to fetch URL '{target_url}': {exc}") from exc

    content_type = response.headers.get("content-type", "").lower()
    raw_body = response.text

    if "html" in content_type or "<html" in raw_body[:500].lower():
        parser = _ArticleTextExtractor()
        parser.feed(raw_body)
        extracted_title, cleaned_content = parser.result()
        title = (explicit_title or extracted_title or target_url).strip()
        content = cleaned_content.strip()
    else:
        title, content = extract_markdown_post(raw_body, explicit_title=explicit_title)

    if len(content) < 20:
        raise IngestionError("Fetched URL did not contain enough readable text.")

    return target_url, title, content

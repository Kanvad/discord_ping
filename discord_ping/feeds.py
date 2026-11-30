"""GitHub releases.atom feed loading, fetching, and XML parsing."""

from __future__ import annotations

import html
import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

ATOM_NS = "http://www.w3.org/2005/Atom"
DEFAULT_USER_AGENT = "DiscordBot (https://github.com/discord-ping, 1.0)"
_SHORTHAND_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class ReleaseEntry:
    """Single release item parsed from an Atom feed."""

    entry_id: str
    title: str
    url: str
    updated: str
    author: str
    summary: str


class _HTMLTextExtractor(HTMLParser):
    """Extract clean plain text from HTML release notes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in {"script", "style"}:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if lower in {"br", "p", "div", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self._chunks.append("\n")
        elif lower == "li":
            self._chunks.append("\n• ")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if not self._skip_depth and lower in {"p", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self._chunks.append(data)

    def get_text(self) -> str:
        raw = html.unescape("".join(self._chunks))
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        cleaned: list[str] = []
        for line in lines:
            if line:
                cleaned.append(line)
            elif cleaned and cleaned[-1] != "":
                cleaned.append("")
        return "\n".join(cleaned).strip()


def html_to_text(raw_html: str, max_length: int = 500) -> str:
    """Convert Atom HTML content into concise readable text for Discord embeds."""
    if not raw_html:
        return ""
    parser = _HTMLTextExtractor()
    parser.feed(raw_html)
    parser.close()
    text = parser.get_text()
    if max_length > 3 and len(text) > max_length:
        return text[: max_length - 3].rstrip() + "..."
    return text


def _extract_github_owner_repo(path: str) -> tuple[str, str] | None:
    """Extract (owner, repo) from a GitHub URL path with at least two segments."""
    parts = [part for part in path.split("/") if part]
    if len(parts) < 2:
        return None
    owner = parts[0]
    repo = parts[1].removesuffix(".git")
    if not owner or not repo:
        return None
    return owner, repo


def normalize_feed_url(raw: str) -> str:
    """Normalize a GitHub repo/release URL or shorthand into a releases.atom URL."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Feed URL trống.")

    if _SHORTHAND_REPO_RE.match(cleaned):
        owner, repo = cleaned.split("/", 1)
        return f"https://github.com/{owner}/{repo.removesuffix('.git')}/releases.atom"

    if cleaned.startswith(("github.com/", "www.github.com/")):
        cleaned = f"https://{cleaned}"

    parsed = urlparse(cleaned)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        if parsed.netloc.lower() in {"github.com", "www.github.com"}:
            trimmed_path = parsed.path.rstrip("/")
            if trimmed_path.endswith(".atom"):
                return f"https://github.com{trimmed_path}"
            owner_repo = _extract_github_owner_repo(parsed.path)
            if owner_repo is not None:
                owner, repo = owner_repo
                return f"https://github.com/{owner}/{repo}/releases.atom"
        return cleaned

    raise ValueError(f"Link feed không hợp lệ: {raw}")


def extract_repo_name(feed_url: str, fallback_title: str = "") -> str:
    """Extract 'owner/repo' from a GitHub feed URL, falling back to title or URL."""
    parsed = urlparse(feed_url)
    if parsed.netloc.lower() in {"github.com", "www.github.com"}:
        owner_repo = _extract_github_owner_repo(parsed.path)
        if owner_repo is not None:
            owner, repo = owner_repo
            return f"{owner}/{repo}"
    if fallback_title.strip():
        return fallback_title.strip()
    return feed_url


def load_feed_urls(path: Path) -> list[str]:
    """Load, normalize, and deduplicate feed URLs from feeds.txt."""
    if not path.is_file():
        return []

    seen: set[str] = set()
    urls: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if " #" in line:
            line = line.split(" #", 1)[0].strip()
        if not line:
            continue
        normalized = normalize_feed_url(line)
        if normalized not in seen:
            seen.add(normalized)
            urls.append(normalized)
    return urls


def _find_child(element: ET.Element, tag: str) -> ET.Element | None:
    """Find a child element with Atom namespace or without namespace."""
    child = element.find(f"{{{ATOM_NS}}}{tag}")
    if child is not None:
        return child
    return element.find(tag)


def _find_children(element: ET.Element, tag: str) -> list[ET.Element]:
    """Find child elements with Atom namespace or without namespace."""
    children = element.findall(f"{{{ATOM_NS}}}{tag}")
    if children:
        return children
    return element.findall(tag)


def _child_text(element: ET.Element, tag: str) -> str:
    child = _find_child(element, tag)
    if child is None or child.text is None:
        return ""
    return child.text.strip()


def _extract_entry_url(entry_el: ET.Element, feed_url: str) -> str:
    links = _find_children(entry_el, "link")
    for link in links:
        rel = link.attrib.get("rel", "alternate")
        href = link.attrib.get("href", "").strip()
        if rel == "alternate" and href:
            return href
    for link in links:
        href = link.attrib.get("href", "").strip()
        if href:
            return href
    return feed_url


def _extract_author(entry_el: ET.Element) -> str:
    author_el = _find_child(entry_el, "author")
    if author_el is None:
        return ""
    return _child_text(author_el, "name")


def parse_atom_feed(xml_bytes: bytes, feed_url: str) -> tuple[str, list[ReleaseEntry]]:
    """Parse Atom XML bytes into (repo_name, entries) ordered newest-first."""
    root = ET.fromstring(xml_bytes)
    feed_title = _child_text(root, "title")
    repo_name = extract_repo_name(feed_url, fallback_title=feed_title)

    entries: list[ReleaseEntry] = []
    for entry_el in _find_children(root, "entry"):
        entry_url = _extract_entry_url(entry_el, feed_url)
        title = _child_text(entry_el, "title") or "New Release"
        entry_id = _child_text(entry_el, "id") or entry_url or title
        updated = _child_text(entry_el, "updated") or _child_text(entry_el, "published")
        author = _extract_author(entry_el)
        raw_content = _child_text(entry_el, "content") or _child_text(entry_el, "summary")
        summary = html_to_text(raw_content)

        entries.append(
            ReleaseEntry(
                entry_id=entry_id,
                title=title,
                url=entry_url,
                updated=updated,
                author=author,
                summary=summary,
            )
        )

    return repo_name, entries


def fetch_feed(feed_url: str, timeout: int = 15) -> tuple[str, list[ReleaseEntry]]:
    """Fetch an Atom feed over HTTP(S) and parse its entries."""
    req = urllib.request.Request(
        feed_url,
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        xml_bytes = resp.read()
    return parse_atom_feed(xml_bytes, feed_url)

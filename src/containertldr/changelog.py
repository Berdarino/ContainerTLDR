"""Release notes from a changelog: a text or Markdown file, a web page, or an RSS feed."""

import re
from collections.abc import Collection
from dataclasses import replace
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from xml.etree import ElementTree

import httpx
from packaging.version import Version

from .forge import ForgeError
from .releases import Release
from .versions import parse_version

MAX_BYTES = 5_000_000
MAX_VERSION_PAGES = 12  # for changelogs with a page per version
PLACEHOLDER = "{version}"

MAX_HEADING = 200  # characters; longer lines aren't headings

# A heading that names a version: "[1.2.3] - 2026-10-01", "v1.2.3 (2026-10-01)", "Mosquitto 2.1.4", "Release 19",
# "E.6. Release 18.1 #". Not "Upgrading from 1.2 to 1.3".
_VERSION_TITLE = re.compile(
    r"(?:[A-Z]\.\d+\.\s+)?"  # a chapter number
    r"(?:(?:release|version)\s+(?P<major>\d+)(?![\w.])|(?:[\w.-]*[a-z][\w.-]*\s+)?\[?v?(?P<version>\d+(?:\.\d+)+\S*))"
    r"(?P<rest>.*)",
    re.I,
)
_MARKDOWN = re.compile(r"(#{1,6})\s+(.*?)\s*#*")
_UNDERLINE = re.compile(r"([=~*-])\1{2,}\s*")
_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")


class Changelogs:
    """Reads changelogs, each once per run."""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.http = httpx.Client(
            headers={"User-Agent": "containertldr"}, timeout=30, follow_redirects=True, transport=transport
        )
        self._pages: dict[str, tuple[str, str]] = {}

    def between(
        self, url: str, current: str | None, new: str | None, tags: Collection[str] = (), page: str | None = None
    ) -> list[Release]:
        """The sections for the versions after current, up to and including new, oldest first.

        tags are the releases in between when current and new aren't versions. A url with {version} in it is a
        page per version, listed on the page above them. Links go to page if there is one, otherwise to url.
        Empty when the changelog doesn't have new, since it would leave out the update itself.
        """
        cur_v, new_v = parse_version(current), parse_version(new)
        versions = {v for tag in tags if (v := parse_version(tag))}

        def wanted(version: Version) -> bool:
            if not (cur_v and new_v):
                return version in versions
            return cur_v < version <= new_v and (new_v.is_prerelease or not version.is_prerelease)

        if PLACEHOLDER in url:
            found = self._from_pages(url, wanted, new_v)
        else:
            text, kind = self._read(url)
            found = {v: r for v, r in sections(text, page or url, kind).items() if wanted(v)}
        newest = new_v if cur_v and new_v else max(versions, default=None)
        return [found[v] for v in sorted(found)] if newest in found else []

    def latest(self, url: str, count: int) -> list[Release]:
        """The last few versions' sections, oldest first."""
        if PLACEHOLDER in url:
            pages = self._version_pages(url)
            newest = max((v for v in pages if not v.is_prerelease), default=None)
            found = self._from_pages(url, lambda v: v in sorted(pages)[-count:], newest)
        else:
            text, kind = self._read(url)
            found = {v: r for v, r in sections(text, url, kind).items() if not v.is_prerelease}
        return [found[v] for v in sorted(found)][-count:]

    def _from_pages(self, url: str, wanted, new: Version | None) -> dict[Version, Release]:
        pages = self._version_pages(url)
        versions = sorted(v for v in pages if wanted(v))
        found = {}
        for version in versions[-MAX_VERSION_PAGES:]:
            text, kind = self._read(pages[version])
            if section := sections(text, pages[version], kind).get(version):
                found[version] = section
        if len(found) < len(versions) and new in found:  # so the verdict knows that something's missing
            found[new] = replace(found[new], partial=True)
        return found

    def _version_pages(self, url: str) -> dict[Version, str]:
        """Each version's page, from the links on the page above them."""
        before, _, after = url.partition(PLACEHOLDER)
        index, _ = self._read(before, raw=True)
        path = httpx.URL(before).path
        links = re.findall(rf"{re.escape(path)}(\d[\w.-]*?){re.escape(after)}[\"'#?]", index)
        return {v: f"{before}{link}{after}" for link in links if (v := parse_version(link))}

    def _read(self, url: str, raw: bool = False) -> tuple[str, str]:
        """The text at url and what kind it is: html, rss or text. HTML is made into Markdown unless raw."""
        if url not in self._pages:
            data = b""
            with self.http.stream("GET", url) as r:
                if r.status_code >= 400:
                    raise ForgeError(f"can't read the changelog at {url}: HTTP {r.status_code}")
                for chunk in r.iter_bytes():
                    data += chunk
                    if len(data) > MAX_BYTES:  # the newest versions come first, so the rest can go
                        break
                kind = r.headers.get("Content-Type", "").lower()
            self._pages[url] = data.decode("utf-8", errors="replace"), kind
        text, content_type = self._pages[url]
        start = text[:500].lstrip().lower()
        if "html" in content_type or start.startswith(("<!doctype html", "<html")):
            return (text if raw else html_text(text)), "html"
        if start.startswith(("<?xml", "<rss")) and "<rss" in start:
            return text, "rss"
        return text, "text"


def sections(text: str, url: str, kind: str = "text") -> dict[Version, Release]:
    """A changelog's sections by version. If a version comes up twice, as when a page lists them first, the
    longest one counts."""
    return _feed(text, url) if kind == "rss" else _document(text, url, html=kind == "html")


def _document(text: str, url: str, html: bool) -> dict[Version, Release]:
    lines = text.splitlines()
    found: dict[Version, Release] = {}
    title, level, body = None, 0, []

    def close() -> None:
        if title and (version := _version(title)):
            date = _DATE.search(title["rest"])
            published = datetime.fromisoformat(date[1] + "T00:00:00+00:00") if date else None
            text = "\n".join(body).strip()
            if version not in found or len(text) > len(found[version].body):
                found[version] = Release(str(version), published, text, url)

    i = 0
    while i < len(lines):
        heading = _heading(lines, i)
        named = heading and _VERSION_TITLE.fullmatch(heading[1])
        if named and _is_title(named["rest"]):
            close()
            title, level, body = named, heading[0], []
            i += heading[2]
            continue
        if html and title and heading and heading[0] <= level:  # past the notes, into the rest of the page
            close()
            title = None
        body.append(lines[i])
        i += 1
    close()
    return found


def _version(title: re.Match) -> Version | None:
    return Version(title["major"]) if title["major"] else parse_version(title["version"])


def _heading(lines: list[str], i: int) -> tuple[int, str, int] | None:
    """The heading that starts at line i: its level, its text and how many lines it takes."""
    line = lines[i].strip()
    if len(line) > MAX_HEADING:
        return None
    if m := _MARKDOWN.fullmatch(line):
        return len(m[1]), _LINK.sub(r"\1", m[2]).strip("* "), 1
    if line and i + 1 < len(lines) and _UNDERLINE.fullmatch(lines[i + 1]) and not line.startswith(("-", "*")):
        return 1, line, 2
    return None


def _is_title(rest: str) -> bool:
    """Whether what follows the version is a date or a name, rather than the rest of a sentence."""
    return len(rest) <= 60 and not re.match(r"\s*(to|and|or|is|was|has|with|users?)\b", rest, re.I)


def _feed(text: str, url: str) -> dict[Version, Release]:
    found = {}
    try:
        items = ElementTree.fromstring(text).iter("item")
    except ElementTree.ParseError as e:
        raise ForgeError(f"can't read the feed at {url}: {e}") from e
    for item in items:
        named = _VERSION_TITLE.fullmatch((item.findtext("title") or "").strip()[:MAX_HEADING])
        if not named or not (version := _version(named)) or version in found:
            continue
        date = item.findtext("pubDate")
        body = html_text(item.findtext("description") or "")
        link = item.findtext("link") or url
        found[version] = Release(str(version), parsedate_to_datetime(date) if date else None, body, link)
    return found


def html_text(html: str) -> str:
    """The text of a web page as simple Markdown: headings, lists and paragraphs."""
    parser = _Text()
    parser.feed(html)
    parser.close()
    lines = (re.sub(r"[ \t\xa0]+", " ", line).strip() for line in "".join(parser.out).splitlines())
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return re.sub(r"^-\s+(?=\S)", "- ", text, flags=re.M).strip()


class _Text(HTMLParser):
    SKIP = {"script", "style", "nav", "header", "footer", "svg", "template", "noscript", "button", "form"}
    BLOCKS = {"p", "div", "section", "article", "ul", "ol", "tr", "br", "pre", "table", "blockquote", "dl", "dt", "dd"}

    def __init__(self):
        super().__init__()
        self.out: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self.SKIP:
            self.skipping += 1
        elif re.fullmatch("h[1-6]", tag):
            self.out.append(f"\n\n{'#' * int(tag[1])} ")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in self.BLOCKS:
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.skipping = max(self.skipping - 1, 0)
        elif re.fullmatch("h[1-6]", tag) or tag in self.BLOCKS or tag == "li":
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.out.append(re.sub(r"\s+", " ", data))

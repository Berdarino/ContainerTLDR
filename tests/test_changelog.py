from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from packaging.version import Version

from containertldr.changelog import Changelogs, html_text, sections
from containertldr.forge import ForgeError

FIXTURES = Path(__file__).parent / "fixtures" / "changelogs"  # recorded 2026-12-28, cut to a few versions
MOSQUITTO = "https://mosquitto.org/ChangeLog.txt"
TAILSCALE = "https://tailscale.com/changelog/index.xml"
RUNNER = "https://gitlab.com/gitlab-org/gitlab-runner/-/raw/HEAD/CHANGELOG.md"
POSTGRES = "https://www.postgresql.org/docs/release/{version}/"
PAGES = {
    MOSQUITTO: ("mosquitto.txt", "text/plain"),
    TAILSCALE: ("tailscale.xml", "text/xml"),
    RUNNER: ("gitlab_runner.md", "text/plain; charset=utf-8"),
    "https://www.postgresql.org/docs/release/": ("postgres_index.html", "text/html; charset=utf-8"),
    "https://www.postgresql.org/docs/release/18.7/": ("postgres_18.7.html", "text/html; charset=utf-8"),
    "https://www.postgresql.org/docs/release/19.0/": ("postgres_19.0.html", "text/html; charset=utf-8"),
}


def changelogs(requests=None):
    def handler(request):
        if requests is not None:
            requests.append(str(request.url))
        if (page := PAGES.get(str(request.url))) is None:
            return httpx.Response(404)
        return httpx.Response(200, content=(FIXTURES / page[0]).read_bytes(), headers={"Content-Type": page[1]})

    return Changelogs(httpx.MockTransport(handler))


def test_a_text_file():
    requests = []
    client = changelogs(requests)
    found = client.between(MOSQUITTO, "2.1.2", "2.1.4")
    assert [r.tag for r in found] == ["2.1.3", "2.1.4"]
    assert found[0].body.startswith("# Security\n- Fix incorrect handling of websocket frames")
    assert found[1].body.startswith("Broker:\n- Fix legacy sha512 password hashes")
    assert (found[1].published, found[1].url) == (datetime(2026, 11, 17, tzinfo=UTC), MOSQUITTO)
    client.between(MOSQUITTO, "2.1.1", "2.1.4")
    assert requests == [MOSQUITTO]  # once per run


def test_a_markdown_file():
    page = "https://gitlab.com/gitlab-org/gitlab-runner/-/blob/HEAD/CHANGELOG.md"
    found = changelogs().between(RUNNER, "19.5.4", "19.5.6", page=page)
    assert [(r.tag, r.url) for r in found] == [("19.5.5", page), ("19.5.6", page)]
    assert found[0].body.startswith("### Security fixes")  # deeper headings stay in the section


def test_a_feed_by_the_releases_in_between():
    found = changelogs().between(TAILSCALE, None, None, tags=["v1.106.5", "v1.106.6"])
    assert [r.tag for r in found] == ["1.106.5", "1.106.6"]
    assert found[1].url == "https://tailscale.com/changelog/#2026-12-14-client"
    fixed = "An issue causing MagicSock to report an error on IPv4-only networks is resolved."
    assert found[1].body == f"##### All Platforms\n\n- Fixed: {fixed}"


def test_a_page_per_version():
    requests = []
    found = changelogs(requests).between(POSTGRES, "18.6-1.pgdg13+1", "18.7-1.pgdg13+1")
    assert [(r.tag, r.url) for r in found] == [("18.7", "https://www.postgresql.org/docs/release/18.7/")]
    assert "Release date: 2026-11-12" in found[0].body  # the notes, not the menu that repeats their title
    assert "Quick Links" not in found[0].body
    assert requests == ["https://www.postgresql.org/docs/release/", "https://www.postgresql.org/docs/release/18.7/"]


def test_a_major_version_without_a_dot():
    found = changelogs().between(POSTGRES, "18.7", "19.0")
    assert [r.tag for r in found] == ["19"]
    assert "Migration to Version 19" in found[0].body and not found[0].partial


def test_a_missing_page_counts_as_cut(monkeypatch):
    monkeypatch.setattr("containertldr.changelog.MAX_VERSION_PAGES", 1)
    found = changelogs().between(POSTGRES, "18.6", "19.0")
    assert [(r.tag, r.partial) for r in found] == [("19", True)]


def test_nothing_without_the_new_version_itself():
    assert changelogs().between(MOSQUITTO, "2.1.2", "2.1.5") == []  # 2.1.3 and 2.1.4 alone would say too little


def test_the_latest_versions():
    assert [r.tag for r in changelogs().latest(MOSQUITTO, 3)] == ["2.1.2", "2.1.3", "2.1.4"]
    assert [r.tag for r in changelogs().latest(POSTGRES, 2)] == ["18.7", "19"]


def test_a_changelog_that_is_gone():
    with pytest.raises(ForgeError, match="can't read the changelog at https://example.com/CHANGELOG.md: HTTP 404"):
        changelogs().between("https://example.com/CHANGELOG.md", "1.0", "1.1")


@pytest.mark.parametrize(
    "title, version",
    [
        ("## [1.2.3] - 2026-10-01", "1.2.3"),
        ("# [1.2.3](https://github.com/a/b/compare/v1.2.2...v1.2.3) (2026-10-01)", "1.2.3"),
        ("## v1.2.3", "1.2.3"),
        ("### Version 1.2.3 (Bookworm)", "1.2.3"),
        ("1.2.3 - 2026-10-01\n==========", "1.2.3"),
        ("## Release 19", "19"),
        ("## Upgrading from 1.2 to 1.3", None),
        ("## Requires 1.2 or newer", None),
        ("## Unreleased", None),
        ("## Step 1", None),
        ("- 1.2.3 is out", None),
        ("## 1.2.3 " + "x" * 300, None),
    ],
)
def test_titles(title, version):
    found = sections(f"{title}\n\n- a fix", "https://example.com")
    assert list(found) == ([Version(version)] if version else [])


def test_html_as_text():
    html = "<nav>Menu</nav><h2>1.2</h2><script>x()</script><p>Some   <b>bold</b>\ntext</p>"
    html += "<ul><li><p>one</p></li><li>two</li></ul>"
    assert html_text(html) == "## 1.2\n\nSome bold text\n\n- one\n\n- two"


def test_a_broken_feed():
    with pytest.raises(ForgeError, match="can't read the feed"):
        sections("<rss><channel>", "https://example.com/feed", "rss")

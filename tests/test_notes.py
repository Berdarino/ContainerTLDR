from datetime import UTC, datetime, timedelta

import pytest

from containertldr.notes import brief_notes, build_notes, clean_body
from containertldr.releases import Release


def rel(tag, published, body):
    return Release(tag, datetime.fromisoformat(published).replace(tzinfo=UTC), body, "")


def test_clean_github_generated_notes():
    body = """<!-- Release notes generated using configuration in .github/release.yml -->

## What's Changed
* Fix login redirect by @alice in https://github.com/papra-hq/papra/pull/512
* Add Hungarian translation by @bob in https://github.com/papra-hq/papra/pull/518

## New Contributors
* @bob made their first contribution in https://github.com/papra-hq/papra/pull/518

**Full Changelog**: https://github.com/papra-hq/papra/compare/v26.6.2...v26.7.0
""".replace("\n", "\r\n")
    assert clean_body(body) == "\n".join(
        [
            "## What's Changed",
            "* Fix login redirect by @alice in #512",
            "* Add Hungarian translation by @bob in #518",
        ]
    )


def test_clean_home_assistant_link_references():
    body = """- Fix Hue light flicker ([@alice] - [#130001]) ([hue docs])
- Bump aiohttp to 3.13.2 ([@bob] - [#130002]) ([dependencies docs])

[#130001]: https://github.com/home-assistant/core/pull/130001
[#130002]: https://github.com/home-assistant/core/pull/130002
[@alice]: https://github.com/alice
[@bob]: https://github.com/bob
[hue docs]: https://www.home-assistant.io/integrations/hue/
[dependencies docs]: https://developers.home-assistant.io/docs/creating_platform_code_review.html
"""
    assert clean_body(body) == "\n".join(
        [
            "- Fix Hue light flicker ([@alice] - [#130001]) ([hue docs])",
            "- Bump aiohttp to 3.13.2 ([@bob] - [#130002]) ([dependencies docs])",
        ]
    )


def test_clean_changesets_credits():
    body = (
        "- [#1531](https://github.com/papra-hq/papra/pull/1531) "
        "[`4ac1d68`](https://github.com/papra-hq/papra/commit/4ac1d68e472b115a21bfd3316946a1170076a762) "
        "Thanks [@CorentinTh](https://github.com/CorentinTh)! - Added Hungarian translation\n"
        "- [#1461](https://github.com/papra-hq/papra/pull/1461) "
        "[`5d3063b`](https://github.com/papra-hq/papra/commit/5d3063b) "
        "Thanks [@bartdenhoed](https://github.com/bartdenhoed), [@CorentinTh](https://github.com/CorentinTh)! "
        "- Fixed refresh"
    )
    assert clean_body(body) == "- #1531 Added Hungarian translation\n- #1461 Fixed refresh"


def test_clean_linuxserver_release():
    body = """**CI Report:**

https://ci-tests.linuxserver.io/linuxserver/radarr/6.4.4.10685-ls322/index.html

**LinuxServer Changes:**


* sed commit sha tags in release notes by @aptalca in https://github.com/linuxserver/docker-radarr/pull/271


**Full Changelog**: https://github.com/linuxserver/docker-radarr/compare/6.4.4.10685-ls321...6.4.4.10685-ls322

**Remote Changes:**

## Changes:

* [a96bf7](https://github.com/Radarr/Radarr/commit/a96bf7c3ecb23cb76993770727285dc17a613fbc) Translations updated
"""
    assert clean_body(body) == "\n".join(
        [
            "**LinuxServer Changes:**",
            "",
            "* sed commit sha tags in release notes by @aptalca in #271",
            "",
            "**Remote Changes:**",
            "",
            "## Changes:",
            "",
            "* a96bf7 Translations updated",
        ]
    )


def test_clean_links_and_images():
    body = "![screenshot](https://example.com/a.png)\nSee [the upgrade guide](https://docs.example.com/upgrade) first."
    assert clean_body(body) == "See the upgrade guide first."


def test_clean_keeps_bracketed_text_that_is_not_a_link():
    assert clean_body("[BREAKING]: config.yml moved to /config") == "[BREAKING]: config.yml moved to /config"


def test_build_oldest_first_with_headers():
    notes = build_notes([rel("v1.6.1", "2026-09-01", "Fixes"), rel("v1.6.2", "2026-09-10", "More fixes")], 18000)
    assert notes.text == "## v1.6.1 (2026-09-01)\nFixes\n\n## v1.6.2 (2026-09-10)\nMore fixes"
    assert (notes.count, notes.truncated, notes.body_chars) == (2, False, 15)


def test_build_gives_short_releases_room_and_cuts_the_long_one():
    short = "- fix\n" * 50
    releases = [
        rel("2026.10.0", "2026-10-01", "- new integration\n" * 3000),
        rel("2026.10.1", "2026-10-10", short),
        rel("2026.10.2", "2026-10-17", short),
    ]
    notes = build_notes(releases, 18000)
    assert 17000 < len(notes.text) <= 18000
    assert notes.text.count("- fix") == 100
    assert "[...]" in notes.text
    assert (notes.count, notes.truncated) == (3, True)


def test_build_drops_oldest_when_too_many_releases():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    releases = [Release(f"v1.0.{i}", start + timedelta(days=i), "x" * 2000, "") for i in range(40)]
    notes = build_notes(releases, 18000)
    assert len(notes.text) <= 18000
    assert "## v1.0.39 " in notes.text
    assert "## v1.0.0 " not in notes.text
    assert 0 < notes.count < 40
    assert notes.text.count("## ") == notes.count
    assert notes.truncated


def test_body_chars_ignore_headers():
    releases = [rel(f"v1.90.{i}", f"2026-10-0{i}", "Changelog: https://tailscale.com/changelog") for i in range(1, 5)]
    notes = build_notes(releases, 18000)
    assert notes.body_chars < 200 < len(notes.text)


def test_brief_notes_newest_first_without_headings():
    releases = [
        rel("v1.6.1", "2026-09-01", "### Fixes\n- one\n\n- two"),
        rel("v1.6.2", "2026-09-10", "## What's Changed\n" + "\n".join(f"- change {i}" for i in range(8))),
    ]
    assert brief_notes(releases, lines=3) == "\n".join(
        [
            "**v1.6.2**",
            "- change 0",
            "- change 1",
            "- change 2",
            "…",
            "",
            "**v1.6.1**",
            "- one",
            "- two",
        ]
    )


def test_a_cut_keeps_breaking_changes_and_security_fixes():
    body = (
        "- a new feature\n" * 2000
        + "## Breaking changes\n- config.yml moved to /config\n## Other\n- CVE-2026-1234\n- tidying"
    )
    notes = build_notes([rel("v3.0.0", "2026-10-01", body)], 18000)
    assert notes.truncated and len(notes.text) <= 18000
    assert notes.text.startswith("## v3.0.0 (2026-10-01)\n- a new feature")  # still says what's new
    assert "[...]\n## Breaking changes\n- config.yml moved to /config\n[...]\n- CVE-2026-1234\n[...]" in notes.text
    assert "tidying" not in notes.text


def test_a_dropped_release_keeps_its_breaking_changes():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    releases = [Release("v2.0.0", start, "BREAKING: migrate the database first\n" + "- old\n" * 300, "")]
    releases += [Release(f"v2.{i}.0", start + timedelta(days=i), "- fix\n" * 600, "") for i in range(1, 30)]
    notes = build_notes(releases, 18000)
    assert notes.text.startswith("## v2.0.0 (2026-01-01)\nBREAKING: migrate the database first\n\n## v2.")
    assert "- old" not in notes.text and "## v2.29.0" in notes.text
    assert len(notes.text) <= 18000 and notes.truncated
    assert notes.count == notes.text.count("## ") < 30


@pytest.mark.parametrize("budget", [300, 1000, 5000, 18000])
def test_never_longer_than_the_budget(budget):
    bodies = [
        "x" * 30000,
        "- breaking: " + "y" * 5000,
        "- removed support for z\n\n- fix\n" * 900,
        "- security fix\n" * 40,
    ]
    releases = [rel(f"v1.{i}", f"2026-10-0{i + 1}", body) for i, body in enumerate(bodies)]
    assert len(build_notes(releases, budget).text) <= budget


def test_what_is_only_a_link_says_nothing():
    link = "See https://codeberg.org/forgejo/forgejo/src/branch/forgejo/release-notes-published/17.0.5.md"
    assert build_notes([rel("v17.0.5", "2026-12-23", link)] * 5, 18000).body_chars < 20


def test_more_commits_than_fetched_counts_as_cut():
    release = Release("aaaaaaa...bbbbbbb", datetime(2026, 10, 1, tzinfo=UTC), "- fix", "", partial=True)
    assert build_notes([release], 18000).truncated


def test_changelog_sections_without_a_date():
    assert build_notes([Release("18.7", None, "Fixes", "")], 18000).text == "## 18.7\nFixes"

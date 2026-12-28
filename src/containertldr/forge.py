"""Where projects publish their releases: what GitHub, GitLab and Forgejo have in common."""

import re
from collections.abc import Iterable
from datetime import datetime, timedelta

import httpx

from .releases import Release

# Releases are fetched back to the running image's build date, minus this margin for images that were
# built a while after the release they contain
LOOKBACK = timedelta(days=30)
MAX_PAGES = 10
MAX_COMMITS = 100
_CHANGELOG = re.compile(r"(change-?log|changes|history|news|release-?notes)(\.(md|markdown|txt|rst))?", re.I)


class ForgeError(Exception):
    pass


class Forge:
    def __init__(self, http: httpx.Client):
        self.http = http
        self._releases: dict[tuple[str, datetime], list[Release]] = {}

    def releases(self, repo: str, since: datetime) -> list[Release]:
        """Published releases of repo, newest first, going back far enough to cover since. Cached for the run.

        Paging stops on dates rather than versions: repos with parallel branches (redis 8.8 and 8.10) mix
        old versions in among new releases.
        """
        key = (repo, since)
        if key not in self._releases:
            found = []
            url = self._releases_url(repo)
            for _ in range(MAX_PAGES):
                r = self._get(url)
                page = [release for d in r.json() if (release := self._release(d))]
                found += page
                url = r.links.get("next", {}).get("url")
                if not url or (page and min(p.published for p in page) < since - LOOKBACK):
                    break
            self._releases[key] = found
        return self._releases[key]

    def compare(self, repo: str, base: str, head: str) -> Release:
        """Commits between two revisions as one release, for images built from a branch."""
        raise NotImplementedError

    def changelog(self, repo: str) -> tuple[str, str] | None:
        """The changelog in the repo's top folder: the address of its text and of its page. None without one."""
        return next(((raw, page) for name, raw, page in self._files(repo) if _CHANGELOG.fullmatch(name)), None)

    def _releases_url(self, repo: str) -> str:
        raise NotImplementedError

    def _release(self, d: dict) -> Release | None:
        """None for one that isn't out yet."""
        raise NotImplementedError

    def _files(self, repo: str) -> Iterable[tuple[str, str, str]]:
        """Name, address of the text and address of the page of each file in the repo's top folder."""
        raise NotImplementedError

    def _get(self, url: str) -> httpx.Response:
        raise NotImplementedError


def commits_release(base: str, head: str, commits: list[tuple[str, datetime]], total: int, url: str) -> Release:
    """commits are (message, date), oldest first. The newest are kept when there are too many."""
    kept = commits[-MAX_COMMITS:]
    body = "\n".join("- " + message.partition("\n")[0] for message, _ in kept)
    published = kept[-1][1] if kept else datetime.now().astimezone()
    return Release(f"{base[:7]}...{head[:7]}", published, body, url, partial=total > len(kept))

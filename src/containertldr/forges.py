from collections.abc import Iterable
from datetime import datetime
from urllib.parse import quote

import httpx

from .forge import Forge, ForgeError, commits_release
from .github import GitHub, files, read_release
from .releases import Release
from .versions import parse_version


class _Hosted(Forge):
    """A forge on a host of its own, read without a login."""

    api: str

    def __init__(self, host: str, transport: httpx.BaseTransport | None = None):
        self.host = host
        headers = {"User-Agent": "containertldr"}
        super().__init__(
            httpx.Client(base_url=f"https://{host}{self.api}", headers=headers, timeout=30, transport=transport)
        )

    def _get(self, url: str) -> httpx.Response:
        r = self.http.get(url)
        if r.status_code == 404:
            raise ForgeError(f"not found on {self.host}: {r.url.path}")
        if r.status_code == 429:
            raise ForgeError(f"{self.host} rate limit reached")
        r.raise_for_status()
        return r


class GitLab(_Hosted):
    api = "/api/v4"

    def compare(self, repo: str, base: str, head: str) -> Release:
        data = self._get(f"/projects/{quote(repo, safe='')}/repository/compare?from={base}&to={head}").json()
        commits = [(c["title"], datetime.fromisoformat(c["created_at"])) for c in data["commits"]]
        return commits_release(base, head, commits, len(commits), data["web_url"])

    def _releases_url(self, repo: str) -> str:
        return f"/projects/{quote(repo, safe='')}/releases?per_page=100"

    def _release(self, d: dict) -> Release | None:
        if d.get("upcoming_release"):
            return None
        version = parse_version(d["tag_name"])  # GitLab doesn't mark pre-releases, so only the tag can tell
        return Release(
            d["tag_name"],
            datetime.fromisoformat(d["released_at"]),
            d["description"] or "",
            d["_links"]["self"],
            prerelease=version is not None and version.is_prerelease,
        )

    def _files(self, repo: str) -> Iterable[tuple[str, str, str]]:
        tree = self._get(f"/projects/{quote(repo, safe='')}/repository/tree?per_page=100").json()
        page = f"https://{self.host}/{repo}/-"
        return (
            (f["name"], f"{page}/raw/HEAD/{quote(f['path'])}", f"{page}/blob/HEAD/{quote(f['path'])}")
            for f in tree
            if f["type"] == "blob"
        )


class Forgejo(_Hosted):
    """Codeberg, and any other Forgejo or Gitea. Their API follows GitHub's."""

    api = "/api/v1"

    def compare(self, repo: str, base: str, head: str) -> Release:
        data = self._get(f"/repos/{repo}/compare/{base}...{head}").json()
        commits = [
            (c["commit"]["message"], datetime.fromisoformat(c["commit"]["committer"]["date"])) for c in data["commits"]
        ]
        commits.reverse()  # they come newest first, unlike GitHub's
        url = f"https://{self.host}/{repo}/compare/{base}...{head}"
        return commits_release(base, head, commits, data.get("total_commits", len(commits)), url)

    def _releases_url(self, repo: str) -> str:
        return f"/repos/{repo}/releases?limit=50"

    def _release(self, d: dict) -> Release | None:
        return read_release(d)

    def _files(self, repo: str) -> Iterable[tuple[str, str, str]]:
        return files(self._get(f"/repos/{repo}/contents").json())


def split_repo(repo: str) -> tuple[str | None, str]:
    """'codeberg.org/forgejo/forgejo' -> its host and the rest. No host means GitHub, whose owners have no dots."""
    first, _, rest = repo.partition("/")
    return (first, rest) if "." in first and "/" in rest else (None, repo)


def repo_url(repo: str) -> str:
    host, path = split_repo(repo)
    return f"https://{host or 'github.com'}/{path}"


class Forges:
    """The right client for each repo, kept for the run so that what they cache is too."""

    def __init__(self, github: GitHub, transport: httpx.BaseTransport | None = None):
        self.github = github
        self.transport = transport
        self._others: dict[str, Forge] = {}

    def releases(self, repo: str, since: datetime) -> list[Release]:
        forge, path = self._at(repo)
        return forge.releases(path, since)

    def compare(self, repo: str, base: str, head: str) -> Release:
        forge, path = self._at(repo)
        return forge.compare(path, base, head)

    def changelog(self, repo: str) -> tuple[str, str] | None:
        forge, path = self._at(repo)
        return forge.changelog(path)

    def _at(self, repo: str) -> tuple[Forge, str]:
        host, path = split_repo(repo)
        if host is None:
            return self.github, path
        if host not in self._others:
            kind = GitLab if host.startswith("gitlab.") else Forgejo
            self._others[host] = kind(host, self.transport)
        return self._others[host], path

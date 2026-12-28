import time
from collections.abc import Iterable
from datetime import UTC, datetime

import httpx

from .forge import Forge, ForgeError, commits_release
from .releases import Release


class GitHubError(ForgeError):
    pass


class GitHub(Forge):
    def __init__(
        self,
        token: str | None = None,
        url: str = "https://api.github.com",
        transport: httpx.BaseTransport | None = None,
    ):
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "containertldr",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        super().__init__(httpx.Client(base_url=url, headers=headers, timeout=30, transport=transport))
        self.limited_until: datetime | None = None

    def compare(self, repo: str, base: str, head: str) -> Release:
        data = self._get(f"/repos/{repo}/compare/{base}...{head}").json()
        commits = [
            (c["commit"]["message"], datetime.fromisoformat(c["commit"]["committer"]["date"])) for c in data["commits"]
        ]
        return commits_release(base, head, commits, data.get("total_commits", len(commits)), data["html_url"])

    def rate_limit(self) -> tuple[int, int]:
        """The hourly limit and what's left of it. Asking doesn't count against it."""
        core = self._get("/rate_limit").json()["resources"]["core"]
        return core["limit"], core["remaining"]

    def _releases_url(self, repo: str) -> str:
        return f"/repos/{repo}/releases?per_page=100"

    def _release(self, d: dict) -> Release | None:
        return read_release(d)

    def _files(self, repo: str) -> Iterable[tuple[str, str, str]]:
        return files(self._get(f"/repos/{repo}/contents/").json())

    def _get(self, url: str) -> httpx.Response:
        if self.limited_until and datetime.now(UTC) < self.limited_until:
            raise GitHubError(_limit_message(self.limited_until))
        r = self.http.get(url)
        retry_after = r.headers.get("Retry-After", "")
        if r.status_code in (403, 429) and retry_after.isdigit() and int(retry_after) <= 60:  # secondary limit
            time.sleep(int(retry_after))
            r = self.http.get(url)

        if r.headers.get("X-RateLimit-Remaining") == "0":
            self.limited_until = datetime.fromtimestamp(int(r.headers["X-RateLimit-Reset"]), UTC)
            if r.status_code in (403, 429):
                raise GitHubError(_limit_message(self.limited_until))
        if r.status_code in (403, 429):
            raise GitHubError(f"GitHub refused {url}: {r.text[:200]}")
        if r.status_code == 401:
            raise GitHubError("GitHub refused the token, check GITHUB_TOKEN")
        if r.status_code == 404:
            raise GitHubError(f"not found on GitHub: {url}")
        r.raise_for_status()
        return r


def read_release(d: dict) -> Release | None:
    """A release as GitHub's API has it, and Forgejo's after it."""
    if d["draft"]:
        return None
    published = datetime.fromisoformat(d["published_at"])
    return Release(d["tag_name"], published, d["body"] or "", d["html_url"], d["prerelease"])


def files(contents: list[dict]) -> Iterable[tuple[str, str, str]]:
    return ((f["name"], f["download_url"], f["html_url"]) for f in contents if f["type"] == "file")


def _limit_message(until: datetime) -> str:
    return f"GitHub rate limit reached until {until:%H:%M} UTC, set GITHUB_TOKEN for a higher limit"

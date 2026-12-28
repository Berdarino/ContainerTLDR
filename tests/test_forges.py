import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from containertldr.forge import ForgeError
from containertldr.forges import Forges, repo_url, split_repo

FIXTURES = Path(__file__).parent / "fixtures" / "forges"  # recorded 2026-12-28, trimmed to what's read
RUNNER, FORGEJO = "gitlab.com/gitlab-org/gitlab-runner", "codeberg.org/forgejo/forgejo"
SINCE = datetime(2026, 12, 1, tzinfo=UTC)


def forges(requests=None):
    gitlab, forgejo = "/api/v4/projects/gitlab-org%2Fgitlab-runner", "/api/v1/repos/forgejo/forgejo"
    answers = {
        f"gitlab.com{gitlab}/releases": "gitlab_releases.json",
        f"gitlab.com{gitlab}/repository/compare": "gitlab_compare.json",
        f"gitlab.com{gitlab}/repository/tree": "gitlab_tree.json",
        f"codeberg.org{forgejo}/releases": "forgejo_releases.json",
        f"codeberg.org{forgejo}/compare/v17.0.4...v17.0.5": "forgejo_compare.json",
        f"codeberg.org{forgejo}/contents": "forgejo_contents.json",
    }

    def handler(request):
        if requests is not None:
            requests.append(request)
        name = answers.get(request.url.host + request.url.raw_path.decode().partition("?")[0])
        return httpx.Response(200, json=json.loads((FIXTURES / name).read_text())) if name else httpx.Response(404)

    return Forges(github=None, transport=httpx.MockTransport(handler))


def test_gitlab_releases():
    requests = []
    client = forges(requests)
    first = client.releases(RUNNER, SINCE)[0]
    assert (first.tag, first.published.date().isoformat(), first.prerelease) == ("v19.5.6", "2026-12-16", False)
    assert first.url == "https://gitlab.com/gitlab-org/gitlab-runner/-/releases/v19.5.6"
    client.releases(RUNNER, SINCE)
    assert len(requests) == 1  # cached for the run


def test_gitlab_marks_prereleases_by_their_tag():
    release = {"description": None, "released_at": "2026-12-01T00:00:00Z", "_links": {"self": "https://gitlab.com/x"}}
    data = [
        {**release, "tag_name": "v2.0.0-rc1", "upcoming_release": False},
        {**release, "tag_name": "v2.0.0", "upcoming_release": True},
    ]
    client = Forges(github=None, transport=httpx.MockTransport(lambda request: httpx.Response(200, json=data)))
    assert [(r.tag, r.prerelease, r.body) for r in client.releases("gitlab.com/a/b", SINCE)] == [
        ("v2.0.0-rc1", True, "")
    ]


def test_gitlab_commits_and_changelog():
    client = forges()
    release = client.compare(RUNNER, "ac67aaa2fe", "e8bd9673fb")
    assert release.tag == "ac67aaa...e8bd967"
    assert release.body.splitlines()[0] == "- Install upstream git-lfs in the Ubuntu runner and helper images"
    assert client.changelog(RUNNER) == (
        "https://gitlab.com/gitlab-org/gitlab-runner/-/raw/HEAD/CHANGELOG.md",
        "https://gitlab.com/gitlab-org/gitlab-runner/-/blob/HEAD/CHANGELOG.md",
    )


def test_forgejo():
    client = forges()
    first = client.releases(FORGEJO, SINCE)[0]
    assert (first.tag, first.url) == ("v17.0.5", "https://codeberg.org/forgejo/forgejo/releases/tag/v17.0.5")
    commits = client.compare(FORGEJO, "v17.0.4", "v17.0.5")
    assert commits.body.splitlines()[-1].endswith("fix: security patches for 2026-12-23 (#15766)")  # the newest is last
    assert commits.published == datetime.fromisoformat("2026-12-23T19:01:22+01:00")
    assert client.changelog(FORGEJO)[0] == "https://codeberg.org/forgejo/forgejo/raw/branch/forgejo/RELEASE-NOTES.md"


def test_errors_name_the_host():
    with pytest.raises(ForgeError, match="^not found on codeberg.org: "):
        forges().releases("codeberg.org/nobody/nothing", SINCE)


def test_which_forge():
    assert split_repo("Radarr/Radarr") == (None, "Radarr/Radarr")
    assert split_repo("gitlab.com/group/sub/app") == ("gitlab.com", "group/sub/app")
    assert repo_url("Radarr/Radarr") == "https://github.com/Radarr/Radarr"
    assert repo_url(FORGEJO) == "https://codeberg.org/forgejo/forgejo"

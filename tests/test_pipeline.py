from datetime import UTC, datetime

import httpx
import pytest

from containertldr.changelog import Changelogs
from containertldr.config import Config
from containertldr.discovery import ImageGroup, LocalImage
from containertldr.llm import UNAVAILABLE
from containertldr.messages import Rebuild
from containertldr.notify import NotifyError
from containertldr.pipeline import Checker
from containertldr.registry import NoPlatform, RegistryError, Unavailable, parse_ref
from containertldr.releases import Release
from containertldr.resolve import load_mappings
from containertldr.state import State, state_key, tag_key

REPLY = "**Breaking / action needed:** None mentioned\n**Verdict:** Safe to update"
NOTES = "- Fixed import of movies with special characters in the title\n" * 5
VERSION = "org.opencontainers.image.version"
REVISION = "org.opencontainers.image.revision"


def day(d):
    return datetime.fromisoformat(d).replace(tzinfo=UTC)


def group(ref, labels=None, env=None, created="2026-09-20", container_labels=None, built_here=False):
    image = parse_ref(ref)
    name = image.name.rsplit("/", 1)[-1]
    local = LocalImage(
        f"sha256:id-{name}",
        frozenset({"sha256:old"}),
        {"Labels": labels or {}, "Env": env or []},
        day(created),
        "linux/amd64",
        built_here,
    )
    return ImageGroup(ref, image, local, [name], ["stack"], container_labels or {})


def remote(digest, labels=None, env=None, created="2026-10-15"):
    return digest, {"created": f"{created}T04:00:00Z", "config": {"Labels": labels or {}, "Env": env or []}}


def radarr_release(version, published):
    return Release(f"v{version}", day(published), NOTES, f"https://github.com/Radarr/Radarr/releases/tag/v{version}")


RADARR = "lscr.io/linuxserver/radarr:latest"
RADARR_RELEASES = {
    "Radarr/Radarr": [radarr_release("6.4.5.10720", "2026-10-10"), radarr_release("6.4.4.10685", "2026-10-01")]
}


class FakeDocker:
    def __init__(self, groups):
        self.groups = groups

    def running(self, include=None, exclude=None):
        return self.groups


class FakeRegistry:
    def __init__(self, images):
        self.images = images  # "name:tag" -> (digest, config), or an exception to raise
        self.configs, self.listed = [], []

    def digest(self, image):
        return self._find(image)[0]

    def config(self, image, digest, platform):
        self.configs.append(image.name)
        return self._find(image)[1]

    def tags(self, image):
        self.listed.append(image.name)
        return [ref.rpartition(":")[2] for ref in self.images if ref.rpartition(":")[0] == image.name]

    def _find(self, image):
        found = self.images[f"{image.name}:{image.tag}"]
        if isinstance(found, Exception):
            raise found
        return found


class FakeGitHub:
    def __init__(self, releases, compare):
        self.repos, self.compared, self.calls = releases, compare, []
        self.files = {}  # repo -> its changelog's raw address and page

    def releases(self, repo, since):
        self.calls.append(repo)
        return self.repos.get(repo, [])

    def compare(self, repo, base, head):
        self.calls.append(f"{repo} {base[:7]}...{head[:7]}")
        return self.compared

    def changelog(self, repo):
        return self.files.get(repo)


class FakeLLM:
    model = "qwen3:8b"

    def __init__(self, reply):
        self.reply = reply

    def complete(self, messages):
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class FakeNotifier:
    def __init__(self):
        self.updates, self.rebuilt, self.errors_sent, self.fail, self.fail_errors = [], [], [], False, False

    def update(self, update):
        if self.fail:
            raise NotifyError("no notification target took it")
        self.updates.append(update)

    def rebuilds(self, rebuilds):
        self.rebuilt.append(rebuilds)

    def errors(self, errors):
        if self.fail_errors:
            raise NotifyError("no notification target took it")
        self.errors_sent.append(errors)


class Homelab:
    """The fakes for one test. check() makes a fresh Checker for every run, like the real loop."""

    def __init__(self, tmp_path, groups, images, releases=None, compare=None, llm=REPLY, first_run=False, **config):
        self.path = tmp_path / "state.json"
        if not first_run:
            State.load(self.path).save()
        self.docker, self.registry = FakeDocker(groups), FakeRegistry(images)
        self.github = FakeGitHub(releases or {}, compare)
        self.llm = FakeLLM(llm) if llm is not None else None
        self.notifier = FakeNotifier()
        self.config = Config(notify_urls=["discord://1/a"], **config)
        self.fixes = {}
        self.pages = {}  # address -> the changelog there

    def checker(self):
        args = (
            self.docker,
            self.registry,
            self.github,
            self.llm,
            self.notifier,
            State.load(self.path),
            load_mappings(),
            self.fixes,
            Changelogs(httpx.MockTransport(self.page)),
        )
        return Checker(self.config, *args)

    def page(self, request):
        text = self.pages.get(str(request.url))
        return httpx.Response(404) if text is None else httpx.Response(200, text=text)

    def check(self):
        return self.checker().run()

    @property
    def state(self):
        return State.load(self.path)


def radarr_lab(tmp_path, new="6.4.5.10720-ls320", **kwargs):
    tmp_path.mkdir(exist_ok=True)
    groups = [group(RADARR, {VERSION: "6.4.4.10685-ls318"})]
    return Homelab(tmp_path, groups, {RADARR: remote("sha256:new", {VERSION: new})}, RADARR_RELEASES, **kwargs)


def test_update_is_summarised_and_remembered(tmp_path):
    lab = radarr_lab(tmp_path)
    assert lab.check().updates == 1

    update = lab.notifier.updates[0]
    assert update.title == "⬆️ radarr: 6.4.4.10685-ls318 → 6.4.5.10720-ls320"
    assert (update.summary, update.link) == (REPLY, "https://github.com/Radarr/Radarr/releases/tag/v6.4.5.10720")
    assert update.footer == "Summarised by qwen3:8b from 1 release note"
    key = state_key(RADARR, "sha256:id-radarr")
    assert lab.state.reported(key, "sha256:new")
    sent = {"title": update.title, "summary": REPLY, "link": update.link, "footer": update.footer}
    assert lab.state.entries[key].message == sent

    # Next run: same image in the registry, so nothing new and no second config fetch
    assert lab.check().updates == 0
    assert len(lab.notifier.updates) == 1 and len(lab.registry.configs) == 1


def test_weekly_rebuild_of_a_reported_update_stays_quiet(tmp_path):
    lab = radarr_lab(tmp_path)
    lab.check()
    lab.registry.images[RADARR] = remote("sha256:newer", {VERSION: "6.4.5.10720-ls321"})
    result = lab.check()
    assert (result.updates, result.rebuilds, len(lab.notifier.updates)) == (0, 0, 1)
    entry = lab.state.entries[state_key(RADARR, "sha256:id-radarr")]
    assert entry.digest == "sha256:newer"
    assert entry.message["title"] == lab.notifier.updates[0].title  # still waiting to be deployed
    assert lab.github.calls == ["Radarr/Radarr"]  # only the first run needed GitHub


def test_rebuild_of_the_running_version_is_grouped(tmp_path):
    lab = radarr_lab(tmp_path, new="6.4.4.10685-ls319")
    assert lab.check().rebuilds == 1
    assert lab.notifier.rebuilt == [[Rebuild(["radarr"], "6.4.4.10685-ls319")]]
    assert lab.notifier.updates == [] and lab.github.calls == []


def test_first_run_records_a_baseline(tmp_path):
    lab = radarr_lab(tmp_path, first_run=True)
    assert lab.check().baselined == 1
    assert lab.notifier.updates == []
    assert [e.message for e in lab.state.entries.values()] == [None]
    assert lab.check().updates == 0  # the baselined update isn't reported later either


def test_first_run_can_notify(tmp_path):
    lab = radarr_lab(tmp_path, first_run=True, initial_run="notify")
    assert lab.check().updates == 1


def test_up_to_date_and_removed_images_are_forgotten(tmp_path):
    lab = radarr_lab(tmp_path)
    state = State.load(lab.path)
    state.record(state_key(RADARR, "sha256:id-radarr"), "sha256:older", "6.4.4.10685-ls317")
    state.record(state_key("ghcr.io/someone/gone:1", "sha256:id-gone"), "sha256:x", "1.0")
    lab.registry.images[RADARR] = remote("sha256:old")
    lab.check()
    assert lab.state.entries == {}


def test_checking_one_image(tmp_path):
    redis = group("redis:8", env=["REDIS_VERSION=8.2.1"])
    lab = radarr_lab(tmp_path)
    lab.docker.groups.append(redis)
    lab.registry.images["redis:8"] = remote("sha256:new", env=["REDIS_VERSION=8.2.2"])
    state = State.load(lab.path)
    state.record(state_key("ghcr.io/someone/gone:1", "sha256:id-gone"), "sha256:x", "1.0")
    state.errors = {"jellyfin: rate limit reached"}
    state.save()

    # Named the way the registry knows it; the container says lscr.io, which is the same registry
    assert lab.checker().run("ghcr.io/linuxserver/radarr:latest").updates == 1
    assert lab.registry.configs == ["lscr.io/linuxserver/radarr"]  # redis wasn't looked at
    assert state_key("ghcr.io/someone/gone:1", "sha256:id-gone") in lab.state.entries
    assert lab.state.errors == {"jellyfin: rate limit reached"}
    assert lab.checker().run("redis:7").updates == 0  # not the tag that runs


def test_one_broken_image_does_not_stop_the_others(tmp_path):
    lab = radarr_lab(tmp_path)
    lab.docker.groups.insert(0, group("redis:8.8-alpine", env=["REDIS_VERSION=8.8.2"]))
    lab.registry.images["redis:8.8-alpine"] = RegistryError("registry-1.docker.io rate limit reached")
    result = lab.check()
    assert result.updates == 1
    assert result.errors == ["redis: registry-1.docker.io rate limit reached"]
    assert lab.notifier.errors_sent == [result.errors]


def test_local_builds_the_registry_does_not_have_are_skipped(tmp_path):
    hub_refusal = "registry-1.docker.io refused access to library/myapp, private images need credentials"
    ghcr_refusal = "ghcr.io refused a token for someone/private, check the credentials"
    lab = Homelab(
        tmp_path,
        [group("myapp:latest", built_here=True), group("ghcr.io/someone/private:1")],
        {"myapp:latest": Unavailable(hub_refusal), "ghcr.io/someone/private:1": Unavailable(ghcr_refusal)},
    )
    assert lab.check().errors == [f"private: {ghcr_refusal}"]


def test_local_builds_that_were_pushed_are_still_checked(tmp_path):
    lab = radarr_lab(tmp_path)
    lab.docker.groups[0] = group(RADARR, {VERSION: "6.4.4.10685-ls318"}, built_here=True)
    assert lab.check().updates == 1


def broken_redis(lab):
    lab.docker.groups.insert(0, group("redis:8.8-alpine", env=["REDIS_VERSION=8.8.2"]))
    lab.registry.images["redis:8.8-alpine"] = RegistryError("registry-1.docker.io rate limit reached")
    return "redis: registry-1.docker.io rate limit reached"


def test_a_lasting_problem_is_sent_once(tmp_path):
    lab = radarr_lab(tmp_path)
    error = broken_redis(lab)
    assert lab.check().errors == [error]
    assert lab.check().errors == [error]  # still logged and in the exit code
    assert lab.notifier.errors_sent == [[error]]  # but only sent once

    lab.registry.images["redis:8.8-alpine"] = remote("sha256:old")  # it clears up
    assert lab.check().errors == []
    lab.registry.images["redis:8.8-alpine"] = RegistryError("registry-1.docker.io rate limit reached")  # comes back
    lab.check()
    assert lab.notifier.errors_sent == [[error], [error]]


def test_an_error_notice_that_failed_is_sent_next_run(tmp_path):
    lab = radarr_lab(tmp_path)
    error = broken_redis(lab)
    lab.notifier.fail_errors = True
    lab.check()
    lab.notifier.fail_errors = False
    lab.check()  # sent now
    lab.check()  # and remembered from then on
    assert lab.notifier.errors_sent == [[error]]


def test_label_mistakes_are_reported(tmp_path):
    lab = radarr_lab(tmp_path)
    lab.docker.groups[0] = group(
        RADARR, {VERSION: "6.4.4.10685-ls318"}, container_labels={"containertldr.tag_prefix": "v"}
    )
    assert lab.check().errors[0].startswith("radarr: unknown label containertldr.tag_prefix")


def test_model_down_still_reports_the_update(tmp_path):
    lab = radarr_lab(tmp_path, llm=httpx.ConnectError("Connection refused"))
    lab.check()
    update = lab.notifier.updates[0]
    assert (update.summary, update.footer) == (UNAVAILABLE, "1 release note, summary unavailable")


def test_without_a_model_sends_brief_notes(tmp_path):
    lab = radarr_lab(tmp_path, llm=None)
    lab.check()
    update = lab.notifier.updates[0]
    assert update.summary.startswith("**v6.4.5.10720**\n- Fixed import")
    assert update.footer == "1 release note, not summarised"


def test_failed_notification_is_tried_again_next_run(tmp_path):
    lab = radarr_lab(tmp_path)
    lab.notifier.fail = True
    assert lab.check().errors == ["radarr: no notification target took it"]
    assert lab.state.entries == {}
    lab.notifier.fail = False
    assert lab.check().updates == 1


def test_version_change_without_notes_links_elsewhere(tmp_path):
    lab = Homelab(
        tmp_path,
        [group("postgres:18-alpine", env=["PG_VERSION=18.6"])],
        {"postgres:18-alpine": remote("sha256:new", env=["PG_VERSION=18.7"])},
    )
    lab.check()
    update = lab.notifier.updates[0]
    assert update.title == "⬆️ postgres: 18.6 → 18.7"
    assert update.link == "https://www.postgresql.org/docs/release/"
    assert update.summary == "No detailed release notes for this change, see the link above."
    assert lab.github.calls == []


def test_empty_release_notes_link_to_the_changelog_instead(tmp_path):
    empty = Release("v1.90.9", day("2026-10-01"), "", "https://github.com/tailscale/tailscale/releases/tag/v1.90.9")
    lab = Homelab(
        tmp_path,
        [group("tailscale/tailscale:latest")],
        {"tailscale/tailscale:latest": remote("sha256:new")},
        {"tailscale/tailscale": [empty]},
    )
    lab.check()  # its changelog can't be read here either
    update = lab.notifier.updates[0]
    assert update.link == "https://tailscale.com/changelog"
    assert update.summary == "No detailed release notes for this change, see the link above."


def test_unknown_versions_go_by_build_dates(tmp_path):
    app = "ghcr.io/someone/app:latest"
    releases = {
        "someone/app": [Release("v2.1.0", day("2026-10-01"), NOTES, "https://github.com/someone/app/releases/v2.1.0")]
    }
    lab = Homelab(tmp_path, [group(app)], {"ghcr.io/someone/app:latest": remote("sha256:new")}, releases)
    lab.check()
    update = lab.notifier.updates[0]
    assert update.title == "⬆️ app: latest built 2026-09-20 → latest built 2026-10-15"
    assert update.footer.endswith(" · repo someone/app guessed from the ghcr path")
    assert lab.state.entries[state_key(app, "sha256:id-app")].version == "v2.1.0"


def test_a_fix_saved_in_the_web_ui_is_used(tmp_path):
    app = "ghcr.io/someone/app:latest"
    url = "https://github.com/someone/app-server/releases/v2.1.0"
    releases = {"someone/app-server": [Release("v2.1.0", day("2026-10-01"), NOTES, url)]}
    lab = Homelab(tmp_path, [group(app)], {app: remote("sha256:new")}, releases)
    lab.fixes = {"ghcr.io/someone/app": {"repo": "someone/app-server"}}
    lab.check()
    assert lab.github.calls == ["someone/app-server"]
    assert "guessed" not in lab.notifier.updates[0].footer


def test_checks_read_the_fixes(tmp_path):
    (tmp_path / "settings.json").write_text('{"version": 1, "images": {"redis": {"version": "none"}}}')
    checker = Checker.from_config(Config(notify_urls=["discord://1/a"], data_dir=tmp_path))
    assert checker.fixes == {"redis": {"version": "none"}}


def test_unknown_versions_and_no_releases_is_a_rebuild(tmp_path):
    lab = Homelab(tmp_path, [group("ghcr.io/someone/app:latest")], {"ghcr.io/someone/app:latest": remote("sha256:new")})
    assert lab.check().rebuilds == 1


@pytest.mark.parametrize("container_labels", [{"containertldr.commits": "true"}, {}])
def test_branch_builds_compare_commits(tmp_path, container_labels):
    old, new = "a" * 40, "b" * 40
    commits = Release(
        f"{old[:7]}...{new[:7]}", day("2026-10-14"), NOTES * 2, "https://github.com/someone/app/compare/x"
    )
    lab = Homelab(
        tmp_path,
        [group("ghcr.io/someone/app:main", {VERSION: "main", REVISION: old}, container_labels=container_labels)],
        {"ghcr.io/someone/app:main": remote("sha256:new", {VERSION: "main", REVISION: new})},
        compare=commits,
    )
    lab.check()
    update = lab.notifier.updates[0]
    assert update.title == "⬆️ app: main@aaaaaaa → main@bbbbbbb"
    assert update.link == "https://github.com/someone/app/compare/x"
    assert update.footer.startswith("Summarised by qwen3:8b from 10 commits")
    assert lab.github.calls == ["someone/app aaaaaaa...bbbbbbb"]


def test_test_mode(tmp_path):
    releases = [radarr_release(f"6.4.{i}", f"2026-0{i + 1}-01") for i in range(5)]
    releases.append(Release("v6.5.0-beta.1", day("2026-07-01"), NOTES, "", prerelease=True))
    lab = Homelab(tmp_path, [group(RADARR)], {}, {"Radarr/Radarr": releases})
    lab.checker().test("radarr")
    update = lab.notifier.updates[0]
    assert update.title == "[TEST] ⬆️ radarr: v6.4.1 → v6.4.4"
    assert update.footer == "Summarised by qwen3:8b from 3 release notes"
    assert lab.registry.configs == [] and lab.state.entries == {}
    with pytest.raises(ValueError, match="no running container called sonarr"):
        lab.checker().test("sonarr")


def test_notes_that_were_cut_are_never_safe(tmp_path):
    lab = radarr_lab(tmp_path, notes_max_chars=250)
    lab.check()
    update = lab.notifier.updates[0]
    assert update.summary.endswith("Review before updating, the release notes were too long to read in full")
    assert update.footer == "Summarised by qwen3:8b from 1 release note, shortened to fit"


def test_the_footer_says_how_many_releases_fit(tmp_path):
    lab = radarr_lab(tmp_path, new="6.4.9", notes_max_chars=2000)
    fixes = "- Fixed something small in the interface\n" * 40
    lab.github.repos = {
        "Radarr/Radarr": [Release(f"v6.4.{i}.20000", day(f"2026-10-0{i}"), fixes, "https://x") for i in range(5, 9)]
    }
    lab.registry.images[RADARR] = remote("sha256:new", {VERSION: "6.4.8.20000"})
    lab.check()
    assert lab.notifier.updates[0].footer == "Summarised by qwen3:8b from 2 of 4 release notes, shortened to fit"

    without_model = radarr_lab(tmp_path / "brief", new="6.4.9", notes_max_chars=2000, llm=None)
    without_model.github.repos, without_model.registry.images = lab.github.repos, lab.registry.images
    without_model.check()
    assert without_model.notifier.updates[0].footer == "4 release notes, not summarised"  # a few lines of each


CHANGELOG = f"# Changelog\n\n## 2.1.0 - 2026-10-01\n{NOTES}\n## 2.0.0 - 2026-08-01\n- Rewritten\n"


def test_the_repo_changelog_when_releases_only_link_to_it(tmp_path):
    app = "ghcr.io/someone/app:latest"
    link = Release(
        "v2.1.0", day("2026-10-01"), "See https://github.com/someone/app/blob/main/CHANGELOG.md", "https://r"
    )
    images = {app: remote("sha256:new", {VERSION: "2.1.0"})}
    lab = Homelab(tmp_path, [group(app, {VERSION: "2.0.0"})], images, {"someone/app": [link]})
    lab.github.files["someone/app"] = (
        "https://raw.example/CHANGELOG.md",
        "https://github.com/someone/app/CHANGELOG.md",
    )
    lab.pages["https://raw.example/CHANGELOG.md"] = CHANGELOG
    lab.check()
    update = lab.notifier.updates[0]
    assert update.summary == REPLY and update.link == "https://github.com/someone/app/CHANGELOG.md"
    assert update.footer.startswith("Summarised by qwen3:8b from 1 changelog section")


def test_a_changelog_set_by_label(tmp_path):
    labels = {"containertldr.changelog": "https://example.com/changes"}
    images = {"someone/app:1": remote("sha256:new", {VERSION: "2.1.0"})}
    lab = Homelab(tmp_path, [group("someone/app:1", {VERSION: "2.0.0"}, container_labels=labels)], images)
    lab.pages["https://example.com/changes"] = CHANGELOG
    lab.check()
    assert (lab.notifier.updates[0].summary, lab.notifier.updates[0].link) == (REPLY, "https://example.com/changes")


def test_a_changelog_that_fails_still_reports_the_update(tmp_path):
    labels = {"containertldr.changelog": "https://example.com/gone"}
    images = {"someone/app:1": remote("sha256:new", {VERSION: "2.1.0"})}
    lab = Homelab(tmp_path, [group("someone/app:1", {VERSION: "2.0.0"}, container_labels=labels)], images)
    assert (lab.check().updates, lab.check().errors) == (1, [])
    assert lab.notifier.updates[0].summary == "No detailed release notes for this change."


def test_a_link_from_a_feed_has_to_be_a_web_address(tmp_path):
    release = Release("v6.4.5.10720", day("2026-10-10"), NOTES, "javascript:alert(1)")
    lab = radarr_lab(tmp_path)
    lab.github.repos = {"Radarr/Radarr": [release]}
    lab.check()
    assert lab.notifier.updates[0].link is None


def test_test_mode_with_only_a_changelog(tmp_path):
    lab = Homelab(tmp_path, [group("eclipse-mosquitto:2")], {})
    lab.pages["https://mosquitto.org/ChangeLog.txt"] = CHANGELOG
    lab.checker().test("eclipse-mosquitto")
    assert lab.notifier.updates[0].title == "[TEST] ⬆️ eclipse-mosquitto: 2.0.0 → 2.1.0"


NEWER = {"containertldr.newer-tags": "true"}


def redis_lab(tmp_path, labels=NEWER, **kwargs):
    """redis:8.2 is up to date, and redis:8.4 has come out."""
    images = {
        "redis:8.2": remote("sha256:old"),
        "redis:8.4": remote("sha256:r84", env=["REDIS_VERSION=8.4.0"]),
        "redis:8.4-alpine": remote("sha256:alpine"),
    }
    releases = {"redis/redis": [Release("8.4.0", day("2026-10-10"), NOTES, "https://github.com/redis/redis/8.4.0")]}
    groups = [group("redis:8.2", env=["REDIS_VERSION=8.2.1"], container_labels=labels)]
    return Homelab(tmp_path, groups, images, releases, **kwargs)


def test_a_newer_tag_is_reported_once(tmp_path):
    lab = redis_lab(tmp_path)
    assert lab.check().updates == 1
    update = lab.notifier.updates[0]
    assert update.title == "⬆️ redis: 8.2.1 → 8.4.0 (new tag 8.4)"
    assert update.summary == REPLY
    assert lab.state.entries[tag_key("redis:8.2")].version == "8.4"
    assert lab.check().updates == 0 and lab.registry.configs == ["redis"]

    # A rebuild of 8.2 that's then deployed doesn't make 8.4 news again
    lab.registry.images["redis:8.2"] = remote("sha256:rebuilt", env=["REDIS_VERSION=8.2.1"])
    assert (lab.check().rebuilds, len(lab.notifier.updates)) == (1, 1)
    rebuilt = lab.docker.groups[0]
    local = LocalImage(
        "sha256:id-2", frozenset({"sha256:rebuilt"}), rebuilt.local.config, day("2026-10-15"), "linux/amd64"
    )
    lab.docker.groups = [ImageGroup("redis:8.2", rebuilt.image, local, ["redis"], [], NEWER)]
    assert lab.check().updates == 0

    lab.registry.images["redis:8.6"] = remote("sha256:r86", env=["REDIS_VERSION=8.6.0"])
    assert lab.check().updates == 1


def test_newer_tags_are_only_looked_for_when_asked(tmp_path):
    lab = redis_lab(tmp_path, labels={})
    assert lab.check().updates == 0 and lab.registry.listed == []


def test_a_newer_tag_is_part_of_the_baseline(tmp_path):
    lab = redis_lab(tmp_path, first_run=True)
    assert lab.check().baselined == 1
    assert lab.check().updates == 0 and lab.notifier.updates == []


def test_a_newer_tag_a_webhook_names(tmp_path):
    lab = redis_lab(tmp_path, labels={})
    assert lab.checker().run("redis:8.2", "8.4").updates == 1  # without the label: its sender was asked to look
    assert lab.checker().run("redis:8.2", "8.4").updates == 0
    assert lab.checker().run("redis:8.2", "8.0").updates == 0  # older than what runs
    assert lab.check().updates == 0
    assert tag_key("redis:8.2") in lab.state.entries  # a scheduled check keeps it


def test_a_newer_tag_without_this_platform_waits(tmp_path):
    lab = redis_lab(tmp_path)
    pushed = lab.registry.config
    lab.registry.config = lambda *args: (_ for _ in ()).throw(NoPlatform("no linux/arm64 image in the index"))
    assert (lab.check().updates, lab.check().errors) == (0, [])
    lab.registry.config = pushed
    assert lab.check().updates == 1


def test_an_inherited_version_label_gives_way_to_the_tags(tmp_path):
    ubuntu = {VERSION: "24.04"}
    images = {
        "ghcr.io/someone/app:v2.1.0": remote("sha256:old"),
        "ghcr.io/someone/app:v2.2.0": remote("sha256:n", ubuntu),
    }
    releases = {
        "someone/app": [
            Release(t, day(d), NOTES, "https://r") for t, d in (("v2.2.0", "2026-10-01"), ("v2.1.0", "2026-08-01"))
        ]
    }
    groups = [group("ghcr.io/someone/app:v2.1.0", ubuntu, container_labels=NEWER)]
    lab = Homelab(tmp_path, groups, images, releases)
    lab.check()
    assert lab.notifier.updates[0].title == "⬆️ app: v2.1.0 → v2.2.0 (new tag)"
    assert "from 1 release note" in lab.notifier.updates[0].footer


def deploy(lab, ref, digest):
    old = lab.docker.groups[0]
    local = LocalImage("sha256:id-new", frozenset({digest}), old.local.config, day("2026-10-15"), "linux/amd64")
    lab.docker.groups = [ImageGroup(ref, parse_ref(ref), local, old.containers, old.stacks, old.labels)]


def test_a_deployed_update_goes_to_the_history(tmp_path):
    lab = radarr_lab(tmp_path)
    lab.check()
    deploy(lab, RADARR, "sha256:new")
    lab.check()
    assert lab.state.entries == {}
    assert [(h["title"], h["summary"]) for h in lab.state.history] == [(lab.notifier.updates[0].title, REPLY)]


def test_a_deployed_newer_tag_goes_to_the_history(tmp_path):
    lab = redis_lab(tmp_path)
    lab.check()
    deploy(lab, "redis:8.4", "sha256:r84")
    lab.check()
    assert [h["title"] for h in lab.state.history] == ["⬆️ redis: 8.2.1 → 8.4.0 (new tag 8.4)"]


def test_a_removed_container_leaves_no_history(tmp_path):
    lab = radarr_lab(tmp_path)
    lab.check()
    lab.docker.groups = []
    lab.check()
    assert (lab.state.entries, lab.state.history) == ({}, [])


def test_a_problem_with_both_looks_is_one_error(tmp_path):
    lab = redis_lab(tmp_path)
    lab.registry.images["redis:8.2"] = RegistryError("rate limit reached")
    lab.registry.tags = lambda image: (_ for _ in ()).throw(RegistryError("rate limit reached"))
    assert lab.check().errors == ["redis: rate limit reached"]

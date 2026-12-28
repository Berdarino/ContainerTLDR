import logging
import threading
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial

import httpx

from .changelog import Changelogs
from .config import Config, read_fixes
from .discovery import Docker, ImageGroup
from .forge import ForgeError
from .forges import Forges
from .github import GitHub
from .llm import Ollama, OpenAICompatible, llm_for, summarise
from .messages import Rebuild, Update
from .notes import brief_notes, build_notes
from .notify import Notifier, NotifyError
from .registry import NoPlatform, Registry, RegistryError, Unavailable, parse_ref
from .releases import Release, select_releases
from .resolve import GUESSES, Upstream, image_key, load_mappings, resolve
from .state import Entry, State, state_key, tag_key
from .tags import is_newer, newest_tag
from .versions import parse_version, read_version

log = logging.getLogger(__name__)

MIN_NOTES_CHARS = 200  # less than this is usually just a link to a changelog somewhere else
REVISION = "org.opencontainers.image.revision"
# Scheduled and webhook checks both write state.json, from different threads. Hold this from loading the state
# until the run is done, so neither works from a copy the other has already changed.
CHECKING = threading.Lock()


@dataclass
class RunResult:
    updates: int = 0
    rebuilds: int = 0
    baselined: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Change:
    """What changed between the running image and the registry's, before anything is summarised."""

    group: ImageGroup
    key: str  # its entry in the state
    digest: str
    upstream: Upstream
    current: str  # as shown in the title
    new: str
    version: str | None  # what the state remembers it as, see State.reported_version
    releases: list[Release]
    rebuild: bool
    unit: str = "release note"
    new_tag: str | None = None  # when it's under another tag than the one that runs


class Checker:
    """One check of every running container. Make a new one for each run, so caches and state are fresh."""

    def __init__(
        self,
        config: Config,
        docker: Docker,
        registry: Registry,
        github: GitHub,
        llm: Ollama | OpenAICompatible | None,
        notifier: Notifier,
        state: State,
        mappings: dict[str, dict],
        fixes: dict[str, dict] | None = None,
        changelogs: Changelogs | None = None,
    ):
        self.config = config
        self.docker = docker
        self.registry = registry
        self.forges = Forges(github)
        self.changelogs = changelogs or Changelogs()
        self.llm = llm
        self.notifier = notifier
        self.state = state
        self.mappings = mappings
        self.fixes = fixes or {}  # saved in the web UI

    @classmethod
    def from_config(cls, config: Config, dry_run: bool = False) -> "Checker":
        return cls(
            config,
            Docker(config.docker_host),
            Registry(config.registry_credentials, config.insecure_registries),
            GitHub(config.github_token, config.github_url),
            llm_for(config),
            Notifier(config.notify_urls, dry_run=dry_run),
            State.load(config.data_dir / "state.json", readonly=dry_run),
            load_mappings(),
            read_fixes(config.data_dir),
        )

    def run(self, image: str | None = None, new_tag: str | None = None) -> RunResult:
        """Check every running image, or only the containers running image (a reference, as a webhook names it).

        A check of one image leaves what's remembered about the others alone. new_tag is a newer tag of it that the
        webhook's sender found, which is reported whether or not we were to look for one.
        """
        result = RunResult()
        groups = self.docker.running(self.config.include_label, self.config.exclude_label)
        if image is None:
            running = {state_key(g.ref, g.local.id) for g in groups} | {tag_key(g.ref) for g in groups}
            self.state.keep_only(running, lambda key, entry: _deployed(key, entry, groups))
        else:
            wanted = parse_ref(image)
            groups = [g for g in groups if (image_key(g.image.name), g.image.tag) == (image_key(image), wanted.tag)]
        baseline = self.state.first_run and self.config.initial_run == "baseline"
        rebuilds = []
        looks = [(g, look) for g in groups for look in (self._change, partial(self._newer_tag, named=new_tag))]
        for group, look in looks:
            try:
                change = look(group)
                if change is None:
                    continue
                if baseline:
                    log.info("baseline, not reported: %s %s -> %s", group.ref, change.current, change.new)
                    self.state.record(change.key, change.digest, change.version)
                    result.baselined += 1
                elif change.rebuild:
                    rebuilds.append(change)
                else:
                    update = self._message(change)
                    self.notifier.update(update)
                    # only once it's been sent
                    self.state.record(change.key, change.digest, change.version, _sent(update))
                    result.updates += 1
            except Exception as e:  # one broken image must never stop the others
                error = f"{', '.join(group.containers)}: {_describe(e)}"
                if error not in result.errors:  # both looks can fail for the same reason
                    log.warning("%s: %s", group.ref, _describe(e), exc_info=log.isEnabledFor(logging.DEBUG))
                    result.errors.append(error)

        self._report_rebuilds(rebuilds, result)
        self._report_errors(result.errors, every_image=image is None)
        self.state.save()  # also leaves a file behind after a first run that had nothing to record
        return result

    def test(self, container: str) -> None:
        """Post a [TEST] summary of the app's last few releases, pretending the oldest of them runs. Ignores state."""
        group = next((g for g in self.docker.running() if container in g.containers), None)
        if group is None:
            raise ValueError(f"no running container called {container}")
        upstream = resolve(group.image, group.labels, group.local.config.get("Labels"), self.mappings, self.fixes)
        if upstream.repo:
            stable = [
                r
                for r in self.forges.releases(upstream.repo, datetime.now(UTC))
                if not r.prerelease
                and r.tag.startswith(upstream.tag_prefix)
                and parse_version(r.tag.removeprefix(upstream.tag_prefix))
            ]
            recent = sorted(stable, key=lambda r: r.published)[-4:]
        elif upstream.changelog:
            recent = self.changelogs.latest(upstream.changelog, 4)
        else:
            raise ValueError(f"no repo known for {container}, set containertldr.repo or fix it in the web UI")
        if len(recent) < 2:
            raise ValueError(f"{upstream.repo or upstream.changelog} doesn't have enough releases to test with")
        change = Change(group, "", "", upstream, recent[0].tag, recent[-1].tag, None, recent[1:], rebuild=False)
        self.notifier.update(replace(self._message(change), test=True))

    def _change(self, group: ImageGroup) -> Change | None:
        """None when there's nothing to report: up to date, or this change has been reported already."""
        key = state_key(group.ref, group.local.id)
        try:
            digest = self.registry.digest(group.image)  # a HEAD, which Docker Hub doesn't count
        except Unavailable:
            if not group.local.built_here:
                raise  # e.g. a pulled private image without credentials, which the user should hear about
            log.debug("skipping %s: built on this machine and not in the registry", group.ref)
            return None
        if digest in group.local.digests:
            self.state.forget(key)
            return None
        if self.state.reported(key, digest):
            return None

        remote = self.registry.config(group.image, digest, group.local.platform)
        remote_config = remote.get("config") or {}
        upstream = resolve(group.image, group.labels, remote_config.get("Labels"), self.mappings, self.fixes)
        current, new = read_version(group.local.config, upstream.version), read_version(remote_config, upstream.version)
        cur_v, new_v = parse_version(current), parse_version(new)
        since, until = group.local.created, datetime.fromisoformat(remote["created"])
        old_rev = (group.local.config.get("Labels") or {}).get(REVISION)
        new_rev = (remote_config.get("Labels") or {}).get(REVISION)

        # Built from a branch (the commits label, or a version like "main"): compare the two builds' revisions
        if upstream.repo and old_rev and new_rev and (upstream.commits or (new and new_v is None)):
            current, new = f"{group.image.tag}@{old_rev[:7]}", f"{group.image.tag}@{new_rev[:7]}"
            if self.state.reported_version(key, new):
                return self._quietly(key, digest, new)
            if old_rev == new_rev:
                return Change(group, key, digest, upstream, current, new, new, [], rebuild=True)
            commits = self.forges.compare(upstream.repo, old_rev, new_rev)
            rebuild = not commits.body
            return Change(group, key, digest, upstream, current, new, new, [commits], rebuild, unit="commit")

        if cur_v is not None and new_v is not None:
            if self.state.reported_version(key, new):  # e.g. LinuxServer's weekly rebuild of an update already sent
                return self._quietly(key, digest, new)
            if cur_v == new_v:
                return Change(group, key, digest, upstream, current, new, new, [], rebuild=True)

        releases = []
        if upstream.repo:
            found = self.forges.releases(upstream.repo, since)
            releases = select_releases(found, current, new, since, until, upstream.tag_prefix)
        if cur_v is not None and new_v is not None:
            return Change(group, key, digest, upstream, current, new, new, releases, rebuild=False)

        # No usable versions: go by the releases published between the two builds
        newest = releases[-1].tag if releases else None
        if self.state.reported_version(key, newest):
            return self._quietly(key, digest, newest)
        return Change(
            group,
            key,
            digest,
            upstream,
            current=f"{group.image.tag} built {since:%Y-%m-%d}",
            new=f"{group.image.tag} built {until:%Y-%m-%d}",
            version=newest,
            releases=releases,
            rebuild=not releases,
        )

    def _newer_tag(self, group: ImageGroup, named: str | None = None) -> Change | None:
        """A newer version under another tag, like postgres:19 while postgres:18 runs.

        Only looked for when the container asks for it (containertldr.newer-tags), or for the tag a webhook named.
        """
        local = group.local
        upstream = resolve(group.image, group.labels, local.config.get("Labels"), self.mappings, self.fixes)
        if named:
            tag = None if is_newer(named, group.image.tag) is False else named
        elif upstream.newer_tags:
            try:
                tag = newest_tag(group.image.tag, self.registry.tags(group.image))
            except Unavailable:
                if not local.built_here:
                    raise
                tag = None
        else:
            tag = None
        if tag is None or tag == group.image.tag:
            return None
        key = tag_key(group.ref)
        reported = self.state.entries.get(key)
        if reported and reported.version and (tag == reported.version or is_newer(tag, reported.version) is False):
            return None

        image = replace(group.image, tag=tag)
        digest = self.registry.digest(image)
        try:
            remote = self.registry.config(image, digest, local.platform)
        except NoPlatform:  # often it just hasn't been pushed yet, so there's nothing to report until it is
            log.debug("skipping %s:%s: not there for %s", image.name, tag, local.platform)
            return None
        remote_config = remote.get("config") or {}
        upstream = resolve(group.image, group.labels, remote_config.get("Labels"), self.mappings, self.fixes)
        current, new = read_version(local.config, upstream.version), read_version(remote_config, upstream.version)
        cur_v, new_v = parse_version(current), parse_version(new)
        if cur_v is None or new_v is None or cur_v >= new_v:
            # Not known, or not the app's: images can inherit the label from Ubuntu. The tags say it as well
            current, new = group.image.tag, tag

        releases = []
        if upstream.repo:
            since, until = local.created, datetime.fromisoformat(remote["created"])
            found = self.forges.releases(upstream.repo, since)
            releases = select_releases(found, current, new, since, until, upstream.tag_prefix)
        return Change(group, key, digest, upstream, current, new, tag, releases, rebuild=False, new_tag=tag)

    def _quietly(self, key: str, digest: str, version: str | None) -> None:
        """Remember a new digest without reporting it: the change it carries was reported already."""
        self.state.record(key, digest, version, self.state.entries[key].message)  # it's still the update that's waiting

    def _message(self, change: Change) -> Update:
        group, upstream = change.group, change.upstream
        releases, unit = self._notes(change)
        notes = build_notes(releases, self.config.notes_max_chars)
        counted = _counted(releases, notes.count, unit)
        link = releases[-1].url if releases else upstream.notes_url

        if notes.body_chars < MIN_NOTES_CHARS:
            link = upstream.notes_url or link  # Tailscale's releases are empty; its changelog lives elsewhere
            summary = "No detailed release notes for this change" + (", see the link above." if link else ".")
            footer = "No usable release notes found"
        elif self.llm is None:
            summary, footer = brief_notes(releases), f"{_counted(releases, len(releases), unit)}, not summarised"
        else:
            app = ", ".join(group.containers)
            result = summarise(self.llm, app, change.current, change.new, notes.text, partial=notes.truncated)
            summary = result.text
            if result.error:
                log.warning("no summary for %s: %s", group.ref, result.error)
                footer = f"{counted}, summary unavailable"
            else:
                footer = f"Summarised by {result.model} from {counted}"
                if notes.truncated:
                    footer += ", shortened to fit"
        if link and not link.startswith(("https://", "http://")):  # it can come from a feed, and ends up in a page
            link = None
        if upstream.found_by in GUESSES:
            footer += f" · repo {upstream.repo} guessed from the {upstream.found_by}"
        return Update(
            group.containers,
            group.ref,
            group.stacks,
            change.current,
            change.new,
            summary,
            link,
            footer,
            new_tag=change.new_tag,
        )

    def _notes(self, change: Change) -> tuple[list[Release], str]:
        """What to summarise and what to call it: the releases, or their sections in a changelog.

        A changelog that was set comes first. Without one, the repo's own is tried when its releases say next to
        nothing, as when each only links to it.
        """
        releases, upstream = change.releases, change.upstream
        said = build_notes(releases, self.config.notes_max_chars).body_chars
        if change.unit == "commit" or not (upstream.changelog or upstream.repo):
            return releases, change.unit
        if not upstream.changelog and said >= MIN_NOTES_CHARS * max(len(releases), 1):
            return releases, change.unit
        try:
            url, page = upstream.changelog, None
            if not url:
                if not (file := self.forges.changelog(upstream.repo)):
                    return releases, change.unit
                url, page = file
            tags = [r.tag.removeprefix(upstream.tag_prefix) for r in releases]
            sections = self.changelogs.between(url, change.current, change.new, tags, page)
        except (ForgeError, httpx.HTTPError, ValueError) as e:  # the update still gets reported
            log.warning("no changelog for %s: %s", change.group.ref, _describe(e))
            return releases, change.unit
        if not upstream.changelog and sum(len(r.body) for r in sections) <= said:
            return releases, change.unit
        return (sections, "changelog section") if sections else (releases, change.unit)

    def _report_errors(self, errors: list[str], every_image: bool = True) -> None:
        """Send the errors that weren't sent before. One that clears up and later comes back is sent again."""
        # Only a check of every image can tell which earlier errors have cleared up
        remembered = self.state.errors & set(errors) if every_image else set(self.state.errors)
        new = [e for e in errors if e not in self.state.errors]
        if new:
            try:
                self.notifier.errors(new)
                remembered |= set(new)
            except NotifyError as e:
                log.error("couldn't send the error notice: %s", e)  # not remembered, so it's tried again next run
        self.state.errors = remembered

    def _report_rebuilds(self, changes: list[Change], result: RunResult) -> None:
        if not changes:
            return
        if self.config.notify_rebuilds:
            try:
                self.notifier.rebuilds([Rebuild(c.group.containers, c.new) for c in changes])
            except NotifyError as e:
                result.errors.append(f"rebuilt images: {e}")
                return  # not recorded, so they're tried again next run
        for c in changes:
            self.state.record(c.key, c.digest, c.version)
        result.rebuilds += len(changes)


def _counted(releases: list[Release], count: int, unit: str) -> str:
    """What the summary is made from: "3 release notes", or "21 of 30 release notes" when not all of them fit."""
    if unit == "commit":
        count = total = len(releases[0].body.splitlines())
    else:
        total = len(releases)
    of = "" if count == total else f" of {total}"
    return f"{count}{of} {unit}{'' if total == 1 else 's'}"


def _deployed(key: str, entry: Entry, groups: list[ImageGroup]) -> bool:
    """Whether an entry whose image no longer runs was deployed, rather than its container being removed."""
    ref = key.partition(" ")[0]
    if key != tag_key(ref):
        return any(g.ref == ref for g in groups)  # the same tag, on another image now
    name, tag = parse_ref(ref).name, entry.version or ""
    return any(g.image.name == name and (g.image.tag == tag or is_newer(g.image.tag, tag)) for g in groups)


def _sent(update: Update) -> dict:
    """What the state keeps of a sent update, so the web UI can show what's waiting to be deployed."""
    return {"title": update.title, "summary": update.summary, "link": update.link, "footer": update.footer}


def _describe(e: Exception) -> str:
    # Our own errors are written to be read; for anything else the type helps
    if isinstance(e, (RegistryError, ForgeError, NotifyError, ValueError)):
        return str(e)
    return f"{type(e).__name__}: {e}"

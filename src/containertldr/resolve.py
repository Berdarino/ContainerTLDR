import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .discovery import LABEL_PREFIX
from .forges import split_repo
from .registry import ImageRef, parse_ref

MAPPINGS = Path(__file__).with_name("mappings.yaml")
# containertldr.<label> -> the field it sets
LABELS = {
    "repo": "repo",
    "version": "version",
    "tag-prefix": "tag_prefix",
    "notes-url": "notes_url",
    "changelog": "changelog",
    "commits": "commits",
    "newer-tags": "newer_tags",
}
OCI_SOURCE = "org.opencontainers.image.source"
GUESSES = ("image source label", "ghcr path")  # how a repo was found when nobody said which it is
# Where an image's source label may point. Images come from anyone, so a label can't send us to just any host.
FORGES = ("github.com", "gitlab.com", "codeberg.org")
_REPO = re.compile(r"[\w.-]+(/[\w.-]+)+")


@dataclass(frozen=True)
class Upstream:
    repo: str | None  # owner/name on GitHub, or with its host in front: codeberg.org/owner/name
    version: str | None = "label"  # where the app version is: "label", "env:NAME", or None to use build dates
    tag_prefix: str = ""
    commits: bool = False
    notes_url: str | None = None
    found_by: str = "none"  # how repo was found, for the notification footer
    newer_tags: bool = False  # also report newer versions under another tag
    changelog: str | None = None  # read the release notes from this file, page or feed


def load_mappings(path: Path = MAPPINGS) -> dict[str, dict]:
    return {image_key(name): entry for name, entry in yaml.safe_load(path.read_text()).items()}


def resolve(
    image: ImageRef,
    labels: dict[str, str],
    image_labels: dict[str, str] | None,
    mappings: dict[str, dict],
    fixes: dict[str, dict] | None = None,
) -> Upstream:
    """Where an image's release notes are and how to read its version.

    labels are the containertldr.* labels on its containers, image_labels the image's own, fixes what was saved
    for images in the web UI. Each field comes from a label, then a fix, then the built-in mappings; the repo
    then from the image's OCI source label, then its ghcr.io path. Raises ValueError for a label it doesn't
    understand, so typos don't go unnoticed.
    """
    fix = (fixes or {}).get(image_key(image.name), {})
    entry = {**mappings.get(image_key(image.name), {}), **fix}
    for key, value in labels.items():
        name = key.removeprefix(LABEL_PREFIX)
        if name in LABELS:
            entry[LABELS[name]] = value
        elif name != "enable":
            known = ", ".join(LABEL_PREFIX + n for n in ["enable", *LABELS])
            raise ValueError(f"unknown label {key}, expected one of {known}")
    found_by = "label" if LABEL_PREFIX + "repo" in labels else "fix" if "repo" in fix else "mappings"
    if entry.get("repo"):
        entry["repo"] = read_repo(entry["repo"])
    if (changelog := entry.get("changelog")) and not changelog.startswith(("https://", "http://")):
        raise ValueError(f"{LABEL_PREFIX}changelog should be an address starting with https://, not {changelog!r}")
    if "repo" not in entry:  # an explicit repo: null in the mappings means there's nothing to guess
        entry["repo"], found_by = _guess_repo(image, image_labels or {})

    version = entry.get("version", "label")
    if version not in ("label", "none", None) and not str(version).startswith("env:"):
        raise ValueError(f"{LABEL_PREFIX}version should be label, env:NAME or none, not {version!r}")
    return Upstream(
        repo=entry["repo"],
        version=None if version in ("none", None) else version,
        tag_prefix=entry.get("tag_prefix") or "",
        commits=_true(entry.get("commits")),
        notes_url=entry.get("notes_url"),
        found_by=found_by if entry["repo"] else "none",
        newer_tags=_true(entry.get("newer_tags")),
        changelog=entry.get("changelog"),
    )


def read_repo(value: str) -> str:
    """'owner/name' for GitHub, 'host/owner/name' for others, from either of those or the repo's address."""
    repo = re.sub(r"^https?://", "", value.strip()).split("/-/")[0].strip("/").removesuffix(".git")
    repo = repo.removeprefix("github.com/")
    on_github = split_repo(repo)[0] is None
    if not _REPO.fullmatch(repo) or (on_github and (repo.count("/") != 1 or "." in repo.split("/")[0])):
        expected = "owner/name on GitHub, or the address of a GitLab or Forgejo repo"
        raise ValueError(f"{LABEL_PREFIX}repo should be {expected}, not {value!r}")
    return repo


def _true(value: object) -> bool:
    return str(value).lower() == "true"


def _guess_repo(image: ImageRef, image_labels: dict[str, str]) -> tuple[str | None, str]:
    source = image_labels.get(OCI_SOURCE, "")
    if source.startswith(tuple(f"{scheme}://{host}/" for host in FORGES for scheme in ("https", "http"))):
        try:
            return read_repo(source), "image source label"
        except ValueError:  # not a repo's address, e.g. a page in one
            pass
    if image.host == "ghcr.io" and image.repo.count("/") == 1:
        return image.repo, "ghcr path"
    return None, "none"


def image_key(name: str) -> str:
    """How mappings and fixes name an image: Docker Hub names short, and lscr.io under ghcr.io, the same registry."""
    name = parse_ref(name).name
    return "ghcr.io/" + name.removeprefix("lscr.io/") if name.startswith("lscr.io/") else name

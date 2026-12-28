from starlette.datastructures import FormData

from ..discovery import LABEL_PREFIX, ImageGroup
from ..registry import ImageRef
from ..resolve import LABELS, resolve

# The containertldr.* labels' fields, which a fix can set for every container on an image at once
FIELDS = {
    "repo": "The repo with the release notes: owner/name on GitHub, or the address of a GitLab or Forgejo repo",
    "version": "Where the image keeps its app version: label, env:NAME, or none to go by build dates",
    "tag_prefix": "Only count release tags starting with this, for repos that release several things",
    "notes_url": "Link to send when no release notes are found",
    "changelog": "Read the release notes from this text file, web page or RSS feed",
    "commits": "The image is built from a branch: summarise the commits between the two builds",
    "newer_tags": "Also report newer versions under another tag, like postgres:19 while postgres:18 runs",
}
SWITCHES = ("commits", "newer_tags")  # true or false
TITLES = {
    "repo": "Repo",
    "version": "Version",
    "tag_prefix": "Tag Prefix",
    "notes_url": "Notes URL",
    "changelog": "Changelog",
    "commits": "Commits",
    "newer_tags": "Newer Tags",
}


def fix_from(form: FormData) -> dict[str, str]:
    return {field: value for field in FIELDS if (value := str(form.get(field, "")).strip())}


def fix_problems(image: ImageRef, key: str, fix: dict[str, str], mappings: dict[str, dict]) -> list[str]:
    """What's wrong with a fix, checked the way labels are."""
    problems = []
    if (url := fix.get("notes_url")) and not url.startswith(("https://", "http://")):
        problems.append(f"The notes URL should start with https://, not {url!r}")
    for field, value in fix.items():  # one by one, since resolve() stops at the first problem
        try:
            resolve(image, {}, None, mappings, {key: {field: value}})
        except ValueError as e:
            problems.append(str(e))
    return problems


def defaults(image: ImageRef, groups: list[ImageGroup], mappings: dict[str, dict]) -> dict[str, str]:
    """What each field comes to without a fix or labels: the built-in default, or the guess."""
    upstream = resolve(image, {}, groups[0].local.config.get("Labels") if groups else None, mappings)
    return {
        "repo": upstream.repo or "",
        "version": upstream.version or "none",
        "tag_prefix": upstream.tag_prefix,
        "notes_url": upstream.notes_url or "",
        "changelog": upstream.changelog or "",
        "commits": "true" if upstream.commits else "false",
        "newer_tags": "true" if upstream.newer_tags else "false",
    }


def overridden(groups: list[ImageGroup]) -> dict[str, list[str]]:
    """The containers whose own labels win over the fix, by field."""
    found: dict[str, list[str]] = {}
    for group in groups:
        for label in group.labels:
            if field := LABELS.get(label.removeprefix(LABEL_PREFIX)):
                found.setdefault(field, []).extend(group.containers)
    return found

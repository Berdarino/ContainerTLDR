"""Which of a registry's tags is a newer version of the one that runs."""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from packaging.version import Version

# What Docker allows as a tag
VALID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
# "v2.1.0-rc.1-alpine3.22": prefix v, number 2.1.0, pre -rc.1, suffix -alpine3.22
_TAG = re.compile(
    r"(?P<prefix>\D*)(?P<number>\d+(?:\.\d+)*)"
    r"(?P<pre>[-.]?(?:alpha|beta|preview|pre|rc|dev|a|b)\.?\d*(?![0-9a-z]))?(?P<suffix>(?:[-_+].*)?)",
    re.I,
)


@dataclass(frozen=True)
class Tag:
    style: tuple  # tags are only compared with tags of the same style
    version: Version
    build: tuple[int, ...]  # the numbers in the suffix, which only decide between tags of the same version


def read_tag(tag: str) -> Tag | None:
    """None for a tag that isn't a version: latest, stable, a commit hash."""
    m = _TAG.fullmatch(tag)
    if not m:
        return None
    # 18 isn't compared with 18.1, nor 8.2-alpine with 8.4, but 8.2-alpine3.21 is with 8.4-alpine3.22
    style = (m["prefix"], m["number"].count("."), re.sub(r"\d+(\.\d+)*", "#", m["suffix"]))
    build = tuple(int(n) for n in re.findall(r"\d+", m["suffix"]))
    return Tag(style, Version(m["number"] + (m["pre"] or "")), build)


def is_newer(tag: str, than: str) -> bool | None:
    """None if they can't be compared, because one isn't a version or they're of different styles."""
    a, b = read_tag(tag), read_tag(than)
    if a is None or b is None or a.style != b.style:
        return None
    return a.version > b.version


def newest_tag(current: str, tags: Iterable[str]) -> str | None:
    """The newest version among tags in the style of current, or None if that's current itself.

    Pre-releases only count when current is one.
    """
    running = read_tag(current)
    if running is None:
        return None
    newest, found = running, None
    for tag in tags:
        read = read_tag(tag)
        if read is None or read.style != running.style or read.version <= running.version:
            continue
        if read.version.is_prerelease and not running.version.is_prerelease:
            continue
        # A build date or an all-digit commit hash beside version numbers: 20260101 isn't the next after 18
        if len(str(read.version.major)) > len(str(running.version.major)) + 1:
            continue
        if (read.version, read.build) > (newest.version, newest.build):
            newest, found = read, tag
    return found

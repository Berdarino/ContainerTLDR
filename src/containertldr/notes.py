import re
from dataclasses import dataclass

from .releases import Release

MIN_SHARE = 800  # a release cut shorter than this says too little to be worth including
MIN_OLDER = 120  # the same for the breaking changes and security fixes kept from a release that was dropped
CUT_MARK = "[...]"

# What a cut has to leave in: breaking changes, required actions and security fixes
_IMPORTANT = re.compile(
    r"breaking|incompatible|action required|required action|before (you )?(upgrad|updat)|upgrade notes?|\bmigrat"
    r"|no longer|deprecat|(removed?|dropp?(ed|s)?) support|(has|have|was|were) (been )?removed|⚠|🚨"
    r"|security|vulnerabilit|\bCVE-\d|\bGHSA-",
    re.I,
)
_HEADING = re.compile(r"^(#{1,6})\s|^\*\*[^*]+\*\*:?$")
_URL = re.compile(r"https?://\S+")

_CLEANUP = [
    (re.compile(r"<!--.*?-->", re.S), ""),
    (re.compile(r"!\[[^\]]*\]\([^)]*\)|<img\b[^>]*>", re.I), ""),
    # Link reference definitions: Home Assistant ends every release with hundreds of them
    (re.compile(r"^\[[^\]]+\]:\s*<?https?://.*$", re.M), ""),
    (re.compile(r"\[([^\]]+)\]\(https?://[^)]*\)"), r"\1"),
    (re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/(?:pull|issues)/(\d+)"), r"#\1"),
    # Changesets credits: "- #1474 `aa26524` Thanks @CorentinTh! - Added ..." once the links are gone
    (re.compile(r"`[0-9a-f]{7,40}` Thanks [^!\n]*! - "), ""),
    # GitHub's generated notes: new contributors and the compare link
    (re.compile(r"^#+ New Contributors$|^.*made their first contribution.*$", re.M), ""),
    (re.compile(r"^\*\*Full Changelog\*\*.*$", re.M), ""),
    # LinuxServer's test report link
    (re.compile(r"^\*\*CI Report:\*\*\s+\S+$", re.M), ""),
    (re.compile(r"[ \t]+$", re.M), ""),
    (re.compile(r"\n{3,}"), "\n\n"),
]


@dataclass(frozen=True)
class Notes:
    text: str
    count: int  # releases included, even if it's only their breaking changes
    truncated: bool  # some of what was released isn't in text
    body_chars: int  # cleaned release text before cutting, headers and bare URLs not counted


def clean_body(body: str) -> str:
    """Drop what costs tokens without telling the model anything: comments, images, URLs, contributor lists."""
    body = body.replace("\r\n", "\n")
    for pattern, repl in _CLEANUP:
        body = pattern.sub(repl, body)
    return body.strip()


def build_notes(releases: list[Release], budget: int) -> Notes:
    """Release notes (oldest first) as one text for the LLM, cut to fit in budget characters.

    Short releases are kept whole and the long ones share what's left. If that cuts a release below
    MIN_SHARE, the oldest releases are dropped so the newest ones, including the target, stay readable.
    Breaking changes and security fixes come first in all of this: a cut release loses its other lines
    before those, and a dropped one still gets them in.
    """
    headers = [f"## {r.tag}" + (f" ({r.published:%Y-%m-%d})" if r.published else "") for r in releases]
    bodies = [clean_body(r.body) for r in releases]

    start = 0
    while True:
        lengths = [len(b) for b in bodies[start:]]
        overhead = sum(len(h) + 3 for h in headers[start:])  # newline after each header, blank line between
        older = _older(headers[:start], bodies[:start], budget // 3)
        overhead += sum(len(part) + 2 for part in older)
        limits = _share(lengths, max(budget - overhead, 0))
        squeezed = any(lim < n and lim < MIN_SHARE for lim, n in zip(limits, lengths, strict=True))
        if not squeezed or start >= len(bodies) - 1:
            break
        start += 1

    parts = [f"{h}\n{_cut(b, lim)}".rstrip() for h, b, lim in zip(headers[start:], bodies[start:], limits, strict=True)]
    cut = start > 0 or any(lim < n for lim, n in zip(limits, lengths, strict=True))
    truncated = cut or any(r.partial for r in releases)
    said = sum(len(_URL.sub("", b).strip()) for b in bodies)  # "See https://..." says nothing
    return Notes("\n\n".join(older + parts), len(older) + len(parts), truncated, said)


def brief_notes(releases: list[Release], lines: int = 5) -> str:
    """The first few lines of each release, for when no LLM is configured.

    Newest first, so that a length limit further down (Discord's 4096) cuts the oldest releases.
    """
    parts = []
    for r in reversed(releases):
        body = [line for line in clean_body(r.body).splitlines() if line.strip() and not line.startswith("#")]
        more = "\n…" if len(body) > lines else ""
        parts.append("\n".join([f"**{r.tag}**", *body[:lines]]) + more)
    return "\n\n".join(parts)


def _share(lengths: list[int], budget: int) -> list[int]:
    """Split budget so that short items keep their full length and the rest get equal shares of what's left."""
    limits = [0] * len(lengths)
    order = sorted(range(len(lengths)), key=lengths.__getitem__)
    for done, i in enumerate(order):
        limits[i] = min(lengths[i], budget // (len(order) - done))
        budget -= limits[i]
    return limits


def _older(headers: list[str], bodies: list[str], budget: int) -> list[str]:
    """The breaking changes and security fixes of the releases that didn't fit, oldest first."""
    found = []
    for header, body in zip(headers, bodies, strict=True):
        lines = body.splitlines()
        if important := sorted(_important(lines)):
            found.append((header, "\n".join(lines[i] for i in important)))
    while found:
        lengths = [len(text) for _, text in found]
        limits = _share(lengths, max(budget - sum(len(h) + 3 for h, _ in found), 0))
        if all(lim == n or lim >= MIN_OLDER for lim, n in zip(limits, lengths, strict=True)):
            return [f"{h}\n{_cut(text, lim)}" for (h, text), lim in zip(found, limits, strict=True)]
        found.pop(0)
    return []


def _important(lines: list[str]) -> set[int]:
    """Which lines are about breaking changes or security: those that say so, and everything under a heading
    that does."""
    found, inside = set(), None  # inside: the level of the heading we're under, 7 for a line that's all bold
    for i, line in enumerate(lines):
        if heading := _HEADING.match(line):
            level = len(heading[1] or "") or 7
            if inside is not None and level <= inside:
                inside = None
            if inside is None and _IMPORTANT.search(line):
                inside = level
        if line.strip() and (inside is not None or _IMPORTANT.search(line)):
            found.add(i)
    return found


def _cut(text: str, limit: int) -> str:
    """text in at most limit characters: what's important in it, then as much as fits from the top."""
    if len(text) <= limit:
        return text
    lines = text.splitlines()
    important = _important(lines)
    mark = len(CUT_MARK) + 1
    room = max(limit - mark, 0)  # for the mark at the end
    top = room // 4  # kept for the top of the notes, so there's always something to say about what's new

    # Each important line can leave a gap before it, which takes a mark of its own
    kept, left = _keep(lines, sorted(important), room - top, each=mark)
    kept |= _keep(lines, [i for i in range(len(lines)) if i not in important], left + top)[0]

    out, last = [], -1
    for i in sorted(kept):
        if any(line.strip() for line in lines[last + 1 : i]):
            out.append(CUT_MARK)
        out.append(kept[i])
        last = i
    if last < len(lines) - 1 or not out:
        out.append(CUT_MARK)
    return "\n".join(out)[: max(limit, 0)]


def _keep(lines: list[str], order: list[int], room: int, each: int = 0) -> tuple[dict[int, str], int]:
    """The lines that fit in room, in this order, with the first that doesn't cut short. And the room left."""
    kept = {}
    for i in order:
        cost = len(lines[i]) + 1 + each
        if cost > room:
            piece = room - each - 2  # for the newline and the ellipsis
            if piece > 40:  # shorter isn't worth it
                kept[i] = lines[i][:piece] + "…"
                room = 0
            break
        kept[i] = lines[i]
        room -= cost
    return kept, room

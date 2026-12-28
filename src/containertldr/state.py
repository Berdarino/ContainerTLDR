import json
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from .versions import parse_version

HISTORY = 100  # deployed updates to keep


@dataclass(frozen=True)
class Entry:
    digest: str  # remote digest last reported
    version: str | None  # what it was reported as: app version, newest release tag, branch@commit, or a newer tag
    at: str
    message: dict | None = None  # title, summary, link and footer of the update as sent; None if nothing was sent


def state_key(ref: str, image_id: str) -> str:
    """Entries are per reference and running image, because two containers on one tag can run different images."""
    return f"{ref} {image_id}"


def tag_key(ref: str) -> str:
    """The entry for a newer tag. Not per running image: a rebuild of the tag that runs doesn't make it news again."""
    return f"{ref} newer tag"


def same_version(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return False
    va, vb = parse_version(a), parse_version(b)
    return va == vb if va is not None and vb is not None else a == b


class State:
    """What has been reported, kept in a JSON file.

    Every change is written straight away, so a run that dies halfway doesn't repeat what it already sent.
    Call save() at the end of each run as well, so that the first run leaves a file behind even when it had
    nothing to record.
    """

    def __init__(
        self,
        path: Path,
        entries: dict[str, Entry],
        first_run: bool,
        readonly: bool = False,
        errors: set[str] | None = None,
        history: list[dict] | None = None,
    ):
        self.path = path
        self.entries = entries
        self.first_run = first_run
        self.readonly = readonly  # --dry-run
        self.errors = errors or set()  # error lines already sent, so a lasting problem isn't sent every run
        self.history = history or []  # messages of updates that have been deployed since, newest first

    @classmethod
    def load(cls, path: Path, readonly: bool = False) -> "State":
        if not path.exists():
            return cls(path, {}, first_run=True, readonly=readonly)
        data = json.loads(path.read_text())
        entries = {k: Entry(**v) for k, v in data["images"].items()}
        errors, history = set(data.get("errors", [])), data.get("history", [])
        return cls(path, entries, first_run=False, readonly=readonly, errors=errors, history=history)

    def reported(self, key: str, digest: str) -> bool:
        entry = self.entries.get(key)
        return entry is not None and entry.digest == digest

    def reported_version(self, key: str, version: str | None) -> bool:
        """True if this version was already reported under an older digest, e.g. LinuxServer's weekly rebuilds."""
        entry = self.entries.get(key)
        return entry is not None and same_version(entry.version, version)

    def record(self, key: str, digest: str, version: str | None, message: dict | None = None) -> None:
        self.entries[key] = Entry(digest, version, datetime.now(UTC).isoformat(timespec="seconds"), message)
        self.save()

    def forget(self, key: str) -> None:
        """The running image is up to date again."""
        if self.entries.pop(key, None):
            self.save()

    def keep_only(self, keys: set[str], deployed: Callable[[str, Entry], bool] = lambda key, entry: False) -> None:
        """Drop entries for images that no longer run: the container was removed or redeployed on a newer image.

        deployed says which it was. The updates that were deployed go to the history, with their summaries.
        """
        stale = sorted(self.entries.keys() - keys)
        now = datetime.now(UTC).isoformat(timespec="seconds")
        for key in stale:
            entry = self.entries.pop(key)
            if entry.message and deployed(key, entry):
                self.history.insert(0, {**entry.message, "reported": entry.at, "deployed": now})
        del self.history[HISTORY:]
        if stale:
            self.save()

    def save(self) -> None:
        if self.readonly:
            return
        images = {k: asdict(e) for k, e in sorted(self.entries.items())}
        data = {"version": 1, "images": images, "errors": sorted(self.errors), "history": self.history}
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n")
        os.replace(tmp, self.path)  # atomic, so a crash never leaves half a file

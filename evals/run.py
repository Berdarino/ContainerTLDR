"""How often a model gets the verdict right, on real release notes whose right answer is known.

    uv run python evals/run.py                              # the model your CTLDR_LLM_* variables name
    uv run python evals/run.py --model qwen3:8b --model gemma3:12b

It isn't part of the tests, since it needs a model and its answers vary. Run it when changing the prompt, how notes
are shortened, or the default model. A missed breaking change is the mistake that matters: the update said "Safe to
update" and wasn't.
"""

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

import httpx

from containertldr.config import ConfigError, load
from containertldr.llm import llm_for
from containertldr.notes import Notes, build_notes
from containertldr.prompt import build_messages, clean_reply, verdict_of
from containertldr.releases import Release

CASES = Path(__file__).parent / "cases"


@dataclass(frozen=True)
class Case:
    name: str
    app: str
    current: str
    new: str
    expect: str  # the right verdict: safe or review
    why: str
    names: str | None  # for review: a regex for what the Breaking line should be about
    releases: list[Release]


@dataclass(frozen=True)
class Answer:
    said: str | None  # the model's own verdict
    verdict: str | None  # the verdict that would have been sent, after the checks in clean_reply()
    named: bool | None  # whether the Breaking line is about the right thing; None when nothing breaks
    seconds: float


def read_cases(folder: Path = CASES) -> list[Case]:
    cases = []
    for path in sorted(folder.glob("*.json")):
        data = json.loads(path.read_text())
        releases = [
            Release(r["tag"], datetime.fromisoformat(r["published"]), r["body"], r["url"]) for r in data.pop("releases")
        ]
        cases.append(Case(path.stem, names=data.pop("names", None), releases=releases, **data))
    return cases


def ask(llm, case: Case, notes: Notes) -> Answer:
    started = time.monotonic()
    reply = llm.complete(build_messages(case.app, case.current, case.new, notes.text)) or ""
    sent = clean_reply(reply, notes.truncated)
    breaking = re.search(r"^\W*Breaking.*$", sent, re.M | re.I)
    named = bool(breaking and re.search(case.names, breaking[0], re.I)) if case.names else None
    return Answer(verdict_of(without_thinking(reply)), verdict_of(sent), named, time.monotonic() - started)


def without_thinking(reply: str) -> str:
    """The reply without its thinking, which can mention a verdict of its own."""
    return re.sub(r"<think>.*?</think>", "", reply, flags=re.S)


def totals(results: list[tuple[Case, Answer]]) -> dict[str, int]:
    review = [a for c, a in results if c.expect == "review"]
    return {
        "right": sum(a.verdict == c.expect for c, a in results),
        "missed": sum(a.verdict == "safe" for a in review),  # what must not happen
        "caught": sum(a.said == "safe" and a.verdict == "review" for a in review),
        "false_alarms": sum(c.expect == "safe" and a.verdict == "review" for c, a in results),
        "no_verdict": sum(a.verdict is None for _, a in results),
        "named": sum(bool(a.named) for a in review),
        "review": len(review),
        "all": len(results),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", action="append", help="a model to try, more than once to compare them")
    parser.add_argument("--case", action="append", help="only cases whose name contains this")
    parser.add_argument("--repeat", type=int, default=1, help="ask this many times, since answers vary")
    args = parser.parse_args(argv)
    try:
        config = load({"CTLDR_NOTIFY_URLS": "json://unused", **os.environ})
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    if config.llm_provider == "none":
        print("CTLDR_LLM_PROVIDER is none, so there's no model to try", file=sys.stderr)
        return 2
    cases = [c for c in read_cases() if not args.case or any(part in c.name for part in args.case)]

    missed = 0
    for model in args.model or [config.llm_model]:
        llm, results = llm_for(replace(config, llm_model=model)), []
        print(f"\n{model}\n  {'case':<26}{'right':<9}{'model said':<12}{'sent':<9}{'named it':<10}time")
        for case in cases:
            notes = build_notes(case.releases, config.notes_max_chars)
            for _ in range(args.repeat):
                try:
                    answer = ask(llm, case, notes)
                except (httpx.HTTPError, LookupError, TypeError, ValueError) as e:
                    print(f"  {case.name:<26}failed: {type(e).__name__}: {e}")
                    return 2
                results.append((case, answer))
                named = {None: "", True: "yes", False: "no"}[answer.named]
                wrong = "  <- missed" if case.expect == "review" and answer.verdict == "safe" else ""
                print(
                    f"  {case.name:<26}{case.expect:<9}{answer.said or '-':<12}{answer.verdict or '-':<9}"
                    f"{named:<10}{answer.seconds:.0f}s{wrong}",
                    flush=True,
                )
        t = totals(results)
        missed += t["missed"]
        checks = f"{t['caught']} caught only by the checks, {t['named']} of {t['review']} named"
        print(
            f"  {t['right']} of {t['all']} verdicts right. Breaking changes: {t['missed']} missed, {checks}. "
            f"{t['false_alarms']} false alarm(s), {t['no_verdict']} without a verdict."
        )
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())

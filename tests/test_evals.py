"""The verdict cases without a model: whether they're sound, and whether the breaking changes reach the prompt."""

import importlib.util
import re
import sys
from pathlib import Path

import pytest

from containertldr.config import Config
from containertldr.notes import build_notes
from containertldr.pipeline import MIN_NOTES_CHARS

spec = importlib.util.spec_from_file_location("evals_run", Path(__file__).parent.parent / "evals" / "run.py")
run = importlib.util.module_from_spec(spec)
sys.modules["evals_run"] = run  # dataclasses look their module up
spec.loader.exec_module(run)
CASES = run.read_cases()


def test_there_are_cases_of_both_kinds():
    assert {c.expect for c in CASES} == {"safe", "review"}


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_case(case):
    notes = build_notes(case.releases, Config(notify_urls=[]).notes_max_chars)
    assert notes.body_chars >= MIN_NOTES_CHARS  # otherwise no model would be asked
    assert (case.names is not None) == (case.expect == "review")
    if case.names:
        assert re.search(case.names, notes.text, re.I), "the breaking change was cut from the notes"
    else:
        assert not notes.truncated  # it could never be called safe


class FakeLLM:
    def __init__(self, breaking, verdict):
        self.reply = f"**Breaking / action needed:** {breaking}\n**Verdict:** {verdict}"

    def complete(self, messages):
        return self.reply


def test_scoring():
    websocket = next(c for c in CASES if c.name == "vaultwarden-1.31.0")
    patch = next(c for c in CASES if c.name == "redis-7.4.1")
    notes = build_notes(websocket.releases, 18000)
    missed = run.ask(FakeLLM("None mentioned", "Safe to update"), websocket, notes)
    caught = run.ask(FakeLLM("Port 3012 is gone", "Safe to update"), websocket, notes)
    alarm = run.ask(FakeLLM("None mentioned", "Review before updating"), patch, notes)
    assert (missed.verdict, missed.named, caught.said, caught.verdict, caught.named) == (
        "safe",
        False,
        "safe",
        "review",
        True,
    )
    totals = run.totals([(websocket, missed), (websocket, caught), (patch, alarm)])
    assert (totals["right"], totals["missed"], totals["caught"], totals["false_alarms"]) == (1, 1, 1, 1)

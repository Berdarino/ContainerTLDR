import pytest

from containertldr.tags import is_newer, newest_tag, read_tag

POSTGRES = ["17", "18", "19", "19beta1", "18.7", "19.0", "18-alpine", "19-alpine", "19-trixie", "latest", "alpine"]


@pytest.mark.parametrize(
    "current, tags, newest",
    [
        ("18", POSTGRES, "19"),  # not 19.0, nor the beta
        ("18.6", POSTGRES, "19.0"),
        ("18-alpine", POSTGRES, "19-alpine"),
        ("19", POSTGRES, None),
        ("latest", POSTGRES, None),
        ("8.2-alpine3.21", ["8.2-alpine3.22", "8.4-alpine3.21", "8.4-alpine3.22", "8.4"], "8.4-alpine3.22"),
        ("v2.1.0", ["2.3.0", "v2.2.0", "v2.10.0", "v3.0.0-rc.1", "v2.1.0"], "v2.10.0"),
        ("v3.0.0-rc.1", ["v3.0.0-rc.2", "v2.9.0"], "v3.0.0-rc.2"),
        ("v3.0.0-rc.1", ["v3.0.0-rc.2", "v3.0.0"], "v3.0.0"),
        ("2024.6.4", ["2024.6.5", "2025.1.0", "2025.2.0b1"], "2025.1.0"),
        (
            "6.4.4.10685-ls318",
            ["6.4.5.10720-ls320", "arm64v8-6.4.5.10720-ls320", "6.4.4.10685-ls319"],
            "6.4.5.10720-ls320",
        ),
        # A date, a commit hash: numbers, but not versions that follow this one
        ("18", ["20260101", "1234567", "7f3c2a1"], None),
        ("7f3c2a1", ["8f3c2a1"], None),
    ],
)
def test_newest_tag(current, tags, newest):
    assert newest_tag(current, tags) == newest


def test_is_newer():
    assert is_newer("19", "18") is True
    assert is_newer("18", "18") is False
    assert is_newer("8.2", "8.4") is False
    assert is_newer("8.4", "8.2-alpine") is None
    assert is_newer("latest", "18") is None


def test_tags_that_are_not_versions():
    assert [t for t in ("latest", "stable", "main", "sha-abc") if read_tag(t)] == []

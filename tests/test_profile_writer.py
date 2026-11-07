import re

import pytest

from qbank.classification import load_profile
from qbank.profile_writer import keyword_pattern, slugify, write_keyword_profile


def test_slugify_makes_safe_profile_ids():
    assert slugify("My Subject!") == "my-subject"
    assert slugify("  मराठी  ") == "custom-subject"
    assert slugify("C++ / SQL") == "c-sql"


def test_keyword_pattern_escapes_regex_characters():
    pattern = keyword_pattern(["profit & loss", "C++", "profit & loss"])
    assert re.search(pattern, "profit & loss", re.I)
    assert re.search(pattern, "C++", re.I)
    assert pattern.count("profit") == 1


def test_write_keyword_profile_round_trips(tmp_path):
    path = tmp_path / "current-affairs.yaml"
    created = write_keyword_profile(
        path,
        name="Current Affairs",
        description="Current events and awards.",
        topics=[
            {"name": "Awards", "keywords": "award, पुरस्कार, Nobel"},
            {"name": "Sports", "keywords": "cricket, क्रिकेट, Olympic"},
        ],
        include_unmatched=True,
    )
    assert created == path
    profile = load_profile(str(path))
    assert profile.NAME == "current-affairs"
    assert profile.LABEL == "Current Affairs"
    assert profile.INCLUDE_UNMATCHED is True
    assert profile.topic_for("Who won the Nobel prize?") == "Awards"
    assert profile.topic_for("Which team won the cricket match?") == "Sports"
    assert profile.topic_for("Something unrelated") == "Other / Unclassified"


def test_write_keyword_profile_requires_topics(tmp_path):
    with pytest.raises(ValueError):
        write_keyword_profile(tmp_path / "empty.yaml", name="Empty", description="", topics=[])

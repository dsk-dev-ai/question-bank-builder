from pathlib import Path

from qbank.classification import discover_profiles, load_profile


def test_builtin_profiles_are_discoverable():
    profiles = {info.name: info for info in discover_profiles()}
    assert {"maths", "general"} <= set(profiles)
    assert "Other / Unclassified" in profiles["general"].topics


def test_general_profile_keeps_unmatched_questions():
    profile = load_profile("general")
    assert profile.topic_for("खालीलपैकी कोणता शब्द चुकीचा आहे?") == "Other / Unclassified"
    assert profile.topic_for("Question ID 12345") is None


def test_general_profile_classifies_quantitative_question():
    profile = load_profile("general")
    question = "ट्रेन 60 किमी/तास वेगाने 2 तास धावते. अंतर किती?"
    assert profile.topic_for(question) == "Quantitative Aptitude"


def test_custom_yaml_profile(tmp_path: Path):
    path = tmp_path / "custom.yaml"
    path.write_text(
        """
name: custom
label: Custom Subject
include_unmatched: false
topics:
  - name: Alpha
    pattern: '(?:alpha|अल्फा)'
    requires_digit: true
""",
        encoding="utf-8",
    )
    profile = load_profile(str(path))
    assert profile.NAME == "custom"
    assert profile.LABEL == "Custom Subject"
    assert profile.topic_for("alpha 12 test question") == "Alpha"
    assert profile.topic_for("alpha test question") is None
    assert profile.topic_for("beta 12 test question") is None
    assert profile.TOPIC_ORDER == ["Alpha"]

from qbank.cleaning import clean_page, clean_text, quality_ok


def test_clean_page_removes_exam_furniture():
    page = "\n".join(
        [
            "YBD ACADEMY",
            "Question Type : MCQ",
            "Q.1 2 + 2 = ?",
            "1. 3",
            "2. 4",
            "Status : Answered",
        ]
    )
    cleaned = clean_page(page)
    assert "YBD ACADEMY" not in cleaned
    assert "Question Type" not in cleaned
    assert "Status" not in cleaned
    assert "Q.1 2 + 2 = ?" in cleaned


def test_clean_page_preserves_chosen_option_for_parser():
    page = "\n".join(
        [
            "Q.1 2 + 2 = ?",
            "Ans 1. 3",
            "2. 4",
            "Chosen Option : 2",
        ]
    )
    cleaned = clean_page(page)
    assert "Chosen Option : 2" in cleaned


def test_clean_text_keeps_decimals_and_times():
    assert clean_text("12.30") == "12.30"
    assert clean_text("5:30") == "5:30"
    assert clean_text("वेग 60 किमी/तास आहे. 19") == "वेग 60 किमी/तास आहे."


def test_clean_text_removes_trailing_question_page_number():
    assert clean_text("एकूण किती? 27") == "एकूण किती?"


def test_quality_ok_rejects_tiny_or_metadata_questions():
    assert not quality_ok("क")
    assert not quality_ok("Question ID 12345")
    assert quality_ok("एका वस्तूची किंमत 500 रुपये आहे. नफा किती?")

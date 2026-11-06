import json

from qbank.export import export_all, format_answer
from qbank.models import Question
from qbank.storage import Database


def make_question(text: str, key: str) -> Question:
    return Question(
        page_no=1,
        topic="वेग, वेळ व अंतर",
        question=text,
        options=["100", "120", "140", "160"],
        answer="2",
        confidence=0.9,
        dedupe_key=key,
    )


def test_database_deduplicates_and_exports(tmp_path):
    db_path = tmp_path / "project.sqlite"
    output = tmp_path / "out"
    with Database(db_path) as database:
        run_id = database.create_run("sample.pdf", "maths")
        assert database.add_question(run_id, make_question("ट्रेनचा वेग किती?", "a"))
        assert not database.add_question(run_id, make_question("ट्रेनचा वेग किती?", "a"))
        database.finish_run(
            run_id,
            total_pages=1,
            ocr_pages=0,
            question_count=1,
            skipped_blocks=0,
            duplicate_count=1,
        )
        outputs = export_all(database, run_id, output, ["वेग, वेळ व अंतर"])

    text = (output / "questions_topicwise.txt").read_text(encoding="utf-8")
    assert "ट्रेनचा वेग किती?" in text
    assert "उत्तर: (B) 120" in text

    rows = [
        json.loads(line)
        for line in (output / "questions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(rows) == 1
    assert rows[0]["answer_text"] == "(B) 120"

    csv_text = (output / "questions.csv").read_text(encoding="utf-8-sig")
    assert "option_1" in csv_text
    assert "ट्रेनचा वेग किती?" in csv_text

    html = (output / "questions.html").read_text(encoding="utf-8")
    assert "ट्रेनचा वेग किती?" in html
    assert set(outputs) == {"txt", "jsonl", "csv", "html"}


def test_format_answer_maps_numeric_choice():
    assert format_answer("2", ["a", "b", "c", "d"]) == "(B) b"
    assert format_answer("B", ["a", "b", "c", "d"]) == "B"
    assert format_answer("", ["a"]) == ""

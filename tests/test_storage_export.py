import json
import sqlite3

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



def test_question_review_updates_and_exports(tmp_path):
    db_path = tmp_path / "project.sqlite"
    output = tmp_path / "out"
    with Database(db_path) as database:
        run_id = database.create_run("sample.pdf", "maths")
        assert database.add_question(run_id, make_question("ट्रेनचा वेग किती?", "a"))
        item = next(database.iter_questions(run_id))
        assert item["reviewed"] == 0
        assert database.review_counts(run_id) == {"total": 1, "reviewed": 0, "pending": 1}

        database.update_question(
            item["id"],
            topic="वेग",
            question="ट्रेनचा वेग किती आहे?",
            options=["100", "120", "140", "160"],
            answer="3",
            reviewed=True,
        )
        updated = next(database.iter_questions(run_id))
        assert updated["topic"] == "वेग"
        assert updated["question"] == "ट्रेनचा वेग किती आहे?"
        assert updated["reviewed"] == 1
        assert updated["reviewed_at"]
        assert database.review_counts(run_id) == {"total": 1, "reviewed": 1, "pending": 0}
        database.finish_run(
            run_id,
            total_pages=1,
            ocr_pages=0,
            question_count=1,
            skipped_blocks=0,
            duplicate_count=0,
        )

        export_all(database, run_id, output, ["वेग"])

    row = json.loads((output / "questions.jsonl").read_text(encoding="utf-8"))
    assert row["reviewed"] is True
    assert row["reviewed_at"]
    csv_text = (output / "questions.csv").read_text(encoding="utf-8-sig")
    assert "yes" in csv_text


def test_database_migrates_existing_questions_table(tmp_path):
    db_path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            page_no INTEGER NOT NULL,
            topic TEXT NOT NULL,
            question TEXT NOT NULL,
            options_json TEXT NOT NULL,
            answer TEXT NOT NULL DEFAULT '',
            confidence REAL NOT NULL DEFAULT 0,
            raw_block TEXT NOT NULL DEFAULT '',
            dedupe_key TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()

    with Database(db_path) as database:
        columns = {
            row["name"]
            for row in database.conn.execute("PRAGMA table_info(questions)").fetchall()
        }
    assert {"reviewed", "reviewed_at"} <= columns



def test_reviewed_only_export_and_delete(tmp_path):
    db_path = tmp_path / "project.sqlite"
    output = tmp_path / "reviewed"
    with Database(db_path) as database:
        run_id = database.create_run("sample.pdf", "maths")
        database.add_question(run_id, make_question("पहिला प्रश्न किती?", "a"))
        database.add_question(run_id, make_question("दुसरा प्रश्न किती?", "b"))
        first = next(database.iter_questions(run_id))
        database.update_question(
            first["id"],
            topic=first["topic"],
            question=first["question"],
            options=first["options"],
            answer=first["answer"],
            reviewed=True,
        )
        assert len(list(database.iter_questions(run_id, reviewed_only=True))) == 1
        database.finish_run(
            run_id,
            total_pages=1,
            ocr_pages=0,
            question_count=2,
            skipped_blocks=0,
            duplicate_count=0,
        )
        export_all(database, run_id, output, ["वेग, वेळ व अंतर"], reviewed_only=True)

        second = list(database.iter_questions(run_id))[-1]
        assert database.delete_question(second["id"])
        database.refresh_run_counts(run_id)
        run = database.get_run(run_id)
        assert run["question_count"] == 1
        assert database.review_counts(run_id) == {"total": 1, "reviewed": 1, "pending": 0}

    rows = [
        json.loads(line)
        for line in (output / "questions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(rows) == 1
    assert rows[0]["reviewed"] is True

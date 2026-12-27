import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from qbank import cli, storage
from qbank.export import export_all
from qbank.models import PageText, Question
from qbank.storage import (
    SCHEMA_VERSION,
    Database,
    DatabaseBackupError,
    DatabaseBusyError,
    DatabaseCorruptionError,
    DatabaseMigrationError,
    check_database,
    restore_database,
)


def make_question(text: str, key: str, topic: str = "Topic A") -> Question:
    return Question(
        page_no=1,
        topic=topic,
        question=text,
        options=["10", "20", "30", "40"],
        answer="2",
        confidence=0.85,
        raw_block=f"block for {text}",
        dedupe_key=key,
    )


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def create_v1_database(path: Path) -> dict[str, object]:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_file TEXT NOT NULL,
            profile TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            total_pages INTEGER DEFAULT 0,
            ocr_pages INTEGER DEFAULT 0,
            question_count INTEGER DEFAULT 0,
            skipped_blocks INTEGER DEFAULT 0,
            duplicate_count INTEGER DEFAULT 0
        );
        CREATE TABLE pages (
            run_id INTEGER NOT NULL,
            page_no INTEGER NOT NULL,
            source TEXT NOT NULL,
            raw_text TEXT NOT NULL,
            cleaned_text TEXT NOT NULL,
            PRIMARY KEY (run_id, page_no),
            FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
        );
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
            dedupe_key TEXT NOT NULL,
            reviewed INTEGER NOT NULL DEFAULT 0,
            reviewed_at TEXT,
            UNIQUE (run_id, dedupe_key),
            FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
        );
        CREATE INDEX idx_questions_run_topic ON questions (run_id, topic, id);
        CREATE INDEX idx_questions_run_reviewed ON questions (run_id, reviewed, id);
        """
    )
    conn.execute(
        """
        INSERT INTO runs
            (id, source_file, profile, started_at, finished_at, total_pages,
             ocr_pages, question_count, skipped_blocks, duplicate_count)
        VALUES (1, ?, ?, ?, ?, 2, 1, 2, 1, 0)
        """,
        (
            "source.pdf",
            "maths",
            "2026-01-01T10:00:00+00:00",
            "2026-01-01T10:05:00+00:00",
        ),
    )
    conn.executemany(
        "INSERT INTO pages VALUES (?, ?, ?, ?, ?)",
        [
            (1, 1, "text", "raw page one", "clean page one"),
            (1, 2, "ocr", "raw page two", "clean page two"),
        ],
    )
    conn.executemany(
        """
        INSERT INTO questions
            (id, run_id, page_no, topic, question, options_json, answer,
             confidence, raw_block, dedupe_key, reviewed, reviewed_at)
        VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                10,
                1,
                "Topic A",
                "Reviewed question?",
                json.dumps(["१०", "२०", "३०", "४०"], ensure_ascii=False),
                "2",
                0.91,
                "raw one",
                "key-1",
                1,
                "2026-01-01T11:00:00+00:00",
            ),
            (
                11,
                2,
                "Topic B",
                "Pending question?",
                json.dumps(["A", "B", "C", "D"], ensure_ascii=False),
                "1",
                0.62,
                "raw two",
                "key-2",
                0,
                None,
            ),
        ],
    )
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    return {
        "run_id": 1,
        "question_ids": [10, 11],
        "reviewed_at": "2026-01-01T11:00:00+00:00",
    }


def test_fresh_database_sets_schema_version_and_enforces_foreign_keys(tmp_path):
    db_path = tmp_path / "fresh.sqlite"
    with Database(db_path) as database:
        assert database.schema_version == SCHEMA_VERSION
        assert database.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert database.conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert database.integrity_check() == ["ok"]

        with pytest.raises(sqlite3.IntegrityError):
            database.conn.execute(
                """
                INSERT INTO pages (run_id, page_no, source, raw_text, cleaned_text)
                VALUES (?, ?, ?, ?, ?)
                """,
                (999, 1, "text", "raw", "clean"),
            )
        database.conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            database.conn.execute(
                """
                INSERT INTO questions
                    (run_id, page_no, topic, question, options_json, dedupe_key)
                VALUES (999, 1, 'Topic', 'Question?', '[]', 'orphan')
                """
            )
        database.conn.rollback()

        run_id = database.create_run("sample.pdf", "maths")
        database.add_page(run_id, PageText(page_no=1, text="raw", raw_text="raw"), "clean")
        assert database.add_question(run_id, make_question("Question?", "key"))
        database.commit()
        database.conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
        database.conn.commit()
        assert database.conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0] == 0
        assert database.conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 0


def test_database_migrates_v1_and_preserves_reviews_timestamps_and_options(tmp_path):
    db_path = tmp_path / "old.sqlite"
    fixture = create_v1_database(db_path)

    with Database(db_path) as database:
        backup = database.migration_backup
        assert backup is not None
        assert backup.exists()
        assert backup.parent == db_path.parent
        assert database.schema_version == SCHEMA_VERSION
        assert "deleted_at" in table_columns(database.conn, "questions")
        assert database.integrity_check() == ["ok"]

        run = database.get_run(int(fixture["run_id"]))
        assert run is not None
        assert run["finished_at"] == "2026-01-01T10:05:00+00:00"
        assert run["question_count"] == 2
        assert run["duplicate_count"] == 0

        pages = [
            dict(row)
            for row in database.conn.execute(
                "SELECT * FROM pages ORDER BY page_no"
            ).fetchall()
        ]
        assert [page["cleaned_text"] for page in pages] == [
            "clean page one",
            "clean page two",
        ]
        assert [page["source"] for page in pages] == ["text", "ocr"]

        questions = {int(item["id"]): item for item in database.iter_questions(1)}
        assert set(questions) == set(fixture["question_ids"])
        reviewed = questions[10]
        assert reviewed["question"] == "Reviewed question?"
        assert reviewed["options"] == ["१०", "२०", "३०", "४०"]
        assert reviewed["reviewed"] == 1
        assert reviewed["reviewed_at"] == fixture["reviewed_at"]
        assert reviewed["deleted_at"] is None
        assert questions[11]["reviewed"] == 0

    assert backup is not None
    with sqlite3.connect(backup) as backup_conn:
        assert backup_conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert "deleted_at" not in table_columns(backup_conn, "questions")
        assert backup_conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 2
        assert backup_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_legacy_questions_table_migrates_with_pre_migration_backup(tmp_path):
    db_path = tmp_path / "legacy.sqlite"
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
    conn.execute(
        """
        INSERT INTO questions
            (run_id, page_no, topic, question, options_json, answer,
             confidence, raw_block, dedupe_key)
        VALUES (1, 3, 'Topic', 'Legacy question?', ?, '2', 0.75, 'legacy block', 'legacy-key')
        """,
        (json.dumps(["A", "B"], ensure_ascii=False),),
    )
    conn.commit()
    conn.close()

    with Database(db_path) as database:
        backup = database.migration_backup
        assert backup is not None
        assert backup.exists()
        assert database.schema_version == SCHEMA_VERSION
        assert {"reviewed", "reviewed_at", "deleted_at"} <= table_columns(
            database.conn, "questions"
        )
        row = database.conn.execute("SELECT * FROM questions").fetchone()
        assert row["question"] == "Legacy question?"
        assert json.loads(row["options_json"]) == ["A", "B"]
        assert row["raw_block"] == "legacy block"
        assert database.review_counts(1) == {"total": 1, "reviewed": 0, "pending": 1}

    with sqlite3.connect(backup) as backup_conn:
        assert backup_conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert "reviewed" not in table_columns(backup_conn, "questions")
        assert "deleted_at" not in table_columns(backup_conn, "questions")
        assert backup_conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 1


def test_forced_migration_failure_rolls_back_and_keeps_backup(tmp_path, monkeypatch):
    db_path = tmp_path / "rollback.sqlite"
    create_v1_database(db_path)

    def broken_migration(conn: sqlite3.Connection) -> None:
        conn.execute("ALTER TABLE questions ADD COLUMN partial_migration TEXT")
        raise RuntimeError("forced migration failure")

    monkeypatch.setitem(storage.MIGRATIONS, 2, broken_migration)
    with pytest.raises(DatabaseMigrationError) as exc_info:
        Database(db_path)
    message = str(exc_info.value)
    assert "rolled back" in message
    assert "Pre-migration backup" in message

    backups = sorted(tmp_path.glob("rollback.pre-migration-*.sqlite"))
    assert len(backups) == 1
    backup = backups[0]

    for inspected in (db_path, backup):
        with sqlite3.connect(inspected) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
            columns = table_columns(conn, "questions")
            assert "deleted_at" not in columns
            assert "partial_migration" not in columns
            assert conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 2
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    monkeypatch.undo()
    with Database(db_path) as database:
        assert database.schema_version == SCHEMA_VERSION
        assert "deleted_at" in table_columns(database.conn, "questions")
        assert {int(item["id"]) for item in database.iter_questions(1)} == {10, 11}


def test_corrupt_database_reports_clear_error_without_overwriting(tmp_path):
    db_path = tmp_path / "corrupt.sqlite"
    original = b"this is not a sqlite database" * 400
    db_path.write_bytes(original)

    with pytest.raises(DatabaseCorruptionError) as exc_info:
        Database(db_path)
    message = str(exc_info.value)
    assert "corrupt" in message.lower() or "unreadable" in message.lower()
    assert "not overwritten" in message.lower()
    assert db_path.read_bytes() == original
    assert not Path(f"{db_path}-wal").exists()

    with pytest.raises(DatabaseCorruptionError):
        check_database(db_path)
    assert db_path.read_bytes() == original

    with pytest.raises(FileNotFoundError):
        check_database(tmp_path / "missing.sqlite")


def test_soft_delete_restore_preserves_review_and_excludes_exports(tmp_path):
    db_path = tmp_path / "project.sqlite"
    output = tmp_path / "out"
    with Database(db_path) as database:
        run_id = database.create_run("sample.pdf", "maths")
        assert database.add_question(run_id, make_question("First question?", "a"))
        assert database.add_question(run_id, make_question("Second question?", "b"))
        database.commit()
        first, second = list(database.iter_questions(run_id))
        database.update_question(
            first["id"],
            topic=first["topic"],
            question=first["question"],
            options=first["options"],
            answer=first["answer"],
            reviewed=True,
        )
        reviewed_at = next(
            item["reviewed_at"]
            for item in database.iter_questions(run_id)
            if item["id"] == first["id"]
        )
        assert database.delete_question(first["id"])
        assert not database.delete_question(first["id"])
        assert not database.delete_question(999999)

        deleted = list(database.iter_deleted_questions(run_id))
        assert [item["id"] for item in deleted] == [first["id"]]
        assert deleted[0]["reviewed"] == 1
        assert deleted[0]["reviewed_at"] == reviewed_at
        assert deleted[0]["deleted_at"]

        database.update_question(
            first["id"],
            topic="Changed",
            question="Should not change deleted row",
            options=["x"],
            answer="",
        )
        raw = database.conn.execute(
            "SELECT question, topic FROM questions WHERE id = ?", (first["id"],)
        ).fetchone()
        assert raw["question"] == "First question?"
        assert raw["topic"] == first["topic"]

        active = list(database.iter_questions(run_id))
        assert [item["id"] for item in active] == [second["id"]]
        assert database.review_counts(run_id) == {
            "total": 1,
            "reviewed": 0,
            "pending": 1,
        }
        assert database.topic_counts(run_id) == {second["topic"]: 1}
        database.refresh_run_counts(run_id)
        assert database.get_run(run_id)["question_count"] == 1
        database.finish_run(
            run_id,
            total_pages=3,
            ocr_pages=0,
            question_count=1,
            skipped_blocks=0,
            duplicate_count=0,
        )

        export_all(database, run_id, output, ["Topic A"])
        rows = [
            json.loads(line)
            for line in (output / "questions.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        assert [row["question"] for row in rows] == ["Second question?"]

        assert database.restore_question(first["id"])
        assert not database.restore_question(first["id"])
        assert list(database.iter_deleted_questions(run_id)) == []
        active = list(database.iter_questions(run_id))
        assert {item["id"] for item in active} == {first["id"], second["id"]}
        restored = next(item for item in active if item["id"] == first["id"])
        assert restored["reviewed"] == 1
        assert restored["reviewed_at"] == reviewed_at
        assert database.review_counts(run_id) == {
            "total": 2,
            "reviewed": 1,
            "pending": 1,
        }
        database.refresh_run_counts(run_id)
        assert database.get_run(run_id)["question_count"] == 2

        export_all(database, run_id, output, ["Topic A"])
        rows = [
            json.loads(line)
            for line in (output / "questions.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        assert len(rows) == 2
        restored_row = next(row for row in rows if row["question"] == "First question?")
        assert restored_row["reviewed"] is True
        assert restored_row["reviewed_at"] == reviewed_at


def test_backup_and_restore_roundtrip_preserves_content_and_safety_copy(tmp_path):
    db_path = tmp_path / "project.sqlite"
    with Database(db_path) as database:
        run_id = database.create_run("source.pdf", "maths")
        database.add_page(
            run_id,
            PageText(page_no=2, text="raw page", source="ocr", raw_text="raw page"),
            "cleaned page",
        )
        assert database.add_question(run_id, make_question("First question?", "a"))
        assert database.add_question(run_id, make_question("Second question?", "b"))
        database.commit()
        first, second = list(database.iter_questions(run_id))
        database.update_question(
            first["id"],
            topic=first["topic"],
            question=first["question"],
            options=first["options"],
            answer=first["answer"],
            reviewed=True,
        )
        database.update_question(
            second["id"],
            topic=second["topic"],
            question=second["question"],
            options=second["options"],
            answer=second["answer"],
            reviewed=True,
        )
        database.delete_question(second["id"])
        database.refresh_run_counts(run_id)
        database.finish_run(
            run_id,
            total_pages=3,
            ocr_pages=1,
            question_count=1,
            skipped_blocks=4,
            duplicate_count=2,
        )

        backup_path = database.backup()
        assert backup_path.exists()
        assert backup_path.parent == db_path.parent
        with pytest.raises(DatabaseBackupError):
            database.backup(backup_path)

        expected_run = database.get_run(run_id)
        expected_pages = [
            dict(row)
            for row in database.conn.execute(
                "SELECT * FROM pages WHERE run_id = ? ORDER BY page_no", (run_id,)
            ).fetchall()
        ]
        expected_questions = [
            dict(row)
            for row in database.conn.execute(
                "SELECT * FROM questions WHERE run_id = ? ORDER BY id", (run_id,)
            ).fetchall()
        ]
        expected_active = list(database.iter_questions(run_id))
        expected_deleted = list(database.iter_deleted_questions(run_id))
        expected_counts = database.review_counts(run_id)
        backup_digest = hashlib.sha256(backup_path.read_bytes()).hexdigest()

        assert database.add_question(run_id, make_question("After backup?", "c"))
        database.commit()

    assert check_database(backup_path) == {
        "path": str(backup_path),
        "schema_version": SCHEMA_VERSION,
        "integrity": "ok",
    }
    safety = restore_database(backup_path, db_path)
    assert safety is not None
    assert safety.exists()
    assert hashlib.sha256(backup_path.read_bytes()).hexdigest() == backup_digest

    with sqlite3.connect(safety) as safety_conn:
        assert safety_conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 3

    with Database(db_path) as restored:
        assert restored.schema_version == SCHEMA_VERSION
        assert restored.verify_integrity() is None
        assert restored.get_run(run_id) == expected_run
        assert [
            dict(row)
            for row in restored.conn.execute(
                "SELECT * FROM pages WHERE run_id = ? ORDER BY page_no", (run_id,)
            ).fetchall()
        ] == expected_pages
        assert [
            dict(row)
            for row in restored.conn.execute(
                "SELECT * FROM questions WHERE run_id = ? ORDER BY id", (run_id,)
            ).fetchall()
        ] == expected_questions
        assert list(restored.iter_questions(run_id)) == expected_active
        assert list(restored.iter_deleted_questions(run_id)) == expected_deleted
        assert restored.review_counts(run_id) == expected_counts
        assert all(
            item["question"] != "After backup?"
            for item in restored.iter_questions(run_id)
        )

    copy_path = tmp_path / "restored-copy.sqlite"
    assert restore_database(backup_path, copy_path) is None
    with Database(copy_path) as restored_copy:
        assert restored_copy.get_run(run_id) == expected_run
        assert len(list(restored_copy.iter_questions(run_id))) == 1
        assert len(list(restored_copy.iter_deleted_questions(run_id))) == 1


def test_database_lock_timeout_and_retry_after_release(tmp_path):
    db_path = tmp_path / "concurrent.sqlite"
    with Database(db_path) as database:
        database.create_run("initial.pdf", "maths")

    main = Database(db_path, busy_timeout_ms=2000)
    try:
        main.conn.execute("BEGIN IMMEDIATE")
        timeout_result: dict[str, object] = {}
        started = threading.Event()

        def timeout_worker() -> None:
            started.set()
            try:
                with Database(db_path, busy_timeout_ms=50) as worker:
                    worker.create_run("blocked.pdf", "maths")
            except Exception as exc:
                timeout_result["error"] = exc

        thread = threading.Thread(target=timeout_worker)
        thread.start()
        assert started.wait(timeout=2)
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert isinstance(timeout_result.get("error"), DatabaseBusyError)
        assert "busy" in str(timeout_result["error"]).lower()
        main.conn.rollback()

        main.conn.execute("BEGIN IMMEDIATE")
        retry_result: dict[str, object] = {}
        retry_started = threading.Event()

        def retry_worker() -> None:
            retry_started.set()
            try:
                with Database(db_path, busy_timeout_ms=2000) as worker:
                    retry_result["run_id"] = worker.create_run("retry.pdf", "maths")
            except Exception as exc:
                retry_result["error"] = exc

        retry_thread = threading.Thread(target=retry_worker)
        retry_thread.start()
        assert retry_started.wait(timeout=2)
        time.sleep(0.2)
        assert retry_thread.is_alive()
        main.conn.rollback()
        retry_thread.join(timeout=5)
        assert not retry_thread.is_alive()
        assert "error" not in retry_result, retry_result.get("error")
        assert isinstance(retry_result.get("run_id"), int)
    finally:
        if main.conn.in_transaction:
            main.conn.rollback()
        main.close()


def test_restore_refuses_busy_target_and_preserves_it(tmp_path):
    backup_source = tmp_path / "source.sqlite"
    with Database(backup_source) as database:
        database.create_run("source.pdf", "maths")
        backup_path = database.backup(tmp_path / "verified-backup.sqlite")

    target_path = tmp_path / "target.sqlite"
    with Database(target_path) as target:
        target.create_run("target.pdf", "maths")

    open_target = Database(target_path)
    try:
        open_target.conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(DatabaseBusyError):
            restore_database(backup_path, target_path)
        assert not list(tmp_path.glob("target.pre-restore-*"))
        assert open_target.latest_run()["source_file"] == "target.pdf"
        open_target.conn.rollback()
    finally:
        if open_target.conn.in_transaction:
            open_target.conn.rollback()
        open_target.close()

    safety = restore_database(backup_path, target_path)
    assert safety is not None
    with Database(target_path) as restored:
        assert restored.latest_run()["source_file"] == "source.pdf"


def test_wal_reopen_is_idempotent_and_does_not_repeat_migration_backup(tmp_path):
    db_path = tmp_path / "reopen.sqlite"
    with Database(db_path) as database:
        assert database.schema_version == SCHEMA_VERSION
        run_id = database.create_run("sample.pdf", "maths")
        assert database.add_question(run_id, make_question("Question?", "key"))
        database.commit()
        assert database.conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert not list(tmp_path.glob("reopen.pre-migration-*.sqlite"))

    with Database(db_path) as reopened:
        assert reopened.schema_version == SCHEMA_VERSION
        assert reopened.conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert reopened.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert len(list(reopened.iter_questions(run_id))) == 1
        assert reopened.integrity_check() == ["ok"]

    assert not list(tmp_path.glob("reopen.pre-migration-*.sqlite"))
    assert check_database(db_path)["schema_version"] == SCHEMA_VERSION


def test_cli_backup_check_and_restore(tmp_path, capsys):
    db_path = tmp_path / "cli.sqlite"
    with Database(db_path) as database:
        run_id = database.create_run("sample.pdf", "maths")
        assert database.add_question(run_id, make_question("Original question?", "a"))
        database.commit()

    assert cli.main(["check", "--db", str(db_path), "--json"]) == 0
    check_payload = json.loads(capsys.readouterr().out)
    assert check_payload["schema_version"] == SCHEMA_VERSION
    assert check_payload["integrity"] == "ok"

    backup_path = tmp_path / "cli-backup.sqlite"
    assert (
        cli.main(["backup", "--db", str(db_path), "-o", str(backup_path), "--json"])
        == 0
    )
    backup_payload = json.loads(capsys.readouterr().out)
    assert backup_payload["backup"] == str(backup_path)
    assert backup_path.exists()

    with Database(db_path) as database:
        run_id = database.latest_run()["id"]
        assert database.add_question(run_id, make_question("Added later?", "b"))
        database.commit()

    restored_path = tmp_path / "restored.sqlite"
    assert (
        cli.main(
            ["restore", str(backup_path), "--db", str(restored_path), "--json"]
        )
        == 0
    )
    restore_payload = json.loads(capsys.readouterr().out)
    assert restore_payload["database"] == str(restored_path)
    assert restore_payload["previous_database"] is None
    with Database(restored_path) as restored:
        questions = [item["question"] for item in restored.iter_questions(1)]
        assert questions == ["Original question?"]

    assert cli.main(["check", "--db", str(tmp_path / "missing.sqlite")]) == 1
    assert "Database not found" in capsys.readouterr().err

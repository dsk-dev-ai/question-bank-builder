from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from .models import PageText, Question


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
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

            CREATE TABLE IF NOT EXISTS pages (
                run_id INTEGER NOT NULL,
                page_no INTEGER NOT NULL,
                source TEXT NOT NULL,
                raw_text TEXT NOT NULL,
                cleaned_text TEXT NOT NULL,
                PRIMARY KEY (run_id, page_no),
                FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS questions (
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

            CREATE INDEX IF NOT EXISTS idx_questions_run_topic
                ON questions (run_id, topic, id);
            """
        )
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        columns = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(questions)").fetchall()
        }
        if "reviewed" not in columns:
            self.conn.execute(
                "ALTER TABLE questions ADD COLUMN reviewed INTEGER NOT NULL DEFAULT 0"
            )
        if "reviewed_at" not in columns:
            self.conn.execute("ALTER TABLE questions ADD COLUMN reviewed_at TEXT")
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_questions_run_reviewed "
            "ON questions (run_id, reviewed, id)"
        )

    def create_run(self, source_file: str, profile: str) -> int:
        cursor = self.conn.execute(
            "INSERT INTO runs (source_file, profile, started_at) VALUES (?, ?, ?)",
            (source_file, profile, utc_now()),
        )
        self.conn.commit()
        return int(cursor.lastrowid)

    def finish_run(
        self,
        run_id: int,
        *,
        total_pages: int,
        ocr_pages: int,
        question_count: int,
        skipped_blocks: int,
        duplicate_count: int,
    ) -> None:
        self.conn.execute(
            """
            UPDATE runs
               SET finished_at = ?,
                   total_pages = ?,
                   ocr_pages = ?,
                   question_count = ?,
                   skipped_blocks = ?,
                   duplicate_count = ?
             WHERE id = ?
            """,
            (
                utc_now(),
                total_pages,
                ocr_pages,
                question_count,
                skipped_blocks,
                duplicate_count,
                run_id,
            ),
        )
        self.conn.commit()

    def add_page(self, run_id: int, page: PageText, cleaned_text: str) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO pages
                (run_id, page_no, source, raw_text, cleaned_text)
            VALUES (?, ?, ?, ?, ?)
            """,
            (run_id, page.page_no, page.source, page.raw_text, cleaned_text),
        )

    def add_question(self, run_id: int, question: Question) -> bool:
        cursor = self.conn.execute(
            """
            INSERT OR IGNORE INTO questions
                (run_id, page_no, topic, question, options_json, answer,
                 confidence, raw_block, dedupe_key)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                question.page_no,
                question.topic,
                question.question,
                json.dumps(question.options, ensure_ascii=False),
                question.answer,
                question.confidence,
                question.raw_block,
                question.dedupe_key,
            ),
        )
        return cursor.rowcount > 0

    def commit(self) -> None:
        self.conn.commit()

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def latest_run(self) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def iter_questions(
        self,
        run_id: int,
        *,
        reviewed_only: bool = False,
    ) -> Iterator[dict[str, Any]]:
        sql = "SELECT * FROM questions WHERE run_id = ?"
        if reviewed_only:
            sql += " AND reviewed = 1"
        sql += " ORDER BY topic, id"
        rows = self.conn.execute(sql, (run_id,))
        for row in rows:
            item = dict(row)
            item["options"] = json.loads(item.pop("options_json"))
            yield item

    def topic_counts(self, run_id: int) -> dict[str, int]:
        rows = self.conn.execute(
            """
            SELECT topic, COUNT(*) AS count
              FROM questions
             WHERE run_id = ?
             GROUP BY topic
             ORDER BY count DESC
            """,
            (run_id,),
        )
        return {row["topic"]: int(row["count"]) for row in rows}

    def update_question(
        self,
        question_id: int,
        *,
        topic: str,
        question: str,
        options: Iterable[str],
        answer: str,
        reviewed: bool | None = None,
    ) -> None:
        if reviewed is None:
            self.conn.execute(
                """
                UPDATE questions
                   SET topic = ?, question = ?, options_json = ?, answer = ?
                 WHERE id = ?
                """,
                (
                    topic,
                    question,
                    json.dumps(list(options), ensure_ascii=False),
                    answer,
                    question_id,
                ),
            )
        else:
            self.conn.execute(
                """
                UPDATE questions
                   SET topic = ?, question = ?, options_json = ?, answer = ?,
                       reviewed = ?, reviewed_at = ?
                 WHERE id = ?
                """,
                (
                    topic,
                    question,
                    json.dumps(list(options), ensure_ascii=False),
                    answer,
                    1 if reviewed else 0,
                    utc_now() if reviewed else None,
                    question_id,
                ),
            )
        self.conn.commit()

    def delete_question(self, question_id: int) -> bool:
        cursor = self.conn.execute("DELETE FROM questions WHERE id = ?", (question_id,))
        self.conn.commit()
        return cursor.rowcount > 0

    def refresh_run_counts(self, run_id: int) -> None:
        row = self.conn.execute(
            "SELECT COUNT(*) AS count FROM questions WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        self.conn.execute(
            "UPDATE runs SET question_count = ? WHERE id = ?",
            (int(row["count"]), run_id),
        )
        self.conn.commit()

    def review_counts(self, run_id: int) -> dict[str, int]:
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(reviewed), 0) AS reviewed
              FROM questions
             WHERE run_id = ?
            """,
            (run_id,),
        ).fetchone()
        total = int(row["total"])
        reviewed = int(row["reviewed"])
        return {"total": total, "reviewed": reviewed, "pending": total - reviewed}

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

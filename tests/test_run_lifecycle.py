import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from qbank import cli, pdf
from qbank.config import OCRConfig, PipelineConfig
from qbank.export import export_all
from qbank.lifecycle import (
    CancellationToken,
    IncompleteRunError,
    ResumeValidationError,
    RunCancelled,
)
from qbank.models import PageText, Question
from qbank.pdf import PDFToolError
from qbank.pipeline import resume_pipeline, run_pipeline
from qbank.storage import (
    Database,
    DatabaseError,
    InvalidRunTransitionError,
)

QUESTION_ONE = (
    "Q.1 What is the total distance traveled?\n"
    "Ans 1. 100 km\n"
    "2. 120 km\n"
    "3. 140 km\n"
    "4. 160 km\n"
    "Chosen Option : 2"
)
QUESTION_TWO = (
    "Q.2 What is the average speed of the train?\n"
    "Ans 1. 40 km\n"
    "2. 50 km\n"
    "3. 60 km\n"
    "4. 70 km\n"
    "Chosen Option : 3"
)


def make_page(page_no: int, text: str, source: str = "text") -> PageText:
    return PageText(page_no=page_no, text=text, source=source, raw_text=text)


def make_pdf(tmp_path: Path, content: bytes = b"%PDF-1.4 original") -> Path:
    path = tmp_path / "source.pdf"
    path.write_bytes(content)
    return path


def make_config(output_dir: Path, **kwargs: object) -> PipelineConfig:
    return PipelineConfig(
        profile=str(kwargs.pop("profile", "general")),
        output_dir=output_dir,
        ocr=OCRConfig(mode=str(kwargs.pop("ocr_mode", "never")), workers=1),
        **kwargs,
    )


def install_fake_pages(
    monkeypatch: pytest.MonkeyPatch,
    pages_by_no: dict[int, PageText],
    calls: list[list[int]] | None = None,
) -> None:
    monkeypatch.setattr(
        "qbank.pipeline.page_count",
        lambda pdf_path, **kwargs: max(pages_by_no),
    )

    def fake_extract_pages(
        pdf_path: Path,
        config: OCRConfig,
        *,
        selected_pages: list[int] | None = None,
        progress: object = None,
        cancel_token: CancellationToken | None = None,
        **kwargs: object,
    ) -> list[PageText]:
        selected = list(selected_pages or sorted(pages_by_no))
        if calls is not None:
            calls.append(selected)
        if cancel_token is not None:
            cancel_token.raise_if_cancelled()
        return [pages_by_no[page_no] for page_no in selected]

    monkeypatch.setattr("qbank.pipeline.extract_pages", fake_extract_pages)


def make_question(page_no: int, key: str, text: str = "Sample question?") -> Question:
    return Question(
        page_no=page_no,
        topic="Topic A",
        question=text,
        options=["A", "B", "C", "D"],
        answer="2",
        confidence=0.8,
        raw_block=text,
        dedupe_key=key,
    )


def test_run_state_transitions_are_validated(tmp_path: Path):
    db_path = tmp_path / "state.sqlite"
    with Database(db_path) as database:
        completed = database.create_run("a.pdf", "maths")
        assert database.get_run(completed)["status"] == "running"
        database.finish_run(
            completed,
            total_pages=1,
            ocr_pages=0,
            question_count=0,
            skipped_blocks=0,
            duplicate_count=0,
        )
        assert database.get_run(completed)["status"] == "completed"
        with pytest.raises(InvalidRunTransitionError):
            database.cancel_run(completed)
        with pytest.raises(InvalidRunTransitionError):
            database.fail_run(completed, stage="database", message="late")
        with pytest.raises(InvalidRunTransitionError):
            database.mark_run_running(completed)

        cancelled = database.create_run("b.pdf", "maths")
        database.cancel_run(cancelled, reason="test cancel")
        run = database.get_run(cancelled)
        assert run["status"] == "cancelled"
        assert run["cancellation_reason"] == "test cancel"
        with pytest.raises(InvalidRunTransitionError):
            database.finish_run(
                cancelled,
                total_pages=0,
                ocr_pages=0,
                question_count=0,
                skipped_blocks=0,
                duplicate_count=0,
            )

        failed = database.create_run("c.pdf", "maths")
        database.fail_run(failed, stage="extraction", message="boom")
        run = database.get_run(failed)
        assert run["status"] == "failed"
        assert run["error_stage"] == "extraction"
        assert run["error_message"] == "boom"
        with pytest.raises(InvalidRunTransitionError):
            database.finish_run(
                failed,
                total_pages=0,
                ocr_pages=0,
                question_count=0,
                skipped_blocks=0,
                duplicate_count=0,
            )


def test_successful_pipeline_records_completed_metadata_and_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pdf_path = make_pdf(tmp_path)
    output = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"
    pages = {1: make_page(1, QUESTION_ONE), 2: make_page(2, QUESTION_TWO)}
    install_fake_pages(monkeypatch, pages)

    result = run_pipeline(
        pdf_path,
        make_config(output),
        db_path=db_path,
    )

    assert result.status == "completed"
    assert result.question_count == 2
    assert result.total_pages == 2
    assert set(result.outputs) == {"txt", "jsonl", "csv", "html"}
    with Database(db_path) as database:
        run = database.get_run(result.run_id)
        assert run["status"] == "completed"
        assert run["finished_at"]
        assert len(run["source_hash"]) == 64
        assert run["source_size"] == pdf_path.stat().st_size
        assert run["config_hash"]
        assert json.loads(run["config_json"])["profile"] == "general"
        assert run["processed_pages"] == 2
        assert run["checkpoint_page"] == 2
        assert run["question_count"] == 2
        assert run["ocr_pages"] == 0
        assert run["error_stage"] is None
        assert run["error_message"] is None
    assert not (output / "EXPORT_WARNING.txt").exists()


def test_extraction_failure_marks_run_failed_with_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pdf_path = make_pdf(tmp_path)
    output = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"
    monkeypatch.setattr("qbank.pipeline.page_count", lambda pdf_path, **kwargs: 1)

    def broken_extract(*args: object, **kwargs: object) -> list[PageText]:
        raise PDFToolError("simulated extraction failure")

    monkeypatch.setattr("qbank.pipeline.extract_pages", broken_extract)

    with pytest.raises(PDFToolError):
        run_pipeline(pdf_path, make_config(output), db_path=db_path)

    with Database(db_path) as database:
        run = database.latest_run()
        assert run is not None
        assert run["status"] == "failed"
        assert run["error_stage"] == "extraction"
        assert "simulated extraction failure" in run["error_message"]
        assert run["finished_at"]
        assert run["processed_pages"] == 0
        assert list(database.iter_questions(int(run["id"]))) == []
    assert not (output / "questions.jsonl").exists()


def test_ocr_failure_is_recorded_and_temp_files_are_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pdf_path = make_pdf(tmp_path)
    output = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"
    temp_root = tmp_path / "ocr-temp"
    temp_root.mkdir()
    monkeypatch.setattr(pdf.tempfile, "tempdir", str(temp_root))
    monkeypatch.setattr(
        "qbank.pdf.extract_text_pages",
        lambda pdf_path, **kwargs: ["short"],
    )

    def broken_ocr(*args: object, **kwargs: object) -> str:
        raise RuntimeError("simulated OCR failure")

    monkeypatch.setattr(pdf, "ocr_page", broken_ocr)
    monkeypatch.setattr(pdf, "extract_pages", pdf.extract_pages)
    monkeypatch.setattr("qbank.pipeline.page_count", lambda pdf_path, **kwargs: 1)
    monkeypatch.setattr("qbank.pipeline.extract_pages", pdf.extract_pages)

    config = make_config(output, ocr_mode="always")
    config.ocr.workers = 1
    with pytest.raises(PDFToolError) as exc_info:
        run_pipeline(pdf_path, config, db_path=db_path)
    assert exc_info.value.stage == "ocr"

    with Database(db_path) as database:
        run = database.latest_run()
        assert run is not None
        assert run["status"] == "failed"
        assert run["error_stage"] == "ocr"
        assert "simulated OCR failure" in run["error_message"]
    assert not list(temp_root.glob("qbank_ocr_*"))


def test_database_write_failure_rolls_back_page_and_records_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pdf_path = make_pdf(tmp_path)
    output = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"
    pages = {1: make_page(1, QUESTION_ONE), 2: make_page(2, QUESTION_TWO)}
    install_fake_pages(monkeypatch, pages)

    original = Database.add_question
    state = {"failed": False}

    def flaky_add_question(
        self: Database, run_id: int, question: Question
    ) -> bool:
        inserted = original(self, run_id, question)
        if question.page_no == 2 and not state["failed"]:
            state["failed"] = True
            raise DatabaseError("simulated database write failure")
        return inserted

    monkeypatch.setattr(Database, "add_question", flaky_add_question)

    with pytest.raises(DatabaseError):
        run_pipeline(pdf_path, make_config(output), db_path=db_path)

    with Database(db_path) as database:
        run = database.latest_run()
        assert run is not None
        assert run["status"] == "failed"
        assert run["error_stage"] == "database"
        assert database.processed_page_numbers(int(run["id"])) == {1}
        questions = list(database.iter_questions(int(run["id"])))
        assert len(questions) == 1
        assert questions[0]["page_no"] == 1
        rows = database.conn.execute(
            "SELECT COUNT(*) FROM pages WHERE run_id = ? AND page_no = 2",
            (int(run["id"]),),
        ).fetchone()
        assert rows[0] == 0


def test_parsing_failure_records_failure_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pdf_path = make_pdf(tmp_path)
    output = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"
    install_fake_pages(monkeypatch, {1: make_page(1, QUESTION_ONE)})
    monkeypatch.setattr(
        "qbank.pipeline.parse_block",
        lambda block: (_ for _ in ()).throw(RuntimeError("parser exploded")),
    )

    with pytest.raises(RuntimeError, match="parser exploded"):
        run_pipeline(pdf_path, make_config(output), db_path=db_path)

    with Database(db_path) as database:
        run = database.latest_run()
        assert run is not None
        assert run["status"] == "failed"
        assert run["error_stage"] == "parsing"


def test_classification_failure_records_failure_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pdf_path = make_pdf(tmp_path)
    output = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"
    install_fake_pages(monkeypatch, {1: make_page(1, QUESTION_ONE)})

    class BrokenProfile:
        NAME = "broken"
        TOPIC_ORDER: list[str] = []
        INCLUDE_UNMATCHED = False
        FALLBACK_TOPIC = "Unclassified"
        QUESTION_START_PATTERN = None

        def topic_for(self, question: str) -> str | None:
            raise RuntimeError("classifier exploded")

    monkeypatch.setattr("qbank.pipeline.load_profile", lambda name: BrokenProfile())
    monkeypatch.setattr(
        "qbank.pipeline.split_blocks",
        lambda text, pattern: [QUESTION_ONE],
    )
    monkeypatch.setattr(
        "qbank.pipeline.parse_block",
        lambda block: type(
            "Parsed",
            (),
            {
                "question": "A sufficiently long question text?",
                "options": ["A", "B", "C", "D"],
                "answer": "2",
            },
        )(),
    )

    with pytest.raises(RuntimeError, match="classifier exploded"):
        run_pipeline(pdf_path, make_config(output), db_path=db_path)

    with Database(db_path) as database:
        run = database.latest_run()
        assert run is not None
        assert run["status"] == "failed"
        assert run["error_stage"] == "classification"


def test_cancellation_during_extraction_marks_cancelled_and_stops_promptly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pdf_path = make_pdf(tmp_path)
    output = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"
    token = CancellationToken()
    monkeypatch.setattr("qbank.pipeline.page_count", lambda pdf_path, **kwargs: 3)

    def slow_extract(
        pdf_path: Path,
        config: OCRConfig,
        *,
        cancel_token: CancellationToken | None = None,
        **kwargs: object,
    ) -> list[PageText]:
        for _ in range(500):
            if cancel_token is not None:
                cancel_token.raise_if_cancelled()
            time.sleep(0.01)
        return []

    monkeypatch.setattr("qbank.pipeline.extract_pages", slow_extract)
    timer = threading.Timer(0.05, lambda: token.cancel("test cancellation"))
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(RunCancelled, match="test cancellation") as exc_info:
            run_pipeline(
                pdf_path,
                make_config(output),
                db_path=db_path,
                cancel_token=token,
            )
    finally:
        timer.join(timeout=1)
    elapsed = time.monotonic() - started
    assert elapsed < 1.0
    assert exc_info.value.run_id is not None

    with Database(db_path) as database:
        run = database.get_run(int(exc_info.value.run_id))
        assert run is not None
        assert run["status"] == "cancelled"
        assert run["cancellation_reason"] == "test cancellation"
        assert run["error_stage"] == "cancelled"
        assert run["finished_at"]
        assert run["processed_pages"] == 0


def test_cancellation_during_ocr_cleans_temp_and_records_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pdf_path = make_pdf(tmp_path)
    output = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"
    temp_root = tmp_path / "ocr-temp"
    temp_root.mkdir()
    monkeypatch.setattr(pdf.tempfile, "tempdir", str(temp_root))
    monkeypatch.setattr(
        "qbank.pdf.extract_text_pages",
        lambda pdf_path, **kwargs: ["short", "short"],
    )
    created_dirs: list[Path] = []

    def slow_ocr(
        pdf_path: Path,
        page_no: int,
        config: OCRConfig,
        tmpdir: Path,
        cancel_token: CancellationToken | None = None,
    ) -> str:
        created_dirs.append(tmpdir)
        (tmpdir / f"page_{page_no}.png").write_bytes(b"png")
        while True:
            if cancel_token is not None:
                cancel_token.raise_if_cancelled()
            time.sleep(0.01)

    monkeypatch.setattr(pdf, "ocr_page", slow_ocr)
    monkeypatch.setattr("qbank.pipeline.page_count", lambda pdf_path, **kwargs: 2)
    monkeypatch.setattr("qbank.pipeline.extract_pages", pdf.extract_pages)
    token = CancellationToken()
    config = make_config(output, ocr_mode="always")
    config.ocr.workers = 2
    timer = threading.Timer(0.05, lambda: token.cancel("cancel during OCR"))
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(RunCancelled, match="cancel during OCR"):
            run_pipeline(
                pdf_path,
                config,
                db_path=db_path,
                cancel_token=token,
            )
    finally:
        timer.join(timeout=1)
    elapsed = time.monotonic() - started
    assert elapsed < 1.5
    assert created_dirs
    assert all(not path.exists() for path in created_dirs)
    assert not list(temp_root.glob("qbank_ocr_*"))
    with Database(db_path) as database:
        run = database.latest_run()
        assert run is not None
        assert run["status"] == "cancelled"
        assert run["error_stage"] == "cancelled"


def test_killed_run_is_recovered_on_reopen_without_deleting_partial_data(
    tmp_path: Path,
):
    db_path = tmp_path / "recovery.sqlite"
    with Database(db_path) as database:
        completed = database.create_run("done.pdf", "maths")
        database.finish_run(
            completed,
            total_pages=1,
            ocr_pages=0,
            question_count=0,
            skipped_blocks=0,
            duplicate_count=0,
        )
        interrupted = database.create_run("interrupted.pdf", "maths")
        database.add_page(
            interrupted,
            make_page(1, "partial page"),
            "partial page",
        )
        database.add_question(interrupted, make_question(1, "partial-question"))
        database.commit()
        assert database.get_run(interrupted)["status"] == "running"

    with Database(db_path) as reopened:
        assert [run["id"] for run in reopened.recovered_runs] == [interrupted]
        recovered = reopened.get_run(interrupted)
        assert recovered is not None
        assert recovered["status"] == "failed"
        assert recovered["error_stage"] == "interrupted"
        assert recovered["recovery_reason"]
        assert recovered["recovered_at"]
        assert len(list(reopened.iter_questions(interrupted))) == 1
        assert reopened.processed_page_numbers(interrupted) == {1}
        assert reopened.get_run(completed)["status"] == "completed"


def test_active_run_is_not_recovered_by_another_connection(tmp_path: Path):
    db_path = tmp_path / "active.sqlite"
    owner = Database(db_path)
    try:
        run_id = owner.create_run("active.pdf", "maths")
        with Database(db_path) as observer:
            assert observer.get_run(run_id)["status"] == "running"
            assert observer.recovered_runs == []
    finally:
        owner.close()
    with Database(db_path) as after_close:
        assert after_close.get_run(run_id)["status"] == "failed"
        assert after_close.get_run(run_id)["error_stage"] == "interrupted"


def test_resume_same_pdf_is_idempotent_and_rejects_second_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pdf_path = make_pdf(tmp_path)
    output = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"
    pages = {1: make_page(1, QUESTION_ONE), 2: make_page(2, QUESTION_TWO)}
    extract_calls: list[list[int]] = []
    install_fake_pages(monkeypatch, pages, calls=extract_calls)
    original_save = Database.save_page_progress
    state = {"fail": True}

    def flaky_save(
        self: Database,
        run_id: int,
        page: PageText,
        cleaned_text: str,
        **kwargs: int,
    ) -> None:
        if page.page_no == 2 and state["fail"]:
            raise DatabaseError("simulated failure after page 1 checkpoint")
        original_save(self, run_id, page, cleaned_text, **kwargs)

    monkeypatch.setattr(Database, "save_page_progress", flaky_save)
    with pytest.raises(DatabaseError):
        run_pipeline(pdf_path, make_config(output), db_path=db_path)

    with Database(db_path) as database:
        failed = database.latest_run()
        assert failed is not None
        run_id = int(failed["id"])
        assert failed["status"] == "failed"
        assert database.processed_page_numbers(run_id) == {1}
        assert len(list(database.iter_questions(run_id))) == 1
        assert extract_calls == [[1, 2]]

    state["fail"] = False
    resumed = resume_pipeline(run_id, db_path=db_path)
    assert resumed.status == "completed"
    assert resumed.question_count == 2
    assert resumed.total_pages == 2
    assert extract_calls == [[1, 2], [2]]

    with Database(db_path) as database:
        run = database.get_run(run_id)
        assert run is not None
        assert run["status"] == "completed"
        assert run["resume_count"] == 1
        assert database.processed_page_numbers(run_id) == {1, 2}
        assert len(list(database.iter_questions(run_id))) == 2
        assert len({q["dedupe_key"] for q in database.iter_questions(run_id)}) == 2
        assert database.conn.execute(
            "SELECT COUNT(*) FROM pages WHERE run_id = ?", (run_id,)
        ).fetchone()[0] == 2

    with pytest.raises(ResumeValidationError, match="already completed"):
        resume_pipeline(run_id, db_path=db_path)
    assert extract_calls == [[1, 2], [2]]
    with Database(db_path) as database:
        assert len(list(database.iter_questions(run_id))) == 2


def test_resume_with_changed_pdf_or_config_is_rejected_and_preserves_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pdf_path = make_pdf(tmp_path)
    output = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"
    monkeypatch.setattr("qbank.pipeline.page_count", lambda pdf_path, **kwargs: 1)
    monkeypatch.setattr(
        "qbank.pipeline.extract_pages",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("original failure")),
    )
    with pytest.raises(RuntimeError, match="original failure"):
        run_pipeline(pdf_path, make_config(output), db_path=db_path)

    with Database(db_path) as database:
        run = database.latest_run()
        assert run is not None
        run_id = int(run["id"])
        original = dict(run)
    assert original["status"] == "failed"

    changed_pdf = tmp_path / "changed.pdf"
    changed_pdf.write_bytes(pdf_path.read_bytes() + b"changed")
    with pytest.raises(ResumeValidationError, match="does not match"):
        run_pipeline(
            changed_pdf,
            make_config(output),
            db_path=db_path,
            resume_run_id=run_id,
        )

    changed_config = make_config(output, deduplicate=False)
    with pytest.raises(ResumeValidationError, match="configuration does not match"):
        run_pipeline(
            pdf_path,
            changed_config,
            db_path=db_path,
            resume_run_id=run_id,
        )

    with Database(db_path) as database:
        preserved = database.get_run(run_id)
        assert preserved is not None
        assert preserved["status"] == "failed"
        assert preserved["error_stage"] == original["error_stage"]
        assert preserved["error_message"] == original["error_message"]
        assert preserved["resume_count"] == 0
        assert list(database.iter_questions(run_id)) == []
        assert database.processed_page_numbers(run_id) == set()


def test_partial_exports_are_blocked_by_default_and_marked_when_explicit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    db_path = tmp_path / "project.sqlite"
    with Database(db_path) as database:
        run_id = database.create_run("sample.pdf", "maths")
        database.add_page(
            run_id,
            make_page(1, QUESTION_ONE),
            QUESTION_ONE,
        )
        assert database.add_question(
            run_id,
            Question(
                page_no=1,
                topic="वेग, वेळ व अंतर",
                question="ट्रेनचा वेग किती?",
                options=["१०", "२०", "३०", "४०"],
                answer="2",
                confidence=0.8,
                raw_block=QUESTION_ONE,
                dedupe_key="partial-key",
            ),
        )
        database.save_page_progress(
            run_id,
            make_page(1, QUESTION_ONE),
            QUESTION_ONE,
            question_count=1,
            skipped_blocks=0,
            duplicate_count=0,
        )
        database.fail_run(run_id, stage="extraction", message="interrupted export test")

    blocked_output = tmp_path / "blocked"
    with Database(db_path) as database:
        with pytest.raises(IncompleteRunError, match="failed"):
            export_all(
                database,
                run_id,
                blocked_output,
                ["वेग, वेळ व अंतर"],
            )
    assert not blocked_output.exists()

    partial_output = tmp_path / "partial"
    with Database(db_path) as database:
        outputs = export_all(
            database,
            run_id,
            partial_output,
            ["वेग, वेळ व अंतर"],
            allow_incomplete=True,
        )
    assert "warning" in outputs
    warning = Path(outputs["warning"]).read_text(encoding="utf-8")
    assert "PARTIAL EXPORT" in warning
    assert "failed" in warning

    assert cli.main(["export", "--db", str(db_path), "--run", str(run_id), "-o", str(tmp_path / "cli-blocked")]) == 1
    assert "cannot be exported" in capsys.readouterr().err
    cli_partial = tmp_path / "cli-partial"
    assert (
        cli.main(
            [
                "export",
                "--db",
                str(db_path),
                "--run",
                str(run_id),
                "-o",
                str(cli_partial),
                "--allow-partial",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert "WARNING: partial run export" in captured.err
    assert (cli_partial / "EXPORT_WARNING.txt").exists()


def test_cli_keyboard_interrupt_marks_cancelled_and_returns_130(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    pdf_path = make_pdf(tmp_path)
    output = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"
    monkeypatch.setattr(cli, "missing_tools", lambda mode: [])
    monkeypatch.setattr("qbank.pipeline.page_count", lambda pdf_path, **kwargs: 1)

    def interrupted_extract(*args: object, **kwargs: object) -> list[PageText]:
        raise KeyboardInterrupt

    monkeypatch.setattr("qbank.pipeline.extract_pages", interrupted_extract)

    code = cli.main(
        [
            "extract",
            str(pdf_path),
            "-o",
            str(output),
            "--db",
            str(db_path),
            "--profile",
            "general",
            "--ocr-mode",
            "never",
        ]
    )
    assert code == 130
    assert "Cancelled." in capsys.readouterr().err
    with Database(db_path) as database:
        run = database.latest_run()
        assert run is not None
        assert run["status"] == "cancelled"
        assert run["cancellation_reason"] == "Interrupted by user."


def test_cli_resume_completes_failed_run_and_reports_status_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    pdf_path = make_pdf(tmp_path)
    output = tmp_path / "out"
    db_path = tmp_path / "project.sqlite"
    pages = {1: make_page(1, QUESTION_ONE), 2: make_page(2, QUESTION_TWO)}
    calls: list[list[int]] = []

    monkeypatch.setattr("qbank.pipeline.page_count", lambda pdf_path, **kwargs: 2)

    def extract_once_failing(
        pdf_path: Path,
        config: OCRConfig,
        *,
        selected_pages: list[int] | None = None,
        **kwargs: object,
    ) -> list[PageText]:
        selected = list(selected_pages or sorted(pages))
        calls.append(selected)
        if len(calls) == 1:
            raise PDFToolError("first attempt failed")
        return [pages[page_no] for page_no in selected]

    monkeypatch.setattr("qbank.pipeline.extract_pages", extract_once_failing)

    with pytest.raises(PDFToolError):
        run_pipeline(pdf_path, make_config(output), db_path=db_path)
    with Database(db_path) as database:
        failed = database.latest_run()
        assert failed is not None
        run_id = int(failed["id"])
        assert failed["status"] == "failed"

    resumed_output = tmp_path / "resumed"
    code = cli.main(
        [
            "resume",
            "--db",
            str(db_path),
            "-o",
            str(resumed_output),
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["run_id"] == run_id
    assert payload["status"] == "completed"
    assert payload["question_count"] == 2
    assert calls == [[1, 2], [1, 2]]
    assert (resumed_output / "questions.jsonl").exists()
    with Database(db_path) as database:
        run = database.get_run(run_id)
        assert run is not None
        assert run["status"] == "completed"
        assert run["resume_count"] == 1


def test_killed_process_mid_run_is_discovered_and_recovered_on_next_open(
    tmp_path: Path,
):
    root = tmp_path / "kill"
    root.mkdir()
    pdf_path = root / "source.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 original")
    db_path = root / "project.sqlite"
    ready_file = root / "ready"
    script = textwrap.dedent(
        r"""
        import sys
        import time
        from pathlib import Path

        from qbank.config import OCRConfig, PipelineConfig
        from qbank.models import PageText
        from qbank.pipeline import run_pipeline
        import qbank.pipeline as pipeline
        from qbank.storage import Database

        root = Path(sys.argv[1])
        pdf_path = root / "source.pdf"
        db_path = root / "project.sqlite"
        ready_file = root / "ready"
        questions = [
            (
                "Q.1 What is the total distance traveled?\nAns 1. 100 km\n2. 120 km\n"
                "3. 140 km\n4. 160 km\nChosen Option : 2"
            ),
            (
                "Q.2 What is the average speed of the train?\nAns 1. 40 km\n"
                "2. 50 km\n3. 60 km\n4. 70 km\nChosen Option : 3"
            ),
        ]
        pipeline.page_count = lambda path, **kwargs: 2
        pipeline.extract_pages = lambda path, config, **kwargs: [
            PageText(page_no=1, text=questions[0], source="text", raw_text=questions[0]),
            PageText(page_no=2, text=questions[1], source="text", raw_text=questions[1]),
        ]
        original_save = Database.save_page_progress

        def slow_save(self, run_id, page, cleaned_text, **kwargs):
            if page.page_no == 2:
                ready_file.write_text("ready", encoding="utf-8")
                while True:
                    time.sleep(0.05)
            original_save(self, run_id, page, cleaned_text, **kwargs)

        Database.save_page_progress = slow_save
        config = PipelineConfig(
            profile="general",
            output_dir=root / "out",
            ocr=OCRConfig(mode="never", workers=1),
        )
        run_pipeline(pdf_path, config, db_path=db_path)
        """
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(root)],
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 15
        while not ready_file.exists() and proc.poll() is None:
            if time.monotonic() > deadline:
                raise AssertionError("Child pipeline did not reach the page-2 checkpoint")
            time.sleep(0.02)
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise AssertionError(f"Child exited early: {out}\n{err}")
        proc.kill()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)

    with Database(db_path) as database:
        run = database.latest_run()
        assert run is not None
        assert run["status"] == "failed"
        assert run["error_stage"] == "interrupted"
        assert run["recovery_reason"]
        assert database.processed_page_numbers(int(run["id"])) == {1}
        questions = list(database.iter_questions(int(run["id"])))
        assert [question["page_no"] for question in questions] == [1]
        assert run["id"] in {item["id"] for item in database.recovered_runs}

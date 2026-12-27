import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_gui_script(tmp_path: Path, body: str) -> dict[str, object]:
    prefix = textwrap.dedent(
        """
        import json
        import os
        import tempfile
        import threading
        import time
        from pathlib import Path

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QMessageBox
        import qbank.pdf as pdf
        import qbank.pipeline as pipeline
        from qbank.lifecycle import RunCancelled
        from qbank.storage import Database
        import qbank.desktop.app as appmod

        """
    )
    script = prefix + textwrap.dedent(body)
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["XDG_CONFIG_HOME"] = str(tmp_path / "config")
    env["PYTHONPATH"] = str(ROOT / "src")
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, (
        f"GUI script failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    lines = [line for line in proc.stdout.splitlines() if line.startswith("RESULT ")]
    assert lines, f"No RESULT line in GUI output:\n{proc.stdout}\n{proc.stderr}"
    return json.loads(lines[-1][len("RESULT ") :])


def test_gui_worker_cancels_updates_status_and_close_cancels_running_work(
    tmp_path: Path,
):
    body = """
    root = Path(tempfile.mkdtemp())
    pdf_path = root / "sample.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 fake")
    db_file = root / "project.sqlite"
    with Database(db_file) as database:
        run_id = database.create_run("sample.pdf", "maths")
        database.fail_run(run_id, stage="test", message="prepared run")

    state = {"calls": 0}
    def fake_run(source, config, *, progress=None, db_path=None, cancel_token=None, **kw):
        state["calls"] += 1
        if progress:
            progress("extraction", 1, 1, "Working")
        try:
            while True:
                if cancel_token is not None:
                    cancel_token.raise_if_cancelled()
                time.sleep(0.01)
        except RunCancelled as exc:
            exc.run_id = run_id
            exc.db_path = str(db_file)
            raise

    pipeline.run_pipeline = fake_run
    pdf.missing_tools = lambda mode: []
    orig_exec = QApplication.exec

    def drive():
        windows = [w for w in QApplication.topLevelWidgets() if hasattr(w, "pdf_edit")]
        assert windows
        win = windows[0]
        win.pdf_edit.setText(str(pdf_path))
        win.output_edit.setText(str(root / "out"))
        win.start()
        QTimer.singleShot(80, lambda: win.cancel_button.click())

        def after_cancel():
            assert win.worker is None
            assert win.status.text() == "Cancelled."
            assert win.start_button.isEnabled()
            assert not win.cancel_button.isEnabled()
            assert win.review_button.isEnabled()
            win.start()
            QTimer.singleShot(80, cancel_on_close)

        def cancel_on_close():
            QMessageBox.question = staticmethod(lambda *args, **kwargs: QMessageBox.Yes)
            win.close()

        QTimer.singleShot(500, after_cancel)

    def fake_exec(self=None):
        QTimer.singleShot(0, drive)
        return orig_exec()

    QApplication.exec = fake_exec
    rc = appmod.main()
    print("RESULT " + json.dumps({"rc": rc, "calls": state["calls"]}))
    """
    result = run_gui_script(tmp_path, body)
    assert result["rc"] == 0
    assert result["calls"] == 2


def test_gui_startup_detects_and_marks_interrupted_run_for_resume(
    tmp_path: Path,
):
    body = """
    out = Path.cwd() / "output"
    out.mkdir(exist_ok=True)
    db_path = out / "project.sqlite"
    with Database(db_path) as database:
        run_id = database.create_run("crashed.pdf", "maths")

    orig_exec = QApplication.exec
    observed = {}

    def drive():
        windows = [w for w in QApplication.topLevelWidgets() if hasattr(w, "pdf_edit")]
        assert windows
        win = windows[0]
        observed["status"] = win.status.text()
        observed["incomplete_ids"] = [int(run["id"]) for run in win.incomplete_runs]
        with Database(db_path) as database:
            run = database.get_run(run_id)
            observed["run_status"] = run["status"]
            observed["error_stage"] = run["error_stage"]
            observed["recovery_reason"] = run["recovery_reason"]
        win.close()
        QApplication.instance().quit()

    def fake_exec(self=None):
        QTimer.singleShot(0, drive)
        return orig_exec()

    QApplication.exec = fake_exec
    rc = appmod.main()
    print("RESULT " + json.dumps({"rc": rc, "observed": observed}))
    """
    result = run_gui_script(tmp_path, body)
    observed = result["observed"]
    assert result["rc"] == 0
    assert observed["run_status"] == "failed"
    assert observed["error_stage"] == "interrupted"
    assert observed["recovery_reason"]
    assert 1 in observed["incomplete_ids"]
    assert "Recovered unfinished run" in observed["status"]

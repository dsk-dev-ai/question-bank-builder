from __future__ import annotations

import sys
from pathlib import Path


def main(pdf: str | Path | None = None) -> int:
    try:
        from PySide6.QtCore import Qt, QThread, QUrl, Signal
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtWidgets import (
            QApplication,
            QCheckBox,
            QComboBox,
            QFileDialog,
            QFormLayout,
            QHBoxLayout,
            QLabel,
            QLineEdit,
            QListWidget,
            QListWidgetItem,
            QMainWindow,
            QMessageBox,
            QPlainTextEdit,
            QProgressBar,
            QPushButton,
            QVBoxLayout,
            QWidget,
        )
    except ImportError:
        print(
            "The desktop UI needs PySide6. Install it with:\n"
            "  pip install 'qbank-desktop[desktop]'",
            file=sys.stderr,
        )
        return 1

    from ..classification import discover_profiles
    from ..config import OCRConfig, PipelineConfig
    from ..pipeline import run_pipeline

    class PipelineWorker(QThread):
        progress = Signal(str, int, int, str)
        completed = Signal(object)
        failed = Signal(str)

        def __init__(self, source: Path, config: PipelineConfig) -> None:
            super().__init__()
            self.source = source
            self.config = config

        def run(self) -> None:
            try:
                result = run_pipeline(
                    self.source,
                    self.config,
                    progress=lambda stage, current, total, message: self.progress.emit(
                        stage, current, total, message
                    ),
                )
            except Exception as exc:
                self.failed.emit(str(exc))
            else:
                self.completed.emit(result)

    class MainWindow(QMainWindow):
        def __init__(self, initial_pdf: Path | None = None) -> None:
            super().__init__()
            self.worker: PipelineWorker | None = None
            self.last_output: Path | None = None
            self.setWindowTitle("Question Bank Builder")
            self.resize(860, 720)
            self.setAcceptDrops(True)

            central = QWidget()
            layout = QVBoxLayout(central)

            title = QLabel("Question Bank Builder")
            title.setStyleSheet("font-size: 22px; font-weight: 700;")
            subtitle = QLabel(
                "Extract, classify, review, and export question banks from PDFs. "
                "Processing stays on this computer."
            )
            subtitle.setWordWrap(True)
            layout.addWidget(title)
            layout.addWidget(subtitle)

            form = QFormLayout()
            self.pdf_edit = QLineEdit()
            self.pdf_edit.setPlaceholderText("Choose a PDF or drag one here")
            browse_pdf = QPushButton("Browse…")
            browse_pdf.clicked.connect(self.choose_pdf)
            pdf_row = QHBoxLayout()
            pdf_row.addWidget(self.pdf_edit, 1)
            pdf_row.addWidget(browse_pdf)
            form.addRow("PDF", pdf_row)

            self.output_edit = QLineEdit(str(Path.cwd() / "output"))
            browse_output = QPushButton("Choose…")
            browse_output.clicked.connect(self.choose_output)
            output_row = QHBoxLayout()
            output_row.addWidget(self.output_edit, 1)
            output_row.addWidget(browse_output)
            form.addRow("Output folder", output_row)

            self.profiles = {info.name: info for info in discover_profiles()}
            self.profile_combo = QComboBox()
            for info in self.profiles.values():
                self.profile_combo.addItem(info.label, info.name)
            self.profile_combo.currentIndexChanged.connect(self.on_profile_changed)
            form.addRow("Subject", self.profile_combo)

            self.all_topics_check = QCheckBox("All topics")
            self.all_topics_check.setChecked(True)
            self.all_topics_check.toggled.connect(self.on_all_topics_toggled)
            self.topics_list = QListWidget()
            self.topics_list.setMaximumHeight(115)
            topics_box = QWidget()
            topics_layout = QVBoxLayout(topics_box)
            topics_layout.setContentsMargins(0, 0, 0, 0)
            topics_layout.addWidget(self.all_topics_check)
            topics_layout.addWidget(self.topics_list)
            form.addRow("Topics", topics_box)

            self.ocr_combo = QComboBox()
            self.ocr_combo.addItem("Automatic (recommended)", "auto")
            self.ocr_combo.addItem("Always OCR", "always")
            self.ocr_combo.addItem("Text only", "never")
            form.addRow("OCR mode", self.ocr_combo)

            self.pages_edit = QLineEdit()
            self.pages_edit.setPlaceholderText("All pages, or e.g. 1-20,25,30-35")
            form.addRow("Page range", self.pages_edit)
            layout.addLayout(form)

            actions = QHBoxLayout()
            self.start_button = QPushButton("Start extraction")
            self.start_button.clicked.connect(self.start)
            self.open_button = QPushButton("Open output folder")
            self.open_button.setEnabled(False)
            self.open_button.clicked.connect(self.open_output)
            actions.addWidget(self.start_button)
            actions.addWidget(self.open_button)
            actions.addStretch(1)
            layout.addLayout(actions)

            self.progress = QProgressBar()
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            layout.addWidget(self.progress)

            self.status = QLabel("Ready.")
            layout.addWidget(self.status)

            self.log = QPlainTextEdit()
            self.log.setReadOnly(True)
            layout.addWidget(self.log, 1)

            self.setCentralWidget(central)
            self.on_profile_changed()
            if initial_pdf:
                self.set_pdf(Path(initial_pdf))

        def on_profile_changed(self) -> None:
            info = self.profiles.get(self.profile_combo.currentData())
            self.topics_list.clear()
            if not info:
                return
            for topic in info.topics:
                item = QListWidgetItem(topic)
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked)
                self.topics_list.addItem(item)
            self.all_topics_check.setChecked(True)
            self.profile_combo.setToolTip(info.description)

        def on_all_topics_toggled(self, checked: bool) -> None:
            self.topics_list.setEnabled(not checked)

        def choose_pdf(self) -> None:
            name, _ = QFileDialog.getOpenFileName(self, "Choose PDF", "", "PDF files (*.pdf)")
            if name:
                self.set_pdf(Path(name))

        def set_pdf(self, path: Path) -> None:
            self.pdf_edit.setText(str(path))
            if not self.output_edit.text().strip() or self.output_edit.text().endswith("/output"):
                self.output_edit.setText(str(path.parent / f"{path.stem}_output"))

        def choose_output(self) -> None:
            name = QFileDialog.getExistingDirectory(self, "Choose output folder")
            if name:
                self.output_edit.setText(name)

        def start(self) -> None:
            if self.worker and self.worker.isRunning():
                return
            source = Path(self.pdf_edit.text().strip()).expanduser()
            if not source.exists() or source.suffix.lower() != ".pdf":
                QMessageBox.warning(self, "PDF required", "Choose a valid PDF file first.")
                return
            output = Path(self.output_edit.text().strip() or source.parent / f"{source.stem}_output")
            topics = None
            if not self.all_topics_check.isChecked():
                topics = [
                    self.topics_list.item(index).text()
                    for index in range(self.topics_list.count())
                    if self.topics_list.item(index).checkState() == Qt.Checked
                ]
                if not topics:
                    QMessageBox.warning(
                        self,
                        "Select topics",
                        "Select at least one topic, or tick “All topics”.",
                    )
                    return
            config = PipelineConfig(
                profile=self.profile_combo.currentData(),
                output_dir=output,
                ocr=OCRConfig(mode=self.ocr_combo.currentData()),
                page_range=self.pages_edit.text().strip() or None,
                topics=topics,
            )
            self.log.clear()
            self.progress.setValue(0)
            self.status.setText("Starting…")
            self.start_button.setEnabled(False)
            self.open_button.setEnabled(False)
            self.worker = PipelineWorker(source, config)
            self.worker.progress.connect(self.on_progress)
            self.worker.completed.connect(self.on_completed)
            self.worker.failed.connect(self.on_failed)
            self.worker.start()

        def on_progress(self, stage: str, current: int, total: int, message: str) -> None:
            percent = int(current * 100 / total) if total else 0
            self.progress.setValue(percent)
            label = "OCR" if stage == "ocr" else "Extracting"
            self.status.setText(f"{label}: {message}")
            if current == 1 or current == total or current % 25 == 0:
                self.log.appendPlainText(f"[{label}] {message}")

        def on_completed(self, result: object) -> None:
            self.start_button.setEnabled(True)
            self.progress.setValue(100)
            self.status.setText(f"Finished: {result.question_count} questions.")
            self.last_output = Path(result.outputs["txt"]).parent
            self.open_button.setEnabled(True)
            self.log.appendPlainText(
                f"Done. {result.question_count} questions, {result.ocr_pages} OCR pages."
            )
            for kind, path in result.outputs.items():
                self.log.appendPlainText(f"{kind}: {path}")
            QMessageBox.information(
                self,
                "Extraction complete",
                f"Extracted {result.question_count} questions.\n\n"
                f"Output folder:\n{self.last_output}",
            )

        def on_failed(self, message: str) -> None:
            self.start_button.setEnabled(True)
            self.status.setText("Failed.")
            self.log.appendPlainText(f"Error: {message}")
            QMessageBox.critical(self, "Extraction failed", message)

        def open_output(self) -> None:
            if self.last_output:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.last_output)))

        def dragEnterEvent(self, event: object) -> None:
            urls = event.mimeData().urls()
            if urls and urls[0].toLocalFile().lower().endswith(".pdf"):
                event.acceptProposedAction()

        def dropEvent(self, event: object) -> None:
            urls = event.mimeData().urls()
            if urls:
                self.set_pdf(Path(urls[0].toLocalFile()))

    app = QApplication(sys.argv[:1])
    window = MainWindow(Path(pdf) if pdf else None)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else None))

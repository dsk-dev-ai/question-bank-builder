from __future__ import annotations

import sys
from pathlib import Path


def main(pdf: str | Path | None = None) -> int:
    try:
        from PySide6.QtCore import QSettings, Qt, QThread, QUrl, Signal
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtWidgets import (
            QApplication,
            QCheckBox,
            QComboBox,
            QDialog,
            QFileDialog,
            QFormLayout,
            QHBoxLayout,
            QHeaderView,
            QInputDialog,
            QLabel,
            QLineEdit,
            QListWidget,
            QListWidgetItem,
            QMainWindow,
            QMenu,
            QMessageBox,
            QPlainTextEdit,
            QProgressBar,
            QPushButton,
            QSplitter,
            QTableWidget,
            QTableWidgetItem,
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

    from ..classification import discover_profiles, load_profile, user_profile_dir
    from ..config import OCRConfig, PipelineConfig
    from ..export import export_all
    from ..lifecycle import CancellationToken, IncompleteRunError, RunCancelled
    from ..pdf import missing_tools
    from ..pipeline import resume_pipeline, run_pipeline
    from ..profile_writer import slugify, write_keyword_profile
    from ..storage import Database, restore_database

    class PipelineWorker(QThread):
        progress = Signal(str, int, int, str)
        completed = Signal(object)
        failed = Signal(str)
        cancelled = Signal(object)

        def __init__(
            self,
            source: Path | None,
            config: PipelineConfig | None,
            *,
            resume_db: Path | None = None,
            resume_run_id: int | None = None,
        ) -> None:
            super().__init__()
            self.source = source
            self.config = config
            self.resume_db = resume_db
            self.resume_run_id = resume_run_id
            self.cancel_token = CancellationToken()
            self.last_run_id: int | None = None
            self.last_db_path: str | None = None

        def run(self) -> None:
            def progress(stage: str, current: int, total: int, message: str) -> None:
                self.progress.emit(stage, current, total, message)

            try:
                if self.resume_run_id is not None:
                    if self.resume_db is None:
                        raise ValueError("A database path is required to resume a run.")
                    result = resume_pipeline(
                        self.resume_run_id,
                        db_path=self.resume_db,
                        progress=progress,
                        cancel_token=self.cancel_token,
                    )
                else:
                    if self.source is None or self.config is None:
                        raise ValueError("A PDF and configuration are required.")
                    result = run_pipeline(
                        self.source,
                        self.config,
                        progress=progress,
                        cancel_token=self.cancel_token,
                    )
            except RunCancelled as exc:
                self.last_run_id = getattr(exc, "run_id", None)
                self.last_db_path = getattr(exc, "db_path", None)
                self.cancelled.emit(exc)
            except Exception as exc:
                self.last_run_id = getattr(exc, "run_id", None)
                self.last_db_path = getattr(exc, "db_path", None)
                self.failed.emit(str(exc))
            else:
                self.last_run_id = int(result.run_id)
                self.last_db_path = str(result.db_path)
                self.completed.emit(result)

        def cancel(self, reason: str = "Cancelled by user.") -> None:
            self.cancel_token.cancel(reason)

    class ReviewWindow(QDialog):
        def __init__(self, db_path: Path, run_id: int, parent: QWidget | None = None) -> None:
            super().__init__(parent)
            self.setWindowTitle("Review questions")
            self.resize(1040, 760)
            self.settings = QSettings("dsk-dev-ai", "QuestionBankBuilder")
            geometry = self.settings.value("review/geometry")
            if geometry:
                self.restoreGeometry(geometry)
            self.database = Database(db_path)
            self.db_path = Path(db_path)
            self.run_id = run_id
            self.run = self.database.get_run(run_id)
            if not self.run:
                self.database.close()
                raise ValueError(f"Run {run_id} was not found in {db_path}.")
            self.source_stem = Path(str(self.run["source_file"])).stem
            self.topic_order: list[str] = []
            try:
                profile = load_profile(str(self.run["profile"]))
                self.topic_order = list(getattr(profile, "TOPIC_ORDER", []))
            except Exception:
                pass
            self.items_by_id: dict[int, dict[str, object]] = {}
            self.current_id: int | None = None
            self.loading = False
            self.dirty = False
            self.last_deleted_id: int | None = None
            self._build()
            self.reviewed_only_check.setChecked(
                bool(self.settings.value("review/export_reviewed_only", False, type=bool))
            )
            self._populate_topics()
            self.reload_items()

        def _build(self) -> None:
            layout = QVBoxLayout(self)

            filters = QHBoxLayout()
            self.search_edit = QLineEdit()
            self.search_edit.setPlaceholderText("Search questions or options…")
            filters.addWidget(self.search_edit, 1)
            self.topic_filter = QComboBox()
            self.topic_filter.addItem("All topics", None)
            filters.addWidget(self.topic_filter)
            self.low_confidence_check = QCheckBox("Low confidence (<70%)")
            filters.addWidget(self.low_confidence_check)
            self.unreviewed_check = QCheckBox("Unreviewed only")
            filters.addWidget(self.unreviewed_check)
            self.count_label = QLabel()
            filters.addWidget(self.count_label)
            self.review_progress_label = QLabel()
            filters.addWidget(self.review_progress_label)
            layout.addLayout(filters)

            splitter = QSplitter(Qt.Horizontal)
            self.question_list = QListWidget()
            self.question_list.setMinimumWidth(360)
            splitter.addWidget(self.question_list)

            self.editor_panel = QWidget()
            editor_layout = QVBoxLayout(self.editor_panel)
            editor_layout.setContentsMargins(0, 0, 0, 0)
            self.meta_label = QLabel("Select a question.")
            self.meta_label.setWordWrap(True)
            editor_layout.addWidget(self.meta_label)

            form = QFormLayout()
            self.topic_edit = QComboBox()
            self.topic_edit.setEditable(True)
            form.addRow("Topic", self.topic_edit)
            self.question_edit = QPlainTextEdit()
            self.question_edit.setMinimumHeight(110)
            form.addRow("Question", self.question_edit)
            self.option_edits = [QLineEdit() for _ in range(4)]
            for index, edit in enumerate(self.option_edits, start=1):
                form.addRow(f"Option {index}", edit)
            self.answer_edit = QLineEdit()
            form.addRow("Answer", self.answer_edit)
            editor_layout.addLayout(form)

            self.reviewed_check = QCheckBox("Reviewed")
            editor_layout.addWidget(self.reviewed_check)
            self.reviewed_only_check = QCheckBox("Export reviewed only")
            self.reviewed_only_check.setToolTip(
                "When enabled, saved exports include only questions marked reviewed."
            )
            editor_layout.addWidget(self.reviewed_only_check)
            editor_layout.addStretch(1)

            actions = QHBoxLayout()
            self.previous_button = QPushButton("Previous")
            self.next_button = QPushButton("Next")
            self.mark_button = QPushButton("Mark reviewed")
            self.delete_button = QPushButton("Delete")
            self.undo_button = QPushButton("Undo delete")
            self.undo_button.setEnabled(False)
            self.save_button = QPushButton("Save and re-export")
            close_button = QPushButton("Close")
            actions.addWidget(self.previous_button)
            actions.addWidget(self.next_button)
            actions.addStretch(1)
            actions.addWidget(self.mark_button)
            actions.addWidget(self.delete_button)
            actions.addWidget(self.undo_button)
            actions.addWidget(self.save_button)
            actions.addWidget(close_button)
            editor_layout.addLayout(actions)

            self.status = QLabel("Ready.")
            editor_layout.addWidget(self.status)
            splitter.addWidget(self.editor_panel)
            splitter.setStretchFactor(0, 0)
            splitter.setStretchFactor(1, 1)
            splitter.setSizes([380, 660])
            layout.addWidget(splitter, 1)

            self.question_list.currentItemChanged.connect(self._on_selection_changed)
            self.search_edit.textChanged.connect(self.reload_items)
            self.topic_filter.currentIndexChanged.connect(self.reload_items)
            self.low_confidence_check.toggled.connect(self.reload_items)
            self.unreviewed_check.toggled.connect(self.reload_items)
            self.previous_button.clicked.connect(lambda: self._select_offset(-1))
            self.next_button.clicked.connect(lambda: self._select_offset(1))
            self.mark_button.clicked.connect(self.mark_reviewed)
            self.delete_button.clicked.connect(self.delete_current)
            self.undo_button.clicked.connect(self.undo_delete)
            self.save_button.clicked.connect(self.save_and_export)
            close_button.clicked.connect(self.close)
            self.question_edit.textChanged.connect(self._mark_dirty)
            self.answer_edit.textChanged.connect(self._mark_dirty)
            self.topic_edit.editTextChanged.connect(self._mark_dirty)
            self.reviewed_check.toggled.connect(self._mark_dirty)
            for edit in self.option_edits:
                edit.textChanged.connect(self._mark_dirty)

        def _populate_topics(self) -> None:
            topics = list(self.topic_order)
            for item in self.database.iter_questions(self.run_id):
                topic = str(item["topic"])
                if topic not in topics:
                    topics.append(topic)
            for topic in topics:
                self.topic_filter.addItem(topic, topic)
                self.topic_edit.addItem(topic)

        def _item_text(self, item: dict[str, object]) -> str:
            flag = "x" if item.get("reviewed") else " "
            question = str(item["question"]).replace("\n", " ")
            if len(question) > 115:
                question = question[:112] + "..."
            return (
                f"[{flag}] page {item['page_no']} | {item['topic']} | "
                f"{float(item['confidence']):.0%}\n{question}"
            )

        def _mark_dirty(self, *_: object) -> None:
            if not self.loading and self.current_id is not None:
                self.dirty = True
                self.status.setText("Unsaved changes.")

        def _select_id(self, question_id: int) -> bool:
            for index in range(self.question_list.count()):
                item = self.question_list.item(index)
                if item.data(Qt.UserRole) == question_id:
                    self.question_list.setCurrentRow(index)
                    return True
            return False

        def _select_offset(self, offset: int) -> None:
            row = self.question_list.currentRow()
            if row < 0:
                row = 0
            target = row + offset
            if 0 <= target < self.question_list.count():
                self.question_list.setCurrentRow(target)

        def reload_items(self, *_: object) -> None:
            if self.dirty and self.current_id is not None:
                if not self.save_current(show_message=False, reexport=False):
                    return
            selected = self.current_id
            query = self.search_edit.text().strip().lower()
            topic = self.topic_filter.currentData()
            low_confidence = self.low_confidence_check.isChecked()
            unreviewed_only = self.unreviewed_check.isChecked()

            rows = list(self.database.iter_questions(self.run_id))
            rows.sort(key=lambda item: (int(item["page_no"]), int(item["id"])))
            self.items_by_id = {int(item["id"]): item for item in rows}

            self.loading = True
            self.question_list.clear()
            for item in rows:
                if topic is not None and item["topic"] != topic:
                    continue
                if low_confidence and float(item["confidence"]) >= 0.70:
                    continue
                if unreviewed_only and item.get("reviewed"):
                    continue
                haystack = " ".join(
                    [str(item["question"]), str(item["topic"]), *map(str, item["options"])]
                ).lower()
                if query and query not in haystack:
                    continue
                list_item = QListWidgetItem(self._item_text(item))
                list_item.setData(Qt.UserRole, int(item["id"]))
                self.question_list.addItem(list_item)
            self.loading = False

            self.count_label.setText(f"{self.question_list.count()} / {len(rows)} shown")
            self.update_review_progress()
            if self.question_list.count() == 0:
                self.clear_editor()
                self.status.setText("No questions match the current filters.")
            elif not (selected is not None and self._select_id(selected)):
                self.question_list.setCurrentRow(0)

        def clear_editor(self) -> None:
            self.loading = True
            self.current_id = None
            self.meta_label.setText("No question selected.")
            self.topic_edit.setCurrentText("")
            self.question_edit.clear()
            for edit in self.option_edits:
                edit.clear()
            self.answer_edit.clear()
            self.reviewed_check.setChecked(False)
            self.editor_panel.setEnabled(False)
            self.dirty = False
            self.loading = False

        def load_item(self, question_id: int) -> None:
            item = self.items_by_id.get(question_id)
            if item is None:
                self.clear_editor()
                return
            self.loading = True
            self.current_id = question_id
            self.editor_panel.setEnabled(True)
            self.meta_label.setText(
                f"Question #{question_id} | page {item['page_no']} | "
                f"confidence {float(item['confidence']):.0%}"
            )
            self.topic_edit.setCurrentText(str(item["topic"]))
            self.question_edit.setPlainText(str(item["question"]))
            options = list(item["options"])
            for index, edit in enumerate(self.option_edits):
                edit.setText(str(options[index]) if index < len(options) else "")
            self.answer_edit.setText(str(item["answer"]))
            self.reviewed_check.setChecked(bool(item.get("reviewed")))
            self.loading = False
            self.dirty = False

        def _on_selection_changed(
            self,
            current: QListWidgetItem | None,
            previous: QListWidgetItem | None,
        ) -> None:
            if self.loading:
                return
            if self.dirty and self.current_id is not None:
                if not self.save_current(show_message=False, reexport=False):
                    self.loading = True
                    self._select_id(self.current_id)
                    self.loading = False
                    return
            if current is None:
                self.clear_editor()
                return
            self.load_item(int(current.data(Qt.UserRole)))

        def save_current(self, *, show_message: bool, reexport: bool) -> bool:
            if self.current_id is None:
                return True
            item = self.items_by_id.get(self.current_id)
            if item is None:
                return True
            question = self.question_edit.toPlainText().strip()
            if not question:
                message = "Question text cannot be empty."
                self.status.setText(message)
                if show_message:
                    QMessageBox.warning(self, "Question required", message)
                return False
            topic = self.topic_edit.currentText().strip() or str(item["topic"])
            options = [edit.text().strip() for edit in self.option_edits]
            while options and not options[-1]:
                options.pop()
            answer = self.answer_edit.text().strip()
            reviewed = self.reviewed_check.isChecked()
            self.database.update_question(
                self.current_id,
                topic=topic,
                question=question,
                options=options,
                answer=answer,
                reviewed=reviewed,
            )
            item.update(
                {
                    "topic": topic,
                    "question": question,
                    "options": options,
                    "answer": answer,
                    "reviewed": 1 if reviewed else 0,
                }
            )
            self.dirty = False
            self.refresh_list_item(self.current_id)
            self.update_review_progress()
            exported = True
            if reexport:
                exported = self.export_changes()
            if exported:
                self.status.setText("Saved and re-exported." if reexport else "Saved.")
            return True

        def refresh_list_item(self, question_id: int) -> None:
            item = self.items_by_id.get(question_id)
            if item is None:
                return
            for index in range(self.question_list.count()):
                list_item = self.question_list.item(index)
                if list_item.data(Qt.UserRole) == question_id:
                    list_item.setText(self._item_text(item))
                    return

        def export_changes(self) -> bool:
            try:
                try:
                    export_all(
                        self.database,
                        self.run_id,
                        self.db_path.parent,
                        self.topic_order,
                        title=self.source_stem.replace("_", " "),
                        reviewed_only=self.reviewed_only_check.isChecked(),
                    )
                except IncompleteRunError as exc:
                    answer = QMessageBox.question(
                        self,
                        "Partial run export",
                        f"{exc}\n\nExport the currently saved partial data anyway?",
                        QMessageBox.Yes | QMessageBox.No,
                        QMessageBox.No,
                    )
                    if answer != QMessageBox.Yes:
                        self.status.setText("Partial export cancelled.")
                        return False
                    export_all(
                        self.database,
                        self.run_id,
                        self.db_path.parent,
                        self.topic_order,
                        title=self.source_stem.replace("_", " "),
                        reviewed_only=self.reviewed_only_check.isChecked(),
                        allow_incomplete=True,
                    )
            except Exception as exc:
                message = f"Changes were saved, but re-export failed: {exc}"
                self.status.setText(message)
                QMessageBox.warning(self, "Export failed", message)
                return False
            return True

        def update_review_progress(self) -> None:
            counts = self.database.review_counts(self.run_id)
            self.review_progress_label.setText(
                f"Reviewed {counts['reviewed']} / {counts['total']}"
            )

        def delete_current(self) -> None:
            if self.current_id is None:
                return
            snippet = self.question_edit.toPlainText().strip().replace("\n", " ")[:100]
            answer = QMessageBox.question(
                self,
                "Delete question",
                f"Move this question to trash? You can undo this action.\n\n{snippet}",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
            row = self.question_list.currentRow()
            question_id = self.current_id
            if not self.database.delete_question(question_id):
                self.status.setText("Question was already deleted or no longer exists.")
                self.reload_items()
                return
            self.database.refresh_run_counts(self.run_id)
            self.items_by_id.pop(question_id, None)
            self.current_id = None
            self.dirty = False
            self.last_deleted_id = question_id
            self.undo_button.setEnabled(True)
            exported = self.export_changes()
            self.reload_items()
            if self.question_list.count():
                self.question_list.setCurrentRow(
                    min(max(row, 0), self.question_list.count() - 1)
                )
            if exported:
                self.status.setText("Question moved to trash and exports updated.")
            else:
                self.status.setText("Question moved to trash, but re-export failed.")

        def undo_delete(self) -> None:
            if self.last_deleted_id is None:
                return
            question_id = self.last_deleted_id
            if not self.database.restore_question(question_id):
                self.status.setText("The deleted question could not be restored.")
                return
            self.database.refresh_run_counts(self.run_id)
            self.last_deleted_id = None
            self.undo_button.setEnabled(False)
            self.reload_items()
            self._select_id(question_id)
            exported = self.export_changes()
            if exported:
                self.status.setText("Question restored and exports updated.")
            else:
                self.status.setText("Question restored, but re-export failed.")

        def save_and_export(self) -> None:
            self.save_current(show_message=True, reexport=True)

        def mark_reviewed(self) -> None:
            self.reviewed_check.setChecked(True)
            self.save_current(show_message=True, reexport=True)

        def closeEvent(self, event: object) -> None:
            if self.dirty and self.current_id is not None:
                answer = QMessageBox.question(
                    self,
                    "Unsaved changes",
                    "Save changes before closing?",
                    QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                )
                if answer == QMessageBox.Cancel:
                    event.ignore()
                    return
                if answer == QMessageBox.Save:
                    if not self.save_current(show_message=True, reexport=True):
                        event.ignore()
                        return
            self.settings.setValue("review/geometry", self.saveGeometry())
            self.settings.setValue(
                "review/export_reviewed_only",
                self.reviewed_only_check.isChecked(),
            )
            self.settings.sync()
            self.database.close()
            event.accept()

    class ProfileBuilderDialog(QDialog):
        def __init__(self, parent: QWidget | None = None) -> None:
            super().__init__(parent)
            self.setWindowTitle("Add subject")
            self.resize(680, 580)
            self.created: Path | None = None

            layout = QVBoxLayout(self)
            form = QFormLayout()
            self.name_edit = QLineEdit()
            self.name_edit.setPlaceholderText("e.g. Reasoning, Marathi, Current Affairs")
            self.name_edit.textChanged.connect(self.update_slug)
            form.addRow("Subject name", self.name_edit)
            self.slug_label = QLabel("custom-subject")
            form.addRow("Profile ID", self.slug_label)
            self.description_edit = QLineEdit()
            self.description_edit.setPlaceholderText("Optional description")
            form.addRow("Description", self.description_edit)
            self.include_unmatched_check = QCheckBox("Keep unmatched questions")
            self.include_unmatched_check.setToolTip(
                "Store questions that match no topic under the fallback topic."
            )
            form.addRow("", self.include_unmatched_check)
            self.fallback_edit = QLineEdit("Other / Unclassified")
            form.addRow("Fallback topic", self.fallback_edit)
            layout.addLayout(form)

            layout.addWidget(QLabel("Topics and keywords"))
            self.topic_table = QTableWidget(0, 3)
            self.topic_table.setHorizontalHeaderLabels(
                ["Topic", "Keywords (comma separated)", "Needs digit"]
            )
            self.topic_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
            layout.addWidget(self.topic_table, 1)

            topic_actions = QHBoxLayout()
            add_topic = QPushButton("Add topic")
            add_topic.clicked.connect(lambda: self.add_topic_row())
            remove_topic = QPushButton("Remove selected")
            remove_topic.clicked.connect(self.remove_topics)
            topic_actions.addWidget(add_topic)
            topic_actions.addWidget(remove_topic)
            topic_actions.addStretch(1)
            layout.addLayout(topic_actions)

            buttons = QHBoxLayout()
            cancel = QPushButton("Cancel")
            cancel.clicked.connect(self.reject)
            save = QPushButton("Save subject")
            save.clicked.connect(self.save)
            buttons.addStretch(1)
            buttons.addWidget(cancel)
            buttons.addWidget(save)
            layout.addLayout(buttons)

            self.add_topic_row()

        def update_slug(self, *_: object) -> None:
            self.slug_label.setText(slugify(self.name_edit.text()))

        def add_topic_row(
            self,
            name: str = "",
            keywords: str = "",
            requires_digit: bool = False,
        ) -> None:
            row = self.topic_table.rowCount()
            self.topic_table.insertRow(row)
            self.topic_table.setItem(row, 0, QTableWidgetItem(name))
            self.topic_table.setItem(row, 1, QTableWidgetItem(keywords))
            digit = QTableWidgetItem("")
            digit.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            digit.setCheckState(Qt.Checked if requires_digit else Qt.Unchecked)
            self.topic_table.setItem(row, 2, digit)

        def remove_topics(self) -> None:
            rows = sorted(
                {index.row() for index in self.topic_table.selectedIndexes()},
                reverse=True,
            )
            for row in rows:
                self.topic_table.removeRow(row)

        def save(self) -> None:
            name = self.name_edit.text().strip()
            if not name:
                QMessageBox.warning(self, "Subject required", "Enter a subject name.")
                return

            topics: list[dict[str, object]] = []
            for row in range(self.topic_table.rowCount()):
                topic_item = self.topic_table.item(row, 0)
                keyword_item = self.topic_table.item(row, 1)
                topic = (topic_item.text() if topic_item else "").strip()
                keywords = (keyword_item.text() if keyword_item else "").strip()
                if not topic and not keywords:
                    continue
                if not topic or not keywords:
                    QMessageBox.warning(
                        self,
                        "Incomplete topic",
                        f"Row {row + 1} needs both a topic name and keywords.",
                    )
                    return
                digit_item = self.topic_table.item(row, 2)
                topics.append(
                    {
                        "name": topic,
                        "keywords": keywords,
                        "requires_digit": bool(
                            digit_item and digit_item.checkState() == Qt.Checked
                        ),
                    }
                )
            if not topics:
                QMessageBox.warning(
                    self,
                    "Topics required",
                    "Add at least one topic with keywords.",
                )
                return

            slug = slugify(name)
            path = user_profile_dir() / f"{slug}.yaml"
            if path.exists():
                answer = QMessageBox.question(
                    self,
                    "Replace subject",
                    f"A profile named '{slug}' already exists. Replace it?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    return
            try:
                self.created = write_keyword_profile(
                    path,
                    name=name,
                    description=self.description_edit.text(),
                    topics=topics,
                    include_unmatched=self.include_unmatched_check.isChecked(),
                    fallback_topic=self.fallback_edit.text(),
                )
            except Exception as exc:
                QMessageBox.critical(self, "Could not save subject", str(exc))
                return
            self.accept()

    class MainWindow(QMainWindow):
        def __init__(self, initial_pdf: Path | None = None) -> None:
            super().__init__()
            self.worker: PipelineWorker | None = None
            self.last_output: Path | None = None
            self.last_db: Path | None = None
            self.last_run_id: int | None = None
            self.settings = QSettings("dsk-dev-ai", "QuestionBankBuilder")
            self.recent_pdfs: list[str] = []
            self.incomplete_runs: list[dict[str, object]] = []
            self.setWindowTitle("Question Bank Builder")
            self.resize(860, 720)
            self.setAcceptDrops(True)

            database_menu = self.menuBar().addMenu("&Database")
            self.backup_action = database_menu.addAction("&Backup database…")
            self.backup_action.triggered.connect(self.backup_database)
            self.restore_action = database_menu.addAction(
                "&Restore database from backup…"
            )
            self.restore_action.triggered.connect(self.restore_database_backup)
            self.resume_action = database_menu.addAction(
                "&Resume failed or cancelled run…"
            )
            self.resume_action.triggered.connect(self.choose_resume)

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
            self.recent_button = QPushButton("Recent…")
            self.recent_button.setEnabled(False)
            self.recent_menu = QMenu(self)
            self.recent_button.setMenu(self.recent_menu)
            pdf_row = QHBoxLayout()
            pdf_row.addWidget(self.pdf_edit, 1)
            pdf_row.addWidget(browse_pdf)
            pdf_row.addWidget(self.recent_button)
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
            add_subject = QPushButton("Add…")
            add_subject.setToolTip("Create a custom keyword-based subject profile.")
            add_subject.clicked.connect(self.add_subject)
            profiles_folder = QPushButton("Folder")
            profiles_folder.setToolTip("Open the custom profiles folder.")
            profiles_folder.clicked.connect(self.open_profiles_folder)
            subject_row = QHBoxLayout()
            subject_row.addWidget(self.profile_combo, 1)
            subject_row.addWidget(add_subject)
            subject_row.addWidget(profiles_folder)
            form.addRow("Subject", subject_row)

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
            self.cancel_button = QPushButton("Cancel extraction")
            self.cancel_button.setEnabled(False)
            self.cancel_button.clicked.connect(self.cancel_extraction)
            self.review_button = QPushButton("Review questions")
            self.review_button.setEnabled(False)
            self.review_button.clicked.connect(self.open_review)
            self.open_button = QPushButton("Open output folder")
            self.open_button.setEnabled(False)
            self.open_button.clicked.connect(self.open_output)
            actions.addWidget(self.start_button)
            actions.addWidget(self.cancel_button)
            actions.addWidget(self.review_button)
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
            self.restore_settings()
            if initial_pdf:
                self.set_pdf(Path(initial_pdf))
            self.scan_incomplete_runs()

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

        def backup_database(self, *_: object) -> None:
            db_path = self.last_db
            if db_path is None or not db_path.is_file():
                name, _ = QFileDialog.getOpenFileName(
                    self,
                    "Choose database to back up",
                    self.output_edit.text().strip(),
                    "SQLite databases (*.sqlite *.db);;All files (*)",
                )
                if not name:
                    return
                db_path = Path(name)
            default_backup = db_path.with_name(f"{db_path.stem}.backup.sqlite")
            name, _ = QFileDialog.getSaveFileName(
                self,
                "Save verified database backup",
                str(default_backup),
                "SQLite databases (*.sqlite);;All files (*)",
            )
            if not name:
                return
            try:
                with Database(db_path) as database:
                    destination = database.backup(Path(name))
            except Exception as exc:
                QMessageBox.critical(self, "Backup failed", str(exc))
                return
            message = f"Verified backup created:\n{destination}"
            self.status.setText(f"Backup created: {destination.name}")
            QMessageBox.information(self, "Backup complete", message)

        def restore_database_backup(self, *_: object) -> None:
            backup_name, _ = QFileDialog.getOpenFileName(
                self,
                "Choose database backup",
                self.output_edit.text().strip(),
                "SQLite databases (*.sqlite *.db *.bak);;All files (*)",
            )
            if not backup_name:
                return
            output = Path(self.output_edit.text().strip() or Path.cwd() / "output")
            default_target = self.last_db or output / "project.sqlite"
            target_name, _ = QFileDialog.getSaveFileName(
                self,
                "Choose database to restore into",
                str(default_target),
                "SQLite databases (*.sqlite *.db);;All files (*)",
            )
            if not target_name:
                return
            target = Path(target_name)
            try:
                safety = restore_database(Path(backup_name), target)
            except Exception as exc:
                QMessageBox.critical(self, "Restore failed", str(exc))
                return
            self.last_db = target
            self.last_run_id = None
            try:
                with Database(target) as database:
                    latest = database.latest_run()
            except Exception as exc:
                self.review_button.setEnabled(False)
                self.status.setText("Database restored, but could not be reopened.")
                QMessageBox.critical(self, "Reopen failed", str(exc))
                return
            if latest is not None:
                self.last_run_id = int(latest["id"])
            self.review_button.setEnabled(self.last_run_id is not None)
            self.status.setText(f"Restored database: {target.name}")
            message = f"Restored database:\n{target}"
            if safety is not None:
                message += f"\n\nPrevious database preserved at:\n{safety}"
            QMessageBox.information(self, "Restore complete", message)

        def start(self) -> None:
            if self.worker and self.worker.isRunning():
                return
            source = Path(self.pdf_edit.text().strip()).expanduser()
            if not source.exists() or source.suffix.lower() != ".pdf":
                QMessageBox.warning(self, "PDF required", "Choose a valid PDF file first.")
                return
            missing = missing_tools(str(self.ocr_combo.currentData()))
            if missing:
                QMessageBox.critical(
                    self,
                    "Missing PDF tools",
                    "Required tools were not found: "
                    + ", ".join(missing)
                    + "\n\nInstall Poppler and Tesseract (with mar and eng data), "
                    "or place their binaries in the application folder.",
                )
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
            self.remember_pdf(source)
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
            self.cancel_button.setEnabled(True)
            self.review_button.setEnabled(False)
            self.open_button.setEnabled(False)
            self.worker = PipelineWorker(source, config)
            self._connect_worker(self.worker)
            self.worker.start()

        def _connect_worker(self, worker: PipelineWorker) -> None:
            worker.progress.connect(self.on_progress)
            worker.completed.connect(self.on_completed)
            worker.failed.connect(self.on_failed)
            worker.cancelled.connect(self.on_cancelled)
            worker.finished.connect(self.on_worker_finished)

        def on_worker_finished(self) -> None:
            worker = self.worker
            self.worker = None
            self.cancel_button.setEnabled(False)
            if worker is not None:
                worker.deleteLater()

        def cancel_extraction(self) -> None:
            if self.worker is not None and self.worker.isRunning():
                self.cancel_button.setEnabled(False)
                self.status.setText("Cancelling…")
                self.log.appendPlainText("Cancellation requested.")
                self.worker.cancel()

        def on_progress(self, stage: str, current: int, total: int, message: str) -> None:
            percent = int(current * 100 / total) if total else 0
            self.progress.setValue(percent)
            label = "OCR" if stage == "ocr" else "Extracting"
            self.status.setText(f"{label}: {message}")
            if current == 1 or current == total or current % 25 == 0:
                self.log.appendPlainText(f"[{label}] {message}")

        def on_completed(self, result: object) -> None:
            self.start_button.setEnabled(True)
            self.cancel_button.setEnabled(False)
            self.progress.setValue(100)
            self.status.setText(f"Finished: {result.question_count} questions.")
            self.last_output = Path(result.outputs["txt"]).parent
            self.last_db = Path(result.db_path)
            self.last_run_id = int(result.run_id)
            self.review_button.setEnabled(result.question_count > 0)
            self.open_button.setEnabled(True)
            self.log.appendPlainText(
                f"Done. {result.question_count} questions, {result.ocr_pages} OCR pages."
            )
            for kind, path in result.outputs.items():
                self.log.appendPlainText(f"{kind}: {path}")
            self.save_settings()
            QMessageBox.information(
                self,
                "Extraction complete",
                f"Extracted {result.question_count} questions.\n\n"
                f"Output folder:\n{self.last_output}",
            )

        def on_failed(self, message: str) -> None:
            self.start_button.setEnabled(True)
            self.cancel_button.setEnabled(False)
            worker = self.worker
            run_id = getattr(worker, "last_run_id", None)
            db_path = getattr(worker, "last_db_path", None)
            if run_id is not None and db_path:
                candidate = Path(db_path)
                if candidate.is_file():
                    self.last_db = candidate
                    self.last_run_id = int(run_id)
            self.review_button.setEnabled(
                self.last_db is not None and self.last_run_id is not None
            )
            self.open_button.setEnabled(self.last_output is not None)
            self.status.setText("Failed.")
            self.log.appendPlainText(f"Error: {message}")
            QMessageBox.critical(self, "Extraction failed", message)

        def on_cancelled(self, exc: object) -> None:
            self.start_button.setEnabled(True)
            self.cancel_button.setEnabled(False)
            run_id = getattr(exc, "run_id", None)
            db_path = getattr(exc, "db_path", None)
            if run_id is not None and db_path:
                candidate = Path(db_path)
                if candidate.is_file():
                    self.last_db = candidate
                    self.last_run_id = int(run_id)
                    self.review_button.setEnabled(True)
            self.status.setText("Cancelled.")
            message = str(exc) or "Run cancelled."
            self.log.appendPlainText(f"Cancelled: {message}")

        def start_resume(self, db_path: Path, run_id: int) -> bool:
            if self.worker is not None and self.worker.isRunning():
                return False
            database_path = Path(db_path).expanduser()
            if not database_path.is_file():
                QMessageBox.warning(
                    self, "Database required", "Choose an existing project database."
                )
                return False
            self.log.clear()
            self.progress.setValue(0)
            self.status.setText(f"Resuming run {run_id}…")
            self.start_button.setEnabled(False)
            self.cancel_button.setEnabled(True)
            self.review_button.setEnabled(False)
            self.open_button.setEnabled(False)
            self.worker = PipelineWorker(
                None,
                None,
                resume_db=database_path,
                resume_run_id=run_id,
            )
            self._connect_worker(self.worker)
            self.worker.start()
            return True

        def choose_resume(self) -> None:
            default_db = self.last_db
            if default_db is None:
                candidate = Path(
                    self.output_edit.text().strip() or Path.cwd() / "output"
                ) / "project.sqlite"
                if candidate.is_file():
                    default_db = candidate
            db_path = default_db
            if db_path is None or not db_path.is_file():
                name, _ = QFileDialog.getOpenFileName(
                    self,
                    "Choose project database",
                    self.output_edit.text().strip(),
                    "SQLite databases (*.sqlite *.db);;All files (*)",
                )
                if not name:
                    return
                db_path = Path(name)
            try:
                with Database(db_path) as database:
                    runs = [
                        run
                        for run in database.list_incomplete_runs()
                        if run.get("status") in {"failed", "cancelled"}
                    ]
            except Exception as exc:
                QMessageBox.critical(self, "Could not inspect database", str(exc))
                return
            if not runs:
                QMessageBox.information(
                    self,
                    "No incomplete runs",
                    "No failed or cancelled runs were found in this database.",
                )
                return
            labels = [
                f"Run {run['id']} — {run['status']} — {run['source_file']}"
                for run in runs
            ]
            choice, accepted = QInputDialog.getItem(
                self,
                "Resume run",
                "Select an incomplete run:",
                labels,
                0,
                False,
            )
            if not accepted or not choice:
                return
            index = labels.index(choice)
            run_id = int(runs[index]["id"])
            self.last_db = db_path
            self.start_resume(db_path, run_id)

        def scan_incomplete_runs(self, db_path: Path | None = None) -> list[dict[str, object]]:
            candidate = db_path or self.last_db
            if candidate is None:
                path = Path(self.output_edit.text().strip() or Path.cwd() / "output")
                maybe = path / "project.sqlite"
                if maybe.is_file():
                    candidate = maybe
            if candidate is None or not Path(candidate).is_file():
                self.incomplete_runs = []
                return []
            try:
                with Database(candidate) as database:
                    recovered = list(database.recovered_runs)
                    incomplete = database.list_incomplete_runs()
            except Exception as exc:
                self.log.appendPlainText(f"Could not inspect recoverable runs: {exc}")
                self.incomplete_runs = []
                return []
            self.incomplete_runs = incomplete
            if recovered:
                run_ids = ", ".join(str(run["id"]) for run in recovered)
                self.status.setText(
                    f"Recovered unfinished run(s): {run_ids}. Open Database to resume."
                )
                self.log.appendPlainText(
                    f"Unfinished run(s) recovered after an interrupted process: {run_ids}"
                )
                for run in recovered:
                    self.log.appendPlainText(
                        f"Run {run['id']}: {run.get('recovery_reason') or ''}"
                    )
            return incomplete

        def reload_profiles(self, select_name: str | None = None) -> None:
            current = select_name or self.profile_combo.currentData()
            self.profiles = {info.name: info for info in discover_profiles()}
            self.profile_combo.blockSignals(True)
            self.profile_combo.clear()
            for info in self.profiles.values():
                self.profile_combo.addItem(info.label, info.name)
            self.profile_combo.blockSignals(False)
            index = self.profile_combo.findData(current)
            self.profile_combo.setCurrentIndex(index if index >= 0 else 0)
            self.on_profile_changed()

        def add_subject(self) -> None:
            dialog = ProfileBuilderDialog(self)
            if dialog.exec() == QDialog.Accepted and dialog.created is not None:
                self.reload_profiles(dialog.created.stem)
                self.status.setText(f"Added subject: {dialog.created.stem}")

        def open_profiles_folder(self) -> None:
            path = user_profile_dir()
            path.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

        def restore_settings(self) -> None:
            geometry = self.settings.value("window/geometry")
            if geometry:
                self.restoreGeometry(geometry)

            pdf_path = str(self.settings.value("last/pdf", "") or "")
            output = str(self.settings.value("last/output", "") or "")
            last_db = str(self.settings.value("last/db", "") or "")
            if last_db and Path(last_db).is_file():
                self.last_db = Path(last_db)
            if pdf_path and Path(pdf_path).exists():
                self.pdf_edit.setText(pdf_path)
            if output:
                self.output_edit.setText(output)

            profile = str(self.settings.value("last/profile", "") or "")
            if profile:
                index = self.profile_combo.findData(profile)
                if index >= 0:
                    self.profile_combo.setCurrentIndex(index)
            ocr_mode = str(self.settings.value("last/ocr_mode", "auto") or "auto")
            ocr_index = self.ocr_combo.findData(ocr_mode)
            if ocr_index >= 0:
                self.ocr_combo.setCurrentIndex(ocr_index)
            self.pages_edit.setText(str(self.settings.value("last/page_range", "") or ""))

            all_topics = bool(self.settings.value("last/all_topics", True, type=bool))
            self.all_topics_check.setChecked(all_topics)
            saved_topics = self.settings.value("last/topics", []) or []
            if isinstance(saved_topics, str):
                saved_topics = [saved_topics]
            selected = {str(topic) for topic in saved_topics}
            if not all_topics and selected:
                for index in range(self.topics_list.count()):
                    item = self.topics_list.item(index)
                    item.setCheckState(
                        Qt.Checked if item.text() in selected else Qt.Unchecked
                    )

            recent = self.settings.value("recent/pdf", []) or []
            if isinstance(recent, str):
                recent = [recent]
            self.recent_pdfs = [str(path) for path in recent if Path(str(path)).exists()][:10]
            self.refresh_recent_menu()

        def save_settings(self) -> None:
            self.settings.setValue("window/geometry", self.saveGeometry())
            self.settings.setValue("last/pdf", self.pdf_edit.text().strip())
            self.settings.setValue("last/output", self.output_edit.text().strip())
            self.settings.setValue("last/profile", self.profile_combo.currentData() or "")
            self.settings.setValue("last/ocr_mode", self.ocr_combo.currentData() or "auto")
            self.settings.setValue("last/page_range", self.pages_edit.text().strip())
            all_topics = self.all_topics_check.isChecked()
            self.settings.setValue("last/all_topics", all_topics)
            if all_topics:
                topics: list[str] = []
            else:
                topics = [
                    self.topics_list.item(index).text()
                    for index in range(self.topics_list.count())
                    if self.topics_list.item(index).checkState() == Qt.Checked
                ]
            self.settings.setValue("last/topics", topics)
            self.settings.setValue("recent/pdf", self.recent_pdfs[:10])
            if self.last_db is not None:
                self.settings.setValue("last/db", str(self.last_db))
            else:
                self.settings.remove("last/db")
            self.settings.sync()

        def remember_pdf(self, path: Path) -> None:
            value = str(path.expanduser().resolve())
            if value in self.recent_pdfs:
                self.recent_pdfs.remove(value)
            self.recent_pdfs.insert(0, value)
            self.recent_pdfs = self.recent_pdfs[:10]
            self.settings.setValue("recent/pdf", self.recent_pdfs)
            self.settings.sync()
            self.refresh_recent_menu()

        def refresh_recent_menu(self) -> None:
            self.recent_menu.clear()
            for path in self.recent_pdfs:
                action = self.recent_menu.addAction(Path(path).name)
                action.setToolTip(path)
                action.triggered.connect(
                    lambda checked=False, selected=path: self.open_recent(selected)
                )
            if self.recent_pdfs:
                self.recent_menu.addSeparator()
                clear_action = self.recent_menu.addAction("Clear recent")
                clear_action.triggered.connect(self.clear_recent)
            self.recent_button.setEnabled(bool(self.recent_pdfs))

        def open_recent(self, path: str) -> None:
            source = Path(path)
            if not source.exists():
                self.recent_pdfs = [item for item in self.recent_pdfs if item != path]
                self.refresh_recent_menu()
                return
            self.pdf_edit.setText(str(source))
            self.output_edit.setText(str(source.parent / f"{source.stem}_output"))

        def clear_recent(self) -> None:
            self.recent_pdfs = []
            self.settings.setValue("recent/pdf", [])
            self.settings.sync()
            self.refresh_recent_menu()

        def closeEvent(self, event: object) -> None:
            if self.worker and self.worker.isRunning():
                answer = QMessageBox.question(
                    self,
                    "Extraction running",
                    "Cancel the current extraction and close?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    event.ignore()
                    return
                self.status.setText("Cancelling before close…")
                self.worker.cancel("Cancelled while closing the application.")
                if not self.worker.wait(5000):
                    QMessageBox.warning(
                        self,
                        "Still stopping",
                        "The extraction is still stopping. Try closing again shortly.",
                    )
                    event.ignore()
                    return
            self.save_settings()
            event.accept()

        def open_review(self) -> None:
            if not self.last_db or self.last_run_id is None:
                return
            try:
                window = ReviewWindow(self.last_db, self.last_run_id, self)
                window.exec()
            except Exception as exc:
                QMessageBox.critical(self, "Review failed", str(exc))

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

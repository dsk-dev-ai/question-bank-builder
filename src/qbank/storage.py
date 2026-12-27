from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import PageText, Question

SCHEMA_VERSION = 3
DEFAULT_BUSY_TIMEOUT_MS = 5000


class StorageError(RuntimeError):
    pass


class DatabaseError(StorageError):
    pass


class DatabaseCorruptionError(DatabaseError):
    pass


class DatabaseMigrationError(DatabaseError):
    pass


class DatabaseBackupError(DatabaseError):
    pass


class DatabaseRestoreError(DatabaseError):
    pass


class DatabaseBusyError(DatabaseError):
    pass


class InvalidRunTransitionError(DatabaseError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _file_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _unique_path(path: Path) -> Path:
    if not path.exists() and not path.is_symlink():
        return path
    for index in range(1, 10000):
        candidate = path.with_name(f"{path.name}.{index}")
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
    raise DatabaseBackupError(f"Could not find an available file name for {path}.")


def _remove_database_files(path: Path) -> None:
    for candidate in (
        path,
        Path(f"{path}-wal"),
        Path(f"{path}-shm"),
        Path(f"{path}-journal"),
    ):
        try:
            candidate.unlink()
        except FileNotFoundError:
            pass


def _fsync_file(path: Path) -> None:
    with path.open("rb") as handle:
        os.fsync(handle.fileno())


def _translate_sqlite_error(
    exc: sqlite3.Error,
    path: Path,
    action: str,
) -> DatabaseError:
    message = str(exc)
    lower = message.lower()
    if isinstance(exc, sqlite3.OperationalError) and (
        "locked" in lower or "busy" in lower
    ):
        return DatabaseBusyError(
            f"Database is busy while {action}: {path}. "
            "Close other instances or wait for the active operation and retry. "
            f"({message})"
        )
    if any(
        marker in lower
        for marker in (
            "not a database",
            "malformed",
            "corrupt",
            "encrypted",
            "file is encrypted",
            "database disk image",
        )
    ):
        return DatabaseCorruptionError(
            f"Database appears corrupt or unreadable while {action}: {path}. "
            "The database was not overwritten; restore a verified backup. "
            f"({message})"
        )
    return DatabaseError(f"SQLite error while {action}: {path}: {message}")


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _ensure_column(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    definition: str,
) -> None:
    if column not in _table_columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _migration_1(conn: sqlite3.Connection) -> None:
    conn.execute(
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
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pages (
            run_id INTEGER NOT NULL,
            page_no INTEGER NOT NULL,
            source TEXT NOT NULL,
            raw_text TEXT NOT NULL,
            cleaned_text TEXT NOT NULL,
            PRIMARY KEY (run_id, page_no),
            FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        """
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
        )
        """
    )
    _ensure_column(conn, "questions", "reviewed", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "questions", "reviewed_at", "TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_questions_run_topic "
        "ON questions (run_id, topic, id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_questions_run_reviewed "
        "ON questions (run_id, reviewed, id)"
    )


def _migration_2(conn: sqlite3.Connection) -> None:
    _ensure_column(conn, "questions", "deleted_at", "TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_questions_run_deleted "
        "ON questions (run_id, deleted_at, id)"
    )


def _migration_3(conn: sqlite3.Connection) -> None:
    run_columns = {
        "status": "TEXT NOT NULL DEFAULT 'running'",
        "source_hash": "TEXT",
        "source_size": "INTEGER",
        "config_json": "TEXT",
        "config_hash": "TEXT",
        "checkpoint_page": "INTEGER NOT NULL DEFAULT 0",
        "processed_pages": "INTEGER NOT NULL DEFAULT 0",
        "error_stage": "TEXT",
        "error_message": "TEXT",
        "cancellation_reason": "TEXT",
        "recovery_reason": "TEXT",
        "recovered_at": "TEXT",
        "resume_count": "INTEGER NOT NULL DEFAULT 0",
    }
    for column, definition in run_columns.items():
        _ensure_column(conn, "runs", column, definition)
    page_columns = {
        "question_count": "INTEGER NOT NULL DEFAULT 0",
        "skipped_blocks": "INTEGER NOT NULL DEFAULT 0",
        "duplicate_count": "INTEGER NOT NULL DEFAULT 0",
    }
    for column, definition in page_columns.items():
        _ensure_column(conn, "pages", column, definition)
    conn.execute(
        """
        UPDATE runs
           SET status = CASE
                   WHEN finished_at IS NOT NULL AND finished_at <> '' THEN 'completed'
                   ELSE 'running'
               END
         WHERE status IS NULL OR status = ''
            OR (status = 'running' AND finished_at IS NOT NULL AND finished_at <> '')
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_runs_status ON runs (status, id)"
    )


MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    1: _migration_1,
    2: _migration_2,
    3: _migration_3,
}


def _inspect_database_file(
    path: Path,
    *,
    full: bool = True,
) -> tuple[list[str], int]:
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(path, timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000)
        conn.execute(f"PRAGMA busy_timeout = {DEFAULT_BUSY_TIMEOUT_MS}")
        pragma = "integrity_check" if full else "quick_check"
        rows = conn.execute(f"PRAGMA {pragma}").fetchall()
        issues = [str(row[0]) for row in rows]
        version_row = conn.execute("PRAGMA user_version").fetchone()
        version = int(version_row[0]) if version_row else 0
        return issues, version
    except sqlite3.Error as exc:
        raise _translate_sqlite_error(exc, path, "checking database integrity") from exc
    finally:
        if conn is not None:
            conn.close()


def _copy_connection_to_file(
    source: sqlite3.Connection,
    destination: Path,
) -> tuple[list[str], int]:
    target: sqlite3.Connection | None = None
    try:
        target = sqlite3.connect(destination, timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000)
        target.execute(f"PRAGMA busy_timeout = {DEFAULT_BUSY_TIMEOUT_MS}")
        source.backup(target)
        target.execute("PRAGMA journal_mode = DELETE")
        issues = [
            str(row[0]) for row in target.execute("PRAGMA integrity_check").fetchall()
        ]
        version_row = target.execute("PRAGMA user_version").fetchone()
        version = int(version_row[0]) if version_row else 0
        return issues, version
    finally:
        if target is not None:
            target.close()


def _copy_database_file(source_path: Path, destination: Path) -> tuple[list[str], int]:
    source: sqlite3.Connection | None = None
    try:
        source = sqlite3.connect(source_path, timeout=DEFAULT_BUSY_TIMEOUT_MS / 1000)
        source.execute(f"PRAGMA busy_timeout = {DEFAULT_BUSY_TIMEOUT_MS}")
        return _copy_connection_to_file(source, destination)
    finally:
        if source is not None:
            source.close()


def check_database(path: str | Path) -> dict[str, Any]:
    db_path = Path(path).expanduser()
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    if not db_path.is_file():
        raise DatabaseError(f"Database path is not a file: {db_path}")
    issues, version = _inspect_database_file(db_path, full=True)
    if issues != ["ok"]:
        raise DatabaseCorruptionError(
            f"Database integrity check failed for {db_path}: "
            + "; ".join(issues[:5])
        )
    if version > SCHEMA_VERSION:
        raise DatabaseMigrationError(
            f"Database {db_path} uses schema version {version}, "
            f"but this build supports up to version {SCHEMA_VERSION}."
        )
    return {
        "path": str(db_path),
        "schema_version": version,
        "integrity": "ok",
    }


def _ensure_restore_target_available(target: Path) -> None:
    if not target.exists():
        return
    if not target.is_file():
        raise DatabaseRestoreError(f"Restore target is not a file: {target}")
    if target.stat().st_size == 0:
        return
    probe: sqlite3.Connection | None = None
    try:
        probe = sqlite3.connect(target, timeout=0)
        probe.execute("PRAGMA busy_timeout = 0")
        probe.execute("BEGIN IMMEDIATE")
        probe.rollback()
    except sqlite3.Error as exc:
        lower = str(exc).lower()
        if "locked" in lower or "busy" in lower:
            raise DatabaseBusyError(
                f"Database is busy while preparing to restore {target}. "
                "Close all connections and retry."
            ) from exc
    finally:
        if probe is not None:
            probe.close()


def restore_database(
    backup_path: str | Path,
    target_path: str | Path,
) -> Path | None:
    backup = Path(backup_path).expanduser()
    target = Path(target_path).expanduser()
    if not backup.exists():
        raise DatabaseRestoreError(f"Backup not found: {backup}")
    if not backup.is_file():
        raise DatabaseRestoreError(f"Backup path is not a file: {backup}")
    if backup.resolve() == target.resolve():
        raise DatabaseRestoreError("Backup and restore target must be different files.")

    issues, version = _inspect_database_file(backup, full=True)
    if issues != ["ok"]:
        raise DatabaseRestoreError(
            f"Backup failed integrity check: {backup}: " + "; ".join(issues[:5])
        )
    if version > SCHEMA_VERSION:
        raise DatabaseRestoreError(
            f"Backup {backup} uses unsupported schema version {version}."
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    _ensure_restore_target_available(target)
    target_existed = target.exists()
    sidecar_suffixes = ("-wal", "-shm", "-journal")
    existing_sidecars = [
        Path(f"{target}{suffix}")
        for suffix in sidecar_suffixes
        if Path(f"{target}{suffix}").exists()
    ]
    if not target_existed and existing_sidecars:
        raise DatabaseRestoreError(
            f"Cannot restore to {target}: SQLite sidecar files exist without the database. "
            "Recover or move them first."
        )

    stamp = _file_timestamp()
    temp = _unique_path(target.with_name(f".{target.name}.restore-{stamp}.tmp"))
    safety: Path | None = None
    moved: list[tuple[Path, Path]] = []
    try:
        copy_issues, copy_version = _copy_database_file(backup, temp)
        if copy_issues != ["ok"]:
            raise DatabaseRestoreError(
                f"Backup copy failed integrity check: {'; '.join(copy_issues[:5])}"
            )
        if copy_version != version:
            raise DatabaseRestoreError("Backup copy schema version did not match the source.")
        _fsync_file(temp)

        if target_existed:
            safety = _unique_path(
                target.with_name(
                    f"{target.stem}.pre-restore-{stamp}{target.suffix}"
                )
            )
            os.replace(target, safety)
            moved.append((target, safety))
            for suffix in sidecar_suffixes:
                sidecar = Path(f"{target}{suffix}")
                if sidecar.exists():
                    moved_sidecar = Path(f"{safety}{suffix}")
                    os.replace(sidecar, moved_sidecar)
                    moved.append((sidecar, moved_sidecar))

        os.replace(temp, target)
        return safety
    except Exception as exc:
        rollback_error: Exception | None = None
        for original, saved in reversed(moved):
            try:
                os.replace(saved, original)
            except OSError as rollback_exc:
                rollback_error = rollback_exc
        _remove_database_files(temp)
        if rollback_error is not None:
            raise DatabaseRestoreError(
                f"Restore failed and rollback was incomplete. Safety copy: {safety}. "
                f"Original error: {exc}; rollback error: {rollback_error}"
            ) from exc
        if isinstance(exc, (DatabaseRestoreError, DatabaseBusyError)):
            raise
        if isinstance(exc, sqlite3.Error):
            translated = _translate_sqlite_error(exc, backup, "restoring backup")
            if isinstance(translated, DatabaseBusyError):
                raise translated from exc
            raise DatabaseRestoreError(str(translated)) from exc
        raise DatabaseRestoreError(f"Could not restore {target} from {backup}: {exc}") from exc


class Database:
    def __init__(
        self,
        path: str | Path,
        *,
        busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    ):
        if busy_timeout_ms < 0:
            raise ValueError("busy_timeout_ms must be zero or greater.")
        self.path = Path(path).expanduser()
        if self.path.exists() and not self.path.is_file():
            raise DatabaseError(f"Database path is not a file: {self.path}")
        existed = (
            self.path.exists() and self.path.stat().st_size > 0
        )
        self.busy_timeout_ms = int(busy_timeout_ms)
        self.migration_backup: Path | None = None
        self.recovered_runs: list[dict[str, Any]] = []
        self._run_locks: dict[int, Any] = {}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.conn = sqlite3.connect(
                self.path,
                timeout=self.busy_timeout_ms / 1000,
            )
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(
                exc, self.path, "opening database"
            ) from exc
        self.conn.row_factory = sqlite3.Row
        try:
            self._configure_connection()
            self._verify_quick()
            self._prepare_schema(existing=existed)
            self.recovered_runs = self.recover_unfinished_runs()
        except Exception:
            self._release_all_run_locks()
            self.conn.close()
            raise

    def _configure_connection(self) -> None:
        try:
            self.conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
            self.conn.execute("PRAGMA foreign_keys = ON")
            row = self.conn.execute("PRAGMA foreign_keys").fetchone()
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(
                exc, self.path, "configuring database"
            ) from exc
        if not row or int(row[0]) != 1:
            raise DatabaseError(
                f"Could not enable foreign-key enforcement for {self.path}."
            )

    def _enable_wal(self) -> None:
        try:
            self.conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(
                exc, self.path, "enabling WAL mode"
            ) from exc

    def _pragma_issues(self, pragma: str) -> list[str]:
        rows = self._fetchall(f"PRAGMA {pragma}", action="checking database integrity")
        return [str(row[0]) for row in rows]

    def _verify_quick(self) -> None:
        issues = self._pragma_issues("quick_check")
        if issues != ["ok"]:
            raise DatabaseCorruptionError(
                f"Database failed quick integrity check: {self.path}: "
                + "; ".join(issues[:5])
                + ". The file was not overwritten; restore a verified backup."
            )

    def integrity_check(self) -> list[str]:
        return self._pragma_issues("integrity_check")

    def verify_integrity(self) -> None:
        issues = self.integrity_check()
        if issues != ["ok"]:
            raise DatabaseCorruptionError(
                f"Database integrity check failed: {self.path}: "
                + "; ".join(issues[:5])
            )

    def _schema_version(self) -> int:
        row = self._fetchone("PRAGMA user_version", action="reading schema version")
        return int(row[0]) if row else 0

    @property
    def schema_version(self) -> int:
        return self._schema_version()

    def _prepare_schema(self, *, existing: bool) -> None:
        version = self._schema_version()
        if version > SCHEMA_VERSION:
            raise DatabaseMigrationError(
                f"Database {self.path} uses schema version {version}, "
                f"but this build supports up to version {SCHEMA_VERSION}. "
                "Use a newer application version or restore an older backup."
            )
        if version == SCHEMA_VERSION:
            self._enable_wal()
            return

        if existing:
            self.migration_backup = self.backup(label="pre-migration")
        start_version = version
        try:
            self._execute("BEGIN IMMEDIATE", action="starting schema migration")
            version = self._schema_version()
            if version > SCHEMA_VERSION:
                raise DatabaseMigrationError(
                    f"Database schema version {version} is newer than supported."
                )
            while version < SCHEMA_VERSION:
                target = version + 1
                migration = MIGRATIONS.get(target)
                if migration is None:
                    raise DatabaseMigrationError(
                        f"No migration is registered for schema version {target}."
                    )
                migration(self.conn)
                self.conn.execute(f"PRAGMA user_version = {target}")
                version = target
            self.conn.commit()
        except Exception as exc:
            try:
                self.conn.rollback()
            except sqlite3.Error:
                pass
            backup_note = (
                f" Pre-migration backup: {self.migration_backup}."
                if self.migration_backup is not None
                else ""
            )
            if isinstance(exc, DatabaseBusyError):
                raise DatabaseBusyError(f"{exc}{backup_note}") from exc
            if isinstance(exc, DatabaseCorruptionError):
                raise
            if isinstance(exc, DatabaseMigrationError):
                raise DatabaseMigrationError(f"{exc}{backup_note}") from exc
            raise DatabaseMigrationError(
                f"Database migration from schema version {start_version} to "
                f"{SCHEMA_VERSION} failed and was rolled back.{backup_note}"
            ) from exc

        self._enable_wal()
        self._verify_quick()

    def _execute(
        self,
        sql: str,
        params: Iterable[Any] = (),
        *,
        action: str = "updating database",
    ) -> sqlite3.Cursor:
        try:
            return self.conn.execute(sql, tuple(params))
        except sqlite3.IntegrityError:
            raise
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc, self.path, action) from exc

    def _fetchone(
        self,
        sql: str,
        params: Iterable[Any] = (),
        *,
        action: str = "reading database",
    ) -> sqlite3.Row | None:
        try:
            return self.conn.execute(sql, tuple(params)).fetchone()
        except sqlite3.IntegrityError:
            raise
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc, self.path, action) from exc

    def _fetchall(
        self,
        sql: str,
        params: Iterable[Any] = (),
        *,
        action: str = "reading database",
    ) -> list[sqlite3.Row]:
        try:
            return self.conn.execute(sql, tuple(params)).fetchall()
        except sqlite3.IntegrityError:
            raise
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc, self.path, action) from exc

    def _commit(self, *, action: str = "committing database changes") -> None:
        try:
            self.conn.commit()
        except sqlite3.Error as exc:
            raise _translate_sqlite_error(exc, self.path, action) from exc

    def _default_backup_path(self, label: str) -> Path:
        suffix = self.path.suffix or ".sqlite"
        stem = self.path.stem if self.path.suffix else self.path.name
        return _unique_path(
            self.path.with_name(f"{stem}.{label}-{_file_timestamp()}{suffix}")
        )

    def backup(
        self,
        destination: str | Path | None = None,
        *,
        label: str = "backup",
    ) -> Path:
        safe_label = "".join(
            character if character.isalnum() or character in "-_" else "-"
            for character in label
        ).strip("-") or "backup"
        if destination is None:
            dest = self._default_backup_path(safe_label)
        else:
            dest = Path(destination).expanduser()
        if dest.resolve() == self.path.resolve():
            raise DatabaseBackupError("Backup destination must differ from the database.")
        if dest.exists() or dest.is_symlink():
            raise DatabaseBackupError(
                f"Backup destination already exists and will not be overwritten: {dest}"
            )
        if dest.is_dir():
            raise DatabaseBackupError(f"Backup destination is a directory: {dest}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        temp = _unique_path(
            dest.with_name(f".{dest.name}.tmp-{os.getpid()}-{_file_timestamp()}")
        )
        try:
            issues, version = _copy_connection_to_file(self.conn, temp)
            if issues != ["ok"]:
                raise DatabaseBackupError(
                    f"Backup failed integrity check: {'; '.join(issues[:5])}"
                )
            source_version = self._schema_version()
            if version != source_version:
                raise DatabaseBackupError(
                    "Backup schema version did not match the source database."
                )
            _fsync_file(temp)
            os.replace(temp, dest)
        except (DatabaseBackupError, DatabaseBusyError, DatabaseCorruptionError):
            _remove_database_files(temp)
            raise
        except (sqlite3.Error, OSError) as exc:
            _remove_database_files(temp)
            if isinstance(exc, sqlite3.Error):
                translated = _translate_sqlite_error(
                    exc, self.path, "creating backup"
                )
                if isinstance(
                    translated,
                    (DatabaseBusyError, DatabaseCorruptionError),
                ):
                    raise translated from exc
                raise DatabaseBackupError(str(translated)) from exc
            raise DatabaseBackupError(
                f"Could not write backup {dest}: {exc}"
            ) from exc
        return dest

    @staticmethod
    def restore(
        backup_path: str | Path,
        target_path: str | Path,
    ) -> Path | None:
        return restore_database(backup_path, target_path)

    def _run_lock_path(self, run_id: int) -> Path:
        return self.path.with_name(f".{self.path.name}.run-{run_id}.lock")

    @staticmethod
    def _try_acquire_file_lock(handle: Any) -> bool:
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    @staticmethod
    def _release_file_lock(handle: Any) -> None:
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass

    def _open_lock_handle(self, run_id: int) -> Any:
        lock_path = self._run_lock_path(run_id)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = lock_path.open("a+", encoding="utf-8")
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write("0")
            handle.flush()
        return handle

    def _acquire_run_lock(self, run_id: int) -> bool:
        if run_id in self._run_locks:
            return True
        try:
            handle = self._open_lock_handle(run_id)
        except OSError as exc:
            raise DatabaseError(
                f"Could not create a run activity lock for run {run_id}: {exc}"
            ) from exc
        if not self._try_acquire_file_lock(handle):
            handle.close()
            return False
        self._run_locks[run_id] = handle
        return True

    def _release_run_lock(self, run_id: int) -> bool:
        handle = self._run_locks.pop(run_id, None)
        if handle is None:
            return False
        self._release_file_lock(handle)
        try:
            handle.close()
        except OSError:
            pass
        return True

    def _release_all_run_locks(self) -> None:
        for run_id in list(self._run_locks):
            self._release_run_lock(run_id)

    def _run_status(self, run_id: int) -> str:
        row = self._fetchone(
            "SELECT status FROM runs WHERE id = ?",
            (run_id,),
            action="reading extraction run status",
        )
        if row is None:
            raise DatabaseError(f"Run {run_id} was not found.")
        return str(row["status"])

    def _transition_run(
        self,
        run_id: int,
        *,
        from_statuses: tuple[str, ...],
        updates: dict[str, Any],
        action: str,
    ) -> None:
        current = self._run_status(run_id)
        if current not in from_statuses:
            allowed = ", ".join(from_statuses)
            raise InvalidRunTransitionError(
                f"Illegal run transition for run {run_id}: cannot move from "
                f"'{current}' to '{updates.get('status', current)}' (allowed from: {allowed})."
            )
        assignments = ", ".join(f"{column} = ?" for column in updates)
        values = list(updates.values()) + [run_id, current]
        cursor = self._execute(
            f"UPDATE runs SET {assignments} WHERE id = ? AND status = ?",
            values,
            action=action,
        )
        if cursor.rowcount != 1:
            self.conn.rollback()
            raise InvalidRunTransitionError(
                f"Run {run_id} changed state while attempting to {action}."
            )
        self._commit(action=action)

    def recover_unfinished_runs(
        self,
        *,
        reason: str = (
            "Unfinished run detected after its previous process ended. "
            "Partial data was preserved for inspection or safe resume."
        ),
    ) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM runs WHERE status = 'running' ORDER BY id",
            action="finding unfinished runs",
        )
        recovered: list[dict[str, Any]] = []
        for row in rows:
            run_id = int(row["id"])
            if run_id in self._run_locks:
                continue
            try:
                probe = self._open_lock_handle(run_id)
            except OSError:
                continue
            locked = False
            try:
                if not self._try_acquire_file_lock(probe):
                    continue
                locked = True
                now = utc_now()
                cursor = self._execute(
                    """
                    UPDATE runs
                       SET status = 'failed',
                           finished_at = COALESCE(finished_at, ?),
                           error_stage = 'interrupted',
                           error_message = ?,
                           recovery_reason = COALESCE(recovery_reason, ?),
                           recovered_at = COALESCE(recovered_at, ?)
                     WHERE id = ? AND status = 'running'
                    """,
                    (
                        now,
                        "Run ended unexpectedly before reaching a terminal state.",
                        reason,
                        now,
                        run_id,
                    ),
                    action="recovering interrupted run",
                )
                if cursor.rowcount == 1:
                    self._commit(action="recovering interrupted run")
                    recovered_run = self.get_run(run_id)
                    if recovered_run is not None:
                        recovered.append(recovered_run)
                else:
                    self.conn.rollback()
            finally:
                if locked:
                    self._release_file_lock(probe)
                try:
                    probe.close()
                except OSError:
                    pass
        return recovered

    def find_unfinished_runs(self) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM runs WHERE status = 'running' ORDER BY id",
            action="finding unfinished runs",
        )
        return [dict(row) for row in rows]

    def list_incomplete_runs(self) -> list[dict[str, Any]]:
        rows = self._fetchall(
            """
            SELECT *
              FROM runs
             WHERE status IN ('running', 'failed', 'cancelled')
             ORDER BY id DESC
            """,
            action="listing incomplete runs",
        )
        return [dict(row) for row in rows]

    def create_run(
        self,
        source_file: str,
        profile: str,
        *,
        source_hash: str | None = None,
        source_size: int | None = None,
        config_json: str | None = None,
        config_hash: str | None = None,
    ) -> int:
        cursor = self._execute(
            """
            INSERT INTO runs
                (source_file, profile, started_at, status, source_hash,
                 source_size, config_json, config_hash)
            VALUES (?, ?, ?, 'running', ?, ?, ?, ?)
            """,
            (
                source_file,
                profile,
                utc_now(),
                source_hash,
                source_size,
                config_json,
                config_hash,
            ),
            action="creating extraction run",
        )
        run_id = int(cursor.lastrowid)
        self._commit(action="saving extraction run")
        try:
            acquired = self._acquire_run_lock(run_id)
        except Exception:
            self._execute(
                """
                UPDATE runs
                   SET status = 'failed', finished_at = ?, error_stage = 'database',
                       error_message = ?
                 WHERE id = ? AND status = 'running'
                """,
                (utc_now(), "Could not acquire the run activity lock.", run_id),
                action="failing extraction run",
            )
            self._commit(action="failing extraction run")
            raise
        if not acquired:
            self._execute(
                """
                UPDATE runs
                   SET status = 'failed', finished_at = ?, error_stage = 'database',
                       error_message = ?
                 WHERE id = ? AND status = 'running'
                """,
                (utc_now(), "Run is already active in another process.", run_id),
                action="failing extraction run",
            )
            self._commit(action="failing extraction run")
            raise DatabaseError(f"Run {run_id} is already active in another process.")
        return run_id

    def set_run_total_pages(self, run_id: int, total_pages: int) -> None:
        self._transition_run(
            run_id,
            from_statuses=("running",),
            updates={"total_pages": int(total_pages)},
            action="recording total page count",
        )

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
        updates = {
            "status": "completed",
            "finished_at": utc_now(),
            "total_pages": total_pages,
            "ocr_pages": ocr_pages,
            "question_count": question_count,
            "skipped_blocks": skipped_blocks,
            "duplicate_count": duplicate_count,
            "error_stage": None,
            "error_message": None,
            "cancellation_reason": None,
        }
        self._transition_run(
            run_id,
            from_statuses=("running",),
            updates=updates,
            action="finishing extraction run",
        )
        self._release_run_lock(run_id)

    def fail_run(
        self,
        run_id: int,
        *,
        stage: str,
        message: str,
    ) -> None:
        updates = {
            "status": "failed",
            "finished_at": utc_now(),
            "error_stage": stage,
            "error_message": message,
        }
        self._transition_run(
            run_id,
            from_statuses=("running",),
            updates=updates,
            action="recording extraction failure",
        )
        self._release_run_lock(run_id)

    def cancel_run(
        self,
        run_id: int,
        *,
        reason: str = "Cancelled by user.",
    ) -> None:
        updates = {
            "status": "cancelled",
            "finished_at": utc_now(),
            "cancellation_reason": reason,
            "error_stage": "cancelled",
            "error_message": reason,
        }
        self._transition_run(
            run_id,
            from_statuses=("running",),
            updates=updates,
            action="cancelling extraction run",
        )
        self._release_run_lock(run_id)

    def mark_run_running(self, run_id: int) -> None:
        row = self._fetchone(
            "SELECT resume_count FROM runs WHERE id = ?",
            (run_id,),
            action="preparing run resume",
        )
        if row is None:
            raise DatabaseError(f"Run {run_id} was not found.")
        if not self._acquire_run_lock(run_id):
            raise InvalidRunTransitionError(
                f"Run {run_id} is still active in another process and cannot be resumed."
            )
        try:
            self._transition_run(
                run_id,
                from_statuses=("failed", "cancelled"),
                updates={
                    "status": "running",
                    "finished_at": None,
                    "error_stage": None,
                    "error_message": None,
                    "cancellation_reason": None,
                    "resume_count": int(row["resume_count"] or 0) + 1,
                },
                action="resuming extraction run",
            )
        except Exception:
            self._release_run_lock(run_id)
            raise

    def add_page(self, run_id: int, page: PageText, cleaned_text: str) -> None:
        self._execute(
            """
            INSERT OR REPLACE INTO pages
                (run_id, page_no, source, raw_text, cleaned_text)
            VALUES (?, ?, ?, ?, ?)
            """,
            (run_id, page.page_no, page.source, page.raw_text, cleaned_text),
            action="saving page",
        )

    def add_question(self, run_id: int, question: Question) -> bool:
        cursor = self._execute(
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
            action="saving question",
        )
        return cursor.rowcount > 0

    def save_page_progress(
        self,
        run_id: int,
        page: PageText,
        cleaned_text: str,
        *,
        question_count: int,
        skipped_blocks: int,
        duplicate_count: int,
    ) -> None:
        self._execute(
            """
            INSERT OR REPLACE INTO pages
                (run_id, page_no, source, raw_text, cleaned_text,
                 question_count, skipped_blocks, duplicate_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                page.page_no,
                page.source,
                page.raw_text,
                cleaned_text,
                question_count,
                skipped_blocks,
                duplicate_count,
            ),
            action="saving page checkpoint",
        )
        cursor = self._execute(
            """
            UPDATE runs
               SET checkpoint_page = (
                       SELECT COALESCE(MAX(page_no), 0)
                         FROM pages
                        WHERE run_id = ?
                   ),
                   processed_pages = (
                       SELECT COUNT(*) FROM pages WHERE run_id = ?
                   ),
                   ocr_pages = (
                       SELECT COUNT(*)
                         FROM pages
                        WHERE run_id = ? AND source = 'ocr'
                   ),
                   question_count = (
                       SELECT COALESCE(SUM(question_count), 0)
                         FROM pages
                        WHERE run_id = ?
                   ),
                   skipped_blocks = (
                       SELECT COALESCE(SUM(skipped_blocks), 0)
                         FROM pages
                        WHERE run_id = ?
                   ),
                   duplicate_count = (
                       SELECT COALESCE(SUM(duplicate_count), 0)
                         FROM pages
                        WHERE run_id = ?
                   )
             WHERE id = ? AND status = 'running'
            """,
            (
                run_id,
                run_id,
                run_id,
                run_id,
                run_id,
                run_id,
                run_id,
            ),
            action="updating run checkpoint",
        )
        if cursor.rowcount != 1:
            self.conn.rollback()
            raise InvalidRunTransitionError(
                f"Run {run_id} is not running and cannot update its checkpoint."
            )
        self._commit(action="saving page checkpoint")

    def processed_page_numbers(self, run_id: int) -> set[int]:
        rows = self._fetchall(
            "SELECT page_no FROM pages WHERE run_id = ? ORDER BY page_no",
            (run_id,),
            action="reading run checkpoints",
        )
        return {int(row["page_no"]) for row in rows}

    def page_stats(self, run_id: int) -> dict[str, int]:
        row = self._fetchone(
            """
            SELECT COUNT(*) AS processed_pages,
                   COALESCE(SUM(question_count), 0) AS question_count,
                   COALESCE(SUM(skipped_blocks), 0) AS skipped_blocks,
                   COALESCE(SUM(duplicate_count), 0) AS duplicate_count,
                   COALESCE(SUM(CASE WHEN source = 'ocr' THEN 1 ELSE 0 END), 0)
                       AS ocr_pages,
                   COALESCE(MAX(page_no), 0) AS checkpoint_page
              FROM pages
             WHERE run_id = ?
            """,
            (run_id,),
            action="reading run checkpoint totals",
        )
        if row is None:
            return {
                "processed_pages": 0,
                "question_count": 0,
                "skipped_blocks": 0,
                "duplicate_count": 0,
                "ocr_pages": 0,
                "checkpoint_page": 0,
            }
        return {key: int(row[key]) for key in row.keys()}

    def rollback(self) -> None:
        self.conn.rollback()

    def commit(self) -> None:
        self._commit()

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        row = self._fetchone(
            "SELECT * FROM runs WHERE id = ?",
            (run_id,),
            action="reading extraction run",
        )
        return dict(row) if row else None

    def latest_run(self) -> dict[str, Any] | None:
        row = self._fetchone(
            "SELECT * FROM runs ORDER BY id DESC LIMIT 1",
            action="reading extraction run",
        )
        return dict(row) if row else None

    def iter_questions(
        self,
        run_id: int,
        *,
        reviewed_only: bool = False,
    ) -> Iterator[dict[str, Any]]:
        sql = "SELECT * FROM questions WHERE run_id = ? AND deleted_at IS NULL"
        if reviewed_only:
            sql += " AND reviewed = 1"
        sql += " ORDER BY topic, id"
        rows = self._fetchall(sql, (run_id,), action="reading questions")
        for row in rows:
            item = dict(row)
            item["options"] = json.loads(item.pop("options_json"))
            yield item

    def iter_deleted_questions(self, run_id: int) -> Iterator[dict[str, Any]]:
        rows = self._fetchall(
            """
            SELECT *
              FROM questions
             WHERE run_id = ? AND deleted_at IS NOT NULL
             ORDER BY deleted_at DESC, id DESC
            """,
            (run_id,),
            action="reading deleted questions",
        )
        for row in rows:
            item = dict(row)
            item["options"] = json.loads(item.pop("options_json"))
            yield item

    def topic_counts(self, run_id: int) -> dict[str, int]:
        rows = self._fetchall(
            """
            SELECT topic, COUNT(*) AS count
              FROM questions
             WHERE run_id = ? AND deleted_at IS NULL
             GROUP BY topic
             ORDER BY count DESC
            """,
            (run_id,),
            action="counting topics",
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
            self._execute(
                """
                UPDATE questions
                   SET topic = ?, question = ?, options_json = ?, answer = ?
                 WHERE id = ? AND deleted_at IS NULL
                """,
                (
                    topic,
                    question,
                    json.dumps(list(options), ensure_ascii=False),
                    answer,
                    question_id,
                ),
                action="updating question",
            )
        else:
            self._execute(
                """
                UPDATE questions
                   SET topic = ?, question = ?, options_json = ?, answer = ?,
                       reviewed = ?, reviewed_at = ?
                 WHERE id = ? AND deleted_at IS NULL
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
                action="updating question",
            )
        self._commit(action="saving question")

    def delete_question(self, question_id: int) -> bool:
        cursor = self._execute(
            """
            UPDATE questions
               SET deleted_at = ?
             WHERE id = ? AND deleted_at IS NULL
            """,
            (utc_now(), question_id),
            action="moving question to trash",
        )
        self._commit(action="moving question to trash")
        return cursor.rowcount > 0

    def restore_question(self, question_id: int) -> bool:
        cursor = self._execute(
            """
            UPDATE questions
               SET deleted_at = NULL
             WHERE id = ? AND deleted_at IS NOT NULL
            """,
            (question_id,),
            action="restoring deleted question",
        )
        self._commit(action="restoring deleted question")
        return cursor.rowcount > 0

    def refresh_run_counts(self, run_id: int) -> None:
        self._execute(
            """
            UPDATE runs
               SET question_count = (
                   SELECT COUNT(*)
                     FROM questions
                    WHERE run_id = ? AND deleted_at IS NULL
               )
             WHERE id = ?
            """,
            (run_id, run_id),
            action="refreshing run counts",
        )
        self._commit(action="refreshing run counts")

    def review_counts(self, run_id: int) -> dict[str, int]:
        row = self._fetchone(
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(reviewed), 0) AS reviewed
              FROM questions
             WHERE run_id = ? AND deleted_at IS NULL
            """,
            (run_id,),
            action="counting reviewed questions",
        )
        if row is None:
            return {"total": 0, "reviewed": 0, "pending": 0}
        total = int(row["total"])
        reviewed = int(row["reviewed"])
        return {"total": total, "reviewed": reviewed, "pending": total - reviewed}

    def close(self) -> None:
        self._release_all_run_locks()
        self.conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
